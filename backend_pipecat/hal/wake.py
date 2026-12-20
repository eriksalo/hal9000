"""Local always-on wake-word detection (openWakeWord, ONNX backend).

A lightweight detector runs on the echo-cancelled mic so HAL only spins up the
cloud STT / LLM / TTS session once it hears its wake phrase. Idle costs nothing:
no cloud audio streams while nobody is talking to HAL, and HAL stops answering
conversations that were never addressed to it.

The detector is paused while a conversation is active, so it neither fires on
HAL's own voice nor contends with the pipeline for the microphone.

Cost on the Pi 5: ~5 ms of one core per 80 ms frame with the ONNX runtime.
"""

from __future__ import annotations

import asyncio
import queue
import threading
import time
from collections.abc import Awaitable, Callable
from typing import Any, Protocol

import numpy as np
from loguru import logger

from hal.config import AudioConfig, WakeConfig
from hal.vision.faces import UNKNOWN

SAMPLE_RATE = 16000
FRAME_SAMPLES = 1280  # 80 ms @ 16 kHz: openWakeWord's native chunk size

WakeCallback = Callable[[], Awaitable[None]]


class WakeModel(Protocol):
    """The slice of ``openwakeword.Model`` the listener uses (lets tests fake it)."""

    models: dict[str, Any]

    def predict(self, x: np.ndarray, **kwargs: Any) -> dict[str, float]: ...

    def reset(self) -> None: ...


def choose_wake_person(*, known_present: list[str], present: list[str], default_person: str) -> str:
    """Who HAL should assume said the wake phrase.

    A recognised face in view wins; an unrecognised face means HAL should ask
    who they are (and can link the face to the name); nobody in view falls back
    to the configured default partner.
    """
    if known_present:
        return known_present[0]
    if UNKNOWN in present:
        return UNKNOWN
    return default_person


def load_wake_model(config: WakeConfig) -> WakeModel:
    """Load (downloading if needed) the configured openWakeWord model."""
    from openwakeword import Model
    from openwakeword.utils import download_models

    spec = config.model_path
    is_path = spec.endswith(".onnx") or spec.endswith(".tflite") or "/" in spec or "\\" in spec
    try:
        # Stock names need the wake model + the shared feature models; a custom
        # path still needs the feature models, which download_models([]) fetches.
        download_models(model_names=[] if is_path else [spec])
    except Exception as exc:  # offline with everything already cached is fine
        logger.debug(f"openWakeWord model download skipped: {exc}")
    return Model(
        wakeword_models=[spec],
        inference_framework=config.inference_framework,
        vad_threshold=config.vad_threshold,
    )


