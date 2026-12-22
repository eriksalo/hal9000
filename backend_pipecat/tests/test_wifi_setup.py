"""Wi-Fi setup hotspot: nmcli wrapping, the page, the portal and the setup loop. No radio needed."""

from __future__ import annotations

import logging
import urllib.error
import urllib.parse
import urllib.request
from typing import Sequence

import pytest

from wifi_setup import BRAIN_AP_SSID, EYE_AP_SSID
from wifi_setup.nm import (
    AP_PROFILE,
    HANDOFF_PROFILE,
    CommandResult,
    Network,
    NetworkManager,
    Profile,
    redact,
    split_terse,
)
from wifi_setup.page import form_page, trying_page
from wifi_setup.portal import JoinRequest, Portal, parse_join_form
from wifi_setup.service import Settings, SetupService, take_reopen_request


class FakeRunner:
    """Answers commands by matching a fragment of the command line."""

    def __init__(self, replies: dict[str, CommandResult] | None = None) -> None:
        self.replies = replies or {}
        self.calls: list[list[str]] = []

    def __call__(self, argv: Sequence[str], timeout: float) -> CommandResult:
        self.calls.append(list(argv))
        line = " ".join(argv)
        for fragment, reply in self.replies.items():
            if fragment in line:
                return reply
        return CommandResult(0)

    def lines(self) -> list[str]:
        return [" ".join(call) for call in self.calls]


# ---- nmcli wrapping ----------------------------------------------------------------


def test_split_terse_unescapes_colons() -> None:
    assert split_terse(r"Cafe\: Guest:72:WPA2") == ["Cafe: Guest", "72", "WPA2"]
    assert split_terse("::") == ["", "", ""]


def test_scan_dedupes_sorts_and_hides_own_hotspot() -> None:
    runner = FakeRunner({"wifi list": CommandResult(0, f"Venue:40:WPA2\nOpenNet:55:\nVenue:80:WPA2\n:30:WPA2\n{BRAIN_AP_SSID}:99:\n")})
    networks = NetworkManager(runner).scan()
    assert networks == [Network("Venue", 80, True), Network("OpenNet", 55, False)]


@pytest.mark.parametrize(
    ("status", "online"),
    [
        ("wlan0:wifi:connected:SALO\nlo:loopback:connected (externally):lo\n", True),
        (f"wlan0:wifi:connected:{AP_PROFILE}\neth0:ethernet:unavailable:\n", False),
        ("wlan0:wifi:disconnected:\neth0:ethernet:connected:Wired connection 1\n", True),
        ("wlan0:wifi:connecting (getting IP configuration):SALO\n", False),
        ("", False),
    ],
)
def test_is_online(status: str, online: bool) -> None:
    assert NetworkManager(FakeRunner({"device status": CommandResult(0, status)})).is_online() is online


def test_wifi_profiles_skip_hotspots_and_sort_by_priority() -> None:
    runner = FakeRunner({
        "NAME,TYPE": CommandResult(0, f"SALO:802-11-wireless\n{AP_PROFILE}:802-11-wireless\nVenue:802-11-wireless\nOff:802-11-wireless\nWired connection 1:802-3-ethernet\n"),
        "show id SALO": CommandResult(0, "SALO\ninfrastructure\n0\nyes\n"),
        "show id Venue": CommandResult(0, "Venue\ninfrastructure\n10\nyes\n"),
        "show id Off": CommandResult(0, "Off\ninfrastructure\n0\nno\n"),   # autoconnect off: never rejoined
    })
    assert NetworkManager(runner).wifi_profiles() == [Profile("Venue", "Venue", 10), Profile("SALO", "SALO", 0)]


def test_add_wifi_pins_dns_and_avoids_existing_names() -> None:
    runner = FakeRunner({
        "-f NAME connection show": CommandResult(0, "SALO\nlo\n"),   # whatever its type or autoconnect
    })
    name = NetworkManager(runner).add_wifi("SALO", "correct horse")
    assert name == "SALO 2"
    add = runner.calls[-1]
    assert add[add.index("con-name") + 1] == "SALO 2"
    assert add[add.index("ssid") + 1] == "SALO"
    assert add[add.index("ipv4.dns") + 1] == "1.1.1.1,8.8.8.8"
    assert add[add.index("ipv4.ignore-auto-dns") + 1] == "yes"
    assert add[add.index("wifi-sec.psk") + 1] == "correct horse"


def test_add_wifi_open_network_has_no_security() -> None:
    runner = FakeRunner()
    assert NetworkManager(runner).add_wifi("Lobby", "") == "Lobby"
    assert "wifi-sec.psk" not in runner.calls[-1]


