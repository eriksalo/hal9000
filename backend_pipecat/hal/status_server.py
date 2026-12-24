"""Small HTTP API for the ESP32 eye display, the debug page, and manual control.

Endpoints (compatible with the firmware in ``esp32_display/``):
    GET  /                              -> HAL control dashboard (HTML)
    GET  /health
    GET  /api/hal/display               -> {"mode": "eye"|"face", "state": ..., "person": ...}
    GET  /api/hal/ws                    -> WebSocket: display payload pushed on change + live
                                           voice/mic levels at 25 Hz (see hal/display_stream.py)
    GET  /api/hal/face_frame?red=true&size=480  -> JPEG
    GET  /api/vision/frame              -> JPEG (full size)
    GET  /api/hal/status                -> runtime state + presence debug info
    POST /api/hal/speak  {"text": ...}  -> HAL says the text (if a session is active)
    POST /api/hal/volume {"level": 0-100}-> set speaker output volume
    POST /api/hal/gaze   {"x": -1..1, "y": -1..1} -> point the eye by hand (held ~2.5 s; for tuning)
    GET  /api/hal/eye                   -> eye debug overrides, render stats, option lists
    POST /api/hal/eye    {...}          -> replace the eye debug overrides (hal/eye_debug.py); {} = normal
    POST /api/hal/eye/action {"name": "blink"|"focus"|"accent"} -> one-shot on the eye
    POST /api/hal/register {"name": ...}-> register the last unknown face under a name
    GET  /api/hal/devices               -> paired devices and devices waiting to pair (headless)
    POST /api/hal/devices/approve {"code": ...} -> pair the device showing that code
    POST /api/hal/devices/forget {"device_id": ...} -> unpair a device
    POST /api/hal/devices/restart {"device_id": ...} -> reboot a device over its eye link (installs new firmware)
    POST /api/hal/devices/test-audio?device_id=... -> the device hears the body (16 kHz mono
                                           s16le, up to 6 s) as if its microphone had: a wake word test
    POST /api/hal/devices/wake-tune {"device_id", "threshold": 0-1, "phrases": [{"text", "phonemes"?}]}
                                        -> other wake phrases, until the device restarts
    POST /api/hal/start  {"name": ...}  -> start a conversation manually
    POST /api/hal/end                   -> end the active conversation
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import time
from typing import TYPE_CHECKING

from aiohttp import web
from loguru import logger

from hal.display_stream import TICK_SECS, DisplayStream
from hal.device.eye_link import MAX_TEST_AUDIO_BYTES
from hal.device.registry import normalize_device_id
from hal.eye_debug import ACTIONS, EyeDebugError, options, sanitize_eye_debug

if TYPE_CHECKING:
    from hal.app import AppContext


DASHBOARD_HTML = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>HAL 9000</title>
<link rel="icon" type="image/svg+xml" href="data:image/svg+xml;base64,PHN2ZyB4bWxucz0iaHR0cDovL3d3dy53My5vcmcvMjAwMC9zdmciIHZpZXdCb3g9IjAgMCAzMiAzMiIgd2lkdGg9IjMyIiBoZWlnaHQ9IjMyIj4KICA8dGl0bGU+SEFMIDkwMDA8L3RpdGxlPgogIDxkZWZzPgogICAgPCEtLSBEYXJrIG1ldGFsbGljIGJlemVsIC0tPgogICAgPHJhZGlhbEdyYWRpZW50IGlkPSJiZXplbCIgY3g9IjUwJSIgY3k9IjQyJSIgcj0iNjAlIj4KICAgICAgPHN0b3Agb2Zmc2V0PSIwJSIgc3RvcC1jb2xvcj0iIzIwMjAyMCIvPgogICAgICA8c3RvcCBvZmZzZXQ9IjcwJSIgc3RvcC1jb2xvcj0iIzBkMGQwZCIvPgogICAgICA8c3RvcCBvZmZzZXQ9IjEwMCUiIHN0b3AtY29sb3I9IiMwMDAwMDAiLz4KICAgIDwvcmFkaWFsR3JhZGllbnQ+CiAgICA8IS0tIEV5ZSBib2R5OiByZWQgLT4gZGFyayByZWQgLT4gYmxhY2sgKG1hdGNoZXMgLmhhbC1leWUpIC0tPgogICAgPHJhZGlhbEdyYWRpZW50IGlkPSJleWUiIGN4PSI1MCUiIGN5PSI1MCUiIHI9IjUwJSI+CiAgICAgIDxzdG9wIG9mZnNldD0iMCUiIHN0b3AtY29sb3I9IiNmZjAwMDAiLz4KICAgICAgPHN0b3Agb2Zmc2V0PSI1MCUiIHN0b3AtY29sb3I9IiM4YjAwMDAiLz4KICAgICAgPHN0b3Agb2Zmc2V0PSIxMDAlIiBzdG9wLWNvbG9yPSIjMDAwMDAwIi8+CiAgICA8L3JhZGlhbEdyYWRpZW50PgogICAgPCEtLSBHbG93aW5nIGxlbnM6IHllbGxvdyAtPiByZWQgKG1hdGNoZXMgLmV5ZS1pbm5lcikgLS0+CiAgICA8cmFkaWFsR3JhZGllbnQgaWQ9ImxlbnMiIGN4PSI1MCUiIGN5PSI1MCUiIHI9IjUwJSI+CiAgICAgIDxzdG9wIG9mZnNldD0iMCUiIHN0b3AtY29sb3I9IiNmZmZmMDAiLz4KICAgICAgPHN0b3Agb2Zmc2V0PSIxMDAlIiBzdG9wLWNvbG9yPSIjZmYwMDAwIi8+CiAgICA8L3JhZGlhbEdyYWRpZW50PgogICAgPHJhZGlhbEdyYWRpZW50IGlkPSJnbG93IiBjeD0iNTAlIiBjeT0iNTAlIiByPSI1MCUiPgogICAgICA8c3RvcCBvZmZzZXQ9IjAlIiBzdG9wLWNvbG9yPSIjZmYwMDAwIiBzdG9wLW9wYWNpdHk9IjAuNTUiLz4KICAgICAgPHN0b3Agb2Zmc2V0PSIxMDAlIiBzdG9wLWNvbG9yPSIjZmYwMDAwIiBzdG9wLW9wYWNpdHk9IjAiLz4KICAgIDwvcmFkaWFsR3JhZGllbnQ+CiAgPC9kZWZzPgoKICA8IS0tIEJlemVsIHBsYXRlIC0tPgogIDxjaXJjbGUgY3g9IjE2IiBjeT0iMTYiIHI9IjE2IiBmaWxsPSJ1cmwoI2JlemVsKSIvPgogIDxjaXJjbGUgY3g9IjE2IiBjeT0iMTYiIHI9IjE1LjMiIGZpbGw9Im5vbmUiIHN0cm9rZT0iIzJhMDAwMCIgc3Ryb2tlLXdpZHRoPSIwLjciLz4KCiAgPCEtLSBPdXRlciByZWQgZ2xvdyAtLT4KICA8Y2lyY2xlIGN4PSIxNiIgY3k9IjE2IiByPSIxMyIgZmlsbD0idXJsKCNnbG93KSIvPgoKICA8IS0tIEV5ZSBib2R5IC0tPgogIDxjaXJjbGUgY3g9IjE2IiBjeT0iMTYiIHI9IjEwLjUiIGZpbGw9InVybCgjZXllKSIvPgoKICA8IS0tIEdsb3dpbmcgY2VudHJhbCBsZW5zIC0tPgogIDxjaXJjbGUgY3g9IjE2IiBjeT0iMTYiIHI9IjMuNiIgZmlsbD0idXJsKCNsZW5zKSIvPgoKICA8IS0tIFRpbnkgc3BlY3VsYXIgaGlnaGxpZ2h0IC0tPgogIDxjaXJjbGUgY3g9IjE0LjciIGN5PSIxNC43IiByPSIwLjkiIGZpbGw9IiNmZmZmZmYiIGZpbGwtb3BhY2l0eT0iMC44NSIvPgo8L3N2Zz4K">
<style>
  :root { --red:#e01010; --amber:#f5a623; --green:#39d353; --orange:#ff7a00; --bg:#0a0a0a; --panel:#141414; --dim:#6a6a6a; }
  * { box-sizing:border-box; }
  body { margin:0; background:var(--bg); color:#d8d8d8; font-family:"Courier New",monospace; }
  header { text-align:center; padding:14px; border-bottom:1px solid #222; letter-spacing:6px; color:#aaa; font-size:14px; }
  .wrap { max-width:960px; margin:0 auto; padding:16px; display:grid; gap:16px; grid-template-columns:1fr 1fr; }
  @media (max-width:720px){ .wrap{ grid-template-columns:1fr; } }
  .panel { background:var(--panel); border:1px solid #222; border-radius:10px; padding:16px; }
  .eye-wrap { grid-column:1 / -1; display:flex; align-items:center; gap:24px; justify-content:center; flex-wrap:wrap; }
  .eye { position:relative; width:180px; height:180px; border-radius:50%;
         background:radial-gradient(circle at 50% 45%, #150202 0%, #0a0000 68%, #000 100%);
         box-shadow:0 0 0 1px #050505, 0 0 46px 7px var(--accent,var(--red)),
                    0 0 100px 16px color-mix(in srgb, var(--accent,var(--red)) 36%, transparent),
                    inset 0 0 24px 7px #000;
         display:flex; align-items:center; justify-content:center;
         transition:box-shadow .55s ease; animation:breathe 5s ease-in-out infinite; }
  .eye::after { content:""; position:absolute; inset:8px; border-radius:50%;
         background:radial-gradient(circle at 50% 38%, #1b1b1b 0%, #0b0b0b 55%, #000 100%);
         box-shadow:inset 0 0 20px 7px #000, inset 0 3px 4px rgba(255,255,255,.05); }
  .lens { position:relative; z-index:1; width:56%; height:56%; border-radius:50%;
         background:radial-gradient(circle at 50% 40%, #ff7a5c 0%, #ff2410 22%, #cc0a00 46%, #6e0000 72%, #260000 100%);
         box-shadow:0 0 28px 8px rgba(255,40,16,.8), inset 0 0 22px 6px rgba(0,0,0,.65), inset 0 0 7px 1px rgba(255,150,120,.45);
         animation:flicker 6s ease-in-out infinite; }
  .core { position:absolute; top:40%; left:50%; width:30%; height:30%; transform:translate(-50%,-50%); border-radius:50%;
         background:radial-gradient(circle, #fffef6 0%, #ffe6a0 32%, #ffab18 56%, rgba(255,130,0,0) 78%);
         box-shadow:0 0 18px 6px rgba(255,200,96,.85); animation:corepulse 4s ease-in-out infinite; }
  .glint { position:absolute; top:29%; left:37%; width:13%; height:13%; border-radius:50%;
         background:radial-gradient(circle, rgba(255,255,255,.92) 0%, rgba(255,255,255,0) 70%); filter:blur(1px); }
  @keyframes breathe { 0%,100%{ transform:scale(.99);} 50%{ transform:scale(1.025);} }
  @keyframes flicker { 0%,100%{ filter:brightness(1);} 48%{ filter:brightness(1.09);} 52%{ filter:brightness(.95);} }
  @keyframes corepulse { 0%,100%{ opacity:.82; transform:translate(-50%,-50%) scale(.95);} 50%{ opacity:1; transform:translate(-50%,-50%) scale(1.07);} }
  .mode { font-size:26px; letter-spacing:3px; text-transform:uppercase; color:var(--accent,var(--red)); }
  .sub { color:var(--dim); font-size:13px; margin-top:4px; }
  h2 { margin:0 0 10px; font-size:12px; letter-spacing:2px; color:#888; text-transform:uppercase; }
  .row { display:flex; justify-content:space-between; padding:4px 0; border-bottom:1px solid #1d1d1d; font-size:14px; }
  .row span:last-child { color:#fff; }
  .say { min-height:40px; padding:8px 10px; background:#101010; border-left:3px solid #333; border-radius:4px; margin-top:6px; font-size:14px; }
  .say.you { border-color:var(--green); } .say.hal { border-color:var(--orange); }
  .cam { position:relative; width:100%; aspect-ratio:4/3; border-radius:8px; overflow:hidden; background:#000; }
  .cam img { width:100%; height:100%; object-fit:contain; display:block; }
  .cam.dark img { visibility:hidden; }
  .cam-msg { position:absolute; inset:0; display:none; flex-direction:column; align-items:center; justify-content:center;
             text-align:center; gap:8px; padding:24px; color:#b8b8b8; font-size:14px; line-height:1.5; }
  .cam.dark .cam-msg { display:flex; }
  .cam-msg b { color:var(--amber); font-weight:normal; letter-spacing:2px; text-transform:uppercase; }
  .cam:fullscreen { aspect-ratio:auto; border-radius:0; }
  .cam-foot { display:flex; justify-content:space-between; align-items:center; gap:10px; margin-top:8px; font-size:12px; color:#8a8a8a; }
  input,button { font-family:inherit; font-size:14px; }
  input { background:#0c0c0c; border:1px solid #333; color:#eee; padding:8px; border-radius:6px; }
  button { background:#1c1c1c; border:1px solid #444; color:#eee; padding:8px 14px; border-radius:6px; cursor:pointer; }
  button:hover { background:#2a2a2a; border-color:var(--red); }
  .ctl { display:flex; gap:8px; margin-top:8px; flex-wrap:wrap; }
  .ctl input { flex:1; min-width:120px; }
  .pill { font-size:11px; padding:2px 8px; border-radius:10px; border:1px solid #333; color:#999; }
  .online { color:var(--green); border-color:#1e4; } .offline { color:var(--red); border-color:#611; }
  .tag { color:var(--dim); font-size:12px; }
  .people-panel { grid-column:1 / -1; }
  .people-head { display:flex; align-items:center; justify-content:space-between; }
  .people { margin-top:8px; display:flex; flex-direction:column; gap:6px; }
  .person { display:flex; align-items:center; gap:10px; padding:8px 10px; background:#101010;
            border:1px solid #1d1d1d; border-radius:6px; }
  .person .pname { font-size:15px; color:#fff; min-width:120px; }
  .person .meta { color:var(--dim); font-size:12px; flex:1; }
  .person .here { color:var(--green); }
  .badge { font-size:10px; padding:1px 6px; border-radius:8px; border:1px solid #333; color:#999; }
  .badge.face { border-color:#355; color:#8cc; } .badge.mem { border-color:#453; color:#cb8; }
  .btn-ren { background:#161616; border:1px solid #444; color:#ccc; padding:5px 12px; border-radius:6px; cursor:pointer; }
  .btn-ren:hover { background:#262626; border-color:var(--amber); color:#fff; }
  .btn-del { background:#1c1010; border:1px solid #633; color:#e88; padding:5px 12px; border-radius:6px; cursor:pointer; }
  .btn-del:hover { background:#3a1414; border-color:var(--red); color:#fff; }
  .empty { color:var(--dim); font-size:13px; padding:6px 2px; }
  .eyedbg-panel { grid-column:1 / -1; }
  .eyebtns { display:flex; gap:8px; flex-wrap:wrap; margin-top:8px; }
  .eyebtns button.on { border-color:var(--amber); color:var(--amber); }
  .stats { font-size:12px; color:var(--dim); margin-top:10px; }
  .stats b { color:#fff; font-weight:normal; }
</style>
</head>
<body>
<header>H A L &nbsp; 9 0 0 0 &nbsp;&mdash;&nbsp; CONTROL</header>
<div class="wrap">
  <div class="panel eye-wrap">
    <div class="eye" id="eye"><div class="lens"><div class="core"></div><div class="glint"></div></div></div>
    <div>
      <div class="mode" id="mode">&mdash;</div>
      <div class="sub" id="sub">connecting&hellip;</div>
      <div style="margin-top:8px"><span class="pill" id="net">&mdash;</span> <span class="pill" id="esp">eye &mdash;</span> <span class="pill" id="wake">wake &mdash;</span></div>
    </div>
  </div>

  <div class="panel">
    <h2>Status</h2>
    <div class="row"><span>Speaking with</span><span id="person">&mdash;</span></div>
    <div class="row"><span>In conversation</span><span id="inconv">&mdash;</span></div>
    <div class="row"><span>People in view</span><span id="present">&mdash;</span></div>
    <div class="row"><span>Known faces</span><span id="faces">&mdash;</span></div>
    <div class="row"><span>Conversations</span><span id="count">&mdash;</span></div>
    <div class="row" id="devrow" style="display:none"><span>Device</span><span id="devstat">&mdash;</span></div>
    <div class="row"><span>Brain / Ears / Voice</span><span id="svc" class="tag">&mdash;</span></div>
    <h2 style="margin-top:16px">Transcript</h2>
    <div class="say you"><span class="tag">YOU&nbsp;</span><span id="you">&mdash;</span></div>
    <div class="say hal"><span class="tag">HAL&nbsp;</span><span id="hal">&mdash;</span></div>
  </div>

  <div class="panel">
    <h2>Camera</h2>
    <div class="cam dark" id="cambox">
      <img id="cam" alt="What HAL sees">
      <div class="cam-msg"><b id="camtitle">Connecting</b><span id="camwhy"></span></div>
    </div>
    <div class="cam-foot"><span id="caminfo">&mdash;</span><button onclick="$('cambox').requestFullscreen()">Full screen</button></div>
    <h2 style="margin-top:16px">Controls</h2>
    <div class="ctl">
      <input id="startName" placeholder="name (e.g. Erik)">
      <button onclick="startConv()">Start</button>
      <button onclick="endConv()">End</button>
    </div>
    <div class="ctl">
      <input id="sayText" placeholder="make HAL say&hellip;" onkeydown="if(event.key==='Enter')speak()">
      <button onclick="speak()">Speak</button>
    </div>
    <div class="ctl">
      <input id="regName" placeholder="name the last unknown face">
      <button onclick="register()">Register face</button>
    </div>
    <div class="ctl">
      <span class="tag" style="align-self:center">Volume</span>
      <input id="vol" type="range" min="0" max="100" value="100" oninput="volLabel()" onchange="setVol()">
      <span id="volval" class="tag" style="align-self:center;min-width:42px;text-align:right">&mdash;</span>
    </div>
    <div class="sub" id="msg" style="margin-top:8px"></div>
  </div>

  <div class="panel people-panel">
    <div class="people-head">
      <h2 style="margin:0">People HAL knows</h2>
      <button onclick="loadPeople()">Refresh</button>
    </div>
    <div class="people" id="people"><div class="empty">loading&hellip;</div></div>
  </div>

  <div class="panel people-panel" id="devpanel" style="display:none">
    <div class="people-head">
      <h2 style="margin:0">Devices</h2>
      <span>
        <input id="pairCode" placeholder="code shown on the device" inputmode="numeric" style="width:190px"
               onkeydown="if(event.key==='Enter')pairDevice()">
        <button onclick="pairDevice()">Pair</button>
      </span>
    </div>
    <div class="people" id="devices"><div class="empty">loading&hellip;</div></div>
  </div>

  <div class="panel eyedbg-panel">
    <h2 style="margin:0">Eye</h2>
    <div class="eyebtns">
      <span class="tag" style="align-self:center;min-width:52px">Mode</span>
      <button data-state="" onclick="eyeState('')" title="HAL picks the mode">Auto</button>
      <button data-state="idle" onclick="eyeState('idle')">Idle</button>
      <button data-state="listening" onclick="eyeState('listening')">Listening</button>
      <button data-state="thinking" onclick="eyeState('thinking')">Thinking</button>
      <button data-state="speaking" onclick="eyeState('speaking')">Speaking</button>
    </div>
    <div class="eyebtns">
      <span class="tag" style="align-self:center;min-width:52px">Look</span>
      <button data-preset="normal" onclick="eyePreset('normal')" title="HAL drives the eye">Normal</button>
      <button data-preset="steady" onclick="eyePreset('steady')" title="no blinks, flickers or breathing">Steady</button>
      <button data-preset="freeze" onclick="eyePreset('freeze')" title="stop all animation">Freeze</button>
      <button data-preset="bars" onclick="eyePreset('bars')" title="colour bars test pattern">Test pattern</button>
      <button onclick="eyeAct('blink')">Blink now</button>
    </div>
    <div class="stats" id="eyestats">no stats yet</div>
  </div>
</div>

<script>
const EYE = { idle:getcss('--red'), listening:getcss('--green'), thinking:getcss('--amber'), speaking:getcss('--orange'), offline:'#500' };
function getcss(v){ return getComputedStyle(document.documentElement).getPropertyValue(v).trim(); }
function $(id){ return document.getElementById(id); }
function flash(t){ $('msg').textContent = t; setTimeout(()=>{ if($('msg').textContent===t) $('msg').textContent=''; }, 4000); }

async function poll(){
  try {
    const r = await fetch('/api/hal/status',{cache:'no-store'}); const d = await r.json();
    const mode = d.mode || 'idle';
    document.documentElement.style.setProperty('--accent', EYE[mode] || EYE.idle);
    $('mode').textContent = mode;
    $('sub').textContent = d.in_conversation ? ('talking with '+(d.person||'someone')) : 'idle — watching';
    $('person').textContent = d.person || '—';
    $('inconv').textContent = d.in_conversation ? 'yes' : 'no';
    $('present').textContent = (d.people_present&&d.people_present.length)? d.people_present.join(', ') : 'nobody';
    $('faces').textContent = (d.known_faces&&d.known_faces.length)? d.known_faces.join(', ') : 'none enrolled';
    $('count').textContent = d.conversation_count ?? 0;
    const s = d.services||{}; $('svc').textContent = (s.llm||'?')+' / '+(s.stt||'?')+' / '+(s.tts||'?');
    $('you').textContent = d.last_user_text || '—';
    $('hal').textContent = d.last_hal_text || '—';
    $('net').textContent = d.online ? 'online' : 'offline'; $('net').className = 'pill '+(d.online?'online':'offline');
    if(d.headless) showDevice(d.devices||[]);
    else {
      const e = d.esp32||{}; $('esp').textContent = 'eye '+(e.connected?'connected':'offline'); $('esp').className='pill '+(e.connected?'online':'offline');
      $('wake').textContent = d.wake_armed ? 'wake armed' : (d.in_conversation ? 'wake paused' : 'wake off'); $('wake').className='pill '+(d.wake_armed?'online':'offline');
    }
    showCamera(d.camera||{});
    if(d.volume==null){ $('vol').disabled=true; $('volval').textContent='n/a'; }
    else { $('vol').disabled=false; if(!volDragging){ $('vol').value=d.volume; volLabel(); } }
  } catch(err){ $('sub').textContent = 'backend unreachable'; camDark('No signal','HAL is not answering. The picture returns when it does.'); }
}

// ---- Mini: its own online/offline state (headless only) -----------------
function ago(t){
  const s=Math.max(0, Date.now()/1000-t);
  return s<90 ? Math.round(s)+' s ago' : s<5400 ? Math.round(s/60)+' min ago' : s<129600 ? Math.round(s/3600)+' h ago' : Math.round(s/86400)+' days ago';
}
function deviceState(v){ return v.in_conversation ? 'talking' : v.online===true ? 'online' : v.online===false ? 'offline' : 'not seen since restart'; }
function showDevice(list){
  $('wake').style.display='none';  // the device listens for its own wake word
  $('devrow').style.display='';
  const v=list.find(x=>x.online) || list[0];
  if(!v){ $('esp').textContent='no device paired'; $('esp').className='pill offline'; $('devstat').textContent='none paired'; return; }
  const st=deviceState(v), name=v.board||v.device_id;
  $('esp').textContent=name+' '+st; $('esp').className='pill '+(v.online?'online':v.online===false?'offline':'');
  $('devstat').textContent=[st, v.firmware&&('v'+v.firmware), v.last_seen&&('last contact '+ago(v.last_seen))].filter(Boolean).join(', ');
}

// ---- Camera --------------------------------------------------------------
let camLive=false, camBusy=false;
function camDark(title, why){ camLive=false; $('cambox').classList.add('dark'); $('camtitle').textContent=title; $('camwhy').textContent=why; $('caminfo').textContent='no picture'; }
function showCamera(c){
  if(c.live){
    camLive=true;
    $('caminfo').textContent=['live', c.size, c.last_frame_secs_ago!=null&&(c.last_frame_secs_ago.toFixed(1)+' s old')].filter(Boolean).join(', ');
    return;
  }
  if(c.type==='none') return camDark('Camera off','Vision is turned off on this HAL.');
  if(c.problem && c.problem_secs_ago<60) return camDark('Camera fault', c.problem);
  if(c.last_frame_secs_ago!=null) return camDark('Signal lost','Last picture '+ago(Date.now()/1000-c.last_frame_secs_ago)+'. Check that the camera board has power and WiFi.');
  camDark('No picture yet', c.type==='remote' ? 'The camera board has not sent a frame since HAL started.' : 'The camera has not delivered a frame.');
}
// One request at a time, and none while the tab is hidden: being watched makes the camera send faster.
async function refreshCam(){
  if(!camLive || camBusy || document.hidden) return;
  camBusy=true;
  try {
    const r=await fetch('/api/vision/frame',{cache:'no-store'});
    if(!r.ok) return;
    const url=URL.createObjectURL(await r.blob()), img=$('cam'), old=img.src;
    img.src=url; await img.decode();
    $('cambox').classList.remove('dark');
    if(old.startsWith('blob:')) URL.revokeObjectURL(old);
  } catch(e){} finally { camBusy=false; }
}
async function post(url, body){
  try { const r = await fetch(url,{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify(body||{})});
    const d = await r.json().catch(()=>({})); flash(JSON.stringify(d)); poll(); loadPeople(); return d; }
  catch(e){ flash('request failed'); return {}; }
}
function startConv(){ post('/api/hal/start', {name: $('startName').value || undefined}); }
function endConv(){ post('/api/hal/end'); }
function speak(){ const t=$('sayText').value.trim(); if(t){ post('/api/hal/speak',{text:t}); $('sayText').value=''; } }
function register(){ const n=$('regName').value.trim(); if(n){ post('/api/hal/register',{name:n}); $('regName').value=''; } }

let volDragging=false;
$('vol').addEventListener('pointerdown',()=>{ volDragging=true; });
window.addEventListener('pointerup',()=>{ volDragging=false; });
function volLabel(){ $('volval').textContent = $('vol').value + '%'; }
function setVol(){ volDragging=false; post('/api/hal/volume',{level:parseInt($('vol').value,10)}); }

function badge(cls, text, color){
  const b=document.createElement('span'); b.className='badge '+(cls||''); b.textContent=text;
  if(color){ b.style.borderColor=color; b.style.color=color; } return b;
}
async function loadPeople(){
  const box=$('people');
  try {
    const r=await fetch('/api/hal/people',{cache:'no-store'}); const list=(await r.json()).people||[];
    box.innerHTML='';
    if(!list.length){ box.innerHTML='<div class="empty">No one enrolled yet. HAL adds people as it meets them.</div>'; return; }
    for(const p of list){
      const row=document.createElement('div'); row.className='person';
      const nm=document.createElement('div'); nm.className='pname'; nm.textContent=p.name; row.appendChild(nm);
      const meta=document.createElement('div'); meta.className='meta';
      const bits=[(p.conversation_count||0)+' conv'+(p.conversation_count===1?'':'s')];
      if(p.last_seen) bits.push('last seen '+String(p.last_seen).replace('T',' '));
      meta.textContent=bits.join('  •  '); row.appendChild(meta);
      if(p.present) row.appendChild(badge('', 'here now', '#39d353'));
      if(p.has_face) row.appendChild(badge('face','face'));
      if(p.has_memory) row.appendChild(badge('mem','memory'));
      const ren=document.createElement('button'); ren.className='btn-ren'; ren.textContent='Rename';
      ren.onclick=()=>renPerson(p.name); row.appendChild(ren);
      const del=document.createElement('button'); del.className='btn-del'; del.textContent='Delete';
      del.onclick=()=>delPerson(p.name); row.appendChild(del);
      box.appendChild(row);
    }
  } catch(e){ box.innerHTML='<div class="empty">could not load people</div>'; }
}
async function delPerson(name){
  if(!confirm('Delete '+name+'?\n\nThis erases their face, profile, notes, transcripts and semantic memory. It cannot be undone.')) return;
  await post('/api/hal/delete', {name});
}
async function renPerson(name){
  const nn=prompt('Rename '+name+' to:', name);
  if(nn===null) return;
  const t=nn.trim();
  if(!t || t===name) return;
  await post('/api/hal/rename', {old:name, new:t});
}

// ---- Devices (headless only) -------------------------------------------
async function loadDevices(){
  try {
    const d=await (await fetch('/api/hal/devices',{cache:'no-store'})).json();
    $('devpanel').style.display = d.enabled ? '' : 'none';
    if(!d.enabled) return;
    const box=$('devices'); box.innerHTML='';
    if(!d.approved.length && !d.pending.length){ box.innerHTML='<div class="empty">No devices yet. Point a device at this server and it will show a pairing code.</div>'; return; }
    for(const p of d.pending){
      const row=document.createElement('div'); row.className='person';
      const nm=document.createElement('div'); nm.className='pname'; nm.textContent=p.device_id; row.appendChild(nm);
      const meta=document.createElement('div'); meta.className='meta'; meta.textContent=(p.board||'unknown board')+'  •  waiting '+p.waiting_secs+' s'; row.appendChild(meta);
      row.appendChild(badge('', 'wants to pair', '#f0a020'));
      box.appendChild(row);
    }
    for(const a of d.approved){
      const row=document.createElement('div'); row.className='person';
      const nm=document.createElement('div'); nm.className='pname'; nm.textContent=a.device_id; row.appendChild(nm);
      const meta=document.createElement('div'); meta.className='meta'; meta.textContent=a.board||''; row.appendChild(meta);
      meta.textContent=[a.board, a.ip, a.firmware&&('v'+a.firmware)].filter(Boolean).join('  •  ');
      row.appendChild(badge('', deviceState(a), a.online ? '#39d353' : '#999'));
      if(a.eye_link){
        const rst=document.createElement('button'); rst.textContent='Restart'; rst.title='Also installs new firmware, if there is any';
        rst.onclick=()=>restartDevice(a.device_id); row.appendChild(rst);
      }
      const del=document.createElement('button'); del.className='btn-del'; del.textContent='Forget';
      del.onclick=()=>forgetDevice(a.device_id); row.appendChild(del);
      box.appendChild(row);
    }
  } catch(e){}
}
async function pairDevice(){
  const code=$('pairCode').value.trim(); if(!code) return;
  const r=await fetch('/api/hal/devices/approve',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({code})});
  const d=await r.json();
  flash(r.ok ? 'Paired '+d.device_id : (d.error||'pairing failed'));
  if(r.ok) $('pairCode').value='';
  loadDevices();
}
async function restartDevice(id){
  const r=await fetch('/api/hal/devices/restart',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({device_id:id})});
  const d=await r.json(); flash(r.ok ? 'Restarting' : (d.error||'restart failed'));
}
async function forgetDevice(id){
  if(!confirm('Forget device '+id+'?\n\nIt will have to be paired again.')) return;
  await fetch('/api/hal/devices/forget',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({device_id:id})});
  loadDevices();
}
loadDevices(); setInterval(loadDevices, 5000);

// ---- Eye ---------------------------------------------------------------
const EYE_PRESETS = {
  normal: {},
  steady: { off:['blink','flicker','breathe','jitter'] },
  freeze: { speed:0 },
  bars:   { pattern:'bars' },
};
let eyeCur={preset:'normal', state:''};
function presetOf(dbg){
  const {state, ...rest}=dbg||{}; const k=JSON.stringify(rest);
  for(const [n,p] of Object.entries(EYE_PRESETS)) if(JSON.stringify(p)===k) return n;
  return null;
}
function eyeShow(d){
  const cur=presetOf(d.debug), st=(d.debug||{}).state||'';
  if(cur!==null) eyeCur={preset:cur, state:st};
  document.querySelectorAll('.eyebtns button[data-preset]').forEach(b=>b.classList.toggle('on', b.dataset.preset===cur));
  document.querySelectorAll('.eyebtns button[data-state]').forEach(b=>b.classList.toggle('on', b.dataset.state===st));
  const s=d.stats||{};
  if(d.linked===false){ $('eyestats').innerHTML='<span style="color:var(--red)">The eye is not connected, so these buttons do nothing yet.</span>'; return; }
  if(s.fps!=null){
    const stale=s.age_s!=null && s.age_s>3;
    $('eyestats').innerHTML=(stale?'<span style="color:var(--red)">stale '+s.age_s+'s</span> · ':'')+
      'fps <b>'+s.fps+'</b> · blinks <b>'+s.blinks+'</b> · flickers <b>'+s.flicks+'</b>'+
      (s.asleep?' · <span style="color:var(--amber)">screen off: no wake word, nobody in view</span>':'')+
      (s.wake_s!=null?' · last wake word <b>'+s.wake_s+' s</b> ago':'')+
      (cur===null?' · <span style="color:var(--amber)">custom overrides</span>':'');
  }
}
function eyePreset(name){ eyeCur.preset=name; eyeSend(); }
function eyeState(name){ eyeCur.state=name; eyeSend(); }
async function eyeSend(){
  const body={...EYE_PRESETS[eyeCur.preset]}; if(eyeCur.state) body.state=eyeCur.state;
  try { const r=await fetch('/api/hal/eye',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify(body)});
    const d=await r.json(); if(d.error) flash(d.error); else eyeShow(d); }
  catch(e){ flash('eye request failed'); }
}
async function eyePollStats(){ try { eyeShow(await (await fetch('/api/hal/eye',{cache:'no-store'})).json()); } catch(e){} }
async function eyeAct(name){ await post('/api/hal/eye/action',{name}); }
eyePollStats(); setInterval(eyePollStats, 1000);

poll(); loadPeople(); setInterval(poll, 1000); setInterval(refreshCam, 300); setInterval(loadPeople, 5000);
</script>
</body>
</html>
"""


