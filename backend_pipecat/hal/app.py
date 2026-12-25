"""Application context: long-lived resources plus conversation orchestration.

Used by every entry point. The autonomous controller adds the presence
monitor; the dev entry points just start a session for a named person.
"""

from __future__ import annotations

import asyncio
import sys
import time
from collections.abc import Callable
from typing import TYPE_CHECKING

import aiohttp
import anthropic
from loguru import logger
from pipecat.transports.base_transport import BaseTransport

from hal.config import HALConfig
from hal.connectivity import is_online, request_setup_hotspot
from hal.memory.semantic import SemanticMemory, build_mem0_config
from hal.memory.store import MemoryStore, slugify
from hal.pipeline import HALSession, ServiceProfile, SessionDeps, SessionOpening, speak_notice
from hal.prompts import FALLBACK_LINES
from hal.services.volume import VolumeControl
from hal.state import HALState
from hal.vision.faces import UNKNOWN
from hal.vision.gaze import gaze_target
from hal.device.eye_link import EyeLinks
from hal.device.firmware import FirmwareStore
from hal.device.volume import DeviceVolume
from hal.display_serial import DisplaySerialLink
from hal.vision.tracker import PresenceEvent
from hal.wake import WakeWordListener, choose_wake_person

if TYPE_CHECKING:  # camera stack (OpenCV, dlib) is imported only when vision is on
    from hal.device.registry import DeviceRegistry
    from hal.vision.camera import FrameSource
    from hal.vision.faces import FaceRecognizer
    from hal.vision.presence import PresenceMonitor

TransportFactory = Callable[[], BaseTransport]


# Don't nag: with no network, HAL says so at most this often.
OFFLINE_NOTICE_INTERVAL_SECS = 60.0
# An unknown face seen up to this long before a stranger's session began is theirs.
UNKNOWN_FACE_LEAD_SECS = 30.0
# Someone introduced during another person's session must have been in view this recently.
INTRODUCED_FACE_MAX_AGE_SECS = 10.0


def configure_logging(level: str) -> None:
    logger.remove()
    logger.add(sys.stderr, level=level.upper(), enqueue=True)


# A dashboard that fetched a frame this recently counts as watching the camera.
CAMERA_WATCHED_SECS = 5.0


