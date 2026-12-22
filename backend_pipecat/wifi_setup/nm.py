"""NetworkManager (nmcli), iw and nft, wrapped for the setup service.

Every command goes through one injectable runner, so the tests never touch a
radio, and --dry-run logs the commands that would change something instead of
running them.
"""

from __future__ import annotations

import logging
import subprocess
from dataclasses import dataclass
from typing import Callable, Sequence

from . import BRAIN_AP_ADDRESS, BRAIN_AP_SSID

log = logging.getLogger(__name__)

AP_PROFILE = "hal-setup-ap"
HANDOFF_PROFILE = "hal-eye-handoff"
PINNED_DNS = "1.1.1.1,8.8.8.8"      # the venue's own resolver has silenced HAL before
NEW_PROFILE_PRIORITY = 10
NFT_TABLE = "hal_wifi_setup"
CAPTIVE_DNS_CONF = "/etc/NetworkManager/dnsmasq-shared.d/hal-wifi-setup.conf"
_SECRET_FLAGS = ("wifi-sec.psk",)


@dataclass(frozen=True)
class CommandResult:
    returncode: int
    stdout: str = ""
    stderr: str = ""

    @property
    def ok(self) -> bool:
        return self.returncode == 0


Runner = Callable[[Sequence[str], float], CommandResult]


def run_command(argv: Sequence[str], timeout: float) -> CommandResult:
    try:
        done = subprocess.run(list(argv), capture_output=True, text=True, timeout=timeout, check=False)
    except FileNotFoundError:
        return CommandResult(127, "", f"{argv[0]}: not installed")
    except subprocess.TimeoutExpired:
        return CommandResult(124, "", f"{argv[0]}: timed out after {timeout:.0f}s")
    return CommandResult(done.returncode, done.stdout, done.stderr)


def redact(argv: Sequence[str]) -> list[str]:
    """argv safe to log: the value after a secret flag is hidden."""
    out: list[str] = []
    hide = False
    for arg in argv:
        out.append("********" if hide else arg)
        hide = arg in _SECRET_FLAGS
    return out


def split_terse(line: str) -> list[str]:
    """Split one `nmcli -t` line on its unescaped colons."""
    fields: list[str] = []
    current: list[str] = []
    chars = iter(line)
    for char in chars:
        if char == "\\":
            current.append(next(chars, ""))
        elif char == ":":
            fields.append("".join(current))
            current = []
        else:
            current.append(char)
    fields.append("".join(current))
    return fields


@dataclass(frozen=True)
class Network:
    ssid: str
    signal: int
    secured: bool


@dataclass(frozen=True)
class Profile:
    name: str
    ssid: str
    priority: int


