"""Per-person filesystem memory.

Layout::

    memory/people/{slug}/
        profile.json              facts, counters, timestamps
        notes.md                  HAL's own free-form notes (see notes.py)
        summary.json              rolling conversation summaries
        conversations/{ts}.json   full transcripts, kept forever and searchable
"""

from __future__ import annotations

import json
import math
import os
import re
import shutil
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from loguru import logger

_SLUG_RE = re.compile(r"[^a-z0-9]+")
_WORD_RE = re.compile(r"[a-z0-9]+")
_STOPWORDS = frozenset(
    "a about all an and any are as at be been but by can conversation conversations did do does earlier for from "
    "had hal has have he her him his how i in is it its last me my of on or our said say she so talk talked tell that "
    "the their them then there they this to told us was we were what when where which who why will with you your".split()
)


def slugify(name: str) -> str:
    return _SLUG_RE.sub("_", name.strip().lower()).strip("_") or "unknown"


def _words(text: str) -> set[str]:
    """Search terms in ``text``: lowercase, without filler words, plurals folded."""
    words = (w for w in _WORD_RE.findall(text.lower().replace("'s", "")) if w not in _STOPWORDS)
    return {w[:-1] if len(w) > 3 and w.endswith("s") and not w.endswith("ss") else w for w in words}


