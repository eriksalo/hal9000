"""Typed configuration loaded from environment variables / .env.

Every knob HAL needs lives here so the rest of the package never touches
``os.environ`` directly. Call :func:`load_config` once at startup.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Literal

from dotenv import load_dotenv
from loguru import logger

STTProvider = Literal["deepgram_flux", "deepgram", "hailo", "whisper", "moonshine"]
TTSProvider = Literal["cartesia", "elevenlabs", "piper"]
Effort = Literal["low", "medium", "high", "xhigh", "max"]

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent

# Custom "Hello, HAL" wake model (openWakeWord, trained on an RTX 4070; 250k clips).
HELLO_HAL_WAKE_MODEL = str(PROJECT_ROOT / "backend_pipecat" / "wake_models" / "hello_hal.onnx")


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def _env_bool(name: str, default: bool = False) -> bool:
    raw = _env(name)
    if not raw:
        return default
    return raw.lower() in {"1", "true", "yes", "on"}


def _env_int(name: str, default: int) -> int:
    raw = _env(name)
    return int(raw) if raw else default


def _env_float(name: str, default: float) -> float:
    raw = _env(name)
    return float(raw) if raw else default


def _env_path(name: str, default: Path) -> Path:
    raw = _env(name)
    return Path(raw).expanduser() if raw else default


@dataclass(frozen=True)
class LLMConfig:
    api_key: str
    model: str = "claude-opus-5-5"
    effort: Effort = "low"
    side_model: str = "claude-haiku-5-5"
    max_tokens: int = 1024
    enable_prompt_caching: bool = True
    system_prompt_cache_ttl: Literal["5m", "1h"] = "1h"
    enable_web_search: bool = True
    enable_vision: bool = True


@dataclass(frozen=True)
class STTConfig:
    provider: STTProvider = "deepgram_flux"
    fallback_provider: STTProvider = "whisper"
    deepgram_api_key: str = ""
    keyterms: tuple[str, ...] = ("HAL", "Dave", "Discovery")
    whisper_model: str = "base.en"
    hailo_variant: str = "small"
    language: str = "en"


@dataclass(frozen=True)
class TTSConfig:
    provider: TTSProvider = "cartesia"
    fallback_provider: TTSProvider = "piper"
    cartesia_api_key: str = ""
    cartesia_voice_id: str = ""
    cartesia_model: str = "sonic-3"
    elevenlabs_api_key: str = ""
    elevenlabs_voice_id: str = ""
    elevenlabs_model: str = "eleven_flash_v2_5"
    piper_url: str = "http://localhost:5002"
    piper_model_path: Path = PROJECT_ROOT / "hal_9000_model" / "hal.onnx"
    piper_sample_rate: int = 22050
    # Cartesia sonic-3 speed multiplier (0.6-1.5); None leaves the cloned voice's own pace.
    cartesia_speed: float | None = None


@dataclass(frozen=True)
class AudioConfig:
    input_device_index: int | None = None
    output_device_index: int | None = None
    sample_rate: int = 16000
    output_sample_rate: int = 24000
    input_gain: float = 1.0
    input_gate_rms: float = 0.0
    input_target_rms: float = 0.0
    input_max_gain: float = 30.0
    echo_mute: bool = True
    echo_mute_hangover_secs: float = 0.4
    # Output volume (ALSA mixer on the ReSpeaker). Empty card = auto-detect.
    mixer_card: str = ""
    mixer_control: str = "PCM"
    # Volume HAL boots at, so a reboot can't leave it at 100% (which overwhelms
    # the XVF3800 AEC and brings the echo back). AUDIO_STARTUP_VOLUME=off keeps
    # whatever the mixer is already at.
    startup_volume: int | None = 60


@dataclass(frozen=True)
class TurnConfig:
    """Local turn-taking knobs (used when STT does not provide its own EOT)."""

    smart_turn_enabled: bool = True
    smart_turn_cpu_count: int = 2
    smart_turn_stop_secs: float = 2.0
    vad_stop_secs: float = 0.2
    vad_confidence: float = 0.6
    vad_min_volume: float = 0.0
    idle_timeout_secs: float = 90.0
    # Deepgram Flux end-of-turn: higher = HAL waits to be surer you have finished
    # (fewer sentences split in two, a slightly longer, more HAL-like beat before replying).
    flux_eot_threshold: float = 0.8
    flux_eot_timeout_ms: int = 4000
    # After the wake phrase, close quietly if nobody says anything for this long (0 = off).
    wake_no_reply_secs: float = 20.0


@dataclass(frozen=True)
class WakeConfig:
    """Local wake-word detection (openWakeWord) so idle costs nothing."""

    enabled: bool = True
    model_path: str = HELLO_HAL_WAKE_MODEL  # stock openWakeWord name, or a path to a custom .onnx
    threshold: float = 0.5
    trigger_frames: int = 1
    # A single frame scoring this high fires at once, even when trigger_frames > 1
    # (a crisp "Hello, HAL" often peaks for just one 80 ms frame). 0 disables.
    instant_threshold: float = 0.8
    refractory_secs: float = 3.0
    inference_framework: str = "onnx"
    vad_threshold: float = 0.0
    debug_scores: bool = False  # log each utterance's peak score for threshold tuning


@dataclass(frozen=True)
class MemoryConfig:
    base_dir: Path = PROJECT_ROOT / "memory"
    semantic_enabled: bool = True
    qdrant_path: Path = PROJECT_ROOT / "memory" / "qdrant"
    embedder_model: str = "sentence-transformers/all-MiniLM-L6-v2"
    recall_limit: int = 5


@dataclass(frozen=True)
class VisionConfig:
    enabled: bool = True
    # "remote": frames are posted to the device port by another board (the mini's camera).
    camera_type: Literal["picamera2", "opencv", "remote"] = "picamera2"
    camera_index: int = 0
    width: int = 1280
    height: int = 720
    fps: int = 15
    rotate_180: bool = False
    face_database: Path = PROJECT_ROOT / "face_database.json"
    face_tolerance: float = 0.6
    presence_threshold_secs: float = 3.0
    departure_threshold_secs: float = 5.0
    # After HAL replies, keep listening this long for a follow-up even if the
    # camera has lost the person (they often look away during long answers).
    follow_up_secs: float = 8.0
    greeting_cooldown_secs: float = 300.0
    detection_interval_secs: float = 0.2
    name_hold_secs: float = 120.0  # hold a recognized name under the eye for 2 min
    # Remote camera only: a frame older than this is no evidence anyone is there, and
    # the pace the camera is told to keep with the room empty / with someone in view.
    remote_stale_secs: float = 5.0
    remote_idle_interval_ms: int = 1000
    remote_active_interval_ms: int = 300


@dataclass(frozen=True)
class HailoConfig:
    enabled: bool = False
    ollama_url: str = "http://localhost:8000"
    offline_model: str = "qwen3:1.7b"
    vlm_enabled: bool = False


@dataclass(frozen=True)
class ServerConfig:
    status_port: int = 5000
    webrtc_port: int = 7860
    host: str = "0.0.0.0"
    # USB serial link to the eye display: "auto" (find it), "off", or a device path.
    display_serial_port: str = "auto"
    # Headless only: where remote devices (the mini) connect, on its own port so a
    # public tunnel never reaches the dashboard. No token = endpoint not served.
    device_port: int = 8090
    device_token: str = ""
    # Device ids (MACs) approved without pairing; normally empty, devices pair by code.
    device_ids: tuple[str, ...] = ()
    # The ws(s):// URL devices are told to connect to. Empty = derive it from the
    # address the device reached the OTA endpoint on (right for LAN and for a tunnel).
    device_public_url: str = ""


@dataclass(frozen=True)
class HALConfig:
    llm: LLMConfig
    stt: STTConfig = field(default_factory=STTConfig)
    tts: TTSConfig = field(default_factory=TTSConfig)
    audio: AudioConfig = field(default_factory=AudioConfig)
    turn: TurnConfig = field(default_factory=TurnConfig)
    memory: MemoryConfig = field(default_factory=MemoryConfig)
    vision: VisionConfig = field(default_factory=VisionConfig)
    hailo: HailoConfig = field(default_factory=HailoConfig)
    server: ServerConfig = field(default_factory=ServerConfig)
    wake: WakeConfig = field(default_factory=WakeConfig)
    default_person: str = "Dave"
    timezone: str = "America/Denver"
    log_level: str = "INFO"
    # Directory of HAL film clips (*.wav) HAL can play via the play_hal_clip tool,
    # e.g. 'sorrydave' for "open the pod bay doors". Gitignored; deployed to the Pi.
    clips_dir: Path = PROJECT_ROOT / "assets" / "clips"
    # True when this host has no HAL hardware of its own (a container serving a
    # remote device such as the mini). Set by HAL_HEADLESS; see apply_headless.
    headless: bool = False

    def validate(self) -> list[str]:
        """Return human-readable problems; empty list means the config is usable."""
        problems: list[str] = []
        if not self.llm.api_key:
            problems.append("ANTHROPIC_API_KEY is not set")
        if self.stt.provider in {"deepgram_flux", "deepgram"} and not self.stt.deepgram_api_key:
            problems.append(f"STT_PROVIDER={self.stt.provider} requires DEEPGRAM_API_KEY")
        if self.tts.provider == "cartesia" and not (self.tts.cartesia_api_key and self.tts.cartesia_voice_id):
            problems.append("TTS_PROVIDER=cartesia requires CARTESIA_API_KEY and CARTESIA_VOICE_ID")
        if self.tts.provider == "elevenlabs" and not (self.tts.elevenlabs_api_key and self.tts.elevenlabs_voice_id):
            problems.append("TTS_PROVIDER=elevenlabs requires ELEVENLABS_API_KEY and ELEVENLABS_VOICE_ID")
        return problems


def apply_headless(config: HALConfig) -> HALConfig:
    """Switch off everything that needs hardware attached to this host.

    Headless HAL runs in a container and talks to a remote device that owns the
    microphone, speaker and screen. So: no local camera, no local-mic wake listener,
    no Hailo, no ALSA mixer, no USB display link. Echo-mute goes too, because the
    remote device cancels its own echo and muting would kill barge-in. These win
    over whatever a copied Pi ``.env`` says.

    Vision survives only with ``CAMERA_TYPE=remote``: a camera board that posts its
    frames to the device port needs nothing attached to this host.
    """
    remote_vision = config.vision.enabled and config.vision.camera_type == "remote"
    return replace(
        config,
        headless=True,
        vision=replace(config.vision, enabled=remote_vision),
        wake=replace(config.wake, enabled=False),
        hailo=replace(config.hailo, enabled=False, vlm_enabled=False),
        audio=replace(
            config.audio,
            input_device_index=None,
            output_device_index=None,
            echo_mute=False,
            startup_volume=None,
        ),
        server=replace(config.server, display_serial_port="off"),
    )


def _optional_int(name: str) -> int | None:
    raw = _env(name)
    return int(raw) if raw else None


def _optional_float(name: str) -> float | None:
    raw = _env(name)
    return float(raw) if raw else None


def _startup_volume() -> int | None:
    """AUDIO_STARTUP_VOLUME: a 0-100 level, or off/none/-1 to leave the mixer alone."""
    raw = _env("AUDIO_STARTUP_VOLUME")
    if raw.lower() in {"off", "none", "-1"}:
        return None
    return int(raw) if raw else 60


def load_config(dotenv_path: Path | None = None) -> HALConfig:
    """Build a :class:`HALConfig` from the environment (loading ``.env`` first)."""
    load_dotenv(dotenv_path)

    config = HALConfig(
        llm=LLMConfig(
            api_key=_env("ANTHROPIC_API_KEY"),
            model=_env("LLM_MODEL", "claude-opus-5-5"),
            effort=_env("LLM_EFFORT", "low"),  # type: ignore[arg-type]
            side_model=_env("LLM_SIDE_MODEL", "claude-haiku-5-5"),
            max_tokens=_env_int("LLM_MAX_TOKENS", 1024),
            enable_prompt_caching=_env_bool("LLM_PROMPT_CACHING", True),
            system_prompt_cache_ttl=_env("LLM_CACHE_TTL", "1h"),  # type: ignore[arg-type]
            enable_web_search=_env_bool("LLM_WEB_SEARCH", True),
            enable_vision=_env_bool("LLM_VISION", True),
        ),
        stt=STTConfig(
            provider=_env("STT_PROVIDER", "deepgram_flux"),  # type: ignore[arg-type]
            fallback_provider=_env("STT_FALLBACK_PROVIDER", "whisper"),  # type: ignore[arg-type]
            deepgram_api_key=_env("DEEPGRAM_API_KEY"),
            keyterms=tuple(k.strip() for k in _env("STT_KEYTERMS", "HAL,Dave,Discovery").split(",") if k.strip()),
            whisper_model=_env("WHISPER_MODEL", "base.en"),
            hailo_variant=_env("HAILO_WHISPER_VARIANT", "small"),
            language=_env("STT_LANGUAGE", "en"),
        ),
        tts=TTSConfig(
            provider=_env("TTS_PROVIDER", "cartesia"),  # type: ignore[arg-type]
            fallback_provider=_env("TTS_FALLBACK_PROVIDER", "piper"),  # type: ignore[arg-type]
            cartesia_api_key=_env("CARTESIA_API_KEY"),
            cartesia_voice_id=_env("CARTESIA_VOICE_ID"),
            cartesia_model=_env("CARTESIA_MODEL", "sonic-3"),
            elevenlabs_api_key=_env("ELEVENLABS_API_KEY"),
            elevenlabs_voice_id=_env("ELEVENLABS_VOICE_ID"),
            elevenlabs_model=_env("ELEVENLABS_MODEL", "eleven_flash_v2_5"),
            piper_url=_env("PIPER_URL", "http://localhost:5002"),
            piper_model_path=_env_path("PIPER_MODEL_PATH", PROJECT_ROOT / "hal_9000_model" / "hal.onnx"),
            piper_sample_rate=_env_int("PIPER_SAMPLE_RATE", 22050),
            cartesia_speed=_optional_float("CARTESIA_SPEED"),
        ),
        audio=AudioConfig(
            input_device_index=_optional_int("AUDIO_INPUT_DEVICE_INDEX"),
            output_device_index=_optional_int("AUDIO_OUTPUT_DEVICE_INDEX"),
            sample_rate=_env_int("AUDIO_IN_SAMPLE_RATE", 16000),
            output_sample_rate=_env_int("AUDIO_OUT_SAMPLE_RATE", 24000),
            input_gain=_env_float("AUDIO_INPUT_GAIN", 1.0),
            input_gate_rms=_env_float("AUDIO_INPUT_GATE_RMS", 0.0),
            input_target_rms=_env_float("AUDIO_INPUT_TARGET_RMS", 0.0),
            input_max_gain=_env_float("AUDIO_INPUT_MAX_GAIN", 30.0),
            echo_mute=_env_bool("ECHO_MUTE", True),
            echo_mute_hangover_secs=_env_float("ECHO_MUTE_HANGOVER_SECS", 0.4),
            mixer_card=_env("AUDIO_MIXER_CARD", ""),
            mixer_control=_env("AUDIO_MIXER_CONTROL", "PCM"),
            startup_volume=_startup_volume(),
        ),
        turn=TurnConfig(
            smart_turn_enabled=_env_bool("SMART_TURN_ENABLED", True),
            smart_turn_cpu_count=_env_int("SMART_TURN_CPU_COUNT", 2),
            smart_turn_stop_secs=_env_float("SMART_TURN_STOP_SECS", 2.0),
            vad_stop_secs=_env_float("VAD_STOP_SECS", 0.2),
            vad_confidence=_env_float("VAD_CONFIDENCE", 0.6),
            vad_min_volume=_env_float("VAD_MIN_VOLUME", 0.0),
            idle_timeout_secs=_env_float("IDLE_TIMEOUT_SECS", 90.0),
            flux_eot_threshold=_env_float("FLUX_EOT_THRESHOLD", 0.8),
            flux_eot_timeout_ms=_env_int("FLUX_EOT_TIMEOUT_MS", 4000),
            wake_no_reply_secs=_env_float("WAKE_NO_REPLY_SECS", 20.0),
        ),
        memory=MemoryConfig(
            base_dir=_env_path("MEMORY_DIR", PROJECT_ROOT / "memory"),
            semantic_enabled=_env_bool("MEMORY_SEMANTIC_ENABLED", True),
            qdrant_path=_env_path("QDRANT_PATH", PROJECT_ROOT / "memory" / "qdrant"),
            embedder_model=_env("MEMORY_EMBEDDER_MODEL", "sentence-transformers/all-MiniLM-L6-v2"),
            recall_limit=_env_int("MEMORY_RECALL_LIMIT", 5),
        ),
        vision=VisionConfig(
            enabled=_env_bool("VISION_ENABLED", True),
            camera_type=_env("CAMERA_TYPE", "picamera2"),  # type: ignore[arg-type]
            camera_index=_env_int("CAMERA_INDEX", 0),
            width=_env_int("CAMERA_WIDTH", 1280),
            height=_env_int("CAMERA_HEIGHT", 720),
            fps=_env_int("CAMERA_FPS", 15),
            rotate_180=_env_bool("CAMERA_ROTATE_180", False),
            face_database=_env_path("FACE_DATABASE", PROJECT_ROOT / "face_database.json"),
            face_tolerance=_env_float("FACE_TOLERANCE", 0.6),
            presence_threshold_secs=_env_float("PRESENCE_THRESHOLD_SECS", 3.0),
            departure_threshold_secs=_env_float("DEPARTURE_THRESHOLD_SECS", 5.0),
            follow_up_secs=_env_float("FOLLOW_UP_SECS", 8.0),
            greeting_cooldown_secs=_env_float("GREETING_COOLDOWN_SECS", 300.0),
            detection_interval_secs=_env_float("DETECTION_INTERVAL_SECS", 0.2),
            name_hold_secs=_env_float("NAME_HOLD_SECS", 120.0),
            remote_stale_secs=_env_float("CAMERA_STALE_SECS", 5.0),
            remote_idle_interval_ms=_env_int("CAMERA_IDLE_INTERVAL_MS", 1000),
            remote_active_interval_ms=_env_int("CAMERA_ACTIVE_INTERVAL_MS", 300),
        ),
        hailo=HailoConfig(
            enabled=_env_bool("HAILO_ENABLED", False),
            ollama_url=_env("HAILO_OLLAMA_URL", "http://localhost:8000"),
            offline_model=_env("HAILO_OFFLINE_MODEL", "qwen3:1.7b"),
            vlm_enabled=_env_bool("HAILO_VLM_ENABLED", False),
        ),
        server=ServerConfig(
            status_port=_env_int("STATUS_PORT", 5000),
            webrtc_port=_env_int("WEBRTC_PORT", 7860),
            host=_env("SERVER_HOST", "0.0.0.0"),
            display_serial_port=_env("DISPLAY_SERIAL_PORT", "auto"),
            device_port=_env_int("DEVICE_PORT", 8090),
            device_token=_env("DEVICE_TOKEN"),
            device_ids=tuple(d.strip() for d in _env("DEVICE_IDS").split(",") if d.strip()),
            device_public_url=_env("DEVICE_PUBLIC_URL"),
        ),
        wake=WakeConfig(
            enabled=_env_bool("WAKE_ENABLED", True),
            model_path=_env("WAKE_MODEL", HELLO_HAL_WAKE_MODEL),
            threshold=_env_float("WAKE_THRESHOLD", 0.5),
            trigger_frames=_env_int("WAKE_TRIGGER_FRAMES", 1),
            instant_threshold=_env_float("WAKE_INSTANT_THRESHOLD", 0.8),
            refractory_secs=_env_float("WAKE_REFRACTORY_SECS", 3.0),
            inference_framework=_env("WAKE_FRAMEWORK", "onnx"),
            vad_threshold=_env_float("WAKE_VAD_THRESHOLD", 0.0),
            debug_scores=_env_bool("WAKE_DEBUG_SCORES", False),
        ),
        default_person=_env("PERSON_NAME", "Dave"),
        timezone=_env("TIMEZONE", "America/Denver"),
        log_level=_env("LOG_LEVEL", "INFO"),
        clips_dir=_env_path("CLIPS_DIR", PROJECT_ROOT / "assets" / "clips"),
    )

    if _env_bool("HAL_HEADLESS"):
        config = apply_headless(config)

    for problem in config.validate():
        logger.warning(f"Config: {problem}")
    return config