def create_status_app(ctx: "AppContext") -> web.Application:
    app = web.Application()
    app["ctx"] = ctx
    app.add_routes(
        [
            web.get("/", _dashboard),
            web.get("/health", _health),
            web.get("/api/hal/display", _display),
            web.get("/api/hal/ws", _display_ws),
            web.get("/api/hal/face_frame", _face_frame),
            web.get("/api/vision/frame", _vision_frame),
            web.get("/api/hal/status", _status),
            web.get("/api/hal/people", _people),
            web.post("/api/hal/delete", _delete_person),
            web.post("/api/hal/rename", _rename_person),
            web.post("/api/hal/speak", _speak),
            web.post("/api/hal/volume", _volume),
            web.post("/api/hal/gaze", _gaze),
            web.get("/api/hal/eye", _eye_get),
            web.post("/api/hal/eye", _eye_set),
            web.post("/api/hal/eye/action", _eye_action),
            web.post("/api/hal/register", _register),
            web.get("/api/hal/devices", _devices),
            web.post("/api/hal/devices/approve", _device_approve),
            web.post("/api/hal/devices/forget", _device_forget),
            web.post("/api/hal/devices/restart", _device_restart),
            web.post("/api/hal/devices/test-audio", _device_test_audio),
            web.post("/api/hal/devices/wake-tune", _device_wake_tune),
            web.post("/api/hal/start", _start),
            web.post("/api/hal/wake/training", _wake_training),
            web.get("/api/hal/wake/training", _wake_training_peak),
            web.post("/api/hal/end", _end),
        ]
    )
    return app


