"""One HAL conversation = one :class:`HALSession` wrapping a Pipecat pipeline.

    transport.input -> STT -> user aggregator -> LLM -> TTS -> transport.output -> assistant aggregator

Everything per-person (prompt, tools, transcript, memory write-back) lives here.
Long-lived resources (config, memory store, camera, API clients) are passed in
via :class:`SessionDeps` and shared across sessions.
"""

from __future__ import annotations

import asyncio
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Literal

import aiohttp
import anthropic
from loguru import logger
from pipecat.frames.frames import EndFrame, Frame, LLMMessagesAppendFrame, SpeechOutputAudioRawFrame, TTSSpeakFrame
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.runner import PipelineRunner
from pipecat.pipeline.task import PipelineParams, PipelineTask
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import (
    LLMContextAggregatorPair,
    LLMUserAggregatorParams,
)
from pipecat.transports.base_transport import BaseTransport

from hal.config import HALConfig, STTProvider, TTSProvider
from hal.memory.extraction import ConversationReflector
from hal.memory.notes import PersonNotes
from hal.memory.semantic import SemanticMemory
from hal.memory.store import ConversationRecord, MemoryStore
from hal.prompts import (
    conversation_system_prompt,
    greeting_instruction,
    idle_check_instruction,
    presence_update,
    unknown_person_instruction,
    wake_acknowledgement,
    wake_context_note,
    wake_instruction,
)
from hal.services.llm import build_claude
from hal.services.audio_gain import InputGainProcessor
from hal.services.clips import available_clips, clip_line, load_clip_pcm, pcm_duration_secs
from hal.services.echo_mute import EchoMuteProcessor
from hal.services.level_tap import MicLevelTap, VoiceLevelTap
from hal.services.stt import build_stt, build_user_turn_strategies, build_vad, stt_provides_turn_detection
from hal.services.tts import build_tts
from hal.services.volume import VolumeControl
from hal.state import HALState
from hal.tools.registry import HALToolbox
from hal.tools.search import WebSearcher
from hal.tools.vision import CameraAnalyzer
from hal.turn_activity import TurnActivity
from hal.vision.faces import UNKNOWN

if TYPE_CHECKING:  # type only: keeps OpenCV out of hosts without a camera
    from hal.vision.camera import FrameSource

# One calm check-in after a long silence, then HAL closes the conversation quietly.
MAX_IDLE_NUDGES = 1

# Spoken phrases that deterministically end the conversation, independent of the
# LLM deciding to call the end_conversation tool. Matched against the user's
# transcript, normalised (lowercased, punctuation stripped, whitespace collapsed).
DISMISS_PHRASES = ("not now hal",)


def _is_dismissal(text: str) -> bool:
    norm = " ".join(re.sub(r"[^a-z0-9 ]", " ", text.lower()).split())
    return any(phrase in norm for phrase in DISMISS_PHRASES)


SessionOpening = Literal["presence", "wake"]

# HAL's attitude labels for the expressive eye. Kept in sync with the ESP32
# firmware's Emotion enum (esp32_display/src/main.cpp).
EMOTIONS = ("neutral", "snarky", "amused", "ominous", "pleased", "confused", "alert")
EMOTION_SYSTEM = (
    "You label the emotional tone of one line of HAL 9000's dialogue, to drive an "
    "expressive eye. Reply with EXACTLY ONE word from this list, nothing else:\n"
    "neutral, snarky, amused, ominous, pleased, confused, alert\n"
    "- snarky: condescending, sarcastic, dry, a superior put-down\n"
    "- amused: light, playful, teasing, joking\n"
    "- ominous: cold, foreboding, a veiled threat or warning\n"
    "- pleased: warm, approving, genuinely satisfied or helpful\n"
    "- confused: uncertain, puzzled, asking for clarification\n"
    "- alert: urgent, surprised, demands attention\n"
    "- neutral: none of the above clearly applies\n"
    "HAL is famously calm and superior; pick the specific label when it fits, "
    "else neutral."
)