class NetworkManager:
    def __init__(self, runner: Runner = run_command, interface: str = "wlan0", dry_run: bool = False) -> None:
        self._run = runner
        self.interface = interface
        self.dry_run = dry_run

    # ---- plumbing ----------------------------------------------------------------

    def _read(self, argv: Sequence[str], timeout: float = 30.0) -> CommandResult:
        result = self._run(argv, timeout)
        if not result.ok:
            log.warning("%s failed (%d): %s", " ".join(redact(argv)), result.returncode, result.stderr.strip())
        return result

    def _write(self, argv: Sequence[str], timeout: float = 30.0, quiet: bool = False) -> CommandResult:
        if self.dry_run:
            log.info("dry-run, not running: %s", " ".join(redact(argv)))
            return CommandResult(0)
        result = self._run(argv, timeout)
        if not result.ok and not quiet:
            log.warning("%s failed (%d): %s", " ".join(redact(argv)), result.returncode, result.stderr.strip())
        return result

    # ---- state -------------------------------------------------------------------

    def is_online(self) -> bool:
        """True when Wi-Fi (not our own hotspot) or a wired link is connected."""
        result = self._read(["nmcli", "-t", "-f", "DEVICE,TYPE,STATE,CONNECTION", "device", "status"])
        for line in result.stdout.splitlines():
            fields = split_terse(line)
            if len(fields) < 4:
                continue
            _device, kind, state, connection = fields[:4]
            if kind in ("wifi", "ethernet") and state == "connected" and connection not in (AP_PROFILE, HANDOFF_PROFILE):
                return True
        return False

    def scan(self) -> list[Network]:
        """Networks in range, strongest first, one entry per name, without our own hotspot."""
        result = self._read(
            ["nmcli", "-t", "-f", "SSID,SIGNAL,SECURITY", "device", "wifi", "list",
             "ifname", self.interface, "--rescan", "yes"],
            timeout=45.0,
        )
        best: dict[str, Network] = {}
        for line in result.stdout.splitlines():
            fields = split_terse(line)
            if len(fields) < 3 or not fields[0] or fields[0] == BRAIN_AP_SSID:
                continue
            ssid, signal_text, security = fields[:3]
            signal = int(signal_text) if signal_text.isdigit() else 0
            if ssid not in best or signal > best[ssid].signal:
                best[ssid] = Network(ssid, signal, security not in ("", "--"))
        return sorted(best.values(), key=lambda network: -network.signal)

    def wifi_profiles(self) -> list[Profile]:
        """Saved networks HAL may rejoin by itself, highest autoconnect priority first.

        A profile with autoconnect switched off is left alone: someone turned it off on purpose.
        """
        listing = self._read(["nmcli", "-t", "-f", "NAME,TYPE", "connection", "show"])
        profiles: list[Profile] = []
        for line in listing.stdout.splitlines():
            fields = split_terse(line)
            if len(fields) < 2 or fields[1] != "802-11-wireless" or fields[0] in (AP_PROFILE, HANDOFF_PROFILE):
                continue
            detail = self._read(
                ["nmcli", "-g",
                 "802-11-wireless.ssid,802-11-wireless.mode,connection.autoconnect-priority,connection.autoconnect",
                 "connection", "show", "id", fields[0]]
            )
            values = detail.stdout.splitlines()
            if not detail.ok or len(values) < 4 or values[1] != "infrastructure" or values[3] != "yes":
                continue
            priority = int(values[2]) if values[2].lstrip("-").isdigit() else 0
            profiles.append(Profile(fields[0], split_terse(values[0])[0], priority))
        return sorted(profiles, key=lambda profile: -profile.priority)

    def station_count(self) -> int:
        """Phones (or the eye) currently joined to our hotspot."""
        result = self._run(["iw", "dev", self.interface, "station", "dump"], 10.0)
        if not result.ok:
            return 0
        return sum(1 for line in result.stdout.splitlines() if line.startswith("Station "))

    # ---- the hotspot ---------------------------------------------------------------

    def start_ap(self) -> bool:
        """Bring up the open setup hotspot. NetworkManager's shared mode serves DHCP and DNS."""
        self._write(["nmcli", "connection", "delete", "id", AP_PROFILE], quiet=True)
        added = self._write([
            "nmcli", "connection", "add", "type", "wifi", "ifname", self.interface,
            "con-name", AP_PROFILE, "autoconnect", "no", "ssid", BRAIN_AP_SSID,
            "802-11-wireless.mode", "ap", "802-11-wireless.band", "bg", "802-11-wireless.channel", "1",
            "ipv4.method", "shared", "ipv4.addresses", f"{BRAIN_AP_ADDRESS}/24", "ipv6.method", "disabled",
        ])
        return added.ok and self.activate(AP_PROFILE, wait=30)

    def stop_ap(self) -> None:
        self._write(["nmcli", "connection", "down", "id", AP_PROFILE], quiet=True)

    def ensure_captive_dns(self) -> None:
        """Make the hotspot's DNS answer every name with the Pi, so phones open the page by themselves."""
        wanted = f"# Written by hal-wifi-setup: captive portal for the setup hotspot.\naddress=/#/{BRAIN_AP_ADDRESS}\n"
        try:
            with open(CAPTIVE_DNS_CONF, encoding="utf-8") as existing:
                if existing.read() == wanted:
                    return
        except FileNotFoundError:
            pass
        except OSError as error:
            log.warning("cannot read %s: %s", CAPTIVE_DNS_CONF, error)
        if self.dry_run:
            log.info("dry-run, not writing %s", CAPTIVE_DNS_CONF)
            return
        try:
            with open(CAPTIVE_DNS_CONF, "w", encoding="utf-8") as conf:
                conf.write(wanted)
        except OSError as error:
            log.error("cannot write %s (phones will not pop the page up by themselves): %s", CAPTIVE_DNS_CONF, error)

    def redirect_http(self, port: int) -> None:
        """Port 80 on the hotspot goes to the portal; nginx owns the real port 80."""
        self.clear_redirect()
        commands = [
            ["nft", "add", "table", "ip", NFT_TABLE],
            ["nft", "add", "chain", "ip", NFT_TABLE, "prerouting",
             "{ type nat hook prerouting priority -105 ; }"],
            ["nft", "add", "rule", "ip", NFT_TABLE, "prerouting", "iifname", self.interface,
             "tcp", "dport", "80", "redirect", "to", f":{port}"],
        ]
        for argv in commands:
            if not self._write(argv).ok:
                log.error("port 80 redirect not installed; the page is still at http://%s:%d", BRAIN_AP_ADDRESS, port)
                return

    def clear_redirect(self) -> None:
        self._write(["nft", "delete", "table", "ip", NFT_TABLE], quiet=True)

    # ---- joining networks ------------------------------------------------------------

    def add_wifi(self, ssid: str, password: str) -> str | None:
        """Save a profile for a venue network (DNS pinned, autoconnect). Returns its name."""
        # Every saved connection counts, including ones wifi_profiles() leaves out.
        listing = self._read(["nmcli", "-t", "-f", "NAME", "connection", "show"])
        taken = {split_terse(line)[0] for line in listing.stdout.splitlines()}
        name = ssid
        suffix = 2
        while name in taken or name in (AP_PROFILE, HANDOFF_PROFILE):
            name = f"{ssid} {suffix}"
            suffix += 1
        argv = [
            "nmcli", "connection", "add", "type", "wifi", "ifname", self.interface,
            "con-name", name, "ssid", ssid, "autoconnect", "yes",
            "connection.autoconnect-priority", str(NEW_PROFILE_PRIORITY),
            "ipv4.dns", PINNED_DNS, "ipv4.ignore-auto-dns", "yes",
        ]
        if password:
            argv += ["wifi-sec.key-mgmt", "wpa-psk", "wifi-sec.psk", password]
        return name if self._write(argv).ok else None

    def add_open_handoff(self, ssid: str) -> bool:
        """Throwaway profile for the eye's open hotspot. Never autoconnects: the name is spoofable."""
        self.delete(HANDOFF_PROFILE, quiet=True)
        return self._write([
            "nmcli", "connection", "add", "type", "wifi", "ifname", self.interface,
            "con-name", HANDOFF_PROFILE, "ssid", ssid, "autoconnect", "no", "ipv6.method", "disabled",
        ]).ok

    def activate(self, name: str, wait: int = 45) -> bool:
        return self._write(["nmcli", "--wait", str(wait), "connection", "up", "id", name], timeout=wait + 15).ok

    def delete(self, name: str, quiet: bool = False) -> None:
        self._write(["nmcli", "connection", "delete", "id", name], quiet=quiet)