async def start_status_server(ctx: "AppContext", host: str, port: int) -> web.AppRunner:
    runner = web.AppRunner(create_status_app(ctx), access_log=None)
    await runner.setup()
    await web.TCPSite(runner, host, port).start()
    logger.info(f"Status server listening on http://{host}:{port}")
    return runner


async def _dashboard(request: web.Request) -> web.Response:
    return web.Response(text=DASHBOARD_HTML, content_type="text/html")


async def _health(request: web.Request) -> web.Response:
    return web.json_response({"status": "operational", "message": "All systems functional"})


async def _display(request: web.Request) -> web.Response:
    ctx: AppContext = request.app["ctx"]
    ctx.note_esp32(request.remote)
    return web.json_response(ctx.state.display_payload())


async def _display_ws(request: web.Request) -> web.WebSocketResponse:
    """Push display state + live audio levels to the eye until it disconnects."""
    ctx: AppContext = request.app["ctx"]
    ws = web.WebSocketResponse(heartbeat=10.0)
    await ws.prepare(request)
    logger.info(f"Eye display stream connected from {request.remote}")
    sender = asyncio.create_task(_display_ws_sender(ctx, ws, request.remote), name="hal-display-ws")
    try:
        async for _ in ws:  # the eye sends nothing; reading keeps ping/pong and close handling alive
            pass
    finally:
        sender.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await sender
        logger.info(f"Eye display stream from {request.remote} closed")
    return ws


