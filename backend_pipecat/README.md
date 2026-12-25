# HAL 9000 — conversational agent (Pipecat 1.x)

Self-contained on a Raspberry Pi 5 + Hailo-10H, cloud-assisted for the parts
that matter most (brain, ears, voice). Watches the camera, greets people it
knows, asks strangers their name, holds a natural full-duplex conversation, and
remembers everyone across conversations.

```
Pi 5 (edge)                                  Cloud (over the internet)
├─ mic / speakers  ── LocalAudioTransport     ├─ Deepgram Flux      STT + end-of-turn
├─ Pi Camera ─ face recognition ─ presence    ├─ Claude Opus 5.5    conversation (tools, 1h prompt cache)
├─ Silero VAD + Smart Turn v3.2 (fallback)    ├─ Claude Haiku 5.5   reflection, web search, vision
├─ Piper HAL voice (fallback, no-network line)└─ Cartesia Sonic     cloned HAL voice
├─ Hailo-10H: Whisper-Small (optional local ears)
├─ mem0 OSS + Qdrant (on disk) + notes.md
└─ status API :5000 → ESP32 eye display
```

## Layout

```
backend_pipecat/
├─ hal_autonomous.py      camera → greet → converse → remember (production entry point)
├─ hal_local.py           one conversation over local audio, no camera (dev)
├─ hal_webrtc.py          browser client via Pipecat dev runner, http://<pi>:7860/client
├─ hal/
│  ├─ config.py           every knob, loaded from .env
│  ├─ prompts.py          persona (stable, cached) + per-person context
│  ├─ pipeline.py         HALSession: builds and runs one Pipecat pipeline per conversation
│  ├─ app.py              AppContext: shared resources, presence → conversation orchestration
│  ├─ state.py            what HAL is doing right now (feeds the ESP32)
│  ├─ status_server.py    aiohttp API: /api/hal/display, /api/hal/face_frame, /api/hal/status, …
│  ├─ connectivity.py     online? no → HAL says so (Piper) and asks for the setup hotspot
│  ├─ services/           stt.py, tts.py, llm.py factories; hailo_stt.py (Whisper on the NPU)
│  ├─ tools/              remember / recall_memories / update_notes / web_search / analyze_camera /
│  │                      get_current_time / end_conversation / introduce_person
│  ├─ memory/             store.py (profiles, transcripts), notes.py (HAL's own notes),
│  │                      semantic.py (mem0 OSS), extraction.py (Haiku reflection)
│  └─ vision/             camera.py, faces.py, tracker.py, presence.py
├─ tests/                 pytest, runs anywhere (no hardware)
├─ systemd/               hal.service, hal-piper.service, hal-wifi-setup.service
├─ wifi_setup/            setup hotspot + captive page for a new Wi-Fi (stdlib only, runs as root)
├─ requirements.txt
└─ .env.example
```

## How a conversation works

1. Someone says the wake phrase → `AppContext.start_conversation(name, opening="wake")`,
   where `name` is the recognised face in view (or the unknown-person flow, or `PERSON_NAME`).
   With `WAKE_ENABLED=false`, `PresenceMonitor` seeing a known face for 3 s starts it instead.
2. `HALSession` loads the person's profile summary, HAL's `notes.md`, and the top mem0
   memories, builds the system prompt (persona first so the prompt cache hits), and
   registers the tools.
3. On the wake phrase HAL answers someone it knows at once with a canned film line
   ("Affirmative, Dave. I read you."), no LLM round trip; if nobody then speaks for
   `WAKE_NO_REPLY_SECS` it closes quietly. Strangers and presence-started sessions get an
   LLM-written opening instead.
4. Deepgram Flux decides when the user has finished speaking; Claude replies; Cartesia
   streams HAL's voice. Interruptions are handled by the aggregators.
5. HAL calls `remember` as it learns things and `end_conversation` when they say goodbye.
   A long silence gets one check-in, then a quiet close. Leaving the camera view ends it too.
6. On close, Haiku reflects on the transcript (facts, summary, mood, open threads) →
   `profile.json`, `summary.json`, `notes.md`, and the transcript is ingested into mem0.

