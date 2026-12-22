"""The setup loop: watch the network, open the hotspot when there is none, join what the page asks for.

    online ──(offline for `grace` s)──▶ hotspot + page ──(form)──▶ join venue network
       ▲                                   │  ▲                       │ ok: hand the
       │                                   │  └──── failed ───────────┤ details to the eye
       └──(known network back, checked ────┘                          │
           every `retry_interval` s while nobody is on the hotspot) ◀─┘

The hotspot is open, so it does not stay up for ever: `hotspot_window` seconds after
it opened, with nobody on it, it closes. NetworkManager keeps looking for the
networks it knows; the hotspot opens again when someone says the wake word (hal.service
then asks for it), after a reboot, or the next time a working network is lost.
"""

from __future__ import annotations

import argparse
import logging
import signal
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Protocol

from . import BRAIN_AP_ADDRESS, BRAIN_AP_SSID, EYE_AP_SSID, EYE_PORTAL_SAVE_URL
from .nm import HANDOFF_PROFILE, Network, NetworkManager
from .page import JOIN_FAILED_NOTICE
from .portal import JoinRequest, Portal

log = logging.getLogger(__name__)

# hal.service touches this file when someone talks to HAL while it has no network
# (hal/app.py: SETUP_HOTSPOT_REQUEST). The directory is the unit's RuntimeDirectory.
REOPEN_REQUEST = Path("/run/hal-wifi-setup/reopen")


def take_reopen_request(path: Path = REOPEN_REQUEST) -> bool:
    """True once for each request to bring the hotspot back."""
    try:
        path.unlink()
    except FileNotFoundError:
        return False
    except OSError as error:
        log.warning("cannot clear %s: %s", path, error)
        return False
    return True


@dataclass(frozen=True)
class Settings:
    grace: float = 60.0             # offline this long before the hotspot opens
    poll: float = 10.0              # how often the network is checked while online
    retry_interval: float = 180.0   # idle hotspot: look for a known network this often
    hotspot_window: float = 900.0   # an unused hotspot closes after this long
    join_wait: int = 45             # seconds NetworkManager gets to join a network
    port: int = 8088                # the page; port 80 on the hotspot is redirected here
    reply_delay: float = 2.0        # let the "joining" page reach the phone before the hotspot drops
    force_ap: bool = False          # open the hotspot at once (testing)


class PortalLike(Protocol):
    networks: list[Network]
    notice: str
    last_activity: float

    def start(self) -> None: ...
    def stop(self) -> None: ...
    def wait_request(self, timeout: float) -> JoinRequest | None: ...


def post_to_eye(request: JoinRequest, url: str = EYE_PORTAL_SAVE_URL, timeout: float = 8.0) -> bool:
    """Give the eye's own setup page the credentials, as its form would."""
    form = urllib.parse.urlencode({"pick": "", "other": request.ssid, "pass": request.password}).encode()
    try:
        with urllib.request.urlopen(urllib.request.Request(url, data=form, method="POST"), timeout=timeout) as reply:
            return 200 <= reply.status < 300
    except (urllib.error.URLError, OSError) as error:
        log.warning("the eye did not take the credentials: %s", error)
        return False