def _write_json(path: Path, data: dict[str, Any]) -> None:
    """Replace ``path`` in one step, so a crash or power cut leaves the old file, never half a new one."""
    tmp = path.with_name(path.name + ".tmp")
    with tmp.open("w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


@dataclass
class Utterance:
    speaker: str
    text: str
    timestamp: str = field(default_factory=lambda: datetime.now().isoformat(timespec="seconds"))

    def as_dict(self) -> dict[str, str]:
        return {"speaker": self.speaker, "text": self.text, "timestamp": self.timestamp}


@dataclass
class ConversationRecord:
    person_name: str
    started_at: datetime
    utterances: list[Utterance] = field(default_factory=list)
    ended_at: datetime | None = None
    end_reason: str | None = None
    summary: str | None = None
    extracted_facts: list[str] = field(default_factory=list)
    mood: str | None = None
    open_threads: list[str] = field(default_factory=list)
    path: Path | None = None  # where the transcript is saved, once it is

    def add(self, speaker: str, text: str) -> None:
        text = text.strip()
        if text:
            self.utterances.append(Utterance(speaker=speaker, text=text))

    def transcript(self) -> str:
        return "\n".join(f"{u.speaker}: {u.text}" for u in self.utterances)

    def as_messages(self) -> list[dict[str, str]]:
        """Transcript as role/content messages (for mem0 ingestion)."""
        return [
            {"role": "assistant" if u.speaker.upper() == "HAL" else "user", "content": u.text}
            for u in self.utterances
        ]

    def as_dict(self) -> dict[str, Any]:
        return {
            "person_name": self.person_name,
            "started_at": self.started_at.isoformat(timespec="seconds"),
            "ended_at": self.ended_at.isoformat(timespec="seconds") if self.ended_at else None,
            "end_reason": self.end_reason,
            "summary": self.summary,
            "mood": self.mood,
            "extracted_facts": self.extracted_facts,
            "open_threads": self.open_threads,
            "utterances": [u.as_dict() for u in self.utterances],
        }


class MemoryStore:
    def __init__(self, base_dir: Path):
        self.people_dir = base_dir / "people"
        self.people_dir.mkdir(parents=True, exist_ok=True)

    # ---- paths -----------------------------------------------------------

    def person_dir(self, name: str) -> Path:
        path = self.people_dir / slugify(name)
        path.mkdir(parents=True, exist_ok=True)
        return path

    def _profile_path(self, name: str) -> Path:
        return self.person_dir(name) / "profile.json"

    def _summary_path(self, name: str) -> Path:
        return self.person_dir(name) / "summary.json"

    def _conversations_dir(self, name: str) -> Path:
        path = self.person_dir(name) / "conversations"
        path.mkdir(exist_ok=True)
        return path

    # ---- profile -----------------------------------------------------------

    def load_profile(self, name: str) -> dict[str, Any]:
        path = self._profile_path(name)
        if path.exists():
            try:
                return json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                logger.error(f"Corrupt profile for {name}: {exc}")
        return {
            "name": name,
            "first_seen": datetime.now().isoformat(timespec="seconds"),
            "last_seen": None,
            "facts": [],
            "conversation_count": 0,
        }

    def save_profile(self, name: str, profile: dict[str, Any]) -> None:
        _write_json(self._profile_path(name), profile)

    def add_facts(self, name: str, facts: list[str]) -> int:
        profile = self.load_profile(name)
        existing = profile.setdefault("facts", [])
        added = 0
        for fact in facts:
            fact = fact.strip()
            if fact and fact not in existing:
                existing.append(fact)
                added += 1
        if added:
            self.save_profile(name, profile)
        return added

    def person_exists(self, name: str) -> bool:
        return (self.people_dir / slugify(name) / "profile.json").exists()

    def peek_profile(self, name: str) -> dict[str, Any] | None:
        """Read a person's profile without creating their directory. None if absent."""
        path = self.people_dir / slugify(name) / "profile.json"
        if not path.exists():
            return None
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}

    def rename_person(self, old: str, new: str) -> bool:
        """Move a person's memory directory and update their stored display name.

        Returns True if a memory directory existed and was renamed/relabelled.
        """
        src = self.people_dir / slugify(old)
        if not src.exists():
            return False
        dst = self.people_dir / slugify(new)
        if slugify(old) != slugify(new):
            if dst.exists():
                return False  # target slug already taken by someone else
            src.rename(dst)
        profile_path = dst / "profile.json"
        if profile_path.exists():
            try:
                profile = json.loads(profile_path.read_text(encoding="utf-8"))
                profile["name"] = new
                _write_json(profile_path, profile)
            except (OSError, json.JSONDecodeError) as exc:
                logger.error(f"Could not update profile name for {new}: {exc}")
        logger.info(f"Renamed memory {old} -> {new}")
        return True

    def delete_person(self, name: str) -> bool:
        """Delete all on-disk memory for a person. Returns True if anything was removed."""
        path = self.people_dir / slugify(name)
        if not path.exists():
            return False
        shutil.rmtree(path, ignore_errors=True)
        logger.info(f"Deleted memory directory for {name}")
        return True

    def list_known_people(self) -> list[str]:
        names: list[str] = []
        for path in sorted(self.people_dir.glob("*/profile.json")):
            try:
                names.append(json.loads(path.read_text(encoding="utf-8")).get("name", path.parent.name))
            except (OSError, json.JSONDecodeError):
                names.append(path.parent.name)
        return names

    # ---- conversations ------------------------------------------------------

    def start_conversation(self, name: str) -> ConversationRecord:
        profile = self.load_profile(name)
        profile["conversation_count"] = profile.get("conversation_count", 0) + 1
        profile["last_seen"] = datetime.now().isoformat(timespec="seconds")
        self.save_profile(name, profile)
        return ConversationRecord(person_name=name, started_at=datetime.now())

    def save_transcript(self, record: ConversationRecord) -> Path:
        """Write the conversation as it stands. Called as it goes, so a crash loses nothing said."""
        folder = self._conversations_dir(record.person_name)
        if record.path is None or record.path.parent != folder:
            previous = record.path
            stem = record.started_at.strftime("%Y-%m-%d_%H%M%S")
            path, n = folder / f"{stem}.json", 2
            while path.exists():
                path, n = folder / f"{stem}_{n}.json", n + 1
            _write_json(path, record.as_dict())
            record.path = path
            if previous is not None:  # the speaker turned out to be someone else: it moved to them
                previous.unlink(missing_ok=True)
        else:
            _write_json(record.path, record.as_dict())
        return record.path

    def finish_conversation(self, record: ConversationRecord, reason: str) -> Path | None:
        record.ended_at = datetime.now()
        record.end_reason = reason
        if not record.utterances:
            logger.info(f"Conversation with {record.person_name} had no utterances; not saved")
            return None
        path = self.save_transcript(record)
        if record.extracted_facts:
            self.add_facts(record.person_name, record.extracted_facts)
        if record.summary:
            self._append_summary(record.person_name, record.summary, record.open_threads)
        logger.info(f"Saved conversation with {record.person_name} to {path.name}")
        return path

    def _append_summary(self, name: str, summary: str, open_threads: list[str]) -> None:
        path = self._summary_path(name)
        summaries: list[dict[str, Any]] = []
        if path.exists():
            try:
                summaries = json.loads(path.read_text(encoding="utf-8")).get("summaries", [])
            except (OSError, json.JSONDecodeError):
                summaries = []
        summaries.append(
            {
                "timestamp": datetime.now().isoformat(timespec="seconds"),
                "summary": summary,
                "open_threads": open_threads,
            }
        )
        _write_json(path, {"summaries": summaries[-20:]})

    def recent_conversations(self, name: str, limit: int = 5) -> list[dict[str, Any]]:
        files = sorted(self._conversations_dir(name).glob("*.json"), reverse=True)[:limit]
        records: list[dict[str, Any]] = []
        for path in files:
            try:
                records.append(json.loads(path.read_text(encoding="utf-8")))
            except (OSError, json.JSONDecodeError) as exc:
                logger.warning(f"Skipping unreadable conversation {path.name}: {exc}")
        return records

    def search_conversations(
        self, name: str, query: str = "", *, after: str = "", before: str = "", limit: int = 5, excerpts: int = 4
    ) -> list[dict[str, Any]]:
        """Search every saved conversation, best match first (newest first without a query).

        ``after`` and ``before`` are inclusive ``YYYY-MM-DD`` dates.
        """
        terms = _words(query) - _words(name)  # their name is in every conversation
        if not terms and not after and not before:
            return []
        found: list[tuple[dict[str, Any], list[set[str]], set[str]]] = []
        for path in sorted(self._conversations_dir(name).glob("*.json"), reverse=True):
            day = path.name[:10]
            if (after and day < after) or (before and day > before):
                continue
            try:
                record = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            lines = [_words(u.get("text", "")) & terms for u in record.get("utterances", [])]
            hits = set().union(_words(record.get("summary") or "") & terms, *lines)
            if hits or not terms:
                found.append((record, lines, hits))
        # A word that appears in few conversations says more than one that appears in most.
        spread = {t: sum(t in hits for _, _, hits in found) for t in terms}
        weight = {t: math.log(1 + len(found) / n) if n else 0.0 for t, n in spread.items()}
        found.sort(key=lambda item: sum(weight[t] for t in item[2]), reverse=True)  # stable: newest first on ties
        results: list[dict[str, Any]] = []
        for record, lines, _ in found[:limit]:
            said = record.get("utterances", [])
            best = sorted(range(len(said)), key=lambda i: -sum(weight[t] for t in lines[i]))
            chosen = {i for i in best[:excerpts] if lines[i]} if terms else set(range(min(len(said), excerpts)))
            chosen |= {i + 1 for i in chosen if terms and i + 1 < len(said)}  # with the reply to it
            results.append(
                {
                    "when": _pretty_date(record.get("started_at") or ""),
                    "summary": record.get("summary"),
                    "excerpts": [f"{said[i].get('speaker')}: {said[i].get('text', '')[:300]}" for i in sorted(chosen)],
                }
            )
        return results

    def search_facts(self, name: str, query: str) -> list[str]:
        """Every known fact that shares a word with ``query``."""
        terms = _words(query) - _words(name)
        return [f for f in self.load_profile(name).get("facts", []) if _words(f) & terms]

    # ---- context for the LLM ---------------------------------------------------

    def profile_summary(self, name: str, *, max_facts: int = 15, max_summaries: int = 3) -> str:
        """Compact, human-readable relationship summary for the system prompt."""
        profile = self.load_profile(name)
        lines: list[str] = []
        first_seen = profile.get("first_seen")
        if first_seen:
            lines.append(f"First met: {_pretty_date(first_seen)}")
        last_seen = profile.get("last_seen")
        if last_seen:
            lines.append(f"Last conversation: {_pretty_date(last_seen)}")
        count = profile.get("conversation_count", 0)
        if count:
            lines.append(f"Conversations so far: {count}")
        facts = profile.get("facts", [])[-max_facts:]
        if facts:
            lines.append("Known facts:")
            lines += [f"- {f}" for f in facts]
        path = self._summary_path(name)
        if path.exists():
            try:
                summaries = json.loads(path.read_text(encoding="utf-8")).get("summaries", [])[-max_summaries:]
            except (OSError, json.JSONDecodeError):
                summaries = []
            if summaries:
                lines.append("Recent conversations:")
                for s in summaries:
                    lines.append(f"- [{_pretty_date(s.get('timestamp', ''))}] {s.get('summary', '')}")
                    for thread in s.get("open_threads", []):
                        lines.append(f"  (follow up: {thread})")
        return "\n".join(lines)


def _pretty_date(iso: str) -> str:
    try:
        return datetime.fromisoformat(iso).strftime("%B %d, %Y")
    except ValueError:
        return iso
