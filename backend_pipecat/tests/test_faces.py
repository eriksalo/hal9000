"""Face finding and keeping a recognised name while its owner looks away."""

import numpy as np
import pytest

pytest.importorskip("cv2")
from hal.vision.detector import MODEL_PATH, YuNetDetector, to_dlib_box  # noqa: E402
from hal.vision.faces import UNKNOWN, FaceRecognizer  # noqa: E402

HERE = (100, 200, 200, 100)
NEARBY = (120, 230, 220, 130)
ELSEWHERE = (100, 700, 200, 600)


def vector(distance: float) -> np.ndarray:
    """An encoding this far from the enrolled one (the origin)."""
    out = np.zeros(128)
    out[0] = distance
    return out


@pytest.fixture
def recognizer(tmp_path, monkeypatch):
    clock = [0.0]
    r = FaceRecognizer(tmp_path / "db.json", clock=lambda: clock[0])
    r._known = {"Erik": vector(0.0)}
    monkeypatch.setattr(r, "identify", lambda enc: "Erik" if np.linalg.norm(enc) <= 0.6 else UNKNOWN)
    view: list = []
    monkeypatch.setattr(r, "detect", lambda frame: view)

    def look(at: float, *found) -> list[str]:
        clock[0] = at
        view[:] = [(vector(d), loc) for d, loc in found]
        return [name for name, _, _ in r.recognize(np.zeros((1, 1, 3), np.uint8))]

    return look


def test_a_near_match_keeps_the_name_while_it_stays_put(recognizer):
    assert recognizer(0, (0.5, HERE)) == ["Erik"]
    assert recognizer(4, (0.67, NEARBY)) == ["Erik"]
    assert recognizer(8, (0.67, NEARBY)) == ["Erik"]  # the chain renews itself


def test_a_near_match_alone_is_not_enough(recognizer):
    assert recognizer(0, (0.67, HERE)) == [UNKNOWN]


def test_a_stranger_elsewhere_or_later_does_not_inherit_the_name(recognizer):
    recognizer(0, (0.5, HERE))
    assert recognizer(1, (0.9, HERE)) == [UNKNOWN]  # someone else took the seat
    assert recognizer(2, (0.67, ELSEWHERE)) == [UNKNOWN]
    assert recognizer(9, (0.67, HERE)) == [UNKNOWN]  # too long ago


def test_one_name_is_given_to_one_face(recognizer):
    recognizer(0, (0.5, HERE))
    assert recognizer(1, (0.65, NEARBY), (0.5, HERE)) == [UNKNOWN, "Erik"]


def test_the_model_ships_and_loads():
    assert MODEL_PATH.is_file()
    assert YuNetDetector().locations(np.zeros((600, 800, 3), np.uint8)) == []


def test_dlib_box_is_square_and_centred():
    top, right, bottom, left = to_dlib_box(100, 200, 80, 100)
    assert (right - left, bottom - top) == (80, 80)
    assert (left + right) / 2 == 140

