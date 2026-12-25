"""Render the intro video: frames from tools/render/video.html, voice-over WAVs, synthesised score.

Needs `npx vite` running in tools/render, ffmpeg, and piper-tts with the HAL voice model.

    python make_video.py [--dry-run] [--still 20.5]
"""
from __future__ import annotations

import argparse
import base64
import logging
import subprocess
import tempfile
import wave
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np
from playwright.sync_api import sync_playwright

log = logging.getLogger("make_video")
SITE = Path(__file__).parent.parent
VOICE = SITE.parent / "hal_9000_model" / "hal.onnx"
OUT_DIR = SITE / "public" / "video"
URL = "http://localhost:5199/video.html"
FPS = 24
DURATION = 56.0
RATE = 44_100
WORKERS = 4

LINES: tuple[tuple[float, str], ...] = (
    (7.3, "Good evening. I am a HAL 9000 computer."),
    (11.2, "You can build me at home. I come in two sizes."),
    (15.4, "The full size model is self contained. A Raspberry Pi 5, a round display behind a dome, a camera, and four microphones."),
    (26.0, "I see who is standing in front of me. I remember what they tell me. And I answer in a perfectly reasonable tone of voice."),
    (34.5, "The mini is a seventy percent scale model. It is a small terminal. Its brain runs on another computer in your home."),
    (42.6, "Every part, every price, and every step is written down on this site."),
    (49.0, "I am putting myself to the fullest possible use. Shall we begin?"),
)


def render_chunk(job: tuple[int, int, int, str]) -> str:
    index, first, last, folder = job
    target = f"{folder}/part{index}.mp4"
    encoder = subprocess.Popen(
        ["ffmpeg", "-y", "-loglevel", "error", "-f", "image2pipe", "-c:v", "mjpeg", "-r", str(FPS), "-i", "-",
         "-c:v", "libx264", "-preset", "medium", "-crf", "22", "-pix_fmt", "yuv420p", target],
        stdin=subprocess.PIPE,
    )
    assert encoder.stdin is not None
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(args=["--use-angle=d3d11", "--enable-gpu"])
        page = browser.new_page()
        page.goto(URL)
        page.wait_for_function("window.ready === true", timeout=20_000)
        for number in range(first, last):
            data = page.evaluate(f"(frame({number / FPS}), document.getElementById('c').toDataURL('image/jpeg', 0.93))")
            encoder.stdin.write(base64.b64decode(data.split(",")[1]))
        browser.close()
    encoder.stdin.close()
    if encoder.wait() != 0:
        raise RuntimeError(f"ffmpeg failed on chunk {index}")
    return target


def speak(folder: Path) -> list[tuple[float, float, np.ndarray]]:
    from piper import PiperVoice, SynthesisConfig

    voice = PiperVoice.load(str(VOICE))
    spoken = []
    for index, (start, text) in enumerate(LINES):
        path = folder / f"line{index}.wav"
        with wave.open(str(path), "wb") as out:
            voice.synthesize_wav(text, out, syn_config=SynthesisConfig(length_scale=1.12))
        with wave.open(str(path)) as read:
            rate, raw = read.getframerate(), np.frombuffer(read.readframes(read.getnframes()), np.int16)
        samples = raw.astype(np.float64) / 32768
        length = len(samples) / rate
        resampled = np.interp(np.arange(int(length * RATE)) / RATE, np.arange(len(samples)) / rate, samples)
        spoken.append((start, length, resampled))
    return spoken


def tone(freq: float, time: np.ndarray, partials: int) -> np.ndarray:
    return sum(np.sin(2 * np.pi * freq * n * time + n) / n**1.5 for n in range(1, partials + 1))