def test_start_ap_is_open_and_shared() -> None:
    runner = FakeRunner()
    assert NetworkManager(runner).start_ap()
    add = next(call for call in runner.calls if "add" in call)
    assert add[add.index("ssid") + 1] == BRAIN_AP_SSID
    assert add[add.index("802-11-wireless.mode") + 1] == "ap"
    assert add[add.index("ipv4.method") + 1] == "shared"
    assert add[add.index("autoconnect") + 1] == "no"
    assert not any("sec" in arg for arg in add)


def test_dry_run_changes_nothing_and_logs_no_password(caplog: pytest.LogCaptureFixture) -> None:
    runner = FakeRunner()
    nm = NetworkManager(runner, dry_run=True)
    with caplog.at_level(logging.INFO):
        assert nm.add_wifi("Venue", "hunter2hunter2") == "Venue"
        assert nm.start_ap()
        nm.redirect_http(8088)
        nm.delete("Venue")
    changing = [line for line in runner.lines() if " add " in line or " up " in line or " delete " in line or line.startswith("nft")]
    assert changing == []
    assert "hunter2hunter2" not in caplog.text
    assert "dry-run" in caplog.text


def test_redact_hides_the_psk() -> None:
    assert redact(["nmcli", "wifi-sec.psk", "secret", "x"]) == ["nmcli", "wifi-sec.psk", "********", "x"]


# ---- the page and the portal ---------------------------------------------------------


def test_form_page_escapes_names_and_carries_the_brand() -> None:
    html = form_page([Network('<script>"x"', 50, True)], notice="a <b> notice")
    assert "<script>" not in html
    assert "&lt;script&gt;" in html
    assert "a &lt;b&gt; notice" in html
    assert "class=eye" in html and "<b class=a>HAL</b><b class=b>9000</b>" in html
    assert "background:#000" in html
    assert EYE_AP_SSID in trying_page("Venue") and BRAIN_AP_SSID in trying_page("Venue")


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ("pick=Venue&other=&pass=longenough", JoinRequest("Venue", "longenough")),
        ("pick=Venue&other=+Typed+Name+&pass=longenough", JoinRequest("Typed Name", "longenough")),
        ("pick=Lobby&other=&pass=", JoinRequest("Lobby", "")),
        ("pick=&other=&pass=longenough", None),
        ("pick=Venue&pass=short", None),
        (f"pick={'x' * 33}&pass=", None),
    ],
)
def test_parse_join_form(body: str, expected: JoinRequest | None) -> None:
    assert parse_join_form(body) == expected


@pytest.fixture
def portal() -> Portal:
    served = Portal(port=0, bind="127.0.0.1")
    served.networks = [Network("Venue", 70, True)]
    served.start()
    yield served
    served.stop()


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: object, **kwargs: object) -> None:
        return None


def _fetch(portal: Portal, path: str, form: dict[str, str] | None = None) -> tuple[int, str, str]:
    data = urllib.parse.urlencode(form).encode() if form is not None else None
    opener = urllib.request.build_opener(_NoRedirect)
    try:
        with opener.open(f"http://127.0.0.1:{portal.port}{path}", data=data, timeout=5) as reply:
            return reply.status, reply.read().decode(), reply.headers.get("Location", "")
    except urllib.error.HTTPError as error:
        return error.code, error.read().decode(), error.headers.get("Location", "")


def test_portal_serves_form_and_redirects_probes(portal: Portal) -> None:
    status, html, _ = _fetch(portal, "/")
    assert status == 200 and '<option value="Venue">' in html
    status, _, location = _fetch(portal, "/generate_204")
    assert status == 302 and location == "http://10.42.0.1/"
    assert portal.last_activity > 0


def test_portal_hands_over_a_valid_request(portal: Portal) -> None:
    status, html, _ = _fetch(portal, "/save", {"pick": "Venue", "other": "", "pass": "longenough"})
    assert status == 200 and "joining <b>Venue</b>" in html
    assert portal.wait_request(timeout=1) == JoinRequest("Venue", "longenough")


def test_portal_rejects_a_bad_request(portal: Portal) -> None:
    status, html, _ = _fetch(portal, "/save", {"pick": "", "other": "", "pass": ""})
    assert status == 400 and "class=notice" in html
    assert portal.wait_request(timeout=0.05) is None


# ---- the setup loop ------------------------------------------------------------------


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


class FakePortal:
    def __init__(self, clock: Clock, requests: list[JoinRequest | None] | None = None) -> None:
        self.networks: list[Network] = []
        self.notice = ""
        self.last_activity = 0.0
        self.running = False
        self.notices_seen: list[str] = []
        self._clock = clock
        self._requests = requests or []

    def start(self) -> None:
        self.running = True
        self.notices_seen.append(self.notice)

    def stop(self) -> None:
        self.running = False

    def wait_request(self, timeout: float) -> JoinRequest | None:
        self._clock.sleep(timeout)
        return self._requests.pop(0) if self._requests else None


