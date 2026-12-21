from dataclasses import replace

import pytest

from hal.config import HALConfig, LLMConfig, VisionConfig, apply_headless, load_config

REMOTE = VisionConfig(camera_type="remote", remote_stale_secs=5.0)


class Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


def jpeg(width: int = 64, height: int = 48, *, top_value: int = 255) -> bytes:
    """A JPEG whose top half is bright and bottom half dark."""
    cv2 = pytest.importorskip("cv2")
    import numpy as np

    image = np.zeros((height, width, 3), np.uint8)
    image[: height // 2] = top_value
    ok, buf = cv2.imencode(".jpg", image)
    assert ok
    return buf.tobytes()


def make_camera(config: VisionConfig = REMOTE):
    pytest.importorskip("cv2")
    from hal.vision.remote_camera import RemoteCamera

    clock = Clock()
    return RemoteCamera(config, clock=clock), clock


def test_headless_keeps_vision_for_a_remote_camera():
    base = HALConfig(llm=LLMConfig(api_key="sk-test"), vision=REMOTE)
    assert apply_headless(base).vision.enabled


def test_headless_remote_camera_respects_vision_disabled():
    base = HALConfig(llm=LLMConfig(api_key="sk-test"), vision=replace(REMOTE, enabled=False))
    assert not apply_headless(base).vision.enabled


def test_headless_env_with_remote_camera(monkeypatch, tmp_path):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    monkeypatch.setenv("HAL_HEADLESS", "true")
    monkeypatch.setenv("CAMERA_TYPE", "remote")
    monkeypatch.setenv("CAMERA_IDLE_INTERVAL_MS", "2000")
    config = load_config(dotenv_path=tmp_path / "nonexistent.env")
    assert config.vision.enabled
    assert config.vision.camera_type == "remote"
    assert config.vision.remote_idle_interval_ms == 2000


def test_interval_is_slow_in_an_empty_room_and_quick_otherwise():
    pytest.importorskip("cv2")
    from hal.vision.remote_camera import frame_interval_ms

    config = replace(REMOTE, remote_idle_interval_ms=1000, remote_active_interval_ms=300)
    assert frame_interval_ms(config, in_conversation=False, people_present=False) == 1000
    assert frame_interval_ms(config, in_conversation=True, people_present=False) == 300
    assert frame_interval_ms(config, in_conversation=False, people_present=True) == 300


def test_no_frame_before_the_first_push():
    camera, _ = make_camera()
    assert camera.latest_frame() is None
    assert camera.jpeg() is None
    assert camera.info() == {"type": "remote", "live": False, "frames": 0}


def test_push_makes_the_frame_available():
    camera, _ = make_camera()
    assert camera.push_jpeg(jpeg(64, 48), device_id="aa:bb")
    frame = camera.latest_frame()
    assert frame is not None and frame.shape == (48, 64, 3)
    assert camera.frame_seq == 1
    assert camera.jpeg() is not None and camera.jpeg_base64() is not None
    info = camera.info()
    assert info["live"] and info["size"] == "64x48" and info["device_id"] == "aa:bb"


def test_garbage_is_refused_and_keeps_the_last_frame():
    camera, _ = make_camera()
    camera.push_jpeg(jpeg())
    assert not camera.push_jpeg(b"not a jpeg")
    assert camera.frame_seq == 1
    assert camera.latest_frame() is not None


def test_a_stale_frame_is_not_served():
    camera, clock = make_camera()
    camera.push_jpeg(jpeg())
    clock.now += 4.0
    assert camera.latest_frame() is not None
    clock.now += 2.0
    assert camera.latest_frame() is None
    assert not camera.info()["live"]
    camera.push_jpeg(jpeg())
    assert camera.latest_frame() is not None


def test_rotate_180_flips_the_frame():
    camera, _ = make_camera(replace(REMOTE, rotate_180=True))
    camera.push_jpeg(jpeg())
    frame = camera.latest_frame()
    assert frame[0, 0, 0] < 60 and frame[-1, -1, 0] > 200
