import subprocess
import sys
from pathlib import Path

import pytest

from hal.config import HALConfig, LLMConfig, apply_headless, load_config
from hal.services.volume import VolumeControl

BACKEND_ROOT = Path(__file__).resolve().parent.parent


def test_apply_headless_turns_off_local_hardware():
    config = apply_headless(HALConfig(llm=LLMConfig(api_key="sk-test")))
    assert config.headless
    assert not config.vision.enabled
    assert not config.wake.enabled
    assert not config.hailo.enabled
    assert not config.audio.echo_mute
    assert config.audio.startup_volume is None
    assert config.server.display_serial_port == "off"


def test_apply_headless_keeps_everything_else():
    base = HALConfig(llm=LLMConfig(api_key="sk-test"), default_person="Erik")
    config = apply_headless(base)
    assert config.llm == base.llm
    assert config.stt == base.stt
    assert config.tts == base.tts
    assert config.memory == base.memory
    assert config.default_person == "Erik"


def test_headless_env_beats_hardware_settings(monkeypatch, tmp_path):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    monkeypatch.setenv("HAL_HEADLESS", "true")
    monkeypatch.setenv("VISION_ENABLED", "true")
    monkeypatch.setenv("WAKE_ENABLED", "true")
    monkeypatch.setenv("ECHO_MUTE", "true")
    monkeypatch.setenv("DISPLAY_SERIAL_PORT", "/dev/ttyACM0")
    config = load_config(dotenv_path=tmp_path / "nonexistent.env")
    assert config.headless
    assert not config.vision.enabled
    assert not config.wake.enabled
    assert not config.audio.echo_mute
    assert config.server.display_serial_port == "off"


def test_not_headless_by_default(monkeypatch, tmp_path):
    monkeypatch.delenv("HAL_HEADLESS", raising=False)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    config = load_config(dotenv_path=tmp_path / "nonexistent.env")
    assert not config.headless


def test_disabled_volume_control_is_unavailable():
    assert not VolumeControl(card="1", enabled=False).available


def test_app_imports_without_camera_stack():
    """The headless image has no OpenCV/dlib; importing the app must not need them."""
    pytest.importorskip("pipecat")
    code = (
        "import sys; import hal.app, hal.status_server, hal.pipeline; "
        "bad = [m for m in ('cv2', 'picamera2', 'pyaudio') if m in sys.modules]; "
        "sys.exit(f'imported {bad}' if bad else 0)"
    )
    result = subprocess.run([sys.executable, "-c", code], cwd=BACKEND_ROOT, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr[-2000:]
