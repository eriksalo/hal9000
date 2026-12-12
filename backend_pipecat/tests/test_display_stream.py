"""Audio level mapping and the eye display's push-stream logic (no hardware, no Pipecat)."""

from __future__ import annotations

import numpy as np
import pytest

from hal.audio_level import AudioLevels, pcm_level
from hal.display_stream import DisplayStream
from hal.state import HALState


def tone(amplitude: float, samples: int = 640) -> bytes:
    """A sine at ``amplitude`` (0..1 of full scale) as 16-bit PCM."""
    t = np.arange(samples, dtype=np.float32)
    return (np.sin(t * 0.2) * amplitude * 32767).astype(np.int16).tobytes()


def test_pcm_level_maps_db_range_to_unit_interval() -> None:
    assert pcm_level(b"", floor_db=-45, ceil_db=-12) == 0.0
    assert pcm_level(bytes(640), floor_db=-45, ceil_db=-12) == 0.0
    assert pcm_level(tone(1.0), floor_db=-45, ceil_db=-12) == 1.0
    quiet = pcm_level(tone(0.02), floor_db=-45, ceil_db=-12)
    loud = pcm_level(tone(0.2), floor_db=-45, ceil_db=-12)
    assert 0.0 < quiet < loud < 1.0


def test_pcm_level_ignores_a_trailing_odd_byte() -> None:
    assert pcm_level(tone(0.2) + b"\x01", floor_db=-45, ceil_db=-12) == pytest.approx(
        pcm_level(tone(0.2), floor_db=-45, ceil_db=-12)
    )


def test_levels_expire_when_audio_stops() -> None:
    levels = AudioLevels(hold_secs=0.25)
    levels.note_voice(tone(0.3), now=10.0)
    levels.note_mic(tone(0.3), now=10.1)
    voice, mic = levels.snapshot(now=10.2)
    assert voice > 0 and mic > 0
    assert levels.snapshot(now=10.3) == (0.0, mic)  # voice stale, mic still fresh
    assert levels.snapshot(now=11.0) == (0.0, 0.0)


def test_stream_sends_display_on_connect_then_only_on_change() -> None:
    state = HALState()
    stream = DisplayStream(state, keepalive_secs=2.0)
    assert stream.messages(now=100.0) == [state.display_payload()]
    assert stream.messages(now=100.04) == []
    state.set_mode("speaking")
    (message,) = stream.messages(now=100.08)
    assert message["state"] == "speaking"
    assert stream.messages(now=100.12) == []


def test_stream_repeats_display_as_keepalive() -> None:
    state = HALState()
    stream = DisplayStream(state, keepalive_secs=2.0)
    stream.messages(now=100.0)
    assert stream.messages(now=101.9) == []
    assert stream.messages(now=102.0) == [state.display_payload()]


def test_stream_sends_levels_while_they_change_and_a_final_zero() -> None:
    state = HALState()
    stream = DisplayStream(state)
    stream.messages(now=100.0)
    state.levels.note_voice(tone(0.3), now=100.0)
    (message,) = stream.messages(now=100.04)
    assert message["v"] > 0 and message["m"] == 0.0
    assert stream.messages(now=100.08) == []  # unchanged level: nothing to say
    assert stream.messages(now=100.5) == [{"v": 0.0, "m": 0.0}]  # audio stopped -> eye goes dark
    assert stream.messages(now=100.54) == []