class SetupService:
    def __init__(
        self,
        nm: NetworkManager,
        portal: PortalLike,
        settings: Settings = Settings(),
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        eye_post: Callable[[JoinRequest], bool] = post_to_eye,
        reopen_requested: Callable[[], bool] = take_reopen_request,
    ) -> None:
        self.nm = nm
        self.portal = portal
        self.settings = settings
        self._clock = clock
        self._sleep = sleep
        self._eye_post = eye_post
        self._reopen_requested = reopen_requested
        self._offline_since: float | None = None
        self._window_spent = False   # the hotspot had its 15 minutes; not again until HAL has been online
        self.stopping = False

    # ---- watching ------------------------------------------------------------------

    def run(self) -> None:
        self.nm.ensure_captive_dns()
        self.nm.clear_redirect()
        self.nm.stop_ap()            # a hotspot left over from a crash would look like "offline" forever
        if self.settings.force_ap:
            self.ap_session()
        while not self.stopping:
            self.tick()
            self._sleep(self.settings.poll)

    def tick(self) -> None:
        if self.nm.is_online():
            self._offline_since = None
            self._window_spent = False
            self._reopen_requested()     # a request left over from before the network came back
            return
        if self._window_spent:
            # NetworkManager keeps trying the known networks by itself. The hotspot
            # comes back when someone asks HAL for it (says the wake word).
            if self._reopen_requested():
                log.info("someone is talking to HAL; opening the setup hotspot again")
                self._window_spent = False
                self.ap_session()
            return
        now = self._clock()
        if self._offline_since is None:
            self._offline_since = now
            log.info("no network; the setup hotspot opens in %.0f s unless one comes back", self.settings.grace)
        elif now - self._offline_since >= self.settings.grace:
            self.ap_session()
            self._offline_since = None

    # ---- the hotspot ---------------------------------------------------------------

    def ap_session(self) -> None:
        """Runs until HAL is on a network again, the hotspot's window runs out, or the service is stopping."""
        self.portal.notice = ""
        self.portal.networks = self.nm.scan()
        if not self._open_hotspot():
            self._sleep(self.settings.poll)
            return
        try:
            idle_since = self._clock()
            closes_at = idle_since + self.settings.hotspot_window
            while not self.stopping:
                request = self.portal.wait_request(timeout=5.0)
                if request is not None:
                    self._sleep(self.settings.reply_delay)
                    self._close_hotspot()
                    if self.join(request):
                        return
                    self.portal.notice = JOIN_FAILED_NOTICE.format(ssid=request.ssid)
                    self.portal.networks = self.nm.scan()
                    if not self._open_hotspot():
                        return
                    idle_since = self._clock()
                    closes_at = idle_since + self.settings.hotspot_window   # someone is here: a fresh window
                    continue
                if self.nm.station_count() > 0:
                    idle_since = self._clock()
                    continue
                if self._clock() >= closes_at:
                    log.info("nobody used the hotspot in %.0f min; closing it until someone talks to HAL",
                             self.settings.hotspot_window / 60)
                    self._window_spent = True
                    return
                idle_since = max(idle_since, self.portal.last_activity)
                if self._clock() - idle_since >= self.settings.retry_interval:
                    self._close_hotspot()
                    if self.rejoin_known():
                        return
                    if not self._open_hotspot():
                        return
                    idle_since = self._clock()
        finally:
            self._close_hotspot()

    def _open_hotspot(self) -> bool:
        if not self.nm.start_ap():
            log.error("could not start the %s hotspot", BRAIN_AP_SSID)
            self.nm.stop_ap()
            return False
        self.nm.redirect_http(self.settings.port)
        self.portal.start()
        log.info("hotspot %s is up (open); setup page at http://%s/", BRAIN_AP_SSID, BRAIN_AP_ADDRESS)
        return True

    def _close_hotspot(self) -> None:
        self.portal.stop()
        self.nm.clear_redirect()
        self.nm.stop_ap()

    # ---- joining -------------------------------------------------------------------

    def join(self, request: JoinRequest) -> bool:
        """Save and join the requested network; on failure nothing is kept."""
        log.info("joining %s", request.ssid)
        self.nm.scan()               # back in station mode: NetworkManager must see the network to join it
        name = self.nm.add_wifi(request.ssid, request.password)
        if name is None:
            return False
        if not self.nm.activate(name, wait=self.settings.join_wait):
            log.warning("could not join %s; forgetting it", request.ssid)
            self.nm.delete(name)
            return False
        log.info("joined %s; saved as connection '%s'", request.ssid, name)
        self.hand_off_to_eye(request, name)
        return True

    def hand_off_to_eye(self, request: JoinRequest, venue_profile: str) -> None:
        """If the eye is still showing its own setup hotspot, hop onto it and give it the same network."""
        if not any(network.ssid == EYE_AP_SSID for network in self.nm.scan()):
            return
        log.info("the eye is waiting on %s; passing the credentials along", EYE_AP_SSID)
        try:
            if self.nm.add_open_handoff(EYE_AP_SSID) and self.nm.activate(HANDOFF_PROFILE, wait=20):
                if self._eye_post(request):
                    log.info("the eye has the credentials")
            else:
                log.warning("could not reach the eye's hotspot; set it up from its own QR code")
        finally:
            self.nm.delete(HANDOFF_PROFILE, quiet=True)
            if not self.nm.activate(venue_profile, wait=self.settings.join_wait):
                log.warning("did not get back onto %s at once; NetworkManager keeps trying", request.ssid)

    def rejoin_known(self) -> bool:
        """Nobody is using the hotspot: maybe a network HAL already knows has come back."""
        visible = {network.ssid for network in self.nm.scan()}
        for profile in self.nm.wifi_profiles():
            if profile.ssid in visible and self.nm.activate(profile.name, wait=self.settings.join_wait):
                log.info("known network %s is back; setup hotspot closed", profile.ssid)
                return True
        return False


def build_parser() -> argparse.ArgumentParser:
    defaults = Settings()
    parser = argparse.ArgumentParser(prog="wifi_setup", description=__doc__.split("\n")[0])
    parser.add_argument("--dry-run", action="store_true", help="log the changes instead of making them")
    parser.add_argument("--force-ap", action="store_true", help="open the hotspot at once, without waiting to be offline")
    parser.add_argument("--interface", default="wlan0")
    parser.add_argument("--grace", type=float, default=defaults.grace, help="seconds offline before the hotspot opens")
    parser.add_argument("--retry-interval", type=float, default=defaults.retry_interval,
                        help="seconds an unused hotspot waits before looking for a known network")
    parser.add_argument("--hotspot-window", type=float, default=defaults.hotspot_window,
                        help="seconds an unused hotspot stays up before it closes")
    parser.add_argument("--port", type=int, default=defaults.port)
    parser.add_argument("--verbose", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    settings = Settings(grace=args.grace, retry_interval=args.retry_interval,
                        hotspot_window=args.hotspot_window, port=args.port, force_ap=args.force_ap)
    service = SetupService(NetworkManager(interface=args.interface, dry_run=args.dry_run), Portal(settings.port), settings)

    def stop(_signum: int, _frame: object) -> None:
        service.stopping = True
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, stop)
    try:
        service.run()
    except KeyboardInterrupt:
        log.info("stopping")
    return 0