Strangers: HAL asks their name; when they answer, `introduce_person` links the last
unknown face encoding to that name and the conversation continues as that person.

No network: HAL does not converse. If none of the cloud services is reachable when a
conversation would start, HAL says one line in the local Piper voice (it has lost contact,
join `HAL 9000 Brain Setup`), asks `hal-wifi-setup` to reopen its hotspot, and goes back to
waiting. The small on-device model that used to stand in for Claude is gone.

## Setup

```bash
cd ~/hal9000
python3 -m venv .venv && source .venv/bin/activate
pip install -r backend_pipecat/requirements.txt
sudo apt install python3-picamera2          # Pi Camera
cp backend_pipecat/.env.example backend_pipecat/.env   # fill in keys
```

Keys you need: `ANTHROPIC_API_KEY`, `DEEPGRAM_API_KEY`, `CARTESIA_API_KEY` +
`CARTESIA_VOICE_ID` (clone the HAL voice from a few clean Douglas Rain clips in the
Cartesia dashboard, paste the voice id). Everything else has a working default.

Local HAL voice fallback (Piper):

```bash
python -m piper.http_server --model hal_9000_model/hal.onnx --port 5002
```

Find audio device indices:

```bash
python -c "import pyaudio;p=pyaudio.PyAudio();[print(i,p.get_device_info_by_index(i)['name']) for i in range(p.get_device_count())]"
```

## Run

```bash
cd backend_pipecat
python hal_local.py --person Erik          # talk to HAL now, no camera
python hal_webrtc.py -t webrtc --host 0.0.0.0   # browser: http://<pi>:7860/client
python hal_autonomous.py                   # production: camera + status API on :5000
pytest -q tests                            # unit tests
```

Status API: `curl localhost:5000/api/hal/status`, `curl -X POST localhost:5000/api/hal/speak -d '{"text":"Hello, Dave."}' -H 'content-type: application/json'`.

Install as a service:

```bash
sudo cp systemd/hal.service systemd/hal-piper.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now hal-piper hal
journalctl -fu hal
```

## Wi-Fi at a new location

Neither half of HAL needs a keyboard to get onto a new network. Each opens an **open** (no
password) setup hotspot when it has no Wi-Fi, and one form sets up both.

| Half | Hotspot | Page | Code |
|------|---------|------|------|
| Brain (the Pi) | `HAL 9000 Brain Setup` | `http://10.42.0.1/` | `wifi_setup/`, `systemd/hal-wifi-setup.service` |
| Eye (ESP32 display) | `HAL 9000 Eye Setup` | `http://192.168.4.1/` | `esp32_display/src/wifi_setup.cpp` |

1. Power HAL up. The eye shows a QR code within half a minute; the brain's hotspot appears after
   about a minute and a half (boot, then 60 s without a network), and the QR code then switches to it.
2. Scan the QR code (or join the hotspot by name). The setup page opens by itself.
3. Pick the venue's network, type its password, press **Connect HAL**.

Whichever half gets the form joins the network, then hops onto the other half's hotspot and posts
the same form there, so both end up on the same network. The brain is the better one to use: it
proves the password before passing it on. A wrong password brings the hotspot back.

The brain's service only needs NetworkManager: no venv, no internet, no `hal.service`. New
connections are saved with DNS pinned to 1.1.1.1 / 8.8.8.8. While its hotspot is unused it checks
every three minutes whether a network it already knows has come back, and rejoins it.

Each hotspot stays up for **15 minutes**. If nobody has joined it by then it closes (a phone that
is connected, or a form just submitted, keeps it open). Both halves keep trying the networks they
already know, and the eye carries on over its USB link to the Pi. Saying the wake word with no
network makes HAL say so and reopens the brain's hotspot for another 15 minutes; the eye's own
hotspot comes back after a power cycle.

```bash
sudo cp systemd/hal-wifi-setup.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now hal-wifi-setup
journalctl -u hal-wifi-setup -f

python3 -m wifi_setup --dry-run --force-ap   # serve the page on :8088, change nothing
```