async def _display_ws_sender(ctx: "AppContext", ws: web.WebSocketResponse, remote: str | None) -> None:
    stream = DisplayStream(ctx.state)
    try:
        while not ws.closed:
            for message in stream.messages(time.monotonic()):
                if "state" in message:
                    ctx.note_esp32(remote)  # keepalive doubles as the "eye connected" signal
                await ws.send_str(json.dumps(message, separators=(",", ":")))
            await asyncio.sleep(TICK_SECS)
    except (ConnectionError, RuntimeError) as exc:  # peer vanished mid-send
        logger.debug(f"Eye display stream send failed: {exc}")


async def _face_frame(request: web.Request) -> web.Response:
    ctx: AppContext = request.app["ctx"]
    if ctx.camera is None:
        return web.json_response({"error": "camera disabled"}, status=503)
    size = min(max(int(request.query.get("size", "480")), 64), 480)
    jpeg = ctx.camera.jpeg(size=size)
    if jpeg is None:
        return web.json_response({"error": "no frame"}, status=503)
    if request.query.get("red", "false").lower() == "true":
        from hal.vision.camera import red_filter  # OpenCV; only reachable with a camera

        jpeg = red_filter(jpeg)
    return web.Response(body=jpeg, content_type="image/jpeg")


async def _vision_frame(request: web.Request) -> web.Response:
    ctx: AppContext = request.app["ctx"]
    jpeg = ctx.camera.jpeg() if ctx.camera else None
    ctx.note_camera_viewed()
    if jpeg is None:
        return web.json_response({"error": "no frame"}, status=503)
    return web.Response(body=jpeg, content_type="image/jpeg")


