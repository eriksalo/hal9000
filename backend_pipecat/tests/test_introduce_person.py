"""Meeting someone new: any conversation can enrol a face, not only a stranger's."""

import asyncio
import time
from datetime import datetime
from types import SimpleNamespace

import pytest

pytest.importorskip("pipecat")
pytest.importorskip("cv2")
import numpy as np  # noqa: E402

from hal.app import INTRODUCED_FACE_MAX_AGE_SECS, AppContext  # noqa: E402
from hal.config import VisionConfig  # noqa: E402
from hal.memory.store import ConversationRecord, MemoryStore  # noqa: E402
from hal.pipeline import HALSession  # noqa: E402
from hal.tools.registry import HALToolbox  # noqa: E402
from hal.vision.faces import UNKNOWN  # noqa: E402
from hal.vision.presence import PresenceMonitor  # noqa: E402

ENCODING = np.arange(128, dtype=np.float64)


# ---- toolbox ---------------------------------------------------------------------


def toolbox(person: str, calls: list, *, ok: bool = True) -> HALToolbox:
    async def identified(name: str, is_current_speaker: bool) -> bool:
        calls.append((name, is_current_speaker))
        return ok

    return HALToolbox(
        person_name=person, store=None, notes=None, semantic=None, searcher=None, camera=None,
        on_person_identified=identified,
    )


def call_introduce(box: HALToolbox, **arguments) -> dict:
    results: list[dict] = []

    async def result_callback(result, **_):
        results.append(result)

    asyncio.run(box._introduce_person(SimpleNamespace(arguments=arguments, result_callback=result_callback)))
    return results[0]


def test_tool_is_offered_in_a_known_persons_session() -> None:
    schema = next(s for s in toolbox("Erik", []).schemas() if s.name == "introduce_person")
    assert set(schema.required) == {"name", "is_current_speaker"}


def test_tool_is_absent_without_a_camera() -> None:
    box = HALToolbox(person_name="Erik", store=None, notes=None, semantic=None, searcher=None, camera=None)
    assert "introduce_person" not in [s.name for s in box.schemas()]


def test_tool_passes_who_the_newcomer_is() -> None:
    calls: list = []
    box = toolbox("Erik", calls)
    assert call_introduce(box, name="nick", is_current_speaker=False) == {"status": "registered", "name": "Nick"}
    assert calls == [("Nick", False)]
    assert box.person_name == "Erik"


def test_tool_reports_a_missing_face() -> None:
    result = call_introduce(toolbox("Erik", [], ok=False), name="Nick", is_current_speaker=True)
    assert result["status"] == "no_face_captured"


# ---- session ---------------------------------------------------------------------


def session(tmp_path, person: str, *, ok: bool = True) -> tuple[HALSession, MemoryStore, list]:
    store = MemoryStore(tmp_path)
    identified: list[str] = []

    async def identify(name: str) -> bool:
        identified.append(name)
        return ok

    deps = SimpleNamespace(config=None, store=store, state=SimpleNamespace(person=person), identify_person=identify)
    s = HALSession(deps, transport=None, person_name=person, profile=None)
    s.record = ConversationRecord(person_name=person, started_at=datetime.now())
    s._toolbox = toolbox(person, [])
    return s, store, identified


def test_introduced_companion_is_enrolled_and_session_stays(tmp_path) -> None:
    s, store, identified = session(tmp_path, "Erik")
    assert asyncio.run(s._on_person_identified("Nick", False)) is True
    assert identified == ["Nick"]
    assert s.person_name == "Erik" and s.record.person_name == "Erik"
    assert not store.person_exists("Nick")


def test_mistaken_partner_takes_over_the_session(tmp_path) -> None:
    s, store, _ = session(tmp_path, "Erik")
    assert asyncio.run(s._on_person_identified("Nick", True)) is True
    assert s.person_name == "Nick" and s.record.person_name == "Nick"
    assert s.deps.state.person == "Nick"
    assert s._toolbox.person_name == "Nick"
    assert store.load_profile("Nick")["conversation_count"] == 1


def test_stranger_always_takes_over(tmp_path) -> None:
    s, _, _ = session(tmp_path, UNKNOWN)
    assert asyncio.run(s._on_person_identified("Nick", False)) is True
    assert s.person_name == "Nick"


def test_no_face_changes_nothing(tmp_path) -> None:
    s, store, _ = session(tmp_path, "Erik", ok=False)
    assert asyncio.run(s._on_person_identified("Nick", True)) is False
    assert s.person_name == "Erik"
    assert not store.person_exists("Nick")


# ---- which unknown face counts -------------------------------------------------------


def monitor(seen_secs_ago: float | None) -> PresenceMonitor:
    m = PresenceMonitor(VisionConfig(), camera=None, recognizer=None)
    if seen_secs_ago is not None:
        m._last_unknown_encoding = ENCODING
        m._last_unknown_at = time.time() - seen_secs_ago
    return m


def test_unknown_encoding_since() -> None:
    assert monitor(None).unknown_encoding_since(0.0) is None
    assert monitor(5.0).unknown_encoding_since(time.time() - 10.0) is ENCODING
    assert monitor(60.0).unknown_encoding_since(time.time() - 10.0) is None


class FakeRecognizer:
    def __init__(self) -> None:
        self.registered: dict[str, np.ndarray] = {}

    def register(self, name: str, encoding: np.ndarray) -> None:
        self.registered[name] = encoding


def app(seen_secs_ago: float | None, session_obj) -> SimpleNamespace:
    ctx = SimpleNamespace(
        presence=monitor(seen_secs_ago),
        recognizer=FakeRecognizer(),
        session=session_obj,
        state=SimpleNamespace(people_present=[]),
    )
    ctx._unknown_face_cutoff = lambda: AppContext._unknown_face_cutoff(ctx)
    ctx.register_last_unknown_face = lambda name, **kw: AppContext.register_last_unknown_face(ctx, name, **kw)
    return ctx


def known_session() -> SimpleNamespace:
    return SimpleNamespace(is_unknown=False, record=SimpleNamespace(started_at=datetime.now()))


def test_known_session_enrols_a_face_in_view_now() -> None:
    ctx = app(2.0, known_session())
    assert asyncio.run(AppContext._identify_person(ctx, "Nick")) is True
    assert ctx.recognizer.registered["Nick"] is ENCODING


def test_known_session_ignores_an_old_unknown_face() -> None:
    ctx = app(INTRODUCED_FACE_MAX_AGE_SECS + 60.0, known_session())
    assert asyncio.run(AppContext._identify_person(ctx, "Nick")) is False
    assert ctx.recognizer.registered == {}


def test_strangers_session_accepts_a_face_from_before_they_looked_away() -> None:
    started = datetime.fromtimestamp(time.time() - 120.0)
    stranger = SimpleNamespace(is_unknown=True, record=SimpleNamespace(started_at=started))
    ctx = app(100.0, stranger)
    assert asyncio.run(AppContext._identify_person(ctx, "Nick")) is True


def test_dashboard_naming_has_no_age_limit() -> None:
    ctx = app(3600.0, None)
    assert AppContext.register_last_unknown_face(ctx, "Nick") is True