Both hotspots are open and the page is plain HTTP, so the venue password crosses the air
unencrypted for the few seconds of setup.

## Tuning

| Symptom | Knob |
|---|---|
| HAL answers too slowly | `LLM_MODEL=claude-sonnet-5-5`, keep `LLM_EFFORT=low`; check `usage.cache_read_input_tokens` in logs |
| HAL cuts you off mid-sentence | Flux: raise `FLUX_EOT_THRESHOLD` (0.8 → 0.85); local: raise `SMART_TURN_STOP_SECS` |
| HAL waits too long after you stop | lower `FLUX_EOT_THRESHOLD` / `SMART_TURN_STOP_SECS`; `VAD_STOP_SECS` |
| HAL talks too fast for HAL | `CARTESIA_SPEED=0.9` |
| Name misheard | add to `STT_KEYTERMS` |
| Wake word misses you / false-triggers | lower / raise `WAKE_THRESHOLD`; `WAKE_TRIGGER_FRAMES=2` to require two frames; `WAKE_VAD_THRESHOLD=0.3` |
| HAL answers conversations not meant for it | keep `WAKE_ENABLED=true` (presence alone no longer starts a session) |
| HAL forgets things | check `memory/people/<name>/notes.md` and `summary.json`; `MEMORY_SEMANTIC_ENABLED` |
| Pi CPU pegged | `SMART_TURN_CPU_COUNT=1`, lower `CAMERA_FPS`, raise `DETECTION_INTERVAL_SECS` |

## Wake word