@dataclass(frozen=True)
class ServiceProfile:
    """Which concrete services a session uses.

    There is no offline profile: without a network HAL does not converse, it says
    so (``speak_notice``) and waits to be connected.
    """

    stt: STTProvider
    tts: TTSProvider

    @staticmethod
    def select(config: HALConfig) -> "ServiceProfile":
        return ServiceProfile(stt=config.stt.provider, tts=config.tts.provider)

    def as_dict(self) -> dict:
        return {"stt": self.stt, "tts": self.tts}


async def speak_notice(config: HALConfig, http: aiohttp.ClientSession, transport: BaseTransport, text: str) -> None:
    """Say one line in the local Piper voice with no conversation around it.

    Used when there is no network: nothing here leaves the device.
    """
    tts = build_tts(config, session=http, provider="piper")
    task = PipelineTask(
        Pipeline([tts, transport.output()]),
        params=PipelineParams(audio_out_sample_rate=config.audio.output_sample_rate),
    )
    await task.queue_frames([TTSSpeakFrame(text=text), EndFrame()])
    await PipelineRunner(handle_sigint=False).run(task)


@dataclass
class SessionDeps:
    config: HALConfig
    store: MemoryStore
    semantic: SemanticMemory
    anthropic: anthropic.AsyncAnthropic
    http: aiohttp.ClientSession
    state: HALState
    camera: FrameSource | None = None
    identify_person: Callable[[str], Awaitable[bool]] | None = None
    volume: VolumeControl | None = None


