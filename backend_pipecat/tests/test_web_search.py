"""Web search tool: the answer survives the side model's thinking and paused turns."""

from __future__ import annotations

import asyncio
import importlib.util
from datetime import datetime
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest

pytest.importorskip("anthropic")
pytest.importorskip("loguru")


def _load_search_module() -> ModuleType:
    # hal.tools pulls in Pipecat, which the dev PC lacks; the search module itself does not need it.
    path = Path(__file__).resolve().parents[1] / "hal" / "tools" / "search.py"
    spec = importlib.util.spec_from_file_location("hal_tools_search_under_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


search_module = _load_search_module()
SEARCH_MAX_TOKENS = search_module.SEARCH_MAX_TOKENS
WebSearcher = search_module.WebSearcher


def block(kind: str, text: str = "") -> SimpleNamespace:
    return SimpleNamespace(type=kind, text=text)


def reply(stop_reason: str, *blocks: SimpleNamespace) -> SimpleNamespace:
    return SimpleNamespace(stop_reason=stop_reason, content=list(blocks))


class FakeClient:
    def __init__(self, replies: list[SimpleNamespace]):
        self.calls: list[dict] = []
        self._replies = replies
        self.messages = SimpleNamespace(create=self._create)

    async def _create(self, **kwargs: object) -> SimpleNamespace:
        self.calls.append(kwargs)
        return self._replies[len(self.calls) - 1]


def run_search(client: FakeClient, monkeypatch: pytest.MonkeyPatch) -> str:
    async def no_fallback(query: str, max_results: int = 4) -> str:
        return "FALLBACK"

    monkeypatch.setattr(search_module, "_ddg_fallback", no_fallback)
    return asyncio.run(WebSearcher(client, model="claude-haiku-5-5").search("broncos"))


def test_answer_is_the_text_blocks_with_room_for_thinking(monkeypatch: pytest.MonkeyPatch) -> None:
    client = FakeClient([reply("end_turn", block("thinking"), block("server_tool_use"), block("text", "Denver is 11-3."), block("text", " They lead the West."))])
    assert run_search(client, monkeypatch) == "Denver is 11-3. They lead the West."
    assert client.calls[0]["max_tokens"] == SEARCH_MAX_TOKENS >= 2000


def test_paused_turn_is_continued(monkeypatch: pytest.MonkeyPatch) -> None:
    paused = reply("pause_turn", block("server_tool_use"))
    client = FakeClient([paused, reply("end_turn", block("text", "Done."))])
    assert run_search(client, monkeypatch) == "Done."
    assert client.calls[1]["messages"][1] == {"role": "assistant", "content": paused.content}


def test_no_text_falls_back(monkeypatch: pytest.MonkeyPatch) -> None:
    client = FakeClient([reply("max_tokens", block("thinking"), block("server_tool_use"))])
    assert run_search(client, monkeypatch) == "FALLBACK"


def test_refusal_is_reported_without_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    client = FakeClient([reply("refusal")])
    assert run_search(client, monkeypatch) == "I was unable to research that."


def test_search_model_is_told_the_date(monkeypatch: pytest.MonkeyPatch) -> None:
    assert search_module.search_system(datetime(2026, 12, 21)).endswith("Today is Monday, December 21, 2026.")
    client = FakeClient([reply("end_turn", block("text", "Cold."))])
    run_search(client, monkeypatch)
    assert f"{datetime.now().year}" in client.calls[0]["system"]


def run_backup(engine_search) -> str:
    return asyncio.run(search_module._ddg_fallback("broncos", engine_search=engine_search))


def test_backup_moves_past_a_failing_engine() -> None:
    tried: list[str] = []

    def engine_search(query: str, engine: str, max_results: int) -> list[dict]:
        tried.append(engine)
        if engine == search_module.BACKUP_ENGINES[0]:
            raise TimeoutError("operation timed out")
        return [{"title": "Standings", "body": "Denver 11-3"}]

    assert run_backup(engine_search) == "Standings: Denver 11-3"
    assert tried == list(search_module.BACKUP_ENGINES[:2])


def test_backup_reports_nothing_found_when_engines_answer_empty() -> None:
    def engine_search(query: str, engine: str, max_results: int) -> list[dict]:
        raise RuntimeError("No results found.")

    assert run_backup(engine_search) == "I found nothing useful about broncos."


def test_backup_is_unavailable_only_when_every_engine_fails() -> None:
    def engine_search(query: str, engine: str, max_results: int) -> list[dict]:
        raise TimeoutError("operation timed out")

    assert run_backup(engine_search) == search_module.UNAVAILABLE