class WakeWordListener:
    """Background thread that fires an async callback on wake-word detection.

    The model runs on 16 kHz mono int16 audio read straight from the configured
    input device (the PipeWire echo-cancelled source). Detection is debounced by
    ``trigger_frames`` consecutive over-threshold chunks and rate-limited by
    ``refractory_secs``.
    """

    def __init__(
        self,
        config: WakeConfig,
        audio: AudioConfig,
        *,
        on_wake: WakeCallback,
        on_armed_change: Callable[[bool], None] | None = None,
        model: WakeModel | None = None,
    ):
        self.config = config
        self.audio = audio
        self._on_wake = on_wake
        self._on_armed_change = on_armed_change
        self._model: WakeModel | None = model
        self._key = next(iter(model.models)) if model is not None else ""
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._enabled = threading.Event()  # set == actively listening
        self._pa: Any = None
        self._stream: Any = None
        self._above = 0
        self._last_fire = 0.0
        self.last_score = 0.0
        self._debug_peak = 0.0
        self._debug_fired = False
        # Training mode (scripts/record_wake.py): keep reading and scoring exactly as
        # when live, but never fire, so "Hello, HAL" can be recorded with HAL running.
        self._training_until = 0.0
        self._training_peak = 0.0
        self._hb_last = 0.0
        self._hb_frames = 0
        self._hb_rms = 0.0
        self._hb_score = 0.0
        # Capture is decoupled from inference: a dedicated reader thread does
        # nothing but drain the mic into this queue, so PortAudio never overflows
        # even when face recognition / the pipeline hog the GIL. The consumer
        # (``_run``) pulls frames and scores them, seeing continuous audio.
        self._frames: queue.Queue[bytes] = queue.Queue(maxsize=256)
        self._reader_thread: threading.Thread | None = None
        self._read_gap_peak = 0.0  # worst gap between consecutive reads (ms), per heartbeat

    @property
    def phrase(self) -> str:
        return self._key

    @property
    def armed(self) -> bool:
        return self._enabled.is_set() and not self._stop.is_set()

    # ---- training mode ---------------------------------------------------------

    @property
    def training(self) -> bool:
        return time.monotonic() < self._training_until

    def set_training(self, seconds: float) -> None:
        """Suppress firing for ``seconds`` (0 ends it). It always expires by itself."""
        self._training_until = time.monotonic() + max(0.0, seconds)
        self._training_peak = 0.0
        self._above = 0
        logger.info(f"Wake training mode {'on for ' + format(seconds, '.0f') + 's' if seconds > 0 else 'off'}")

    def take_training_peak(self) -> float:
        """Highest score since the last call: how the live model rated the last take."""
        peak, self._training_peak = self._training_peak, 0.0
        return peak

    # ---- lifecycle -------------------------------------------------------------

    async def start(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop
        if self._model is None:
            self._model = await asyncio.to_thread(load_wake_model, self.config)
            self._key = next(iter(self._model.models))
        logger.info(f"Wake word ready: '{self._key}' (threshold {self.config.threshold})")
        self._stop.clear()
        self._set_enabled(True)
        self._thread = threading.Thread(target=self._run, name="hal-wake", daemon=True)
        self._thread.start()

    async def stop(self) -> None:
        self._stop.set()
        self._enabled.set()  # unblock any wait so the thread can exit
        if self._thread:
            await asyncio.to_thread(self._thread.join, 5.0)
            self._thread = None
        self._set_enabled(False)

    def pause(self) -> None:
        """Stop listening (releases the mic) while a conversation is active."""
        self._set_enabled(False)
        self._drain_queue()

    def resume(self) -> None:
        """Resume listening after a conversation, ignoring any trailing audio."""
        self._above = 0
        self._last_fire = time.monotonic()  # brief refractory so the TTS tail is skipped
        self._drain_queue()  # discard anything captured during the handoff
        if self._model is not None:
            self._model.reset()
        self._set_enabled(True)

    def _drain_queue(self) -> None:
        while True:
            try:
                self._frames.get_nowait()
            except queue.Empty:
                return

    def _set_enabled(self, value: bool) -> None:
        if value:
            self._enabled.set()
        else:
            self._enabled.clear()
        if self._on_armed_change:
            self._on_armed_change(value and not self._stop.is_set())

    # ---- capture ---------------------------------------------------------------

    def _open_stream(self) -> None:
        import pyaudio  # local import: not needed for tests or non-audio hosts

        self._pa = pyaudio.PyAudio()
        self._stream = self._pa.open(
            format=pyaudio.paInt16,
            channels=1,
            rate=SAMPLE_RATE,
            input=True,
            input_device_index=self.audio.input_device_index,
            frames_per_buffer=FRAME_SAMPLES,
        )

    def _close_stream(self) -> None:
        if self._stream is not None:
            try:
                self._stream.stop_stream()
                self._stream.close()
            except Exception:
                pass
            self._stream = None
        if self._pa is not None:
            try:
                self._pa.terminate()
            except Exception:
                pass
            self._pa = None

    def _reader_loop(self) -> None:
        """Dedicated capture thread: do nothing but drain the mic into the queue.

        Keeping inference (``predict``) out of this loop is the whole point: the
        read stays within its 80 ms deadline even while face recognition or the
        pipeline hold the GIL, so PortAudio never overflows and the audio handed
        to the model stays continuous (openWakeWord scores near 0 on gappy audio).
        """
        last_read = 0.0
        while not self._stop.is_set():
            if not self._enabled.is_set():
                self._close_stream()
                last_read = 0.0
                self._enabled.wait(timeout=0.2)
                continue
            if self._stream is None:
                try:
                    self._open_stream()
                except Exception as exc:
                    logger.warning(f"Wake mic open failed ({exc}); retrying")
                    self._close_stream()
                    self._stop.wait(1.0)
                    continue
            try:
                data = self._stream.read(FRAME_SAMPLES, exception_on_overflow=False)
            except Exception as exc:
                logger.warning(f"Wake mic read failed ({exc}); reopening")
                self._close_stream()
                self._stop.wait(0.5)
                continue
            now = time.monotonic()
            if last_read:
                self._read_gap_peak = max(self._read_gap_peak, (now - last_read) * 1000.0)
            last_read = now
            try:
                self._frames.put_nowait(data)
            except queue.Full:
                # Consumer hopelessly behind (should not happen: predict is ~5 ms
                # vs the 80 ms frame). Drop the oldest to bound detection latency.
                try:
                    self._frames.get_nowait()
                except queue.Empty:
                    pass
                self._frames.put_nowait(data)
        self._close_stream()

    def _run(self) -> None:
        self._reader_thread = threading.Thread(target=self._reader_loop, name="hal-wake-read", daemon=True)
        self._reader_thread.start()
        if self._model is not None:
            self._model.reset()
        while not self._stop.is_set():
            try:
                data = self._frames.get(timeout=0.2)
            except queue.Empty:
                continue
            if self._enabled.is_set():
                self.process(np.frombuffer(data, dtype=np.int16))
        self._reader_thread.join(2.0)
        self._reader_thread = None
        logger.info("Wake word listener stopped")

    # ---- detection -------------------------------------------------------------

    def process(self, samples: np.ndarray) -> bool:
        """Feed one 80 ms frame; returns True when the wake phrase fired."""
        if self._model is None:
            return False
        scores = self._model.predict(samples)
        score = float(scores.get(self._key, 0.0))
        self.last_score = score
        if self.config.debug_scores:
            self._heartbeat(samples, score)
            self._debug_watch(score)
        if self.training:
            self._training_peak = max(self._training_peak, score)
            return False
        if score < self.config.threshold:
            self._above = 0
            return False
        self._above += 1
        now = time.monotonic()
        instant = self.config.instant_threshold > 0 and score >= self.config.instant_threshold
        if self._above < self.config.trigger_frames and not instant:
            return False
        if now - self._last_fire < self.config.refractory_secs:
            return False
        self._above = 0
        self._last_fire = now
        self._debug_fired = True
        logger.info(f"Wake word '{self._key}' detected (score {score:.2f})")
        self._model.reset()
        self._fire()
        return True

    def _heartbeat(self, samples: np.ndarray, score: float) -> None:
        """Every 5 s, log that the listener is reading audio (WAKE_DEBUG_SCORES=true).

        ``frames`` > 0 means the capture thread is alive and reading; ``rms_peak``
        near 0 means the mic is delivering silence (deaf); a healthy ``rms_peak``
        with a flat ``score_peak`` when you speak points at the model, not audio.
        This is the probe for the "goes deaf after a conversation" handoff bug.
        """
        rms = float(np.sqrt(np.mean(samples.astype(np.float32) ** 2))) if samples.size else 0.0
        self._hb_frames += 1
        self._hb_rms = max(self._hb_rms, rms)
        self._hb_score = max(self._hb_score, score)
        now = time.monotonic()
        if now - self._hb_last >= 5.0:
            logger.info(
                f"wake heartbeat: frames={self._hb_frames} rms_peak={self._hb_rms:.0f} "
                f"score_peak={self._hb_score:.2f} read_gap_peak={self._read_gap_peak:.0f}ms"
            )
            self._hb_last = now
            self._hb_frames = 0
            self._hb_rms = 0.0
            self._hb_score = 0.0
            self._read_gap_peak = 0.0

    def _debug_watch(self, score: float) -> None:
        """Log the peak score of each near-threshold burst (WAKE_DEBUG_SCORES=true).

        Reports the high-water mark of every utterance that pokes above a low
        floor, even when it never reaches ``threshold`` and so never fires. Lets
        you see how close each "Hello, HAL" came and pick a threshold from real
        numbers instead of guessing.
        """
        floor = 0.1
        if score >= floor:
            self._debug_peak = max(self._debug_peak, score)
        elif self._debug_peak > 0.0:
            if self._debug_fired:
                fired = "FIRED"
            elif self._debug_peak >= self.config.threshold:
                fired = "over threshold but NOT fired: too brief or in refractory"
            else:
                fired = "missed"
            logger.info(f"Wake '{self._key}' peak {self._debug_peak:.2f} ({fired}; threshold {self.config.threshold})")
            self._debug_peak = 0.0
            self._debug_fired = False

    def _fire(self) -> None:
        if self._loop is None:
            return
        try:
            asyncio.run_coroutine_threadsafe(self._on_wake(), self._loop)
        except Exception as exc:
            logger.exception(f"Wake callback scheduling failed: {exc}")