`hal/wake.py` runs [openWakeWord](https://github.com/dscripka/openWakeWord) on the
echo-cancelled mic whenever no conversation is active (~5 ms per 80 ms frame on the Pi 5,
ONNX runtime). On a hit it starts a session for whoever the camera sees; the listener is
paused for the whole conversation so it never hears HAL's own voice. Nothing streams to the
cloud while HAL is idle, and HAL stops answering conversations that were not addressed to it.

```bash
pip install --no-deps 'openwakeword>=0.6'   # tflite-runtime has no py3.13/arm64 wheel; ONNX is used
python scripts/wake_test.py                 # listen 45 s, print scores and detections
python scripts/wake_test.py --wav clip.wav  # score a 16 kHz mono WAV offline
```

Knobs: `WAKE_MODEL`, `WAKE_THRESHOLD`, `WAKE_TRIGGER_FRAMES`, `WAKE_REFRACTORY_SECS` (see
`.env.example`). The dashboard pill shows `wake armed` / `wake paused`.

**Custom "Hey HAL" phrase.** The stock models are `hey_jarvis`, `hey_mycroft`, `alexa`,
`hey_rhasspy`. To get HAL's own name, train a model with the openWakeWord
[automatic training notebook](https://github.com/dscripka/openWakeWord/blob/main/notebooks/automatic_model_training.ipynb)
(Colab, ~1 h on a free GPU; it synthesises the phrase with TTS, no recordings needed), download
the resulting `hey_hal.onnx`, put it under `backend_pipecat/models/`, and set
`WAKE_MODEL=models/hey_hal.onnx`. Two-syllable phrases like "Hey HAL" false-trigger more than
longer ones; "Hello HAL" or "HAL, listen" train noticeably cleaner.

## Hailo-10H

Requires HailoRT ≥ 5.2.0 and hailo-apps checked out at `HAILO_APPS_PATH` (default
`/home/erik/hailo-apps`) with the Whisper HEFs downloaded (`hailo-download-resources`).
Set `HAILO_ENABLED=true` and `STT_PROVIDER=hailo` to use the NPU as HAL's ears. There is no
on-device brain any more; conversations need the network.

## Headless (container brain for the mini)

`hal_headless.py` runs the same brain on a host with no HAL hardware: no local
camera, no local-mic wake word, no Hailo, no ALSA volume, no USB display
link, no echo-mute. `HAL_HEADLESS=true` forces those off whatever else `.env` says.
It is meant for a Proxmox container serving a remote device (the mini) that owns
the microphone, speaker and screen.

```bash
cp .env.example .env                      # API keys
docker compose up -d --build              # dashboard on :80 and :8080, data in ./data
docker compose --profile tunnel up -d     # adds cloudflared once TUNNEL_TOKEN is set
```

- Dependencies are `requirements-headless.txt` (no PyAudio or local STT/TTS; Pipecat >= 1.19).
  The first image build compiles dlib, which takes several minutes.
- `/data` holds person memory, the mem0 store, known faces (`/data/face_database.json`),
  film clips (`/data/clips`) and the embedder cache.
- The dashboard has no authentication. Keep it on the LAN; never route a public
  tunnel hostname at the whole of port 8080.
- To open it as `http://<name>.local/`, install `avahi-daemon` on the host (not in the container)
  and in `/etc/avahi/avahi-daemon.conf` set `host-name=<name>`, `allow-interfaces=eth0` (keeps
  Docker's bridge addresses out of the answers), `use-ipv6=no` and `publish-aaaa-on-ipv4=no`
  (the ports are published on IPv4 only).
- Devices connect to `ws://<host>:8090/xiaozhi/v1/` with `Authorization: Bearer <DEVICE_TOKEN>`
  and speak the xiaozhi-esp32 WebSocket protocol (`hal/device/`). One connection is one
  conversation, with whoever the camera recognises, else `PERSON_NAME`. With no
  `DEVICE_TOKEN` the endpoint is not served.
- The dashboard's volume slider and HAL's `set_volume` tool set the device's own speaker volume
  (`hal/device/volume.py`; 100 unless changed). The device can only be told during a conversation,
  so a change made outside one applies when the next one starts.
- Vision comes from a camera board (`../mini_camera`, a XIAO ESP32S3 Sense) that posts
  JPEGs to `POST http://<host>:8090/camera/v1/frame` with the same bearer token.
  `CAMERA_TYPE=remote` (set by `docker-compose.yml`) turns it on: face recognition, the
  eye's gaze, `analyze_camera`, and naming an unknown face all work as on the Pi. Each
  reply tells the camera when to send the next frame (`CAMERA_IDLE_INTERVAL_MS`,
  `CAMERA_ACTIVE_INTERVAL_MS`); after `CAMERA_STALE_SECS` without one the view counts
  as empty. The camera never starts or ends a conversation: the device does that.
- The tunnel's public hostname must point at port 8090 only.
- Provisioning is the firmware's own: set its OTA URL to `http(s)://<host>/xiaozhi/ota/`
  (`CONFIG_OTA_URL`, or the OTA field on its WiFi setup page). An unknown device shows a
  six-digit code; type it into the dashboard's Devices panel and the device receives the
  WebSocket URL and token. Paired devices are stored in `<MEMORY_DIR>/devices.json`.
- Firmware that sends `features.hal_eye: true` in its hello also receives the eye stream
  (`hal/display_stream.py` messages wrapped as `{"type": "hal_eye", "payload": {...}}`).
- From firmware 2.7.0 the mini also keeps a standing eye link (`/hal/eye/v1/`,
  `hal/device/eye_link.py`), so the dashboard's Eye buttons work outside conversations. HAL
  tells it when a face is in view; the mini hears the wake word itself and turns its screen off after
  `EYE_BLANK_SECS` (300; 0 = never) with neither. A face, the wake word or a dashboard click
  turns it back on at full brightness (firmware 2.9.0; before that any sound woke it).

## Legacy

`backend/` (Flask + Vosk + hand-rolled state machine) and `frontend_pipecat/` (Daily.co
client) are superseded by this package and the prebuilt WebRTC client. They are kept for
reference only.

## Updating the mini over the network

Put its app image at `data/firmware/hal-mini.bin` on the headless host. At its next boot the
mini asks HAL for settings, sees a newer version and installs it. The version is the one built
into the image (`PROJECT_VER`), so raise it for every release. From 2.7.0 on, the **Restart**
button in the dashboard's Devices panel does this without touching the mini.
