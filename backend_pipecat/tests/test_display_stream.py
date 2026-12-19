"""Audio level mapping and the eye display's push-stream logic (no hardware, no Pipecat)."""

from __future__ import annotations

import numpy as np
import pytest

from hal.audio_level import AudioLevels, pcm_level
from hal.display_serial import LineSplitter, find_port, parse_heartbeat, parse_heartbeat_payload
from hal.display_stream import DisplayStream
from hal.state import HALState
from hal.vision.gaze import gaze_target, pick_face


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
    assert stream.messages(now=100.0) == [state.display_payload(), {"dbg": {}}]  # clears stale overrides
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


# face locations are (top, right, bottom, left) in a 1000 x 500 frame
LEFT_SMALL = (200, 150, 300, 50)
RIGHT_BIG = (100, 950, 400, 650)


def test_gaze_is_mirrored_and_centred_on_the_face() -> None:
    assert gaze_target([], 1000, 500) is None
    assert gaze_target([("Erik", (200, 550, 300, 450))], 1000, 500) == (0.0, 0.0)
    x, y = gaze_target([("Erik", LEFT_SMALL)], 1000, 500)
    assert x > 0.9  # image left -> the viewer's right on the screen
    assert y == pytest.approx(0.0)
    x, _ = gaze_target([("Erik", LEFT_SMALL)], 1000, 500, mirror_x=False)
    assert x < -0.9


def test_gaze_prefers_the_person_in_conversation_then_the_nearest_face() -> None:
    faces = [("Erik", LEFT_SMALL), ("Unknown", RIGHT_BIG)]
    assert pick_face(faces) == RIGHT_BIG
    assert pick_face(faces, prefer="Erik") == LEFT_SMALL
    assert pick_face(faces, prefer="Dave") == RIGHT_BIG


def test_gaze_is_held_through_missed_frames_then_released() -> None:
    state = HALState()
    state.set_gaze((0.5, -0.2), now=50.0)
    state.set_gaze(None, now=51.0)  # detector missed a frame: keep looking
    assert state.current_gaze(now=52.0) == (0.5, -0.2)
    assert state.current_gaze(now=53.0) is None


def test_stream_sends_gaze_on_change_and_empty_when_lost() -> None:
    state = HALState()
    stream = DisplayStream(state)
    stream.messages(now=100.0)
    state.set_gaze((0.314, -0.1), now=100.0)
    assert stream.messages(now=100.04) == [{"g": [0.31, -0.1]}]
    assert stream.messages(now=100.08) == []
    assert stream.messages(now=103.0)[-1] == {"g": []}


def test_serial_lines_are_reassembled_across_chunks() -> None:
    splitter = LineSplitter()
    assert splitter.feed(b'{"hal_dis') == []
    assert splitter.feed(b'play":1200}\r\nE (12) wifi: noise\n{"hal') == ['{"hal_display":1200}', "E (12) wifi: noise"]
    assert splitter.feed(b'_display":2200}\n') == ['{"hal_display":2200}']
    assert splitter.feed(b"x" * 5000) == []  # runaway line is dropped, not kept forever
    assert splitter.feed(b'{"hal_display":3200}\n') == ['{"hal_display":3200}']


def test_heartbeat_is_told_apart_from_log_output() -> None:
    assert parse_heartbeat('{"hal_display":1200}') == 1200
    assert parse_heartbeat("E (568393) task_wdt: task not found") is None
    assert parse_heartbeat('{"hal_display":"soon"}') is None
    assert parse_heartbeat('{"state":"idle"}') is None


def test_serial_port_setting(tmp_path) -> None:
    device = tmp_path / "ttyACM0"
    device.touch()
    assert find_port("off") is None
    assert find_port(str(device)) == str(device)
    assert find_port(str(tmp_path / "missing")) is None


def test_stream_sends_debug_overrides_on_change_and_with_keepalives() -> None:
    state = HALState()
    stream = DisplayStream(state, keepalive_secs=2.0)
    stream.messages(now=100.0)
    state.eye_debug = {"pattern": "bars"}
    assert stream.messages(now=100.04) == [{"dbg": {"pattern": "bars"}}]
    assert stream.messages(now=100.08) == []
    assert stream.messages(now=102.1) == [state.display_payload(), {"dbg": {"pattern": "bars"}}]
    state.eye_debug = {}
    assert stream.messages(now=102.2) == [{"dbg": {}}]
    assert stream.messages(now=104.2) == [state.display_payload()]  # nothing to repeat once normal


def test_stream_sends_each_action_once_and_not_an_old_one_on_connect() -> None:
    state = HALState()
    state.fire_eye_action("blink")
    stream = DisplayStream(state)
    assert {"act": "blink"} not in stream.messages(now=100.0)
    state.fire_eye_action("focus")
    assert stream.messages(now=100.04) == [{"act": "focus"}]
    assert stream.messages(now=100.08) == []


def test_heartbeat_carries_render_stats() -> None:
    beat = parse_heartbeat_payload('{"hal_display":5000,"fps":30,"paint_us":21000,"blinks":3,"flicks":9,"dbg":0,"link":"usb"}')
    assert beat == {"hal_display": 5000, "fps": 30, "paint_us": 21000, "blinks": 3, "flicks": 9, "dbg": 0, "link": "usb"}
    assert parse_heartbeat('{"hal_display":5000,"fps":30}') == 5000
