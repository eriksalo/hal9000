"""The xiaozhi-esp32 WebSocket protocol, as far as HAL speaks it. Pure logic, no I/O.

A device (the mini) opens one WebSocket per conversation:

    device -> {"type":"hello","version":1,"transport":"websocket","features":{...},
               "audio_params":{"format":"opus","sample_rate":16000,"channels":1,"frame_duration":60}}
    server -> {"type":"hello","transport":"websocket","session_id":"...",
               "audio_params":{"format":"opus","sample_rate":24000,"channels":1,"frame_duration":60}}

Then binary frames carry Opus packets both ways (framing depends on the protocol
version, see :func:`pack_audio`) and JSON text frames carry control messages:

    device -> listen (state start|stop|detect, mode auto|manual|realtime), abort, mcp
    server -> tts (state start|stop|sentence_start), stt, llm (emotion), mcp, hal_eye

The device plays server audio only between ``tts start`` and ``tts stop``.
``hal_eye`` is HAL's own extension (the eye stream from ``hal.display_stream``),
sent only to firmware that announces ``features.hal_eye`` in its hello.

Checked against xiaozhi-esp32 ``main/protocols/websocket_protocol.cc`` and
``docs/websocket.md`` (Dec 2026).
"""

from __future__ import annotations

import hmac
import json
import struct
from dataclasses import dataclass, field
from typing import Any

# Sample rates Opus can encode. The server hello tells the device which one HAL sends.
OPUS_SAMPLE_RATES = (8000, 12000, 16000, 24000, 48000)
DEFAULT_FRAME_MS = 60
DEVICE_SAMPLE_RATE = 16000

_V2_HEADER = struct.Struct(">HHIII")  # version, type, reserved, timestamp ms, payload size
_V3_HEADER = struct.Struct(">BBH")  # type, reserved, payload size
_AUDIO_TYPE = 0


@dataclass(frozen=True)
class DeviceHello:
    """What the device said about itself when it connected."""

    version: int = 1
    sample_rate: int = DEVICE_SAMPLE_RATE
    frame_ms: int = DEFAULT_FRAME_MS
    features: dict[str, Any] = field(default_factory=dict)

    @property
    def hal_eye(self) -> bool:
        """True for HAL's own firmware, which draws the eye from the ``hal_eye`` stream."""
        return bool(self.features.get("hal_eye"))


def token_ok(authorization: str | None, expected: str) -> bool:
    """Does the ``Authorization`` header carry the expected bearer token?

    An empty expected token never matches: an endpoint with no token set is closed.
    """
    if not expected or not authorization:
        return False
    scheme, _, presented = authorization.strip().partition(" ")
    if scheme.lower() != "bearer":
        return False
    return hmac.compare_digest(presented.strip().encode(), expected.encode())


def parse_json(text: str) -> dict[str, Any] | None:
    """A JSON object from a text frame, or ``None`` for anything else."""
    try:
        message = json.loads(text)
    except ValueError:
        return None
    return message if isinstance(message, dict) else None


def parse_hello(text: str, *, header_version: str | None = None) -> DeviceHello | None:
    """The device hello, or ``None`` if this is not a hello HAL can serve."""
    message = parse_json(text)
    if not message or message.get("type") != "hello":
        return None
    if message.get("transport", "websocket") != "websocket":
        return None
    params = message.get("audio_params")
    params = params if isinstance(params, dict) else {}
    if params.get("format", "opus") != "opus":
        return None
    features = message.get("features")
    try:
        version = int(message.get("version") or header_version or 1)
        sample_rate = int(params.get("sample_rate", DEVICE_SAMPLE_RATE))
        frame_ms = int(params.get("frame_duration", DEFAULT_FRAME_MS))
    except (TypeError, ValueError):
        return None
    if version not in (1, 2, 3) or sample_rate not in OPUS_SAMPLE_RATES or not 0 < frame_ms <= 120:
        return None
    return DeviceHello(
        version=version,
        sample_rate=sample_rate,
        frame_ms=frame_ms,
        features=features if isinstance(features, dict) else {},
    )


def server_hello(session_id: str, *, sample_rate: int, frame_ms: int = DEFAULT_FRAME_MS) -> dict[str, Any]:
    """HAL's reply to the device hello; the device waits 10 s for it."""
    return {
        "type": "hello",
        "transport": "websocket",
        "session_id": session_id,
        "audio_params": {"format": "opus", "sample_rate": sample_rate, "channels": 1, "frame_duration": frame_ms},
    }


def output_sample_rate(wanted: int) -> int:
    """``wanted`` if Opus can carry it, else 24 kHz."""
    return wanted if wanted in OPUS_SAMPLE_RATES else 24000