class AppContext:
    def __init__(self, config: HALConfig, *, transport_factory: TransportFactory | None = None, enable_vision: bool = True):
        self.config = config
        self.state = HALState()
        self.volume: VolumeControl | DeviceVolume = (
            DeviceVolume(config.memory.base_dir / "device_volume.json")
            if config.headless
            else VolumeControl(card=config.audio.mixer_card, control=config.audio.mixer_control)
        )
        self.store = MemoryStore(config.memory.base_dir)
        self.anthropic = anthropic.AsyncAnthropic(api_key=config.llm.api_key)
        self.http: aiohttp.ClientSession | None = None
        self.transport_factory = transport_factory
        self.semantic = SemanticMemory(
            build_mem0_config(
                qdrant_path=config.memory.qdrant_path,
                embedder_model=config.memory.embedder_model,
                anthropic_api_key=config.llm.api_key,
                llm_model=config.llm.side_model,
            ),
            enabled=config.memory.semantic_enabled,
            recall_limit=config.memory.recall_limit,
        )
        self.camera: FrameSource | None = None
        self.recognizer: FaceRecognizer | None = None
        self.presence: PresenceMonitor | None = None
        if enable_vision and config.vision.enabled:
            from hal.vision.faces import FaceRecognizer
            from hal.vision.presence import PresenceMonitor

            if config.vision.camera_type == "remote":
                from hal.vision.remote_camera import RemoteCamera

                self.camera = RemoteCamera(config.vision)
            else:
                from hal.vision.camera import Camera

                self.camera = Camera(config.vision)
            self.recognizer = FaceRecognizer(config.vision.face_database, tolerance=config.vision.face_tolerance)
            self.presence = PresenceMonitor(config.vision, camera=self.camera, recognizer=self.recognizer)
            self.presence.on_presence(self._on_presence)
            self.presence.on_detections(self._on_detections)
        self.wake: WakeWordListener | None = None
        if config.wake.enabled:
            self.wake = WakeWordListener(
                config.wake, config.audio, on_wake=self._on_wake_word, on_armed_change=self._on_wake_armed
            )
        # Remote devices allowed to connect (headless only; set by hal_headless.py).
        self.devices: DeviceRegistry | None = None
        self.session: HALSession | None = None
        self._session_task: asyncio.Task | None = None
        self._session_lock = asyncio.Lock()
        self._departure_timer: asyncio.Task | None = None
        self._esp32_last_seen: tuple[str, float] | None = None
        self._camera_viewed_at = float("-inf")
        self.firmware = FirmwareStore(config.server.firmware_dir)
        self.eye_links = EyeLinks()
        self.current_profile: ServiceProfile | None = None
        self._offline_announced_at = float("-inf")
        self._display_name_until = 0.0
        self._display_task: asyncio.Task | None = None
        self.display_serial = DisplaySerialLink(
            self.state, config.server.display_serial_port, on_seen=lambda: self.note_esp32("usb")
        )

    # ---- lifecycle -------------------------------------------------------------

    async def start(self) -> None:
        self.http = aiohttp.ClientSession()
        if self.volume.available:
            target = self.config.audio.startup_volume
            if target is not None:
                self.state.volume = await self.volume.set(target)
                logger.info(f"Startup volume set to {self.state.volume}%")
            else:
                self.state.volume = await self.volume.get()
        if self.presence:
            await self.presence.start()
            self._display_task = asyncio.create_task(self._display_name_loop(), name="hal-display-name")
        if self.wake:
            try:
                await self.wake.start(asyncio.get_running_loop())
            except Exception as exc:
                logger.error(f"Wake word unavailable ({exc}); HAL will greet on arrival instead")
                self.wake = None
        await self.display_serial.start()
        logger.info("HAL application context started")

    async def stop(self) -> None:
        await self.end_conversation("shutdown")
        if self._session_task:
            try:
                await asyncio.wait_for(self._session_task, timeout=20)
            except (asyncio.TimeoutError, asyncio.CancelledError):
                pass
        if self.wake:
            await self.wake.stop()
        await self.display_serial.stop()
        if self._display_task:
            self._display_task.cancel()
            try:
                await self._display_task
            except asyncio.CancelledError:
                pass
            self._display_task = None
        if self.presence:
            await self.presence.stop()
        elif self.camera:
            self.camera.stop()
        if self.http:
            await self.http.close()
        logger.info("HAL application context stopped")

    # ---- conversations -----------------------------------------------------------

    def _deps(self) -> SessionDeps:
        assert self.http is not None, "AppContext.start() not called"
        return SessionDeps(
            config=self.config,
            store=self.store,
            semantic=self.semantic,
            anthropic=self.anthropic,
            http=self.http,
            state=self.state,
            camera=self.camera,
            volume=self.volume,
            identify_person=self._identify_person if self.recognizer else None,
        )

    async def start_conversation(
        self,
        person_name: str,
        *,
        transport: BaseTransport | None = None,
        opening: SessionOpening = "presence",
    ) -> bool:
        """Start a session for ``person_name``; returns False if one is already running.

        ``opening`` selects HAL's first line: a greeting for someone who appeared on
        camera, or an acknowledgement for someone who said the wake phrase.
        """
        async with self._session_lock:
            if self.session is not None and not self.session._done.is_set():
                logger.info(f"Busy with {self.session.person_name}; not starting {person_name}")
                return False
            transport = transport or (self.transport_factory() if self.transport_factory else None)
            if transport is None:
                raise RuntimeError("No transport available for conversation")
            if not await is_online():
                await self._announce_offline(transport)
                return False
            self.current_profile = ServiceProfile.select(self.config)
            self.session = HALSession(
                self._deps(), transport, person_name=person_name, profile=self.current_profile, opening=opening
            )
            if self.presence:
                self.presence.tracker.mark_in_conversation(person_name, True)
            if self.wake:
                self.wake.pause()
            self._session_task = asyncio.create_task(self._run_session(self.session), name=f"hal-session-{person_name}")
            return True

    async def _announce_offline(self, transport: BaseTransport) -> None:
        """No network: say so in the local voice and ask the Wi-Fi setup service for its hotspot."""
        self.state.online = False
        request_setup_hotspot()
        now = time.monotonic()
        if now - self._offline_announced_at < OFFLINE_NOTICE_INTERVAL_SECS:
            logger.info("Still offline; not repeating the notice")
            return
        self._offline_announced_at = now
        logger.warning("No network: not starting a conversation")
        if self.wake:
            self.wake.pause()            # HAL's own voice must not wake HAL
        self.state.set_mode("speaking")
        try:
            await speak_notice(self.config, self.http, transport, FALLBACK_LINES["offline"])
        except Exception as error:  # noqa: BLE001 - the notice is best effort; Piper may be down too
            logger.error(f"Could not speak the offline notice: {error}")
        finally:
            self.state.set_mode("idle")
            if self.wake:
                self.wake.resume()

    async def _run_session(self, session: HALSession) -> None:
        try:
            await session.run()
        finally:
            if self.wake:
                self.wake.resume()
            if self.presence:
                self.presence.tracker.mark_in_conversation(session.person_name, False)
            if self.session is session:
                self.session = None

    async def end_conversation(self, reason: str) -> None:
        if self.session:
            await self.session.end(reason)

    async def say(self, text: str) -> bool:
        if not self.session:
            return False
        await self.session.say(text)
        return True

    async def wait_for_session(self) -> None:
        if self._session_task:
            await self._session_task

    # ---- presence --------------------------------------------------------------------

    def _on_detections(self, detections: list, width: int, height: int) -> None:
        """Point the eye at whoever HAL is talking to, else at the nearest face; note who is here."""
        if detections:
            self.state.face_seen_at = time.monotonic()
        if self.presence:
            # Every frame, not only on arrivals: someone back within the greeting
            # cooldown is present without having "arrived" again.
            self.state.people_present = self.presence.tracker.present()
        self.state.set_gaze(gaze_target(detections, width, height, prefer=self.state.person))

    async def _on_presence(self, event: PresenceEvent) -> None:
        tracker = self.presence.tracker if self.presence else None

        session = self.session
        if session is None:
            # With a wake word, conversations start on the wake phrase, not on
            # mere presence. Without one, greet whoever arrives, if HAL has a voice
            # of its own here (a remote device opens its own conversations).
            if self.wake is None and self.transport_factory is not None:
                for name in event.arrived:
                    if await self.start_conversation(name):
                        break
            return

        if event.arrived or event.departed:
            await session.notify_presence(event.arrived, event.departed)

        # A remote device ends its own conversations, and its camera sees a
        # narrower slice of the room than its microphone hears.
        if self.config.headless:
            return
        partner = session.person_name
        if partner in event.departed and self._departure_timer is None:
            self._departure_timer = asyncio.create_task(self._end_after_departure(session), name="hal-departure")
        elif partner in event.arrived or (tracker and partner in tracker.present()):
            self._cancel_departure_timer()

    async def _end_after_departure(self, session: HALSession) -> None:
        grace = max(self.config.vision.departure_threshold_secs, 5.0)
        try:
            await asyncio.sleep(grace)
            tracker = self.presence.tracker if self.presence else None
            # Never cut HAL off mid-answer, and leave a follow-up window after it.
            while (wait := session.follow_up_remaining(self.config.vision.follow_up_secs)) > 0:
                if tracker and session.person_name in tracker.present():
                    return
                await asyncio.sleep(min(wait, 1.0))
            if tracker and session.person_name in tracker.present():
                return
            logger.info(f"{session.person_name} left the camera view; ending conversation")
            await session.end("person_departed")
        finally:
            self._departure_timer = None

    def _cancel_departure_timer(self) -> None:
        if self._departure_timer:
            self._departure_timer.cancel()
            self._departure_timer = None

    # ---- wake word -------------------------------------------------------------------

    async def _on_wake_word(self) -> None:
        self.state.last_wake_at = time.time()
        if self.session is not None and not self.session._done.is_set():
            return
        name = self.wake_person_name()
        logger.info(f"Wake word -> starting conversation with {name}")
        # React at once: stop listening for the phrase (a repeat while the session
        # spins up would be swallowed anyway) and wake the eye before any network work.
        if self.wake:
            self.wake.pause()
        self.state.set_mode("thinking")
        started = False
        try:
            started = await self.start_conversation(name, opening="wake")
        finally:
            if not started:
                self.state.set_mode("idle")
                if self.wake and (self.session is None or self.session._done.is_set()):
                    self.wake.resume()

    def wake_person_name(self) -> str:
        """Who HAL should assume just asked for it: a face in view, else the default partner."""
        tracker = self.presence.tracker if self.presence else None
        return choose_wake_person(
            known_present=tracker.present_known() if tracker else [],
            present=tracker.present() if tracker else [],
            default_person=self.config.default_person,
        )

    def _on_wake_armed(self, armed: bool) -> None:
        self.state.wake_armed = armed

    # ---- display name hold -----------------------------------------------------------

    async def _display_name_loop(self) -> None:
        """Show a recognised person's name, holding it after they leave."""
        hold = self.config.vision.name_hold_secs
        while True:
            try:
                tracker = self.presence.tracker if self.presence else None
                known = tracker.present_known() if tracker else []
                now = time.time()
                if known:
                    self.state.display_name = known[0]
                    self._display_name_until = now + hold
                elif self.state.display_name and now >= self._display_name_until:
                    self.state.display_name = None
                await asyncio.sleep(1.0)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.exception(f"Display-name loop error: {exc}")
                await asyncio.sleep(1.0)

    # ---- faces ------------------------------------------------------------------------

    async def _identify_person(self, name: str) -> bool:
        return self.register_last_unknown_face(name, since=self._unknown_face_cutoff())

    def _unknown_face_cutoff(self) -> float:
        """How old an unknown face may be and still belong to the person being introduced.

        A session that began with a stranger accepts any face seen since shortly
        before it started. In a session with someone HAL knows, the newcomer must be
        in view now: an older unknown face could be anybody, or a poor view of the
        partner.
        """
        session = self.session
        if session is not None and session.is_unknown and session.record is not None:
            return session.record.started_at.timestamp() - UNKNOWN_FACE_LEAD_SECS
        return time.time() - INTRODUCED_FACE_MAX_AGE_SECS

    def register_last_unknown_face(self, name: str, *, since: float | None = None) -> bool:
        if not (self.presence and self.recognizer):
            return False
        if since is None:
            encoding = self.presence.last_unknown_encoding
        else:
            encoding = self.presence.unknown_encoding_since(since)
        if encoding is None:
            return False
        self.recognizer.register(name, encoding)
        tracker = self.presence.tracker
        if UNKNOWN in tracker.tracked:
            person = tracker.tracked.pop(UNKNOWN)
            person.name = name
            tracker.tracked[name] = person
        self.state.people_present = tracker.present()
        return True

    # ---- people management ---------------------------------------------------------------

    def list_people(self) -> list[dict]:
        """Everyone HAL knows: union of enrolled faces and memory profiles."""
        face_names = set(self.recognizer.known_names()) if self.recognizer else set()
        mem_names = set(self.store.list_known_people())
        tracker = self.presence.tracker if self.presence else None
        present = set(tracker.present()) if tracker else set()
        people: list[dict] = []
        for name in sorted(face_names | mem_names, key=str.lower):
            if name == UNKNOWN:
                continue
            profile = self.store.peek_profile(name) or {}
            people.append(
                {
                    "name": name,
                    "has_face": name in face_names,
                    "has_memory": name in mem_names,
                    "conversation_count": profile.get("conversation_count", 0),
                    "last_seen": profile.get("last_seen"),
                    "present": name in present,
                }
            )
        return people

    async def rename_person(self, old: str, new: str) -> dict:
        """Re-label a person across face, filesystem memory, and semantic memory."""
        old, new = old.strip(), new.strip()
        if not old or not new or old == UNKNOWN or new == UNKNOWN:
            return {"ok": False, "error": "invalid name"}
        if new == old:
            return {"ok": False, "error": "name unchanged"}
        existing = set(self.recognizer.known_names()) if self.recognizer else set()
        existing |= set(self.store.list_known_people())
        if new in existing and slugify(new) != slugify(old):
            return {"ok": False, "error": f"{new} already exists"}
        session = self.session
        if session is not None and session.person_name == old and not session._done.is_set():
            return {"ok": False, "error": f"currently in conversation with {old}; end it first"}
        face = self.recognizer.rename(old, new) if self.recognizer else False
        memory = self.store.rename_person(old, new)
        semantic = await self.semantic.rename(old, new)
        tracker = self.presence.tracker if self.presence else None
        if tracker and old in tracker.tracked:
            person = tracker.tracked.pop(old)
            person.name = new
            tracker.tracked[new] = person
            self.state.people_present = tracker.present()
        if self.state.display_name == old:
            self.state.display_name = new
        removed = face or memory
        if not removed:
            return {"ok": False, "error": f"{old} not found"}
        logger.info(f"Renamed person {old} -> {new} (face={face}, memory={memory}, semantic={semantic})")
        return {"ok": True, "old": old, "new": new, "face": face, "memory": memory, "semantic": semantic}

    async def delete_person(self, name: str) -> dict:
        """Forget a person entirely: face, filesystem memory, and semantic memory."""
        name = name.strip()
        if not name or name == UNKNOWN:
            return {"ok": False, "error": "invalid name"}
        session = self.session
        if session is not None and session.person_name == name and not session._done.is_set():
            return {"ok": False, "error": f"currently in conversation with {name}; end it first"}
        face = self.recognizer.forget(name) if self.recognizer else False
        memory = self.store.delete_person(name)
        semantic = await self.semantic.delete_all(name)
        tracker = self.presence.tracker if self.presence else None
        if tracker:
            tracker.tracked.pop(name, None)
            self.state.people_present = tracker.present()
        if self.state.display_name == name:
            self.state.display_name = None
        removed = face or memory or semantic
        logger.info(f"Deleted person {name} (face={face}, memory={memory}, semantic={semantic})")
        return {"ok": removed, "name": name, "face": face, "memory": memory, "semantic": semantic}

    # ---- status helpers ------------------------------------------------------------------

    def note_esp32(self, remote: str | None) -> None:
        if remote:
            self._esp32_last_seen = (remote, time.time())

    def note_camera_viewed(self) -> None:
        """The dashboard just fetched a frame."""
        self._camera_viewed_at = time.monotonic()

    def camera_info(self) -> dict:
        if self.camera is None:
            return {"type": "none", "live": False}
        info = getattr(self.camera, "info", None)
        return info() if info else {"type": self.config.vision.camera_type, "live": self.camera.latest_frame() is not None}

    def camera_interval_ms(self) -> int:
        """The pace a remote camera should keep right now."""
        from hal.vision.remote_camera import frame_interval_ms

        in_conversation = self.session is not None and not self.session._done.is_set()
        people_present = bool(self.presence and self.presence.tracker.tracked)
        return frame_interval_ms(
            self.config.vision,
            in_conversation=in_conversation,
            people_present=people_present,
            watched=time.monotonic() - self._camera_viewed_at < CAMERA_WATCHED_SECS,
        )

    def esp32_info(self) -> dict:
        if not self._esp32_last_seen:
            return {"connected": False}
        ip, seen = self._esp32_last_seen
        return {"connected": time.time() - seen < 15, "ip": ip, "last_seen_secs_ago": round(time.time() - seen, 1)}

    def service_profile_info(self) -> dict:
        profile = self.current_profile or ServiceProfile.select(self.config)
        return {**profile.as_dict(), "llm": self.config.llm.model, "side_model": self.config.llm.side_model}