async def _status(request: web.Request) -> web.Response:
    ctx: AppContext = request.app["ctx"]
    payload = ctx.state.status_payload()
    payload["tracker"] = ctx.presence.tracker.debug_info() if ctx.presence else {}
    payload["headless"] = ctx.config.headless
    payload["known_faces"] = ctx.recognizer.known_names() if ctx.recognizer else []
    payload["esp32"] = ctx.esp32_info()
    payload["camera"] = ctx.camera_info()
    payload["devices"] = _device_list(ctx)
    payload["services"] = ctx.service_profile_info()
    return web.json_response(payload)


async def _people(request: web.Request) -> web.Response:
    ctx: AppContext = request.app["ctx"]
    return web.json_response({"people": ctx.list_people()})


async def _delete_person(request: web.Request) -> web.Response:
    ctx: AppContext = request.app["ctx"]
    name = str((await request.json()).get("name", "")).strip()
    if not name:
        return web.json_response({"error": "name required"}, status=400)
    result = await ctx.delete_person(name)
    return web.json_response(result, status=200 if result.get("ok") else 409)


async def _rename_person(request: web.Request) -> web.Response:
    ctx: AppContext = request.app["ctx"]
    body = await request.json()
    old = str(body.get("old", "")).strip()
    new = str(body.get("new", "")).strip()
    if not old or not new:
        return web.json_response({"error": "old and new names required"}, status=400)
    result = await ctx.rename_person(old, new)
    return web.json_response(result, status=200 if result.get("ok") else 409)


