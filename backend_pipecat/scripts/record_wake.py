#!/usr/bin/env python3
"""Guided "Hello, HAL" recorder that runs WITH hal.service running.

    cd ~/hal9000/backend_pipecat
    ../.venv/bin/python scripts/record_wake.py              # 40 clips -> ~/hal-wake-clips-live
    ../.venv/bin/python scripts/record_wake.py --count 20

The wake model has to be trained on audio captured the way HAL actually listens:
service up, camera and face recognition running, the ReSpeaker's echo canceller in
its live state. So this puts the running service into wake *training mode* (it keeps
reading and scoring the mic but does not start a conversation), records each take
through the same audio path (pyaudio, 16 kHz mono, 1280-sample buffers, default
device), and shows what the live model scored it. Training mode is switched off on
exit and expires by itself if this script dies.

Low scores are not a problem: the takes the current model misses are exactly the
ones the retrain needs. Say it the ways you really say it.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.request
import wave
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from hal.config import load_config  # noqa: E402

SAMPLE_RATE = 16000
FRAME_SAMPLES = 1280  # 80 ms, same as the wake listener
CLIP_SECS = 2.0
SILENCE_RMS = 250.0  # below this the take almost certainly did not catch the phrase
TRAINING_SECS = 900.0  # refreshed every take; the service drops out of training mode by itself

# Cycled across the run so the model learns the phrase, not one cadence. Weighted
# toward the deliveries the current model misses: soft, fast, far, off-axis.
STYLES = (
    "normal, as you'd really say it",
    "softer, almost under your breath",
    "fast and clipped, run together",
    "from across the room",
    "normal, relaxed",
    "turned away from HAL, not looking at it",
    "tired / mumbled, end of the day",
    "from the doorway or while walking past",
    "a little louder, slightly impatient",
    "sitting down, at desk height",
)


def rms(samples: np.ndarray) -> float:
    return float(np.sqrt(np.mean(samples.astype(np.float64) ** 2))) if samples.size else 0.0


def save_wav(path: Path, samples: np.ndarray) -> None:
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(SAMPLE_RATE)
        wav.writeframes(samples.astype("<i2").tobytes())


def next_index(out_dir: Path) -> int:
    """Continue numbering after the clips already in ``out_dir``."""
    taken = [int(p.stem.split("_")[2]) for p in out_dir.glob("hello_hal_*.wav") if p.stem.split("_")[2].isdigit()]
    return max(taken) + 1 if taken else 0


class HalService:
    """The running HAL's status API."""

    def __init__(self, base_url: str) -> None:
        self.base_url = base_url.rstrip("/")

    def _call(self, method: str, path: str, body: dict | None = None) -> dict:
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(
            f"{self.base_url}{path}", data=data, method=method, headers={"content-type": "application/json"}
        )
        with urllib.request.urlopen(request, timeout=5) as response:
            return json.loads(response.read() or b"{}")

    def status(self) -> dict:
        return self._call("GET", "/api/hal/status")

    def set_training(self, seconds: float) -> dict:
        return self._call("POST", "/api/hal/wake/training", {"seconds": seconds})

    def take_peak(self) -> float:
        return float(self._call("GET", "/api/hal/wake/training").get("peak", 0.0))


def record_clip(stream, seconds: float) -> np.ndarray:
    frames = max(1, round(seconds * SAMPLE_RATE / FRAME_SAMPLES))
    chunks = [np.frombuffer(stream.read(FRAME_SAMPLES, exception_on_overflow=False), dtype=np.int16) for _ in range(frames)]
    return np.concatenate(chunks)


def countdown() -> None:
    for n in (3, 2, 1):
        print(f"  recording in {n}...", end="\r", flush=True)
        time.sleep(0.7)
    print("  >>> SAY IT NOW            ", flush=True)


