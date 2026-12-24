"""Which devices may talk to HAL, and pairing new ones.

A device identifies itself by its ``Device-Id`` (its MAC). An unknown device is
given a six-digit pairing code, which its firmware shows on screen and speaks;
typing that code into HAL's LAN dashboard approves the device. Only approved
devices are handed the WebSocket URL and token.

Approved devices persist in a JSON file; pending pairings live in memory only.
"""

from __future__ import annotations

import json
import secrets
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

from loguru import logger

PAIRING_TTL_SECS = 15 * 60
MAX_PENDING = 20


def normalize_device_id(device_id: str | None) -> str:
    return (device_id or "").strip().lower()


@dataclass
class Pairing:
    device_id: str
    code: str
    challenge: str
    created_at: float
    board: str = ""


class DeviceRegistry:
    def __init__(self, path: Path, *, preapproved: tuple[str, ...] = ()):
        self._path = path
        self._approved: dict[str, dict] = {}
        self._pending: dict[str, Pairing] = {}
        # Live state for the dashboard; not saved.
        self._last_seen: dict[str, float] = {}
        self._online: dict[str, bool] = {}
        self._talking: set[str] = set()
        self._load()
        for device_id in preapproved:
            self._approved.setdefault(normalize_device_id(device_id), {"approved_at": None, "board": ""})

    # ---- persistence -----------------------------------------------------------

    def _load(self) -> None:
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return
        except (OSError, ValueError) as exc:
            logger.error(f"Device registry {self._path} is unreadable ({exc}); starting with no devices")
            return
        devices = data.get("devices") if isinstance(data, dict) else None
        if isinstance(devices, dict):
            self._approved = {normalize_device_id(k): v for k, v in devices.items() if isinstance(v, dict)}

    def _save(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"devices": self._approved}, indent=2), encoding="utf-8")
        tmp.replace(self._path)

    # ---- queries -----------------------------------------------------------------

    def is_approved(self, device_id: str | None) -> bool:
        return normalize_device_id(device_id) in self._approved

    def approved(self) -> list[dict]:
        return [
            {
                "device_id": device_id,
                **info,
                "online": device_id in self._talking or self._online.get(device_id),
                "in_conversation": device_id in self._talking,
                "last_seen": self._last_seen.get(device_id),
            }
            for device_id, info in sorted(self._approved.items())
        ]

    # ---- live state ----------------------------------------------------------------

    def note_seen(self, device_id: str | None, *, ip: str | None = None, firmware: str | None = None) -> None:
        """An approved device just contacted HAL. Its address and firmware are remembered."""
        device_id = normalize_device_id(device_id)
        info = self._approved.get(device_id)
        if info is None:
            return
        self._last_seen[device_id] = time.time()
        self._online[device_id] = True
        changes = {k: v for k, v in (("ip", ip), ("firmware", firmware)) if v and info.get(k) != v}
        if changes:
            info.update(changes)
            self._save()

    def set_online(self, device_id: str, online: bool) -> None:
        self._online[normalize_device_id(device_id)] = online

    def set_talking(self, device_id: str, talking: bool) -> None:
        device_id = normalize_device_id(device_id)
        if talking:
            self._talking.add(device_id)
        else:
            self._talking.discard(device_id)

    def pending(self, now: float | None = None) -> list[dict]:
        """Devices waiting to be paired. Codes are not included: read them off the device."""
        self._expire(now)
        current = time.time() if now is None else now
        return [
            {"device_id": p.device_id, "board": p.board, "waiting_secs": round(current - p.created_at)}
            for p in self._pending.values()
        ]

    # ---- pairing -----------------------------------------------------------------

    def _expire(self, now: float | None = None) -> None:
        current = time.time() if now is None else now
        for device_id in [d for d, p in self._pending.items() if current - p.created_at > PAIRING_TTL_SECS]:
            del self._pending[device_id]

    def pairing_for(self, device_id: str | None, *, board: str = "", now: float | None = None) -> Pairing | None:
        """The pairing offer for an unapproved device, or ``None`` if none can be made."""
        device_id = normalize_device_id(device_id)
        if not device_id or device_id in self._approved:
            return None
        self._expire(now)
        pairing = self._pending.get(device_id)
        if pairing is None:
            if len(self._pending) >= MAX_PENDING:
                logger.warning("Too many devices waiting to pair; ignoring a new one")
                return None
            in_use = {p.code for p in self._pending.values()}
            code = f"{secrets.randbelow(1_000_000):06d}"
            while code in in_use:
                code = f"{secrets.randbelow(1_000_000):06d}"
            pairing = Pairing(
                device_id=device_id,
                code=code,
                challenge=str(uuid.uuid4()),
                created_at=time.time() if now is None else now,
                board=board,
            )
            self._pending[device_id] = pairing
            logger.info(f"Device {device_id} ({board or 'unknown board'}) is asking to pair; code shown on the device")
        return pairing

    def approve_code(self, code: str, *, now: float | None = None) -> str | None:
        """Approve the device showing ``code``; returns its id, or ``None`` for a wrong code."""
        self._expire(now)
        wanted = "".join(ch for ch in code if ch.isdigit())
        for device_id, pairing in self._pending.items():
            if secrets.compare_digest(pairing.code, wanted):
                del self._pending[device_id]
                self._approved[device_id] = {
                    "approved_at": round(time.time() if now is None else now),
                    "board": pairing.board,
                }
                self._save()
                logger.info(f"Device {device_id} approved")
                return device_id
        return None

    def forget(self, device_id: str) -> bool:
        device_id = normalize_device_id(device_id)
        removed = self._approved.pop(device_id, None) is not None
        self._pending.pop(device_id, None)
        if removed:
            self._save()
            logger.info(f"Device {device_id} forgotten")
        return removed
