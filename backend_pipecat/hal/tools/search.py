"""Web search for HAL.

Runs Anthropic's server-side web search on a fast side model and returns a
short spoken-style answer, so the conversation model never has to read raw
search results. Falls back to plain search-engine snippets if the API call fails.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import datetime

import anthropic
from loguru import logger

SEARCH_SYSTEM = (
    "You are a research assistant for a voice agent. Search the web, then answer the question in two or three "
    "plain spoken sentences with the key facts and, if relevant, the date. No markdown, no lists, no URLs."
)


def _web_search_tool(model: str) -> dict:
    # Dynamic-filtering variant needs Opus/Sonnet 4.6+; older models and Haiku take the basic one.
    modern = any(tag in model for tag in ("opus-5", "opus-4-6", "opus-4-7", "opus-4-8", "sonnet-5", "sonnet-4-6", "fable"))
    return {"type": "web_search_20260209" if modern else "web_search_20250305", "name": "web_search", "max_uses": 3}


# The side model thinks before and after it searches, and that thinking counts against max_tokens.
# 600 was spent before the answer was written, so every search came back empty.
SEARCH_MAX_TOKENS = 3000
MAX_CONTINUATIONS = 2


def search_system(now: datetime) -> str:
    # The model does not know the date; without it "today" and "this week" are guesses.
    return f"{SEARCH_SYSTEM} Today is {now:%A, %B} {now.day}, {now.year}."


def _answer_text(content: list) -> str:
    return "".join(block.text for block in content if block.type == "text").strip()


class WebSearcher:
    def __init__(self, client: anthropic.AsyncAnthropic, *, model: str = "claude-haiku-5-5"):
        self._client = client
        self._model = model

    async def search(self, query: str) -> str:
        try:
            text = await self._ask(query)
            if text:
                return text
        except anthropic.APIConnectionError as exc:
            logger.warning(f"Web search connection error: {exc}")
        except anthropic.APIStatusError as exc:
            logger.warning(f"Web search API error {exc.status_code}: {exc.message}")
        return await _ddg_fallback(query)

    async def _ask(self, query: str) -> str:
        """The spoken answer, or "" when the model produced none."""
        messages: list[dict] = [{"role": "user", "content": query}]
        for _ in range(MAX_CONTINUATIONS + 1):
            response = await self._client.messages.create(
                model=self._model,
                max_tokens=SEARCH_MAX_TOKENS,
                system=search_system(datetime.now()),
                messages=messages,
                tools=[_web_search_tool(self._model)],
            )
            if response.stop_reason == "refusal":
                return "I was unable to research that."
            if response.stop_reason != "pause_turn":
                break
            # A long server-side search pauses the turn; hand the content back to let it finish.
            messages = [messages[0], {"role": "assistant", "content": response.content}]
        text = _answer_text(response.content)
        if not text:
            logger.warning(
                f"Web search returned no text (stop_reason={response.stop_reason}, "
                f"blocks={[block.type for block in response.content]}); falling back to the backup search"
            )
        return text


# Tried in order until one returns results. From the Pi (Dec 2026) Bing and Yahoo answer in about a second;
# the library's "auto" picks engines at random and gave up when one of them (Mojeek) timed out.
BACKUP_ENGINES: tuple[str, ...] = ("bing", "yahoo", "auto")
BACKUP_ENGINE_TIMEOUT_SECS = 5
UNAVAILABLE = "Web search is unavailable right now."

EngineSearch = Callable[[str, str, int], list[dict]]


def _ddgs_engine_search(query: str, engine: str, max_results: int) -> list[dict]:
    from ddgs import DDGS

    with DDGS(timeout=BACKUP_ENGINE_TIMEOUT_SECS) as ddgs:
        return list(ddgs.text(query, max_results=max_results, backend=engine))


def backup_results(query: str, max_results: int, engine_search: EngineSearch) -> list[dict] | None:
    """Results from the first engine that has any; [] when all answered empty, None when all failed."""
    answered = False
    for engine in BACKUP_ENGINES:
        try:
            results = engine_search(query, engine, max_results)
        except Exception as exc:  # the library raises its own error for "no results" as well as for failures
            if "no results" in str(exc).lower():
                answered = True
            else:
                logger.warning(f"Backup search engine {engine} failed: {exc}")
            continue
        if results:
            logger.info(f"Backup search answered by {engine}")
            return results
        answered = True
    return [] if answered else None


async def _ddg_fallback(query: str, max_results: int = 4, engine_search: EngineSearch | None = None) -> str:
    if engine_search is None:
        try:
            import ddgs  # noqa: F401
        except ImportError:
            logger.error("Backup search library (ddgs) is not installed")
            return UNAVAILABLE
        engine_search = _ddgs_engine_search

    results = await asyncio.to_thread(backup_results, query, max_results, engine_search)
    if results is None:
        logger.error("Every backup search engine failed")
        return UNAVAILABLE
    if not results:
        return f"I found nothing useful about {query}."
    return " ".join(f"{r.get('title', '')}: {r.get('body', '')}" for r in results)
