"""Async presence monitor: camera -> faces -> tracker -> callbacks."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable

import numpy as np
from loguru import logger

from hal.config import VisionConfig
from hal.vision.camera import FrameSource
from hal.vision.faces import UNKNOWN, FaceLocation, FaceRecognizer
from hal.vision.tracker import PersonTracker, PresenceEvent

PresenceCallback = Callable[[PresenceEvent], Awaitable[None]]
# (detections, frame_width, frame_height) for every analysed frame, faces or not.
DetectionsCallback = Callable[[list[tuple[str, FaceLocation]], int, int], None]


class PresenceMonitor:
    def __init__(self, config: VisionConfig, *, camera: FrameSource, recognizer: FaceRecognizer):
        self.config = config
        self.camera = camera
        self.recognizer = recognizer
        self.tracker = PersonTracker(
            presence_threshold=config.presence_threshold_secs,
            departure_threshold=config.departure_threshold_secs,
            greeting_cooldown=config.greeting_cooldown_secs,
        )
        self._callbacks: list[PresenceCallback] = []
        self._detection_callbacks: list[DetectionsCallback] = []
        self._task: asyncio.Task | None = None
        self._last_unknown_encoding: np.ndarray | None = None
        self._last_unknown_at = 0.0
        self._last_frame_seq: int | None = None

    def on_presence(self, callback: PresenceCallback) -> None:
        self._callbacks.append(callback)

    def on_detections(self, callback: DetectionsCallback) -> None:
        """Called with every frame's faces and the frame size (drives the eye's gaze)."""
        self._detection_callbacks.append(callback)

    async def start(self) -> None:
        self.camera.start()
        self._task = asyncio.create_task(self._loop(), name="hal-presence")

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
        self.camera.stop()

    @property
    def last_unknown_encoding(self) -> np.ndarray | None:
        """Encoding of the most recently seen unknown face (for registration)."""
        return self._last_unknown_encoding

    def unknown_encoding_since(self, since: float) -> np.ndarray | None:
        """The last unknown face, if the camera saw it at or after ``since`` (epoch seconds)."""
        if self._last_unknown_encoding is None or self._last_unknown_at < since:
            return None
        return self._last_unknown_encoding

    async def _loop(self) -> None:
        logger.info("Presence monitor running")
        while True:
            try:
                frame = self.camera.latest_frame()
                if frame is None:
                    # A local camera with no frame is starting up or has dropped out:
                    # keep what we know. A remote one that has gone quiet shows nobody.
                    if getattr(self.camera, "stale_means_empty", False) and self.tracker.tracked:
                        await self._report([], 0, 0)
                    await asyncio.sleep(0.25)
                    continue
                frame_seq = getattr(self.camera, "frame_seq", None)
                if frame_seq is not None and frame_seq == self._last_frame_seq:
                    # Same frame as last time (a remote camera sends about one a second).
                    await asyncio.sleep(min(self.config.detection_interval_secs, 0.1))
                    continue
                self._last_frame_seq = frame_seq
                results = await asyncio.to_thread(self.recognizer.recognize, frame)
                detections = []
                for name, location, encoding in results:
                    detections.append((name, location))
                    if name == UNKNOWN:
                        self._last_unknown_encoding = encoding
                        self._last_unknown_at = time.time()
                height, width = frame.shape[:2]
                await self._report(detections, width, height)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.exception(f"Presence loop error: {exc}")
                await asyncio.sleep(1.0)
            await asyncio.sleep(self.config.detection_interval_secs)

    async def _report(self, detections: list[tuple[str, FaceLocation]], width: int, height: int) -> None:
        event = self.tracker.update(detections)
        for detections_callback in self._detection_callbacks:
            detections_callback(detections, width, height)
        if event:
            logger.info(f"Presence: arrived={event.arrived} departed={event.departed}")
            for callback in self._callbacks:
                try:
                    await callback(event)
                except Exception as exc:
                    logger.exception(f"Presence callback failed: {exc}")
