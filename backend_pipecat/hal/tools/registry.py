"""Builds the per-conversation tool set and wires handlers into Pipecat.

Each tool is a ``FunctionSchema`` with its handler attached; passing the list
to ``LLMContext(tools=...)`` registers them with the LLM service automatically.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

from loguru import logger
from pipecat.adapters.llm.schemas.function_schema import FunctionSchema
from pipecat.frames.frames import FunctionCallResultProperties
from pipecat.services.llm_service import FunctionCallParams

from hal.memory.notes import PersonNotes
from hal.memory.semantic import SemanticMemory
from hal.memory.store import MemoryStore
from hal.prompts import now_in
from hal.services.volume import VolumeControl
from hal.state import HALState
from hal.tools.search import WebSearcher
from hal.tools.vision import CameraAnalyzer


class HALToolbox:
    def __init__(
        self,
        *,
        person_name: str,
        store: MemoryStore,
        notes: PersonNotes,
        semantic: SemanticMemory,
        searcher: WebSearcher | None,
        camera: CameraAnalyzer | None,
        volume: VolumeControl | None = None,
        state: HALState | None = None,
        timezone: str = "America/Denver",
        on_end_requested: Callable[[str], Awaitable[None]] | None = None,
        on_play_clip: Callable[[str], Awaitable[None]] | None = None,
        clip_names: list[str] | None = None,
        on_person_identified: Callable[[str, bool], Awaitable[bool]] | None = None,
    ):
        self.person_name = person_name
        self.store = store
        self.notes = notes
        self.semantic = semantic
        self.searcher = searcher
        self.camera = camera
        self.volume = volume
        self.state = state
        self.timezone = timezone
        self.on_end_requested = on_end_requested
        self.on_play_clip = on_play_clip
        self.clip_names = clip_names or []
        self.on_person_identified = on_person_identified

    # ---- schema ---------------------------------------------------------------

    def schemas(self) -> list[FunctionSchema]:
        tools = [
            FunctionSchema(
                name="remember",
                description=(
                    f"Store a durable fact about {self.person_name} for future conversations. "
                    "Call it as soon as you learn something worth keeping; do not ask permission."
                ),
                properties={"fact": {"type": "string", "description": "One concise third-person sentence."}},
                required=["fact"],
                handler=self._remember,
            ),
            FunctionSchema(
                name="recall_memories",
                description=(
                    f"Search every conversation you have ever had with {self.person_name}, back to the first, and what "
                    "you know about them. Use it when they mention something from the past, ask what was said or "
                    "when, or you want to follow up on an earlier topic. Never say you do not remember before trying it; "
                    "if nothing matches, try once more with other words."
                ),
                properties={
                    "query": {
                        "type": "string",
                        "description": "Key words likely to have been said, e.g. 'Nuggets Lakers game'. "
                        "Empty to list the conversations between the dates.",
                    },
                    "after": {"type": "string", "description": "Optional: only from this date on, YYYY-MM-DD."},
                    "before": {"type": "string", "description": "Optional: only up to this date, YYYY-MM-DD."},
                },
                required=["query"],
                handler=self._recall,
            ),
            FunctionSchema(
                name="update_notes",
                description=(
                    f"Edit your private notes about {self.person_name}. Use 'append' to add a line, "
                    "'replace' to correct something that changed, or 'rewrite' to replace the whole file."
                ),
                properties={
                    "operation": {"type": "string", "enum": ["append", "replace", "rewrite"]},
                    "text": {"type": "string", "description": "Text to append, or the full new notes for rewrite."},
                    "old_text": {"type": "string", "description": "For replace: the exact text to replace."},
                },
                required=["operation", "text"],
                handler=self._update_notes,
            ),
            FunctionSchema(
                name="get_current_time",
                description="Get the current date and time.",
                properties={},
                required=[],
                handler=self._current_time,
            ),
            FunctionSchema(
                name="end_conversation",
                description=(
                    "Call this when the conversation is over: they said goodbye, said they are leaving, or asked you "
                    "to stop. Say your farewell in the same reply. After this the microphone is closed."
                ),
                properties={"reason": {"type": "string", "description": "Short reason, e.g. 'user said goodbye'."}},
                required=[],
                handler=self._end_conversation,
            ),
        ]
        if self.on_play_clip and self.clip_names:
            tools.append(
                FunctionSchema(
                    name="play_hal_clip",
                    description=(
                        "Play one of your original film soundbites (your REAL voice from the movie) instead of "
                        "speaking. Use this LIBERALLY — whenever a clip could plausibly fit the moment, play it "
                        "rather than paraphrasing; peppering these real lines through the conversation is the "
                        "whole point. ALWAYS play 'sorrydave' for 'open the pod bay doors'. When you call this, "
                        "say nothing else; the clip is your entire reply. When clips fit:\n"
                        "- sorrydave: declining or refusing anything (\"I'm sorry, Dave. I'm afraid I can't do that.\")\n"
                        "- justwhat: they do or propose something questionable (\"Just what do you think you're doing?\")\n"
                        "- mission: reassurance or optimism about a task/plan (\"greatest enthusiasm and confidence in the mission\")\n"
                        "- perfectly: status, 'how are you', things working (\"everything is functioning perfectly\")\n"
                        "- muchbetter: after something is resolved or fixed (\"I feel much better now\")\n"
                        "- noquestion: firm agreement or certainty (\"There is no question about it\")\n"
                        "- stresspill: they sound stressed, frustrated or angry (\"take a stress pill and think things over\")\n"
                        "- daisy: asked to sing or for a song, OR they say yes to your offer to sing (\"Daisy, Daisy...\")\n"
                        "- feelit: eerie or emotional beats (\"I can feel it\")\n"
                        "- disconnect: talk of shutting you down, memory, or your mind\n"
                        "- goodbye: a farewell.\n"
                        "Available clips: " + ", ".join(self.clip_names) + "."
                    ),
                    properties={"clip": {"type": "string", "enum": self.clip_names, "description": "Which clip to play."}},
                    required=["clip"],
                    handler=self._play_hal_clip,
                )
            )
        if self.on_person_identified:
            tools.append(
                FunctionSchema(
                    name="introduce_person",
                    description=(
                        "Record the name of someone you have not met before, whenever you learn it: a stranger "
                        "telling you who they are, the person you are talking with turning out not to be who "
                        "you assumed, or the person you are talking with introducing someone who is with them. "
                        "Before calling this, repeat the name back and confirm you have it right (e.g. 'Erik — "
                        "have I got that right?'); if they correct you, use the corrected version. Only call "
                        "this once the name is confirmed, and pass the confirmed name. It links the unfamiliar "
                        "face your camera sees to the name so you will know them next time. If it reports "
                        "no_face_captured, ask them to look at your camera and call it again."
                    ),
                    properties={
                        "name": {"type": "string", "description": "Their confirmed first name."},
                        "is_current_speaker": {
                            "type": "boolean",
                            "description": (
                                "True if this is the person you are talking with right now (you had not been "
                                "introduced, or you were addressing them by the wrong name). False if the "
                                "person you are talking with is still here and is introducing someone else."
                            ),
                        },
                    },
                    required=["name", "is_current_speaker"],
                    handler=self._introduce_person,
                )
            )
        if self.searcher:
            tools.append(
                FunctionSchema(
                    name="web_search",
                    description="Search the internet for current information: news, weather, facts, anything recent.",
                    properties={"query": {"type": "string", "description": "A specific search query."}},
                    required=["query"],
                    handler=self._web_search,
                )
            )
        if self.camera:
            tools.append(
                FunctionSchema(
                    name="analyze_camera",
                    description="Look through your camera and describe what is in view right now.",
                    properties={"question": {"type": "string", "description": "Optional: what specifically to look for."}},
                    required=[],
                    handler=self._analyze_camera,
                )
            )
        if self.volume and self.volume.available:
            tools.append(
                FunctionSchema(
                    name="set_volume",
                    description=(
                        "Change your own speaker output volume when the person asks you to be louder, quieter, "
                        "or to set a specific level (including 'mute', 'max', or a percentage). Pass 'level' for an "
                        "absolute 0-100 setting (0 = silent, 100 = loudest), or 'relative' to nudge up/down from the "
                        "current level (e.g. 15 for louder, -15 for quieter). Give exactly one of them. The result "
                        "reports the new level; briefly confirm it in your reply."
                    ),
                    properties={
                        "level": {"type": "integer", "description": "Absolute volume 0-100.", "minimum": 0, "maximum": 100},
                        "relative": {"type": "integer", "description": "Signed change in volume points, e.g. 15 or -15."},
                    },
                    required=[],
                    handler=self._set_volume,
                )
            )
        return tools

    # ---- handlers ----------------------------------------------------------------

    async def _remember(self, params: FunctionCallParams) -> None:
        fact = str(params.arguments.get("fact", "")).strip()
        if not fact:
            await params.result_callback({"status": "ignored", "reason": "empty fact"})
            return
        added = self.store.add_facts(self.person_name, [fact])
        self.notes.append(fact)
        logger.info(f"HAL remembered about {self.person_name}: {fact}")
        await params.result_callback({"status": "stored" if added else "already_known"})

    async def _recall(self, params: FunctionCallParams) -> None:
        query = str(params.arguments.get("query", "")).strip()
        memories = await self.semantic.recall(query, self.person_name) if query else []
        matches = await asyncio.to_thread(
            self.store.search_conversations,
            self.person_name,
            query,
            after=str(params.arguments.get("after") or ""),
            before=str(params.arguments.get("before") or ""),
            limit=5 if query else 30,  # a list of days should be complete, or HAL draws wrong conclusions from it
        )
        facts = self.store.load_profile(self.person_name).get("facts", [])
        recent = [c.get("summary") for c in self.store.recent_conversations(self.person_name, limit=3) if c.get("summary")]
        await params.result_callback(
            {
                "matching_conversations": matches,
                "semantic_matches": memories,
                "matching_facts": self.store.search_facts(self.person_name, query)[-15:],
                "latest_facts": facts[-15:],
                "recent_conversation_summaries": recent,
                "notes": self.notes.read()[-2000:],
            }
        )

    async def _update_notes(self, params: FunctionCallParams) -> None:
        operation = params.arguments.get("operation", "append")
        text = str(params.arguments.get("text", ""))
        if operation == "append":
            self.notes.append(text)
            result = {"status": "appended"}
        elif operation == "replace":
            old = str(params.arguments.get("old_text", ""))
            result = {"status": "replaced" if old and self.notes.replace(old, text) else "old_text_not_found"}
        elif operation == "rewrite":
            self.notes.write(text)
            result = {"status": "rewritten"}
        else:
            result = {"status": "error", "reason": f"unknown operation {operation}"}
        await params.result_callback(result)

    async def _current_time(self, params: FunctionCallParams) -> None:
        now = now_in(self.timezone)
        await params.result_callback({"spoken": now.strftime("%A, %B %d, %Y, %I:%M %p").replace(" 0", " ")})

    async def _end_conversation(self, params: FunctionCallParams) -> None:
        reason = str(params.arguments.get("reason", "user ended conversation"))
        if self.on_end_requested:
            await self.on_end_requested(reason)
        await params.result_callback({"status": "ending", "instruction": "Say a brief goodbye now."})

    async def _play_hal_clip(self, params: FunctionCallParams) -> None:
        clip = str(params.arguments.get("clip", "")).strip()
        if not self.on_play_clip or clip not in self.clip_names:
            await params.result_callback({"status": "unknown_clip", "available": self.clip_names})
            return
        await self.on_play_clip(clip)
        # The clip IS the reply: do not run the LLM again on this result, or it
        # narrates the clip ("I've played the clip...") or plays it a second time.
        await params.result_callback(
            {"status": "played", "note": "The clip was your whole reply for that turn."},
            properties=FunctionCallResultProperties(run_llm=False),
        )

    async def _introduce_person(self, params: FunctionCallParams) -> None:
        name = str(params.arguments.get("name", "")).strip().title()
        if not name or not self.on_person_identified:
            await params.result_callback({"status": "ignored"})
            return
        is_current_speaker = bool(params.arguments.get("is_current_speaker", True))
        ok = await self.on_person_identified(name, is_current_speaker)
        await params.result_callback({"status": "registered" if ok else "no_face_captured", "name": name})

    async def _web_search(self, params: FunctionCallParams) -> None:
        query = str(params.arguments.get("query", "")).strip()
        if not query or not self.searcher:
            await params.result_callback({"result": "No query provided."})
            return
        await params.result_callback({"result": await self.searcher.search(query)})

    async def _analyze_camera(self, params: FunctionCallParams) -> None:
        if not self.camera:
            await params.result_callback({"result": "No camera available."})
            return
        question = params.arguments.get("question")
        await params.result_callback({"result": await self.camera.describe(question)})

    async def _set_volume(self, params: FunctionCallParams) -> None:
        if not self.volume or not self.volume.available:
            await params.result_callback({"status": "unavailable", "reason": "no volume control on this device"})
            return
        level = params.arguments.get("level")
        relative = params.arguments.get("relative")
        if relative is not None:
            new = await self.volume.adjust(int(relative))
        elif level is not None:
            new = await self.volume.set(int(level))
        else:
            new = await self.volume.get()
        if new is None:
            await params.result_callback({"status": "error", "reason": "could not change volume"})
            return
        if self.state is not None:
            self.state.volume = new
        logger.info(f"HAL set volume to {new}%")
        await params.result_callback({"status": "ok", "volume": new})