# ---- binary audio framing ------------------------------------------------------


def pack_audio(version: int, payload: bytes, *, timestamp_ms: int = 0) -> bytes:
    """Wrap one Opus packet for the wire in the given protocol version."""
    if version == 2:
        return _V2_HEADER.pack(2, _AUDIO_TYPE, 0, timestamp_ms & 0xFFFFFFFF, len(payload)) + payload
    if version == 3:
        return _V3_HEADER.pack(_AUDIO_TYPE, 0, len(payload)) + payload
    return payload


def unpack_audio(version: int, data: bytes) -> bytes | None:
    """The Opus packet inside a binary frame, or ``None`` if the frame is malformed."""
    if version == 2:
        if len(data) < _V2_HEADER.size:
            return None
        _, kind, _, _, size = _V2_HEADER.unpack_from(data)
        payload = data[_V2_HEADER.size : _V2_HEADER.size + size]
    elif version == 3:
        if len(data) < _V3_HEADER.size:
            return None
        kind, _, size = _V3_HEADER.unpack_from(data)
        payload = data[_V3_HEADER.size : _V3_HEADER.size + size]
    else:
        return data or None
    if kind != _AUDIO_TYPE or len(payload) != size or not payload:
        return None
    return payload


# ---- server -> device messages ----------------------------------------------------


def tts_message(state: str, text: str | None = None) -> dict[str, Any]:
    """``start`` puts the device in its speaking state, ``stop`` returns it to listening."""
    message: dict[str, Any] = {"type": "tts", "state": state}
    if text:
        message["text"] = text
    return message


def stt_message(text: str) -> dict[str, Any]:
    """What HAL heard the person say (shown on stock firmware's chat display)."""
    return {"type": "stt", "text": text}


def emotion_message(emotion: str | None) -> dict[str, Any]:
    return {"type": "llm", "emotion": emotion or "neutral"}


def eye_message(payload: dict[str, Any]) -> dict[str, Any]:
    """One ``hal.display_stream`` message, for HAL firmware only."""
    return {"type": "hal_eye", "payload": payload}


def set_volume_message(level: int, *, request_id: int) -> dict[str, Any]:
    """Call the firmware's own MCP tool for its speaker volume (0-100); the device saves it."""
    return {
        "type": "mcp",
        "payload": {
            "jsonrpc": "2.0",
            "id": request_id,
            "method": "tools/call",
            "params": {"name": "self.audio_speaker.set_volume", "arguments": {"volume": level}},
        },
    }


# ---- OTA (configuration) endpoint --------------------------------------------------
#
# The firmware POSTs here at boot (CONFIG_OTA_URL, or the OTA URL saved from its
# WiFi setup page) and saves what it gets back. See xiaozhi-esp32 docs/ota.md.


def _ota_common(
    *, now_ms: int, timezone_offset_mins: int, firmware_version: str, firmware_url: str = ""
) -> dict[str, Any]:
    return {
        "server_time": {"timestamp": now_ms, "timezone_offset": timezone_offset_mins},
        # The running version and no URL: nothing to update.
        "firmware": {"version": firmware_version, "url": firmware_url},
    }


def ota_config(
    *,
    websocket_url: str,
    token: str,
    now_ms: int,
    timezone_offset_mins: int,
    firmware_version: str,
    firmware_url: str = "",
) -> dict[str, Any]:
    """For an approved device: where to connect, the token to present, and any update.

    With ``firmware_url`` set, ``firmware_version`` is the version found there.
    """
    return {
        "websocket": {"url": websocket_url, "token": token},
        **_ota_common(
            now_ms=now_ms,
            timezone_offset_mins=timezone_offset_mins,
            firmware_version=firmware_version,
            firmware_url=firmware_url,
        ),
    }


def ota_pairing(
    *, code: str, challenge: str, now_ms: int, timezone_offset_mins: int, firmware_version: str
) -> dict[str, Any]:
    """For an unknown device: a pairing code for it to show, and no connection settings."""
    return {
        "activation": {"code": code, "message": f"HAL 9000\n{code}", "challenge": challenge},
        **_ota_common(now_ms=now_ms, timezone_offset_mins=timezone_offset_mins, firmware_version=firmware_version),
    }


def firmware_version_of(body: Any) -> str:
    """The running firmware version from an OTA request body ('0.0.0' if absent)."""
    application = body.get("application") if isinstance(body, dict) else None
    version = application.get("version") if isinstance(application, dict) else None
    return version if isinstance(version, str) and version else "0.0.0"


def board_name_of(body: Any) -> str:
    board = body.get("board") if isinstance(body, dict) else None
    name = board.get("name") or board.get("type") if isinstance(board, dict) else None
    return name if isinstance(name, str) else ""