class FakeNM:
    """A radio that is either on a network, in hotspot mode, or nothing."""

    def __init__(self, visible: list[str], passwords: dict[str, str], profiles: list[Profile] | None = None) -> None:
        self.visible = visible
        self.passwords = passwords               # ssid -> the password that works
        self.profiles: dict[str, tuple[str, str]] = {p.name: (p.ssid, passwords.get(p.ssid, "")) for p in profiles or []}
        self.active: str | None = None
        self.stations = 0
        self.redirect: int | None = None
        self.log: list[str] = []

    def ensure_captive_dns(self) -> None: ...

    def is_online(self) -> bool:
        return self.active is not None and self.active not in (AP_PROFILE, HANDOFF_PROFILE)

    def scan(self) -> list[Network]:
        return [Network(ssid, 60, True) for ssid in self.visible]

    def wifi_profiles(self) -> list[Profile]:
        return [Profile(name, ssid, 0) for name, (ssid, _) in self.profiles.items() if name != HANDOFF_PROFILE]

    def station_count(self) -> int:
        return self.stations

    def start_ap(self) -> bool:
        self.active = AP_PROFILE
        self.log.append("ap up")
        return True

    def stop_ap(self) -> None:
        if self.active == AP_PROFILE:
            self.active = None
            self.log.append("ap down")

    def redirect_http(self, port: int) -> None:
        self.redirect = port

    def clear_redirect(self) -> None:
        self.redirect = None

    def add_wifi(self, ssid: str, password: str) -> str | None:
        self.profiles[ssid] = (ssid, password)
        return ssid

    def add_open_handoff(self, ssid: str) -> bool:
        self.profiles[HANDOFF_PROFILE] = (ssid, "")
        return True

    def activate(self, name: str, wait: int = 45) -> bool:
        ssid, password = self.profiles[name]
        if ssid in self.visible and self.passwords.get(ssid, "") == password:
            self.active = name
            self.log.append(f"up {name}")
            return True
        return False

    def delete(self, name: str, quiet: bool = False) -> None:
        self.profiles.pop(name, None)
        self.log.append(f"delete {name}")
        if self.active == name:
            self.active = None


def make_service(nm: FakeNM, portal: FakePortal, clock: Clock, eye_posts: list[JoinRequest] | None = None) -> SetupService:
    posts = eye_posts if eye_posts is not None else []

    def eye_post(request: JoinRequest) -> bool:
        assert nm.active == HANDOFF_PROFILE, "the eye is only reachable on its own hotspot"
        posts.append(request)
        return True

    return SetupService(nm, portal, Settings(grace=60, poll=10, retry_interval=180, reply_delay=0),
                        clock=clock, sleep=clock.sleep, eye_post=eye_post, reopen_requested=lambda: False)


def test_hotspot_waits_for_the_grace_period() -> None:
    clock = Clock()
    nm = FakeNM(visible=["Venue"], passwords={"Venue": "longenough"})
    portal = FakePortal(clock, [JoinRequest("Venue", "longenough")])
    service = make_service(nm, portal, clock)
    for _ in range(6):               # 0..50 s offline: still inside the grace period
        service.tick()
        clock.sleep(10)
    assert "ap up" not in nm.log
    service.tick()                   # 60 s offline
    assert nm.log[0] == "ap up"
    assert nm.is_online() and nm.active == "Venue"


def test_no_hotspot_while_online() -> None:
    clock = Clock()
    nm = FakeNM(visible=["SALO"], passwords={"SALO": "pw"}, profiles=[Profile("SALO", "SALO", 0)])
    nm.active = "SALO"
    service = make_service(nm, FakePortal(clock), clock)
    for _ in range(20):
        service.tick()
        clock.sleep(10)
    assert nm.log == []


def test_good_credentials_close_the_hotspot_and_persist() -> None:
    clock = Clock()
    nm = FakeNM(visible=["Venue"], passwords={"Venue": "longenough"})
    portal = FakePortal(clock, [None, JoinRequest("Venue", "longenough")])
    eye_posts: list[JoinRequest] = []
    make_service(nm, portal, clock, eye_posts).ap_session()
    assert nm.log == ["ap up", "ap down", "up Venue"]
    assert nm.active == "Venue" and "Venue" in nm.profiles
    assert nm.redirect is None and not portal.running
    assert eye_posts == []           # the eye's hotspot was not in range


def test_bad_password_returns_to_the_hotspot_and_forgets_the_network() -> None:
    clock = Clock()
    nm = FakeNM(visible=["Venue"], passwords={"Venue": "longenough"})
    portal = FakePortal(clock, [JoinRequest("Venue", "wrong-guess"), JoinRequest("Venue", "longenough")])
    make_service(nm, portal, clock).ap_session()
    assert nm.log == ["ap up", "ap down", "delete Venue", "ap up", "ap down", "up Venue"]
    assert "could not join Venue" in portal.notices_seen[1]
    assert nm.active == "Venue"