class HALSession:
    def __init__(
        self,
        deps: SessionDeps,
        transport: BaseTransport,
        *,
        person_name: str,
        profile: ServiceProfile,
        opening: SessionOpening = "presence",
    ):
        self.deps = deps
        self.config = deps.config
        self.transport = transport
        self.person_name = person_name
        self.profile = profile
        self.opening = opening
        self.record: ConversationRecord | None = None
        self.task: PipelineTask | None = None
        self._runner: PipelineRunner | None = None
        self._ending = False
        self._end_reason = "completed"
        self._idle_nudges = 0
        self._toolbox: HALToolbox | None = None
        self._done = asyncio.Event()
        self._emotion_task: asyncio.Task | None = None
        self._activity = TurnActivity()
        self._user_spoke = False
        self._no_reply_task: asyncio.Task | None = None
        self._clip_until = 0.0  # monotonic time the film clip now playing ends

    @property
    def is_unknown(self) -> bool:
        return self.person_name == UNKNOWN

    def follow_up_remaining(self, window_secs: float) -> float:
        """Seconds before a departure may close this conversation (see TurnActivity)."""
        return self._activity.remaining(window_secs)

    # ---- lifecycle -----------------------------------------------------------

    async def run(self) -> None:
        """Build, run to completion, then write memory. Safe to call once."""
        state = self.deps.state
        try:
            task = await self._build()
            state.person = None if self.is_unknown else self.person_name
            state.in_conversation = True
            state.online = True
            state.set_mode("thinking")
            await task.queue_frames(self._opening_frames())
            self._runner = PipelineRunner(handle_sigint=False)
            await self._runner.run(task)
        except Exception as exc:
            logger.exception(f"Session with {self.person_name} crashed: {exc}")
            self._end_reason = f"error: {exc}"
        finally:
            await self._finish()
            state.in_conversation = False
            state.person = None
            state.set_mode("idle")
            self._done.set()

    async def wait(self) -> None:
        await self._done.wait()

    async def end(self, reason: str = "requested") -> None:
        if self._ending:
            return
        self._ending = True
        self._end_reason = reason
        if self.task:
            logger.info(f"Ending conversation with {self.person_name}: {reason}")
            await self.task.queue_frame(EndFrame())

    async def say(self, text: str) -> None:
        if self.task:
            await self.task.queue_frame(TTSSpeakFrame(text=text))

    async def notify_presence(self, arrived: list[str], departed: list[str]) -> None:
        """Tell HAL the camera saw people change, without forcing a reply."""
        if not self.task or self._ending:
            return
        note = presence_update(arrived, departed)
        await self.task.queue_frame(
            LLMMessagesAppendFrame(messages=[{"role": "user", "content": f"[Camera note] {note}"}], run_llm=False)
        )

    # ---- build ---------------------------------------------------------------

    async def _build(self) -> PipelineTask:
        cfg = self.config
        deps = self.deps

        notes = PersonNotes(deps.store.person_dir(self.person_name))
        if not self.is_unknown:
            self.record = deps.store.start_conversation(self.person_name)
            seed_memories = await deps.semantic.recall(f"important things about {self.person_name}", self.person_name)
            profile_summary = deps.store.profile_summary(self.person_name)
        else:
            self.record = ConversationRecord(person_name=UNKNOWN, started_at=datetime.now())
            seed_memories, profile_summary = [], ""

        system_prompt = conversation_system_prompt(
            self.person_name,
            notes=notes.read(),
            profile_summary=profile_summary,
            semantic_memories=seed_memories,
            timezone=cfg.timezone,
        )

        searcher = WebSearcher(deps.anthropic, model=cfg.llm.side_model) if cfg.llm.enable_web_search else None
        camera = (
            CameraAnalyzer(deps.anthropic, deps.camera, model=cfg.llm.side_model)
            if (deps.camera and cfg.llm.enable_vision)
            else None
        )
        self._toolbox = HALToolbox(
            person_name=self.person_name,
            store=deps.store,
            notes=notes,
            semantic=deps.semantic,
            searcher=searcher,
            camera=camera,
            volume=deps.volume,
            state=deps.state,
            timezone=cfg.timezone,
            on_end_requested=self._on_end_requested,
            on_play_clip=self._play_clip,
            clip_names=available_clips(cfg.clips_dir),
            on_person_identified=self._on_person_identified if deps.identify_person else None,
        )

        context = LLMContext(
            messages=[{"role": "system", "content": system_prompt}],
            tools=self._toolbox.schemas(),
        )

        stt = build_stt(cfg, provider=self.profile.stt, extra_keyterms=self._session_keyterms())
        llm = build_claude(cfg)
        tts = build_tts(cfg, session=deps.http, provider=self.profile.tts)

        aggregators = LLMContextAggregatorPair(
            context,
            user_params=LLMUserAggregatorParams(
                vad_analyzer=None if stt_provides_turn_detection(self.profile.stt) else build_vad(cfg),
                user_turn_strategies=build_user_turn_strategies(cfg, provider=self.profile.stt),
                user_idle_timeout=cfg.turn.idle_timeout_secs,
            ),
        )
        self._wire_events(aggregators)

        input_stage = [self.transport.input()]
        a = cfg.audio
        if a.echo_mute:
            input_stage.append(EchoMuteProcessor(hangover_secs=a.echo_mute_hangover_secs))
        if a.input_gain != 1.0 or a.input_gate_rms > 0.0 or a.input_target_rms > 0.0:
            input_stage.append(
                InputGainProcessor(
                    gain=a.input_gain,
                    gate_rms=a.input_gate_rms,
                    target_rms=a.input_target_rms,
                    max_gain=a.input_max_gain,
                )
            )
        # Loudness taps for the eye: the mic as STT hears it, HAL's voice as it plays.
        input_stage.append(MicLevelTap(deps.state.levels.note_mic))
        pipeline = Pipeline(
            [
                *input_stage,
                stt,
                aggregators.user(),
                llm,
                tts,
                self.transport.output(),
                VoiceLevelTap(deps.state.levels.note_voice),
                aggregators.assistant(),
            ]
        )
        self.task = PipelineTask(
            pipeline,
            params=PipelineParams(
                enable_metrics=True,
                enable_usage_metrics=True,
                audio_in_sample_rate=cfg.audio.sample_rate,
                audio_out_sample_rate=cfg.audio.output_sample_rate,
            ),
            idle_timeout_secs=cfg.turn.idle_timeout_secs * (MAX_IDLE_NUDGES + 2),
            cancel_on_idle_timeout=True,
        )

        @self.task.event_handler("on_idle_timeout")
        async def _on_idle(task: PipelineTask) -> None:
            logger.info("Pipeline idle timeout; ending conversation")
            self._end_reason = "idle_timeout"

        return self.task

    def _session_keyterms(self) -> list[str]:
        """Names STT should recognise: who HAL is talking to, then everyone it knows."""
        names = [] if self.is_unknown else [self.person_name]
        try:
            names += [n for n in self.deps.store.list_known_people() if n != UNKNOWN]
        except Exception as exc:
            logger.warning(f"Could not list known people for STT keyterms: {exc}")
        return names

    def _opening_frames(self) -> list[Frame]:
        if self.opening == "wake" and not self.is_unknown:
            # Someone HAL knows said "Hello, HAL": answer at once with a canned film
            # line (no LLM round trip), and note it in the context.
            line = wake_acknowledgement(self.person_name, timezone=self.config.timezone)
            note = wake_context_note(self.person_name)
            return [
                LLMMessagesAppendFrame(messages=[{"role": "user", "content": f"[System] {note}"}], run_llm=False),
                TTSSpeakFrame(text=line),
            ]
        return [self._opening_instruction_frame()]

    def _opening_instruction_frame(self) -> LLMMessagesAppendFrame:
        if self.opening == "wake":
            instruction = wake_instruction(self.person_name, timezone=self.config.timezone)
        elif self.is_unknown:
            instruction = unknown_person_instruction(self.config.timezone)
        else:
            first = self.deps.store.load_profile(self.person_name).get("conversation_count", 0) <= 1
            instruction = greeting_instruction(self.person_name, is_first_meeting=first, timezone=self.config.timezone)
        return LLMMessagesAppendFrame(messages=[{"role": "user", "content": f"[System] {instruction}"}], run_llm=True)

    # ---- events --------------------------------------------------------------

    def _wire_events(self, aggregators: LLMContextAggregatorPair) -> None:
        state = self.deps.state
        user = aggregators.user()
        assistant = aggregators.assistant()

        @user.event_handler("on_user_turn_started")
        async def _user_started(*_) -> None:
            self._idle_nudges = 0
            self._user_spoke = True
            self._activity.mark(busy=True)
            state.set_mode("listening")

        @user.event_handler("on_user_turn_stopped")
        async def _user_stopped(*_) -> None:
            self._activity.mark(busy=True)
            state.set_mode("thinking")

        @user.event_handler("on_user_turn_message_added")
        async def _user_message(_, message) -> None:
            text = (message.content or "").strip()
            if text and not text.startswith("[System]") and not text.startswith("[Camera note]"):
                logger.info(f"{self.person_name}: {text}")
                state.last_user_text = text
                if self.record:
                    self.record.add(self.person_name, text)
                    await self._save_so_far()
                if not self._ending and _is_dismissal(text):
                    # Deterministic "not now, HAL" dismissal: flag the session to end.
                    # HAL's reply to this turn becomes the goodbye; _hal_stopped then
                    # sends the EndFrame, and _forced_end_after is the safety net.
                    logger.info(f"{self.person_name} said 'not now, HAL'; ending conversation")
                    await self._on_end_requested("user dismissed: not now HAL")

        @user.event_handler("on_user_turn_idle")
        async def _user_idle(*_) -> None:
            await self._handle_idle()

        @assistant.event_handler("on_assistant_turn_started")
        async def _hal_started(*_) -> None:
            self._activity.mark(busy=True)
            state.set_mode("speaking")

        @assistant.event_handler("on_assistant_turn_stopped")
        async def _hal_stopped(_, message) -> None:
            text = (message.content or "").strip()
            if text:
                logger.info(f"HAL: {text}" + (" (interrupted)" if getattr(message, "interrupted", False) else ""))
                state.last_hal_text = text
                if self.record:
                    self.record.add("HAL", text)
                    await self._save_so_far()
                self._emotion_task = asyncio.create_task(self._tag_emotion(text))
            clip_playing = time.monotonic() < self._clip_until
            # Empty content = a tool-only step; HAL is still mid-turn.
            self._activity.mark(busy=not text or clip_playing)
            if not clip_playing:  # _after_clip restores the mode once the clip has played out
                state.set_mode("idle" if self._ending else "listening")
            if text and self.opening == "wake" and not self._user_spoke and self._no_reply_task is None:
                self._no_reply_task = asyncio.create_task(self._close_if_unanswered(), name="hal-wake-no-reply")
            # A tool-only turn can stop with empty content before the goodbye is spoken; wait for text.
            if self._ending and text and self.task:
                await self.task.queue_frame(EndFrame())

    async def _handle_idle(self) -> None:
        if self._ending or not self.task:
            return
        self._idle_nudges += 1
        if self._idle_nudges > MAX_IDLE_NUDGES:
            logger.info(f"{self.person_name} silent too long; ending")
            await self.end("silence")
            return
        prompt = f"[System] {idle_check_instruction(self.person_name)}"
        await self.task.queue_frame(LLMMessagesAppendFrame(messages=[{"role": "user", "content": prompt}], run_llm=True))

    async def _close_if_unanswered(self) -> None:
        """A wake with no follow-up (false trigger, or they walked off): close without a word."""
        delay = self.config.turn.wake_no_reply_secs
        if delay <= 0:
            return
        await asyncio.sleep(delay)
        if not self._user_spoke and not self._ending and not self._done.is_set():
            logger.info(f"Nobody spoke within {delay:.0f}s of the wake phrase; closing quietly")
            await self.end("no_reply_after_wake")

    async def _tag_emotion(self, text: str) -> None:
        """Label HAL's last line with an attitude (via the side model) for the eye."""
        try:
            resp = await self.deps.anthropic.messages.create(
                model=self.config.llm.side_model,
                max_tokens=4,
                system=EMOTION_SYSTEM,
                messages=[{"role": "user", "content": text}],
            )
            raw = "".join(getattr(b, "text", "") for b in resp.content).strip().lower()
            word = "".join(ch for ch in raw.split()[0] if ch.isalpha()) if raw else ""
            if word in EMOTIONS and word != "neutral":
                self.deps.state.set_emotion(word)
                logger.info(f"HAL emotion: {word}")
            else:
                self.deps.state.set_emotion(None)
        except Exception as exc:  # never let tagging disturb the conversation
            logger.warning(f"emotion tag failed: {exc}")

    async def _play_clip(self, name: str) -> None:
        """Play one of HAL's film clips (assets/clips/<name>.wav) as bot audio.

        Queued as SpeechOutputAudioRawFrames: unlike a plain OutputAudioRawFrame, the
        output transport counts those as the bot speaking, so the mic is echo-muted
        for the clip and HAL does not transcribe its own film voice as the user.
        """
        if not self.task:
            return
        clip = (self.config.clips_dir / f"{name}.wav") if name else None
        rate = self.config.audio.output_sample_rate
        pcm = load_clip_pcm(clip, rate) if clip else None
        if not pcm:
            logger.warning(f"HAL clip '{name}' not found at {clip}")
            return
        duration = pcm_duration_secs(pcm, rate)
        line = f"[film clip] {clip_line(name)}"
        logger.info(f"Playing HAL clip '{name}' ({duration:.1f}s)")
        state = self.deps.state
        state.last_hal_text = line
        if self.record:
            self.record.add("HAL", line)
        self._clip_until = time.monotonic() + duration
        self._activity.mark(busy=True)
        state.set_mode("speaking")
        chunk = max(2, (rate * 2 // 50) & ~1)  # ~20ms of mono 16-bit, even byte count
        for i in range(0, len(pcm), chunk):
            await self.task.queue_frame(
                SpeechOutputAudioRawFrame(audio=pcm[i : i + chunk], sample_rate=rate, num_channels=1)
            )
        asyncio.create_task(self._after_clip(duration), name="hal-after-clip")

    async def _after_clip(self, duration: float) -> None:
        """The clip is the whole reply (the LLM is not re-run), so close out the turn here."""
        await asyncio.sleep(duration + 0.5)
        if time.monotonic() < self._clip_until or self._done.is_set():
            return  # a newer clip is playing, or the session is over
        self._activity.mark(busy=False)
        if self._ending:
            if self.task:
                await self.task.queue_frame(EndFrame())
        else:
            self.deps.state.set_mode("listening")

    async def _on_end_requested(self, reason: str) -> None:
        # HAL will speak its goodbye in the same turn; the EndFrame goes out when that turn stops.
        self._ending = True
        self._end_reason = reason
        logger.info(f"HAL requested end of conversation: {reason}")
        asyncio.create_task(self._forced_end_after(15.0), name="hal-forced-end")

    async def _forced_end_after(self, delay: float) -> None:
        """Safety net: if the goodbye never materialises, close the session anyway."""
        await asyncio.sleep(delay)
        if self.task and not self._done.is_set():
            logger.warning("Goodbye turn did not complete in time; forcing EndFrame")
            await self.task.queue_frame(EndFrame())

    async def _on_person_identified(self, name: str, is_current_speaker: bool = True) -> bool:
        """Link the unknown face in view to ``name``.

        When they are the one HAL is talking to (always so in a stranger's session),
        the conversation becomes theirs: transcript, notes and memory follow the new
        name. Someone merely introduced by the current partner only gets their face
        enrolled, and the conversation stays where it is.
        """
        if not self.deps.identify_person:
            return False
        previous = self.person_name
        ok = await self.deps.identify_person(name)
        if ok and not (is_current_speaker or self.is_unknown):
            logger.info(f"{previous} introduced {name}; face enrolled")
            return True
        if ok and name == previous:
            return True
        if ok:
            logger.info(f"{'Unknown person' if self.is_unknown else previous + ' turned out to be'} identified as {name}")
            self.person_name = name
            self.deps.state.person = name
            if self.record:
                self.record.person_name = name
            if self._toolbox:
                self._toolbox.person_name = name
                self._toolbox.notes = PersonNotes(self.deps.store.person_dir(name))
            self.deps.store.start_conversation(name)
        return ok

    # ---- memory write-back -----------------------------------------------------------

    async def _save_so_far(self) -> None:
        """Keep the transcript on disk while the conversation runs (strangers are not recorded)."""
        record = self.record
        if record is None or record.person_name == UNKNOWN or not record.utterances:
            return
        try:
            self.deps.store.save_transcript(record)
        except OSError as exc:
            logger.error(f"Could not save the conversation so far: {exc}")

    async def _finish(self) -> None:
        record = self.record
        if record is None or not record.utterances or record.person_name == UNKNOWN:
            if record and record.person_name == UNKNOWN:
                logger.info("Conversation with an unidentified person; nothing persisted")
            return
        deps = self.deps
        notes = PersonNotes(deps.store.person_dir(record.person_name))
        reflector = ConversationReflector(deps.anthropic, model=self.config.llm.side_model)
        reflection = await reflector.reflect(record.person_name, record.transcript(), notes.read())
        record.extracted_facts = reflection.facts
        record.summary = reflection.summary
        record.mood = reflection.mood
        record.open_threads = reflection.open_threads
        for fact in reflection.facts:
            notes.append(fact)
        deps.store.finish_conversation(record, self._end_reason)
        deps.state.conversation_count += 1
        asyncio.create_task(deps.semantic.ingest(record.as_messages(), record.person_name), name="hal-mem0-ingest")
