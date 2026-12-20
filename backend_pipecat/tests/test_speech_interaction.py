"""Film-faithful speech behaviour: wake reply, persona, clips, keyterms."""

import random

import pytest

from hal.config import load_config
from hal.prompts import (
    HAL_PERSONA,
    WAKE_ACKNOWLEDGEMENTS,
    idle_check_instruction,
    wake_acknowledgement,
    wake_context_note,
)
from hal.services.clips import clip_line, pcm_duration_secs


def test_wake_acknowledgement_names_the_person() -> None:
    for seed in range(20):
        line = wake_acknowledgement("Erik", rng=random.Random(seed))
        assert "Erik" in line
        assert "{" not in line
        assert len(line.split()) <= 6  # instant and short


def test_wake_acknowledgement_includes_the_film_reply() -> None:
    assert any("I read you" in template for template in WAKE_ACKNOWLEDGEMENTS)


def test_wake_note_and_idle_check_speak_to_the_person() -> None:
    assert "Erik" in wake_context_note("Erik")
    idle = idle_check_instruction("Erik")
    assert "Erik" in idle and "directly" in idle


def test_persona_is_film_hal_with_snark() -> None:
    lowered = HAL_PERSONA.lower()
    assert "snarky edge" in lowered and "deadpan" in lowered
    assert "unhurried" in lowered
    assert "human error" in lowered
    assert "never play the same clip twice in a row" in lowered


def test_clip_helpers() -> None:
    assert "Dave" in clip_line("sorrydave")
    assert clip_line("unknown_clip") == "unknown_clip"
    assert pcm_duration_secs(b"\x00" * 32000, 16000) == 1.0


def test_turn_defaults(monkeypatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    for name in ("FLUX_EOT_THRESHOLD", "WAKE_NO_REPLY_SECS", "CARTESIA_SPEED"):
        monkeypatch.delenv(name, raising=False)
    config = load_config()
    assert config.turn.flux_eot_threshold == 0.8
    assert config.turn.wake_no_reply_secs == 20.0
    assert config.tts.cartesia_speed is None
    monkeypatch.setenv("CARTESIA_SPEED", "0.9")
    assert load_config().tts.cartesia_speed == 0.9


def test_merge_keyterms_dedupes_and_caps() -> None:
    pytest.importorskip("pipecat")
    from hal.services.stt import merge_keyterms

    assert merge_keyterms(("HAL", "Dave"), ["dave", "Erik", " "]) == ["HAL", "Dave", "Erik"]
    assert len(merge_keyterms((), [f"n{i}" for i in range(50)])) == 30
