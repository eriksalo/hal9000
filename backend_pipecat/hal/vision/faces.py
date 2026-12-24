"""Face detection and recognition (dlib via the face-recognition library)."""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable
from pathlib import Path

import numpy as np
from loguru import logger

from hal.vision.detector import FaceLocation, load_detector

try:
    import face_recognition

    FACE_RECOGNITION_AVAILABLE = True
except ImportError:
    face_recognition = None
    FACE_RECOGNITION_AVAILABLE = False

UNKNOWN = "Unknown"
# A face turned away from the camera matches its owner poorly. While it stays
# where a recognised face just was, and is still a near match, it keeps the name.
KEEP_NAME_SECS = 5.0
KEEP_NAME_MARGIN = 0.12


def _is_same_place(a: FaceLocation, b: FaceLocation) -> bool:
    """Whether two boxes are less than about one face apart."""
    reach = max(a[2] - a[0], b[2] - b[0])
    return (
        abs((a[0] + a[2]) - (b[0] + b[2])) / 2 <= reach
        and abs((a[1] + a[3]) - (b[1] + b[3])) / 2 <= reach
    )


class FaceRecognizer:
    def __init__(self, database_path: Path, *, tolerance: float = 0.6, clock: Callable[[], float] = time.monotonic):
        self.database_path = database_path
        self._clock = clock
        self._recent: dict[str, tuple[FaceLocation, float]] = {}  # name -> where and when last seen
        self._detector = load_detector() if FACE_RECOGNITION_AVAILABLE else None
        self._detector_lock = threading.Lock()
        self.tolerance = tolerance
        self._known: dict[str, np.ndarray] = {}
        self._lock = threading.Lock()
        if not FACE_RECOGNITION_AVAILABLE:
            logger.warning("face_recognition not installed; faces will never be recognized")
        self.load()

    # ---- database --------------------------------------------------------------

    def load(self) -> None:
        if not self.database_path.exists():
            logger.info(f"No face database at {self.database_path}; starting empty")
            return
        try:
            data = json.loads(self.database_path.read_text(encoding="utf-8"))
            self._known = {name: np.asarray(enc, dtype=np.float64) for name, enc in data.items()}
            logger.info(f"Loaded {len(self._known)} known faces")
        except (OSError, json.JSONDecodeError, ValueError) as exc:
            logger.error(f"Cannot load face database: {exc}")

    def save(self) -> None:
        with self._lock:
            data = {name: enc.tolist() for name, enc in self._known.items()}
        self.database_path.write_text(json.dumps(data), encoding="utf-8")

    def register(self, name: str, encoding: np.ndarray) -> None:
        with self._lock:
            self._known[name] = encoding
        self.save()
        logger.info(f"Registered face for {name}")

    def rename(self, old: str, new: str) -> bool:
        """Re-label a registered face. Returns True if a face was moved."""
        with self._lock:
            encoding = self._known.pop(old, None)
            if encoding is None:
                return False
            self._known[new] = encoding
        self.save()
        logger.info(f"Renamed face {old} -> {new}")
        return True

    def forget(self, name: str) -> bool:
        """Remove a registered face. Returns True if a face was removed."""
        with self._lock:
            removed = self._known.pop(name, None) is not None
        if removed:
            self.save()
            logger.info(f"Forgot face for {name}")
        return removed

    def known_names(self) -> list[str]:
        with self._lock:
            return list(self._known)

    # ---- recognition ---------------------------------------------------------------

    def detect(self, frame_bgr: np.ndarray) -> list[tuple[np.ndarray, FaceLocation]]:
        if not FACE_RECOGNITION_AVAILABLE:
            return []
        rgb = np.ascontiguousarray(frame_bgr[:, :, ::-1])
        if self._detector is not None:
            with self._detector_lock:
                locations = self._detector.locations(frame_bgr)
        else:
            locations = face_recognition.face_locations(rgb)
        encodings = face_recognition.face_encodings(rgb, locations)
        return list(zip(encodings, locations))

    def identify(self, encoding: np.ndarray) -> str:
        with self._lock:
            if not self._known:
                return UNKNOWN
            names = list(self._known)
            vectors = list(self._known.values())
        distances = face_recognition.face_distance(vectors, encoding)
        best = int(np.argmin(distances))
        return names[best] if distances[best] <= self.tolerance else UNKNOWN

    def recognize(self, frame_bgr: np.ndarray) -> list[tuple[str, FaceLocation, np.ndarray]]:
        """Return ``(name, location, encoding)`` for every face in the frame."""
        found = [(self.identify(enc), loc, enc) for enc, loc in self.detect(frame_bgr)]
        return self._keep_names(found)

    def _keep_names(self, found: list[tuple[str, FaceLocation, np.ndarray]]) -> list[tuple[str, FaceLocation, np.ndarray]]:
        """Carry a recognised name over frames where the face alone does not match well enough."""
        now = self._clock()
        with self._lock:
            known = dict(self._known)
        self._recent = {n: r for n, r in self._recent.items() if n in known and now - r[1] <= KEEP_NAME_SECS}
        taken = {name for name, _, _ in found if name != UNKNOWN}
        out = []
        for name, location, encoding in found:
            if name == UNKNOWN:
                for candidate, (last_location, _) in self._recent.items():
                    if candidate in taken or not _is_same_place(location, last_location):
                        continue
                    if np.linalg.norm(known[candidate] - encoding) <= self.tolerance + KEEP_NAME_MARGIN:
                        name = candidate
                        taken.add(name)
                        break
            out.append((name, location, encoding))
        self._recent |= {name: (location, now) for name, location, _ in out if name != UNKNOWN}
        return out
