#!/usr/bin/env python3
"""A simulated xiaozhi device, for testing headless HAL without hardware.

Does what the firmware does: asks the OTA endpoint for its settings (pairing
first if HAL does not know it), opens the WebSocket, and talks. "Talking" is
playing a WAV file as the microphone.

    python scripts/device_sim.py --server http://10.0.0.202:8090 \\
        --dashboard http://10.0.0.202:8080 --wav question.wav --save-reply reply.wav

With --dashboard the pairing code is approved automatically; without it the code
is printed for you to type into the dashboard. Needs aiohttp and av.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
import wave
from pathlib import Path

import aiohttp
import av
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from hal.device.opus import OpusDecoder, OpusEncoder  # noqa: E402

FRAME_MS = 60
MIC_RATE = 16000


def load_wav_16k_mono(path: Path) -> bytes:
    """Any audio file PyAV can read, as 16 kHz mono PCM16."""
    resampler = av.AudioResampler(format="s16", layout="mono", rate=MIC_RATE)
    pcm = bytearray()
    with av.open(str(path)) as container:
        for frame in container.decode(audio=0):
            for out in resampler.resample(frame):
                pcm += out.to_ndarray().tobytes()
    return bytes(pcm)


def stamp(start: float) -> str:
    return f"[{time.monotonic() - start:6.2f}s]"


async def get_settings(http: aiohttp.ClientSession, args: argparse.Namespace) -> dict:
    """The OTA exchange, pairing if needed. Returns the ``websocket`` settings."""
    headers = {"Device-Id": args.device_id, "Client-Id": "00000000-0000-4000-8000-000000000001"}
    body = {"application": {"version": "0.0.1"}, "board": {"name": "device-sim"}}
    ota = args.server.rstrip("/") + "/xiaozhi/ota/"
    while True:
        async with http.post(ota, headers=headers, json=body) as response:
            response.raise_for_status()
            reply = await response.json()
        if "websocket" in reply:
            return reply["websocket"]
        code = reply["activation"]["code"]
        if args.dashboard:
            approve = args.dashboard.rstrip("/") + "/api/hal/devices/approve"
            async with http.post(approve, json={"code": code}) as response:
                print(f"paired via dashboard: HTTP {response.status}")
        else:
            print(f"Pairing code: {code}  (type it into the HAL dashboard)")
            while True:
                async with http.post(ota + "activate", headers=headers, json={}) as response:
                    if response.status == 200:
                        break
                await asyncio.sleep(3)


async def run(args: argparse.Namespace) -> int:
    start = time.monotonic()
    async with aiohttp.ClientSession() as http:
        settings = await get_settings(http, args)
        print(f"{stamp(start)} settings: url={settings['url']} token=<{len(settings['token'])} chars>")
        headers = {
            "Authorization": f"Bearer {settings['token']}",
            "Protocol-Version": "1",
            "Device-Id": args.device_id,
        }
        async with http.ws_connect(settings["url"], headers=headers) as ws:
            await ws.send_str(
                json.dumps(
                    {
                        "type": "hello",
                        "version": 1,
                        "features": {"hal_eye": args.hal_eye},
                        "transport": "websocket",
                        "audio_params": {"format": "opus", "sample_rate": MIC_RATE, "channels": 1, "frame_duration": FRAME_MS},
                    }
                )
            )
            hello = json.loads((await ws.receive(timeout=10)).data)
            out_rate = hello["audio_params"]["sample_rate"]
            print(f"{stamp(start)} server hello: {out_rate} Hz, session {hello['session_id'][:8]}")
            decoder = OpusDecoder(out_rate)
            reply_pcm = bytearray()
            utterances = 0
            speaking = False
            done = asyncio.Event()

            async def microphone() -> None:
                """Silence, then the WAV once HAL's opening line is over, then silence."""
                encoder = OpusEncoder(MIC_RATE, FRAME_MS)
                silence = bytes(MIC_RATE * 2 * FRAME_MS // 1000)
                speech = load_wav_16k_mono(Path(args.wav)) if args.wav else b""
                frame_bytes = len(silence)
                await ws.send_str(json.dumps({"type": "listen", "state": "start", "mode": "realtime"}))
                position = None  # None until HAL has finished its opening line
                next_time = time.monotonic()
                while not done.is_set() and not ws.closed:
                    if position is None and utterances >= 1 and not speaking and speech:
                        position = 0
                        print(f"{stamp(start)} >>> playing {args.wav} as the microphone")
                    if position is not None and position < len(speech):
                        chunk = speech[position : position + frame_bytes]
                        position += frame_bytes
                    else:
                        chunk = silence
                    for packet in encoder.encode(chunk):
                        await ws.send_bytes(packet)
                    next_time += FRAME_MS / 1000
                    await asyncio.sleep(max(0.0, next_time - time.monotonic()))

            mic = asyncio.create_task(microphone())
            wanted = 2 if args.wav else 1
            deadline = time.monotonic() + args.timeout
            try:
                while time.monotonic() < deadline:
                    try:
                        message = await ws.receive(timeout=max(0.1, deadline - time.monotonic()))
                    except asyncio.TimeoutError:
                        break
                    if message.type == aiohttp.WSMsgType.BINARY:
                        reply_pcm += decoder.decode(message.data)
                    elif message.type == aiohttp.WSMsgType.TEXT:
                        body = json.loads(message.data)
                        if body.get("type") == "hal_eye" and not args.show_eye:
                            continue
                        print(f"{stamp(start)} {json.dumps(body)}")
                        if body.get("type") == "tts" and body.get("state") == "start":
                            speaking = True
                        elif body.get("type") == "tts" and body.get("state") == "stop":
                            speaking = False
                            utterances += 1
                            if utterances >= wanted:
                                break
                    else:
                        print(f"{stamp(start)} socket closed by HAL ({message.type.name})")
                        break
            finally:
                done.set()
                await mic
            seconds = len(reply_pcm) / (2 * out_rate)
            peak = int(np.abs(np.frombuffer(bytes(reply_pcm), dtype=np.int16)).max()) if reply_pcm else 0
            print(f"{stamp(start)} heard {utterances} utterance(s), {seconds:.1f} s of audio, peak {peak}")
            if args.save_reply and reply_pcm:
                with wave.open(args.save_reply, "wb") as out:
                    out.setnchannels(1)
                    out.setsampwidth(2)
                    out.setframerate(out_rate)
                    out.writeframes(bytes(reply_pcm))
                print(f"saved HAL's audio to {args.save_reply}")
            return 0 if utterances >= wanted else 1


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--server", required=True, help="device endpoint base URL, e.g. http://10.0.0.202:8090")
    parser.add_argument("--dashboard", help="dashboard base URL; if given, pairing is approved automatically")
    parser.add_argument("--device-id", default="02:00:00:00:51:01", help="pretend MAC address")
    parser.add_argument("--wav", help="audio file to speak to HAL after its opening line")
    parser.add_argument("--save-reply", help="write everything HAL said to this WAV file")
    parser.add_argument("--hal-eye", action="store_true", help="announce features.hal_eye (receive the eye stream)")
    parser.add_argument("--show-eye", action="store_true", help="print hal_eye messages too")
    parser.add_argument("--timeout", type=float, default=60.0, help="give up after this many seconds")
    args = parser.parse_args()
    raise SystemExit(asyncio.run(run(args)))


if __name__ == "__main__":
    main()
