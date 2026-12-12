"""Where HAL's eye should look: the position of the face it is attending to.

Output is ``(x, y)`` in **screen** terms for the eye display, each in -1..1:
``x`` > 0 looks toward the viewer's right, ``y`` > 0 looks down. The camera and
the eye both face the room, so the image is mirrored horizontally relative to
the screen: a face on the image's left is on the screen's right.

Pure functions: no camera or recognizer imports.
"""

from __future__ import annotations

FaceLocation = tuple[int, int, int, int]  # top, right, bottom, left
Detection = tuple[str, FaceLocation]

# A face rarely reaches the very edge of the frame; a little gain makes the eye
# visibly follow someone crossing the middle of the room.
GAIN = 1.3


def _area(location: FaceLocation) -> int:
    top, right, bottom, left = location
    return max(0, bottom - top) * max(0, right - left)


def pick_face(detections: list[Detection], prefer: str | None = None) -> FaceLocation | None:
    """The face to look at: the person HAL is talking to if visible, else the nearest (largest)."""
    if not detections:
        return None
    if prefer:
        preferred = [loc for name, loc in detections if name == prefer]
        if preferred:
            return max(preferred, key=_area)
    return max((loc for _, loc in detections), key=_area)


def gaze_target(
    detections: list[Detection],
    frame_width: int,
    frame_height: int,
    *,
    prefer: str | None = None,
    mirror_x: bool = True,
) -> tuple[float, float] | None:
    """Screen-space gaze toward the chosen face, or ``None`` if nobody is visible."""
    location = pick_face(detections, prefer)
    if location is None or frame_width <= 0 or frame_height <= 0:
        return None
    top, right, bottom, left = location
    nx = ((left + right) / 2 / frame_width - 0.5) * 2.0
    ny = ((top + bottom) / 2 / frame_height - 0.5) * 2.0
    if mirror_x:
        nx = -nx
    clamp = lambda v: max(-1.0, min(1.0, v * GAIN))  # noqa: E731
    return clamp(nx), clamp(ny)
