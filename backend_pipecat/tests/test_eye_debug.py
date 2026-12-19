"""Validation of the dashboard's eye debug overrides."""

from __future__ import annotations

import pytest

from hal.eye_debug import EyeDebugError, sanitize_eye_debug


def test_normal_values_are_dropped() -> None:
    body = {"pattern": "eye", "state": None, "emotion": "", "speed": 1, "bright": 1.0, "off": [], "gaze": None}
    assert sanitize_eye_debug(body) == {}


def test_overrides_are_kept_and_clamped() -> None:
    body = {
        "pattern": "scroll", "state": "thinking", "emotion": "none", "speed": 20, "bright": 0.5,
        "off": ["glint", "blink", "blink"], "gaze": [2, -0.25], "v": 0.4, "m": -1,
    }
    assert sanitize_eye_debug(body) == {
        "pattern": "scroll", "state": "thinking", "emotion": "none", "speed": 8.0, "bright": 0.5,
        "off": ["blink", "glint"], "gaze": [1.0, -0.25], "v": 0.4, "m": 0.0,
    }


@pytest.mark.parametrize(
    "body",
    [{"pattern": "plaid"}, {"state": "dancing"}, {"off": ["sparkle"]}, {"gaze": [1]}, {"speed": "fast"}, []],
)
def test_unknown_values_are_rejected(body) -> None:
    with pytest.raises(EyeDebugError):
        sanitize_eye_debug(body)