async def _speak(request: web.Request) -> web.Response:
    ctx: AppContext = request.app["ctx"]
    text = str((await request.json()).get("text", "")).strip()
    if not text:
        return web.json_response({"error": "text required"}, status=400)
    if not await ctx.say(text):
        return web.json_response({"error": "no active conversation"}, status=409)
    return web.json_response({"status": "queued"})


async def _volume(request: web.Request) -> web.Response:
    ctx: AppContext = request.app["ctx"]
    if not ctx.volume or not ctx.volume.available:
        return web.json_response({"error": "volume control unavailable"}, status=409)
    body = await request.json() if request.can_read_body else {}
    level = body.get("level")
    if level is None:
        return web.json_response({"error": "level required"}, status=400)
    try:
        new = await ctx.volume.set(int(level))
    except (TypeError, ValueError):
        return web.json_response({"error": "level must be a number 0-100"}, status=400)
    if new is None:
        return web.json_response({"error": "could not set volume"}, status=500)
    ctx.state.volume = new
    return web.json_response({"volume": new})


async def _gaze(request: web.Request) -> web.Response:
    """Point the eye manually, as if a face were at (x, y). Face detection overrides it."""
    ctx: AppContext = request.app["ctx"]
    body = await request.json() if request.can_read_body else {}
    try:
        x = max(-1.0, min(1.0, float(body.get("x", 0.0))))
        y = max(-1.0, min(1.0, float(body.get("y", 0.0))))
    except (TypeError, ValueError):
        return web.json_response({"error": "x and y must be numbers in -1..1"}, status=400)
    ctx.state.set_gaze((x, y))
    return web.json_response({"gaze": [x, y]})