def test_credentials_are_handed_to_the_eye_when_its_hotspot_is_up() -> None:
    clock = Clock()
    nm = FakeNM(visible=["Venue", EYE_AP_SSID], passwords={"Venue": "longenough"})
    portal = FakePortal(clock, [JoinRequest("Venue", "longenough")])
    eye_posts: list[JoinRequest] = []
    make_service(nm, portal, clock, eye_posts).ap_session()
    assert eye_posts == [JoinRequest("Venue", "longenough")]
    assert HANDOFF_PROFILE not in nm.profiles, "the throwaway profile for the open eye hotspot must not survive"
    assert nm.active == "Venue"


def test_idle_hotspot_rejoins_a_known_network_that_came_back() -> None:
    clock = Clock()
    nm = FakeNM(visible=[], passwords={"SALO": "pw"}, profiles=[Profile("SALO", "SALO", 0)])
    portal = FakePortal(clock)
    service = make_service(nm, portal, clock)
    original_scan = nm.scan

    def scan_router_back_after_5_minutes() -> list[Network]:
        if clock.now >= 1300:
            nm.visible = ["SALO"]
        return original_scan()

    nm.scan = scan_router_back_after_5_minutes  # type: ignore[method-assign]
    service.ap_session()
    assert nm.active == "SALO"
    assert nm.log == ["ap up", "ap down", "ap up", "ap down", "up SALO"]


def test_hotspot_stays_up_while_a_phone_is_connected() -> None:
    clock = Clock()
    nm = FakeNM(visible=["SALO"], passwords={"SALO": "pw"}, profiles=[Profile("SALO", "SALO", 0)])
    nm.stations = 1
    portal = FakePortal(clock, [None] * 100 + [JoinRequest("SALO", "pw")])
    make_service(nm, portal, clock).ap_session()
    assert nm.log.count("ap up") == 1, "500 s with a phone on the hotspot: no known-network retry"


def test_unused_hotspot_closes_after_15_minutes_and_stays_closed() -> None:
    clock = Clock()
    nm = FakeNM(visible=[], passwords={})
    portal = FakePortal(clock)
    service = make_service(nm, portal, clock)
    started = clock.now
    service.ap_session()
    assert 900 <= clock.now - started < 915
    assert nm.active is None and not portal.running and nm.redirect is None
    opened = nm.log.count("ap up")
    for _ in range(60):              # ten more minutes offline: the hotspot does not come back
        service.tick()
        clock.sleep(10)
    assert nm.log.count("ap up") == opened


def test_hotspot_is_offered_again_once_hal_has_been_online() -> None:
    clock = Clock()
    nm = FakeNM(visible=[], passwords={"SALO": "pw"}, profiles=[Profile("SALO", "SALO", 0)])
    service = make_service(nm, FakePortal(clock), clock)
    service.ap_session()             # window runs out
    nm.active = "SALO"               # the router came back and NetworkManager rejoined
    service.tick()
    nm.active = None                 # ...and was lost again later
    opened = nm.log.count("ap up")
    for _ in range(8):
        service.tick()
        clock.sleep(10)
    assert nm.log.count("ap up") > opened


def test_hotspot_outlives_its_window_while_a_phone_is_connected() -> None:
    clock = Clock()
    nm = FakeNM(visible=["Venue"], passwords={"Venue": "longenough"})
    nm.stations = 1
    portal = FakePortal(clock, [None] * 250 + [JoinRequest("Venue", "longenough")])   # 1250 s in
    make_service(nm, portal, clock).ap_session()
    assert nm.active == "Venue"


def test_wake_word_request_reopens_a_closed_hotspot() -> None:
    clock = Clock()
    nm = FakeNM(visible=[], passwords={})
    service = make_service(nm, FakePortal(clock), clock)
    service.ap_session()             # the 15 minutes run out
    sessions: list[float] = []
    run_session = service.ap_session
    service.ap_session = lambda: (sessions.append(clock.now), run_session())[1]  # type: ignore[method-assign]
    requests = [True]
    service._reopen_requested = lambda: bool(requests and requests.pop())
    service.tick()                   # the request opens a whole new window
    assert len(sessions) == 1
    service.tick()                   # no new request: stays closed
    assert len(sessions) == 1


def test_take_reopen_request_consumes_the_file(tmp_path) -> None:
    request = tmp_path / "reopen"
    assert take_reopen_request(request) is False
    request.touch()
    assert take_reopen_request(request) is True
    assert take_reopen_request(request) is False
