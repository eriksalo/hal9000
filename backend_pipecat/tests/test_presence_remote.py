"""Presence monitor behaviour that only a remote camera needs."""

import asyncio

import pytest

pytest.importorskip("cv2")
import numpy as np  # noqa: E402

from hal.config import VisionConfig  # noqa: E402
from hal.vision.presence import PresenceMonitor  # noqa: E402
from hal.vision.tracker import PresenceEvent  # noqa: E402

CONFIG = VisionConfig(
    camera_type="remote", presence_threshold_secs=0.0, departure_threshold_secs=0.0, detection_interval_secs=0.01
)
FACE = (10, 50, 50, 10)


class FakeCamera:
    def __init__(self, *, stale_means_empty: bool) -> None:
        self.stale_means_empty = stale_means_empty
        self.frame: np.ndarray | None = np.zeros((48, 64, 3), np.uint8)
        self.frame_seq = 1

    def start(self) -> None: ...

    def stop(self) -> None: ...

    def latest_frame(self) -> np.ndarray | None:
        return self.frame


class FakeRecognizer:
    def __init__(self) -> None:
        self.calls = 0

    def recognize(self, frame: np.ndarray) -> list:
        self.calls += 1
        return [("Erik", FACE, np.zeros(128))]


async def _run(camera: FakeCamera, steps) -> tuple[list[PresenceEvent], FakeRecognizer]:
    recognizer = FakeRecognizer()
    monitor = PresenceMonitor(CONFIG, camera=camera, recognizer=recognizer)
    events: list[PresenceEvent] = []

    async def collect(event: PresenceEvent) -> None:
        events.append(event)

    monitor.on_presence(collect)
    await monitor.start()
    try:
        await steps(camera)
    finally:
        await monitor.stop()
    return events, recognizer


def test_a_frame_is_analysed_once():
    async def steps(camera: FakeCamera) -> None:
        await asyncio.sleep(0.3)

    _, recognizer = asyncio.run(_run(FakeCamera(stale_means_empty=True), steps))
    assert recognizer.calls == 1


def test_remote_camera_going_quiet_empties_the_view():
    async def steps(camera: FakeCamera) -> None:
        await asyncio.sleep(0.1)
        camera.frame_seq += 1  # second sighting: Erik has arrived
        await asyncio.sleep(0.1)
        camera.frame = None  # the camera stops sending
        await asyncio.sleep(0.6)

    events, _ = asyncio.run(_run(FakeCamera(stale_means_empty=True), steps))
    assert [e.arrived for e in events if e.arrived] == [["Erik"]]
    assert [e.departed for e in events if e.departed] == [["Erik"]]


def test_local_camera_dropping_out_keeps_what_it_knew():
    async def steps(camera: FakeCamera) -> None:
        await asyncio.sleep(0.1)
        camera.frame_seq += 1
        await asyncio.sleep(0.1)
        camera.frame = None
        await asyncio.sleep(0.6)

    events, _ = asyncio.run(_run(FakeCamera(stale_means_empty=False), steps))
    assert not [e for e in events if e.departed]
