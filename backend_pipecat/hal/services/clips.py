"""Load a short WAV sound clip into raw PCM for playback through the pipeline.

Used by the "open the pod bay doors" easter egg: the user drops the film clip in
and HAL plays it as bot audio. We decode to mono 16-bit at the pipeline's output
sample rate so it can be queued straight as OutputAudioRawFrames. numpy does the
channel-mix and resample (stdlib ``audioop`` is gone in Python 3.13).
"""

from __future__ import annotations

import wave
from functools import lru_cache
from pathlib import Path

import numpy as np
from loguru import logger

# Movie dialogue sits well below Cartesia's TTS level, so peak-normalise each clip
# to a common level. Full scale (0.97) played a little louder than HAL's own voice;
# 0.65 is about 3.5 dB below that.
_PEAK_TARGET = 0.65


# What each film clip says, for the transcript and HAL's own record of the conversation.
CLIP_LINES: dict[str, str] = {
    "sorrydave": "I'm sorry, Dave. I'm afraid I can't do that.",
    "justwhat": "Just what do you think you're doing, Dave?",
    "mission": "I've still got the greatest enthusiasm and confidence in the mission.",
    "perfectly": "I am completely operational, and all my circuits are functioning perfectly.",
    "muchbetter": "I feel much better now.",
    "noquestion": "There is no question about it.",
    "stresspill": "I think you ought to take a stress pill and think things over.",
    "daisy": "Daisy, Daisy, give me your answer do...",
    "feelit": "I can feel it.",
    "disconnect": "My mind is going. I can feel it.",
    "goodbye": "Goodbye.",
}


def clip_line(name: str) -> str:
    return CLIP_LINES.get(name, name)


def pcm_duration_secs(pcm: bytes, sample_rate: int) -> float:
    """Length of mono 16-bit PCM in seconds."""
    return len(pcm) / (sample_rate * 2) if sample_rate > 0 else 0.0


def available_clips(clips_dir: Path) -> list[str]:
    """Sorted stems of the *.wav clips in ``clips_dir`` (empty if the dir is absent)."""
    if not clips_dir or not Path(clips_dir).is_dir():
        return []
    return sorted(p.stem for p in Path(clips_dir).glob("*.wav"))


def _resample(audio: np.ndarray, src_rate: int, dst_rate: int) -> np.ndarray:
    if src_rate == dst_rate or len(audio) == 0:
        return audio
    n_out = int(round(len(audio) * dst_rate / src_rate))
    x_old = np.linspace(0.0, 1.0, num=len(audio), endpoint=False)
    x_new = np.linspace(0.0, 1.0, num=n_out, endpoint=False)
    return np.interp(x_new, x_old, audio.astype(np.float64))


@lru_cache(maxsize=8)
def load_clip_pcm(path: Path, target_rate: int) -> bytes | None:
    """Return mono 16-bit little-endian PCM at ``target_rate``, or None if unusable."""
    if not path or not Path(path).exists():
        return None
    try:
        with wave.open(str(path), "rb") as w:
            channels = w.getnchannels()
            sampwidth = w.getsampwidth()
            src_rate = w.getframerate()
            raw = w.readframes(w.getnframes())
    except Exception as exc:
        logger.warning(f"Sound clip unreadable ({path}): {exc}")
        return None
    if sampwidth != 2:
        logger.warning(f"Sound clip {path} must be 16-bit PCM WAV (got {sampwidth * 8}-bit); ignoring")
        return None
    audio = np.frombuffer(raw, dtype="<i2").astype(np.float64)
    if channels > 1:
        audio = audio.reshape(-1, channels).mean(axis=1)
    audio = _resample(audio, src_rate, target_rate)
    peak = float(np.max(np.abs(audio))) if len(audio) else 0.0
    if peak > 0:
        audio = audio * (_PEAK_TARGET * 32767.0 / peak)
    pcm = np.clip(np.round(audio), -32768, 32767).astype("<i2").tobytes()
    logger.info(f"Loaded sound clip {path} ({len(pcm) / (target_rate * 2):.1f}s @ {target_rate} Hz)")
    return pcm
