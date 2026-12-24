"""Finding faces in a frame, from any side.

YuNet (OpenCV's face model, ``models/``) finds faces in profile and at a tilt in
a few tens of milliseconds. dlib's HOG detector only finds faces looking at the
camera, so someone working beside HAL was invisible to it; it stays as the
fallback for an OpenCV without YuNet. Recognition is dlib's either way.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
from loguru import logger

FaceLocation = tuple[int, int, int, int]  # top, right, bottom, left
MODEL_PATH = Path(__file__).resolve().parents[2] / "models" / "face_detection_yunet_2023mar.onnx"
MIN_SCORE = 0.6
MAX_SIDE = 800  # analyse at most this many pixels across
# Smaller faces are too coarse to recognise, and are often photos on a shelf.
MIN_FACE_PX = 32


def to_dlib_box(x: float, y: float, width: float, height: float) -> FaceLocation:
    """YuNet's tall forehead-to-chin box as the square brow-to-chin box dlib expects."""
    side = max(width, height * 0.8)
    center_x, center_y = x + width / 2, y + height * 0.55
    half = side / 2
    return int(center_y - half), int(center_x + half), int(center_y + half), int(center_x - half)


class YuNetDetector:
    """Not thread safe: OpenCV keeps the input size on the detector."""

    def __init__(self, model_path: Path = MODEL_PATH):
        import cv2

        self._cv2 = cv2
        if not model_path.is_file():
            raise FileNotFoundError(model_path)
        self._net = cv2.FaceDetectorYN.create(str(model_path), "", (320, 320), MIN_SCORE, 0.3, 50)

    def locations(self, frame_bgr: np.ndarray) -> list[FaceLocation]:
        height, width = frame_bgr.shape[:2]
        scale = min(1.0, MAX_SIDE / max(height, width))
        image = frame_bgr
        if scale < 1.0:
            image = self._cv2.resize(frame_bgr, None, fx=scale, fy=scale, interpolation=self._cv2.INTER_AREA)
        self._net.setInputSize((image.shape[1], image.shape[0]))
        _, faces = self._net.detect(image)
        if faces is None:
            return []
        return [
            to_dlib_box(*(float(v) / scale for v in face[:4]))
            for face in faces
            if min(face[2], face[3]) >= MIN_FACE_PX
        ]


def load_detector() -> YuNetDetector | None:
    try:
        return YuNetDetector()
    except Exception as exc:  # noqa: BLE001 - OpenCV raises its own types; any failure means "use dlib"
        logger.warning(f"YuNet face detector unavailable ({exc}); only faces looking at the camera will be found")
        return None
