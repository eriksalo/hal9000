import json

from hal.device.protocol import (
    DeviceHello,
    emotion_message,
    eye_message,
    output_sample_rate,
    pack_audio,
    parse_hello,
    server_hello,
    token_ok,
    tts_message,
    unpack_audio,
)

HELLO = {
    "type": "hello",
    "version": 1,
    "features": {"mcp": True, "aec": False},
    "transport": "websocket",
    "audio_params": {"format": "opus", "sample_rate": 16000, "channels": 1, "frame_duration": 60},
}


def test_token_must_match_and_be_configured():
    assert token_ok("Bearer s3cret", "s3cret")
    assert token_ok("bearer   s3cret ", "s3cret")
    assert not token_ok("Bearer wrong", "s3cret")
    assert not token_ok("s3cret", "s3cret")
    assert not token_ok(None, "s3cret")
    assert not token_ok("Bearer ", "")
    assert not token_ok("Bearer anything", "")


def test_parse_hello():
    hello = parse_hello(json.dumps(HELLO))
    assert hello == DeviceHello(version=1, sample_rate=16000, frame_ms=60, features=HELLO["features"])
    assert not hello.hal_eye
    assert parse_hello(json.dumps({**HELLO, "features": {"hal_eye": True}})).hal_eye


def test_parse_hello_version_falls_back_to_header():
    message = {k: v for k, v in HELLO.items() if k != "version"}
    assert parse_hello(json.dumps(message), header_version="3").version == 3
    assert parse_hello(json.dumps(message)).version == 1


def test_parse_hello_rejects_what_hal_cannot_serve():
    assert parse_hello("not json") is None
    assert parse_hello("[1, 2]") is None
    assert parse_hello(json.dumps({**HELLO, "type": "listen"})) is None
    assert parse_hello(json.dumps({**HELLO, "transport": "udp"})) is None
    assert parse_hello(json.dumps({**HELLO, "version": 9})) is None
    assert parse_hello(json.dumps({**HELLO, "audio_params": {"format": "pcm"}})) is None
    assert parse_hello(json.dumps({**HELLO, "audio_params": {"sample_rate": 44100}})) is None


def test_server_hello_shape():
    hello = server_hello("abc", sample_rate=24000)
    assert hello["type"] == "hello" and hello["transport"] == "websocket" and hello["session_id"] == "abc"
    assert hello["audio_params"] == {"format": "opus", "sample_rate": 24000, "channels": 1, "frame_duration": 60}


def test_output_sample_rate_must_be_an_opus_rate():
    assert output_sample_rate(16000) == 16000
    assert output_sample_rate(22050) == 24000


def test_audio_framing_round_trips_in_every_version():
    packet = b"\x01\x02\x03opus"
    for version in (1, 2, 3):
        assert unpack_audio(version, pack_audio(version, packet, timestamp_ms=1234)) == packet
    assert pack_audio(1, packet) == packet
    assert len(pack_audio(2, packet)) == 16 + len(packet)
    assert pack_audio(3, packet)[:4] == b"\x00\x00\x00\x07"


def test_unpack_audio_rejects_malformed_frames():
    assert unpack_audio(1, b"") is None
    assert unpack_audio(2, b"\x00" * 8) is None
    assert unpack_audio(3, b"\x00\x00\x00\x09short") is None  # declared size longer than payload
    assert unpack_audio(3, b"\x01\x00\x00\x02ab") is None  # not an audio frame


def test_server_messages():
    assert tts_message("start") == {"type": "tts", "state": "start"}
    assert tts_message("sentence_start", "Hello, Dave.") == {"type": "tts", "state": "sentence_start", "text": "Hello, Dave."}
    assert emotion_message(None) == {"type": "llm", "emotion": "neutral"}
    assert emotion_message("ominous") == {"type": "llm", "emotion": "ominous"}
    assert eye_message({"v": 0.4, "m": 0.0}) == {"type": "hal_eye", "payload": {"v": 0.4, "m": 0.0}}