def _device_list(ctx: "AppContext") -> list[dict]:
    if ctx.devices is None:
        return []
    return [{**d, "eye_link": d["device_id"] in ctx.eye_links} for d in ctx.devices.approved()]


def _eye_payload(ctx: "AppContext") -> dict:
    stats = dict(ctx.state.eye_stats)
    at = stats.pop("at", None)
    stats["age_s"] = round(time.time() - at, 1) if at else None
    payload = {"debug": ctx.state.eye_debug, "stats": stats, "options": options()}
    if ctx.config.headless:
        payload["linked"] = any(d["eye_link"] for d in _device_list(ctx))
    return payload


async def _eye_get(request: web.Request) -> web.Response:
    return web.json_response(_eye_payload(request.app["ctx"]))


async def _eye_set(request: web.Request) -> web.Response:
    """Replace the eye's debug overrides with the posted set ({} restores normal)."""
    ctx: AppContext = request.app["ctx"]
    try:
        body = await request.json() if request.can_read_body else {}
        ctx.state.eye_debug = sanitize_eye_debug(body)
    except (EyeDebugError, json.JSONDecodeError) as exc:
        return web.json_response({"error": str(exc)}, status=400)
    if ctx.state.eye_debug:
        logger.info(f"Eye debug overrides: {ctx.state.eye_debug}")
    return web.json_response(_eye_payload(ctx))


