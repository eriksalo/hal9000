"""A camera on another board: frames arrive as JPEGs over the device port.

The mini's camera (a XIAO ESP32S3 Sense, firmware in ``mini_camera/``) posts a
frame, and the reply tells it how long to wait before the next one. Nothing
here opens a socket; ``hal.device.server`` owns the endpoint and calls
:meth:`RemoteCamera.push_jpeg`.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable

import cv2
import numpy as np
from loguru import logger

from hal.config import VisionConfig
from hal.vision.camera import FrameSource


def frame_interval_ms(
    config: VisionConfig, *, in_conversation: bool, people_present: bool, watched: bool = False
) -> int:
    """How long the camera should wait before its next frame.

    Slow when the room is empty, so the board stays cool in its case; quick while
    someone is in view or HAL is talking, so the eye can follow them, and while
    somebody has the camera open on the dashboard (``watched``).
    """
    active = in_conversation or people_present or watched
    return config.remote_active_interval_ms if active else config.remote_idle_interval_ms


class RemoteCamera(FrameSource):
    # An old frame says nothing about who is in the room now. When frames stop,
    # the presence monitor treats the view as empty instead of freezing on the
    # last face it saw.
    stale_means_empty = True

    def __init__(self, config: VisionConfig, *, clock: Callable[[], float] = time.monotonic):
        self.config = config
        self._clock = clock
        self._lock = threading.Lock()
        self._frame: np.ndarray | None = None
        self._frame_at = 0.0
        self._frame_seq = 0
        self._device_id: str | None = None
        self._was_live = False
        # Why the board has no picture to send, and when it last said so.
        self._problem: str | None = None
        self._problem_at = 0.0

    def start(self) -> None:
        logger.info("Remote camera: waiting for frames on the device port")

    def stop(self) -> None:
        with self._lock:
            self._frame = None

    def push_jpeg(self, data: bytes, *, device_id: str | None = None) -> bool:
        """Store one JPEG as the latest frame. False if it does not decode."""
        frame = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
        if frame is None:
            return False
        if self.config.rotate_180:
            frame = cv2.rotate(frame, cv2.ROTATE_180)
        with self._lock:
            self._frame = frame
            self._frame_at = self._clock()
            self._frame_seq += 1
            self._device_id = device_id or self._device_id
            self._problem = None
            if not self._was_live:
                self._was_live = True
                height, width = frame.shape[:2]
                logger.info(f"Remote camera {self._device_id or 'unknown'} is sending frames ({width}x{height})")
        return True

    def report_problem(self, problem: str, *, device_id: str | None = None) -> None:
        """The board is up but has no picture; remember why, for the dashboard."""
        problem = problem.strip()[:200]
        with self._lock:
            if problem != self._problem:
                logger.warning(f"Remote camera {device_id or 'unknown'} reports: {problem}")
            self._problem = problem
            self._problem_at = self._clock()
            self._device_id = device_id or self._device_id

    def latest_frame(self) -> np.ndarray | None:
        with self._lock:
            if self._frame is None:
                return None
            if self._clock() - self._frame_at > self.config.remote_stale_secs:
                if self._was_live:
                    self._was_live = False
                    logger.warning(f"Remote camera: no frame for {self.config.remote_stale_secs:.0f}s; treating the view as empty")
                return None
            return self._frame.copy()

    @property
    def frame_seq(self) -> int:
        """Counts frames received; lets the presence monitor skip one it has already analysed."""
        with self._lock:
            return self._frame_seq

    def info(self) -> dict:
        with self._lock:
            problem = {}
            if self._problem:
                problem = {"problem": self._problem, "problem_secs_ago": round(self._clock() - self._problem_at, 1)}
            if self._frame is None:
                return {"type": "remote", "live": False, "frames": 0, **problem}
            age = self._clock() - self._frame_at
            height, width = self._frame.shape[:2]
            return {
                "type": "remote",
                "live": age <= self.config.remote_stale_secs,
                "frames": self._frame_seq,
                "last_frame_secs_ago": round(age, 1),
                "size": f"{width}x{height}",
                "device_id": self._device_id,
                **problem,
            }
