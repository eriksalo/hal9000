"""Firmware images offered to devices, device reachability, and camera faults."""

import asyncio
import struct

import pytest

from hal.device.firmware import MAX_OFFERS, FirmwareStore, image_version, is_newer
from hal.device.reachability import is_reachable
from hal.device.registry import DeviceRegistry

DEVICE = "aa:bb:cc:dd:ee:01"


def app_image(version: str) -> bytes:
    head = bytearray(256)
    head[0] = 0xE9
    struct.pack_into("<I", head, 32, 0xABCD5432)
    head[48 : 48 + len(version)] = version.encode()
    return bytes(head)


def test_version_is_read_from_the_image(tmp_path):
    image = tmp_path / "hal-mini.bin"
    image.write_bytes(app_image("2.6.1"))
    assert image_version(image) == "2.6.1"
    image.write_bytes(b"\xe9" + b"\0" * 200)
    assert image_version(image) is None
    assert image_version(tmp_path / "missing.bin") is None


@pytest.mark.parametrize(
    ("candidate", "running", "newer"),
    [("2.6.1", "2.6.0", True), ("2.10.0", "2.9.9", True), ("2.6.0", "2.6.0", False), ("2.5.9", "2.6.0", False), ("dev", "2.6.0", False)],
)
def test_only_newer_versions_count(candidate, running, newer):
    assert is_newer(candidate, running) is newer


def test_offer_is_for_the_matching_board_and_gives_up(tmp_path):
    (tmp_path / "hal-mini.bin").write_bytes(app_image("2.6.1"))
    store = FirmwareStore(tmp_path)
    assert store.offer(DEVICE, board="other", running="2.6.0") is None
    assert store.offer(DEVICE, board="../hal-mini", running="2.6.0") is None
    assert store.offer(DEVICE, board="hal-mini", running="2.6.1") is None
    offers = [store.offer(DEVICE, board="hal-mini", running="2.6.0") for _ in range(MAX_OFFERS + 1)]
    assert offers == ["2.6.1"] * MAX_OFFERS + [None]
    assert FirmwareStore(None).offer(DEVICE, board="hal-mini", running="2.6.0") is None


def test_a_refused_connection_means_the_host_is_up():
    async def probe() -> tuple[bool, bool]:
        server = await asyncio.start_server(lambda r, w: w.close(), "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        listening = await is_reachable("127.0.0.1", port=port)
        server.close()
        await server.wait_closed()
        return listening, await is_reachable("127.0.0.1", port=port)

    assert asyncio.run(probe()) == (True, True)


def test_registry_reports_live_state(tmp_path):
    path = tmp_path / "devices.json"
    devices = DeviceRegistry(path, preapproved=(DEVICE,))
    assert devices.approved()[0]["online"] is None
    devices.note_seen(DEVICE.upper(), ip="192.0.2.7", firmware="2.6.0")
    devices.note_seen("aa:bb:cc:dd:ee:99", ip="192.0.2.8")
    (device,) = devices.approved()
    assert device["online"] is True and device["ip"] == "192.0.2.7" and device["firmware"] == "2.6.0"
    devices.set_online(DEVICE, False)
    assert devices.approved()[0]["online"] is False
    devices.set_talking(DEVICE, True)
    assert devices.approved()[0]["online"] is True and devices.approved()[0]["in_conversation"] is True
    (reloaded,) = DeviceRegistry(path).approved()
    assert reloaded["ip"] == "192.0.2.7" and reloaded["online"] is None
