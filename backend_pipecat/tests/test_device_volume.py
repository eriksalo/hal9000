"""The remembered volume of a remote device."""

import asyncio

from hal.device.volume import DEFAULT_LEVEL, DeviceVolume


class Wire:
    def __init__(self):
        self.levels = []

    async def send(self, message):
        payload = message["payload"]
        assert message["type"] == "mcp" and payload["jsonrpc"] == "2.0" and payload["method"] == "tools/call"
        assert isinstance(payload["id"], int)  # the firmware ignores calls without an id
        assert payload["params"]["name"] == "self.audio_speaker.set_volume"
        self.levels.append(payload["params"]["arguments"]["volume"])
        return True


def test_level_is_sent_at_the_start_of_a_conversation_and_when_changed(tmp_path):
    async def scenario():
        wire, volume = Wire(), DeviceVolume(tmp_path / "v.json")
        await volume.attach(wire.send)
        assert await volume.set(150) == 100
        assert await volume.adjust(-30) == 70
        volume.detach()
        assert await volume.set(40) == 40  # nobody to tell; kept for the next conversation
        assert wire.levels == [DEFAULT_LEVEL, 100, 70]
        await volume.attach(wire.send)
        assert wire.levels[-1] == 40

    asyncio.run(scenario())


def test_level_survives_a_restart_and_a_damaged_file(tmp_path):
    path = tmp_path / "v.json"
    asyncio.run(DeviceVolume(path).set(55))
    assert asyncio.run(DeviceVolume(path).get()) == 55
    path.write_text("nonsense")
    assert asyncio.run(DeviceVolume(path).get()) == DEFAULT_LEVEL