async def _eye_action(request: web.Request) -> web.Response:
    ctx: AppContext = request.app["ctx"]
    body = await request.json() if request.can_read_body else {}
    name = str(body.get("name", ""))
    if name not in ACTIONS:
        return web.json_response({"error": f"name must be one of {', '.join(ACTIONS)}"}, status=400)
    ctx.state.fire_eye_action(name)
    return web.json_response({"action": name})


async def _register(request: web.Request) -> web.Response:
    ctx: AppContext = request.app["ctx"]
    name = str((await request.json()).get("name", "")).strip()
    if not name:
        return web.json_response({"error": "name required"}, status=400)
    if not ctx.register_last_unknown_face(name):
        return web.json_response({"error": "no unknown face seen recently"}, status=409)
    return web.json_response({"status": "registered", "name": name})


async def _devices(request: web.Request) -> web.Response:
    ctx: AppContext = request.app["ctx"]
    if ctx.devices is None:
        return web.json_response({"enabled": False, "approved": [], "pending": []})
    return web.json_response({"enabled": True, "approved": _device_list(ctx), "pending": ctx.devices.pending()})


async def _device_approve(request: web.Request) -> web.Response:
    """Pair the device that is showing this code."""
    ctx: AppContext = request.app["ctx"]
    if ctx.devices is None:
        return web.json_response({"error": "no device endpoint on this HAL"}, status=404)
    code = str((await request.json()).get("code", "")).strip()
    device_id = ctx.devices.approve_code(code) if code else None
    if device_id is None:
        return web.json_response({"error": "no device is showing that code"}, status=404)
    return web.json_response({"ok": True, "device_id": device_id})


async def _device_restart(request: web.Request) -> web.Response:
    ctx: AppContext = request.app["ctx"]
    body = await request.json() if request.can_read_body else {}
    device_id = normalize_device_id(str(body.get("device_id", "")))
    if ctx.state.in_conversation:
        return web.json_response({"error": "HAL is in a conversation"}, status=409)
    if not await ctx.eye_links.restart(device_id):
        return web.json_response({"error": "device is not connected"}, status=409)
    logger.info(f"Device {device_id} told to restart")
    return web.json_response({"restarting": device_id})


async def _device_wake_tune(request: web.Request) -> web.Response:
    ctx: AppContext = request.app["ctx"]
    try:
        body = await request.json()
        threshold = float(body["threshold"])
        phrases = [
            {key: str(phrase[key])[:64] for key in ("text", "phonemes") if phrase.get(key)}
            for phrase in body["phrases"][:16]
        ]
    except (ValueError, KeyError, TypeError, AttributeError):
        return web.json_response({"error": "need threshold and phrases"}, status=400)
    if not 0 < threshold < 1 or not phrases or not all("text" in phrase for phrase in phrases):
        return web.json_response({"error": "threshold must be 0-1 and every phrase needs text"}, status=400)
    tuning = {"threshold": threshold, "phrases": phrases}
    if not await ctx.eye_links.tune_wake_word(normalize_device_id(str(body.get("device_id", ""))), tuning):
        return web.json_response({"error": "device is not connected"}, status=409)
    return web.json_response({"trying": tuning})


async def _device_test_audio(request: web.Request) -> web.Response:
    ctx: AppContext = request.app["ctx"]
    device_id = normalize_device_id(request.query.get("device_id", ""))
    pcm = await request.read()
    if not pcm or len(pcm) % 2 or len(pcm) > MAX_TEST_AUDIO_BYTES:
        return web.json_response({"error": "body must be 16 kHz mono s16le, up to 6 s"}, status=400)
    if not await ctx.eye_links.play_test_audio(device_id, pcm):
        return web.json_response({"error": "device is not connected"}, status=409)
    return web.json_response({"playing_secs": len(pcm) / 32000})


async def _device_forget(request: web.Request) -> web.Response:
    ctx: AppContext = request.app["ctx"]
    if ctx.devices is None:
        return web.json_response({"error": "no device endpoint on this HAL"}, status=404)
    device_id = str((await request.json()).get("device_id", "")).strip()
    removed = ctx.devices.forget(device_id) if device_id else False
    return web.json_response({"ok": removed, "device_id": device_id}, status=200 if removed else 404)


async def _start(request: web.Request) -> web.Response:
    ctx: AppContext = request.app["ctx"]
    body = await request.json() if request.can_read_body else {}
    name = str(body.get("name", "")).strip() or ctx.config.default_person
    try:
        started = await ctx.start_conversation(name)
    except RuntimeError as exc:  # headless with no device connected: nothing to talk through
        return web.json_response({"status": "unavailable", "error": str(exc), "name": name}, status=503)
    return web.json_response({"status": "started" if started else "busy", "name": name})


MAX_WAKE_TRAINING_SECS = 1800.0


async def _wake_training(request: web.Request) -> web.Response:
    """Turn wake training mode on for ``seconds`` (0 = off): score but never fire."""
    ctx: AppContext = request.app["ctx"]
    if ctx.wake is None:
        return web.json_response({"error": "wake word is not enabled"}, status=409)
    body = await request.json() if request.can_read_body else {}
    try:
        seconds = min(MAX_WAKE_TRAINING_SECS, max(0.0, float(body.get("seconds", 0))))
    except (TypeError, ValueError):
        return web.json_response({"error": "seconds must be a number"}, status=400)
    ctx.wake.set_training(seconds)
    return web.json_response({"training": ctx.wake.training, "seconds": seconds, "armed": ctx.wake.armed})


async def _wake_training_peak(request: web.Request) -> web.Response:
    """The live model's peak score since the last call (resets it)."""
    ctx: AppContext = request.app["ctx"]
    if ctx.wake is None:
        return web.json_response({"error": "wake word is not enabled"}, status=409)
    return web.json_response(
        {"training": ctx.wake.training, "peak": round(ctx.wake.take_training_peak(), 3), "armed": ctx.wake.armed}
    )


async def _end(request: web.Request) -> web.Response:
    ctx: AppContext = request.app["ctx"]
    await ctx.end_conversation("manual")
    return web.json_response({"status": "ending"})
