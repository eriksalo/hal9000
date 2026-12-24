from datetime import datetime
from pathlib import Path

from hal.memory.notes import PersonNotes
from hal.memory.store import ConversationRecord, MemoryStore, slugify


def test_slugify():
    assert slugify("Erik Salo") == "erik_salo"
    assert slugify("  ") == "unknown"
    assert slugify("D'Artagnan!") == "d_artagnan"


def test_profile_roundtrip_and_facts(tmp_path: Path):
    store = MemoryStore(tmp_path)
    profile = store.load_profile("Erik")
    assert profile["conversation_count"] == 0
    assert store.add_facts("Erik", ["Owns a Voron 2.4", "Owns a Voron 2.4", ""]) == 1
    assert store.load_profile("Erik")["facts"] == ["Owns a Voron 2.4"]
    assert store.list_known_people() == ["Erik"]
    assert store.person_exists("erik salo") is False


def test_conversation_lifecycle(tmp_path: Path):
    store = MemoryStore(tmp_path)
    record = store.start_conversation("Erik")
    assert store.load_profile("Erik")["conversation_count"] == 1
    record.add("Erik", "I just finished building my printer.")
    record.add("HAL", "I trust it is functioning normally.")
    record.add("HAL", "   ")
    record.summary = "Erik finished a printer build."
    record.extracted_facts = ["Recently finished building a 3D printer"]
    record.open_threads = ["Ask how the first print went"]
    path = store.finish_conversation(record, "goodbye")
    assert path is not None and path.exists()
    assert len(record.utterances) == 2
    assert record.as_messages()[1]["role"] == "assistant"

    summary = store.profile_summary("Erik")
    assert "Recently finished building a 3D printer" in summary
    assert "Ask how the first print went" in summary
    assert store.recent_conversations("Erik")[0]["end_reason"] == "goodbye"


def test_empty_conversation_not_saved(tmp_path: Path):
    store = MemoryStore(tmp_path)
    record = ConversationRecord(person_name="Erik", started_at=__import__("datetime").datetime.now())
    assert store.finish_conversation(record, "silence") is None


def test_notes_append_replace_dedupe(tmp_path: Path):
    notes = PersonNotes(tmp_path)
    assert notes.read() == ""
    notes.append("Has a dog named Max")
    notes.append("Has a dog named Max")
    assert notes.read().count("Max") == 1
    assert notes.replace("Max", "Rex") is True
    assert "Rex" in notes.read()
    assert notes.replace("nothing here", "x") is False
    notes.write("fresh")
    assert notes.read() == "fresh\n"


def _talk(store: MemoryStore, day: str, *said: tuple[str, str], summary: str = "") -> None:
    record = ConversationRecord(person_name="Erik", started_at=datetime.fromisoformat(f"{day}T20:00:00"))
    for speaker, text in said:
        record.add(speaker, text)
    record.summary = summary
    store.finish_conversation(record, "goodbye")


def test_search_reaches_the_oldest_conversation(tmp_path: Path):
    store = MemoryStore(tmp_path)
    _talk(store, "2026-01-02", ("Erik", "I adopted a greyhound called Biscuit."), ("HAL", "How gratifying."))
    for n in range(40):
        _talk(store, f"2026-03-{n % 28 + 1:02d}", ("Erik", f"Nothing much today, number {n}."))
    match = store.search_conversations("Erik", "greyhounds")[0]
    assert match["when"] == "January 02, 2026"
    assert match["excerpts"] == ["Erik: I adopted a greyhound called Biscuit.", "HAL: How gratifying."]
    assert len(list(tmp_path.glob("people/erik/conversations/*.json"))) == 41  # same start time: none overwritten
    assert store.search_conversations("Erik", "submarine") == []
    assert store.search_conversations("Erik", "what did we talk about") == []


def test_search_prefers_the_rare_word_and_filters_by_date(tmp_path: Path):
    store = MemoryStore(tmp_path)
    _talk(store, "2026-02-01", ("Erik", "The printer jammed on the bracket."))
    for day in ("2026-02-02", "2026-02-03", "2026-02-04"):
        _talk(store, day, ("Erik", "The printer is fine."), summary="Printer chat.")
    assert store.search_conversations("Erik", "printer bracket")[0]["when"] == "February 01, 2026"
    days = [m["when"] for m in store.search_conversations("Erik", "", after="2026-02-02", before="2026-02-03")]
    assert days == ["February 03, 2026", "February 02, 2026"]


def test_transcript_is_on_disk_before_the_conversation_ends(tmp_path: Path):
    store = MemoryStore(tmp_path)
    record = ConversationRecord(person_name="Erik", started_at=datetime(2026, 5, 1, 9))
    record.add("Erik", "Remember the zeppelin.")
    path = store.save_transcript(record)
    assert store.search_conversations("Erik", "zeppelin")  # as after a crash: never finished
    record.person_name = "Dave"
    moved = store.save_transcript(record)
    assert not path.exists() and moved.parent.parent.name == "dave"
    assert store.finish_conversation(record, "goodbye") == moved
    assert [p.name for p in moved.parent.iterdir()] == ["2026-05-01_090000.json"]