def run(args: argparse.Namespace, service: HalService) -> int:
    import pyaudio  # local import so --help works without audio

    out_dir = Path(args.out).expanduser()
    out_dir.mkdir(parents=True, exist_ok=True)
    index = next_index(out_dir)

    audio = pyaudio.PyAudio()
    stream = audio.open(
        format=pyaudio.paInt16,
        channels=1,
        rate=SAMPLE_RATE,
        input=True,
        input_device_index=args.device,
        frames_per_buffer=FRAME_SAMPLES,
    )
    print("=" * 64)
    print("  HAL wake-word recorder: say 'Hello, HAL' once per take")
    print(f"  saving {args.count} clips to {out_dir} (starting at #{index})")
    print("  HAL stays running but will not answer until this finishes.")
    print("  Enter = record, r + Enter = redo the last take, Ctrl-C = stop.")
    print("=" * 64)

    done = 0
    last_path: Path | None = None
    try:
        while done < args.count:
            style = STYLES[index % len(STYLES)]
            print(f"\n[{done + 1}/{args.count}]  {style}")
            if input("  ready? ").strip().lower() == "r" and last_path is not None:
                last_path.unlink(missing_ok=True)
                index -= 1
                done -= 1
                print(f"  discarded {last_path.name}")
                last_path = None
                continue
            service.set_training(TRAINING_SECS)  # refresh the window and reset the peak
            countdown()
            if (stale := stream.get_read_available()) > 0:  # drop audio buffered while idle
                stream.read(stale, exception_on_overflow=False)
            clip = record_clip(stream, args.secs)
            level = rms(clip)
            if level < SILENCE_RMS:
                print(f"  (!) too quiet (rms {level:.0f}); that one did not register, try again")
                continue
            time.sleep(0.3)  # let the service finish scoring the tail of the take
            score = service.take_peak()
            last_path = out_dir / f"hello_hal_{index:03d}_score{round(score * 100):02d}.wav"
            save_wav(last_path, clip)
            verdict = "heard" if score >= args.threshold else "MISSED by the current model (useful!)"
            print(f"  saved {last_path.name}  rms {level:5.0f}  live score {score:.2f}  {verdict}")
            done += 1
            index += 1
    except KeyboardInterrupt:
        print("\n  stopped early; progress is saved.")
    finally:
        stream.stop_stream()
        stream.close()
        audio.terminate()

    clips = sorted(out_dir.glob("hello_hal_*.wav"))
    missed = sum(1 for p in clips if int(p.stem.rsplit("score", 1)[-1]) < round(args.threshold * 100))
    print(f"\n  {done} new clip(s); {len(clips)} total in {out_dir}, {missed} of them missed by the current model.")
    return 0


def main() -> int:
    cfg = load_config()
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", default="~/hal-wake-clips-live")
    parser.add_argument("--count", type=int, default=40)
    parser.add_argument("--secs", type=float, default=CLIP_SECS)
    parser.add_argument("--device", type=int, default=cfg.audio.input_device_index, help="pyaudio input device index")
    parser.add_argument("--status-url", default=f"http://localhost:{cfg.server.status_port}")
    parser.add_argument("--threshold", type=float, default=cfg.wake.threshold)
    args = parser.parse_args()

    service = HalService(args.status_url)
    try:
        if service.status().get("in_conversation"):
            print("HAL is in a conversation. Say 'not now, HAL' or wait for it to end, then run this again.")
            return 1
        service.set_training(TRAINING_SECS)
    except (urllib.error.URLError, OSError) as exc:
        print(f"Cannot reach HAL at {args.status_url} ({exc}). Is hal.service running?")
        return 1
    try:
        return run(args, service)
    finally:
        try:
            service.set_training(0)
            print("  HAL is listening for 'Hello, HAL' again.")
        except (urllib.error.URLError, OSError) as exc:
            print(f"  Could not switch training mode off ({exc}); it expires by itself within 15 minutes.")


if __name__ == "__main__":
    sys.exit(main())
