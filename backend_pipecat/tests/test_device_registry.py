from hal.device.protocol import board_name_of, firmware_version_of, ota_config, ota_pairing
from hal.device.registry import MAX_PENDING, PAIRING_TTL_SECS, DeviceRegistry


def test_unknown_device_gets_a_stable_code_until_approved(tmp_path):
    registry = DeviceRegistry(tmp_path / "devices.json")
    assert not registry.is_approved("AA:BB:CC:00:00:01")
    first = registry.pairing_for("AA:BB:CC:00:00:01", board="amoled", now=100.0)
    again = registry.pairing_for("aa:bb:cc:00:00:01", now=160.0)
    assert first is again and len(first.code) == 6 and first.code.isdigit()
    assert registry.pending(now=160.0) == [{"device_id": "aa:bb:cc:00:00:01", "board": "amoled", "waiting_secs": 60}]

    assert registry.approve_code("not-the-code", now=170.0) is None
    assert registry.approve_code(f" {first.code[:3]} {first.code[3:]} ", now=170.0) == "aa:bb:cc:00:00:01"
    assert registry.is_approved("AA:BB:CC:00:00:01")
    assert registry.pending(now=170.0) == []
    assert registry.pairing_for("aa:bb:cc:00:00:01") is None  # nothing to pair any more


def test_approvals_persist_and_can_be_forgotten(tmp_path):
    path = tmp_path / "memory" / "devices.json"
    registry = DeviceRegistry(path)
    registry.approve_code(registry.pairing_for("aa:bb:cc:00:00:02", board="amoled").code)
    reloaded = DeviceRegistry(path)
    assert [d["device_id"] for d in reloaded.approved()] == ["aa:bb:cc:00:00:02"]
    assert reloaded.approved()[0]["board"] == "amoled"
    assert reloaded.forget("AA:BB:CC:00:00:02")
    assert not reloaded.forget("aa:bb:cc:00:00:02")
    assert not DeviceRegistry(path).is_approved("aa:bb:cc:00:00:02")


def test_pairing_codes_expire(tmp_path):
    registry = DeviceRegistry(tmp_path / "devices.json")
    code = registry.pairing_for("aa:bb:cc:00:00:03", now=0.0).code
    assert registry.approve_code(code, now=PAIRING_TTL_SECS + 1.0) is None
    assert not registry.is_approved("aa:bb:cc:00:00:03")


def test_pending_pairings_are_capped(tmp_path):
    registry = DeviceRegistry(tmp_path / "devices.json")
    codes = {registry.pairing_for(f"aa:bb:cc:00:01:{i:02x}", now=0.0).code for i in range(MAX_PENDING)}
    assert len(codes) == MAX_PENDING  # no two waiting devices share a code
    assert registry.pairing_for("aa:bb:cc:00:02:00", now=1.0) is None
    assert registry.pairing_for("", now=1.0) is None


def test_preapproved_devices_and_corrupt_file(tmp_path):
    path = tmp_path / "devices.json"
    path.write_text("{not json", encoding="utf-8")
    registry = DeviceRegistry(path, preapproved=("AA:BB:CC:00:00:04",))
    assert registry.is_approved("aa:bb:cc:00:00:04")
    assert not registry.is_approved("")
    assert not registry.is_approved(None)


def test_ota_responses():
    common = {"now_ms": 1794448800000, "timezone_offset_mins": -420, "firmware_version": "2.5.4"}
    config = ota_config(websocket_url="wss://hal.example/xiaozhi/v1/", token="tok", **common)
    assert config["websocket"] == {"url": "wss://hal.example/xiaozhi/v1/", "token": "tok"}
    assert config["firmware"] == {"version": "2.5.4", "url": ""}
    assert config["server_time"] == {"timestamp": 1794448800000, "timezone_offset": -420}
    assert "mqtt" not in config and "activation" not in config

    pairing = ota_pairing(code="123456", challenge="c-1", **common)
    assert pairing["activation"] == {"code": "123456", "message": "HAL 9000\n123456", "challenge": "c-1"}
    assert "websocket" not in pairing


def test_ota_request_fields_are_read_defensively():
    assert firmware_version_of({"application": {"version": "2.5.4"}}) == "2.5.4"
    assert firmware_version_of({"application": "x"}) == "0.0.0"
    assert firmware_version_of([]) == "0.0.0"
    assert board_name_of({"board": {"type": "t", "name": "n"}}) == "n"
    assert board_name_of({"board": {"type": "t"}}) == "t"
    assert board_name_of({}) == ""