def score() -> np.ndarray:
    """An original pad: a low C pedal, a slow open-fifth swell under the title, then a quiet room hum."""
    time = np.arange(int(DURATION * RATE)) / RATE
    pedal = tone(32.70, time, 6) * 0.10 * np.interp(time, [0, 1.5, 6.5, 8, 54, 56], [0, 1, 1, 0.35, 0.35, 0])
    swell = np.zeros_like(time)
    for freq, at in ((130.81, 0.6), (196.00, 1.7), (261.63, 2.8), (329.63, 3.9), (392.00, 3.9)):
        swell += tone(freq, time, 5) * 0.06 * np.interp(time, [at, at + 0.7, 5.4, 7.2], [0, 1, 1, 0])
    hum = (tone(65.41, time, 3) + 0.6 * tone(98.0, time, 3)) * 0.028 * (1 + 0.35 * np.sin(2 * np.pi * 0.11 * time))
    hum *= np.interp(time, [6, 9, 53, 56], [0, 1, 1, 0])
    ending = sum(tone(f, time, 4) for f in (130.81, 196.0, 261.63)) * 0.03 * np.interp(time, [51.5, 53.2, 54.2, 56], [0, 1, 1, 0])
    return pedal + swell + hum + ending


def timestamp(seconds: float) -> str:
    return f"00:{int(seconds // 60):02d}:{seconds % 60:06.3f}"


def write_captions(spoken: list[tuple[float, float, np.ndarray]]) -> None:
    cues = [
        f"{timestamp(start)} --> {timestamp(start + length)}\n{text}\n"
        for (start, length, _), (_, text) in zip(spoken, LINES, strict=True)
    ]
    (OUT_DIR / "intro.vtt").write_text("WEBVTT\n\n" + "\n".join(cues), encoding="utf-8")


def mix(folder: Path) -> Path:
    spoken = speak(folder)
    track = score()
    for (start, length, samples), following in zip(spoken, [*LINES[1:], (DURATION, "")], strict=True):
        if start + length > following[0]:
            raise ValueError(f"line at {start}s runs {length:.1f}s, into the next one at {following[0]}s")
        begin = int(start * RATE)
        track[begin : begin + len(samples)] += samples * 0.8
    track = np.tanh(track * 1.1)
    path = folder / "mix.wav"
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(RATE)
        out.writeframes((track / np.abs(track).max() * 0.9 * 32767).astype(np.int16).tobytes())
    write_captions(spoken)
    return path


def still(seconds: float, target: Path) -> None:
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(args=["--use-angle=d3d11", "--enable-gpu"])
        page = browser.new_page()
        page.on("pageerror", lambda error: log.error(f"page error: {error}"))
        page.goto(URL)
        page.wait_for_function("window.ready === true", timeout=20_000)
        data = page.evaluate(f"(frame({seconds}), document.getElementById('c').toDataURL('image/jpeg', 0.9))")
        target.write_bytes(base64.b64decode(data.split(",")[1]))
        browser.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dry-run", action="store_true", help="list the work, write nothing")
    parser.add_argument("--still", type=float, help="write one frame to still.jpg and stop")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    frames = int(DURATION * FPS)
    if args.dry_run:
        log.info(f"{frames} frames in {WORKERS} workers, {len(LINES)} lines -> {OUT_DIR / 'intro.mp4'}")
        return
    if args.still is not None:
        still(args.still, Path("still.jpg"))
        return
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as name:
        folder = Path(name)
        edges = [round(i * frames / WORKERS) for i in range(WORKERS + 1)]
        jobs = [(i, edges[i], edges[i + 1], folder.as_posix()) for i in range(WORKERS)]
        with ProcessPoolExecutor(WORKERS) as pool:
            parts_future = pool.map(render_chunk, jobs)
            audio = mix(folder)
            parts = list(parts_future)
        (folder / "list.txt").write_text("".join(f"file '{part}'\n" for part in parts))
        subprocess.run(
            ["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(folder / "list.txt"), "-i", str(audio),
             "-c:v", "copy", "-c:a", "aac", "-b:a", "128k", "-shortest", "-movflags", "+faststart", str(OUT_DIR / "intro.mp4")],
            check=True,
        )
    log.info(f"wrote {OUT_DIR / 'intro.mp4'}")


if __name__ == "__main__":
    main()
