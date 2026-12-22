"""The captive page's HTTP server: a form in, one JoinRequest out."""

from __future__ import annotations

import logging
import queue
import threading
import time
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs

from . import BRAIN_AP_ADDRESS
from .nm import Network
from .page import INVALID_NOTICE, form_page, trying_page

log = logging.getLogger(__name__)

MAX_FORM_BYTES = 4096


@dataclass(frozen=True)
class JoinRequest:
    ssid: str
    password: str


def parse_join_form(body: str) -> JoinRequest | None:
    """The form the page (and the eye, handing its credentials over) posts. None if unusable."""
    fields = parse_qs(body, keep_blank_values=True)
    ssid = fields.get("other", [""])[0].strip() or fields.get("pick", [""])[0]
    password = fields.get("pass", [""])[0]
    if not ssid or len(ssid.encode("utf-8")) > 32:
        return None
    if password and not 8 <= len(password) <= 63:
        return None
    return JoinRequest(ssid, password)


class Portal:
    def __init__(self, port: int, bind: str = "0.0.0.0") -> None:
        self.port = port
        self.bind = bind
        self.networks: list[Network] = []
        self.notice = ""
        self.last_activity = 0.0
        self._requests: queue.Queue[JoinRequest] = queue.Queue(maxsize=1)
        self._server: ThreadingHTTPServer | None = None

    def start(self) -> None:
        portal = self

        class Handler(BaseHTTPRequestHandler):
            def _send(self, status: int, html: str = "", location: str = "") -> None:
                payload = html.encode("utf-8")
                self.send_response(status)
                if location:
                    self.send_header("Location", location)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(payload)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(payload)

            def do_GET(self) -> None:  # noqa: N802 (http.server's naming)
                portal.last_activity = time.monotonic()
                if self.path.split("?")[0] == "/":
                    self._send(200, form_page(portal.networks, portal.notice))
                else:
                    # Phones probe a known URL after joining; anything but the reply
                    # they expect makes them open the setup page by themselves.
                    self._send(302, location=f"http://{BRAIN_AP_ADDRESS}/")

            do_HEAD = do_GET  # noqa: N815

            def do_POST(self) -> None:  # noqa: N802
                portal.last_activity = time.monotonic()
                if self.path.split("?")[0] != "/save":
                    self._send(302, location=f"http://{BRAIN_AP_ADDRESS}/")
                    return
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                except ValueError:
                    length = 0
                if not 0 < length <= MAX_FORM_BYTES:
                    self._send(400, form_page(portal.networks, INVALID_NOTICE))
                    return
                request = parse_join_form(self.rfile.read(length).decode("utf-8", errors="replace"))
                if request is None:
                    self._send(400, form_page(portal.networks, INVALID_NOTICE))
                    return
                try:
                    portal._requests.put_nowait(request)
                except queue.Full:
                    log.info("already joining a network; ignoring a second request")
                self._send(200, trying_page(request.ssid))

            def log_message(self, format: str, *args: object) -> None:  # noqa: A002
                log.debug("portal %s %s", self.address_string(), format % args)

        ThreadingHTTPServer.allow_reuse_address = True
        self._server = ThreadingHTTPServer((self.bind, self.port), Handler)
        self._server.daemon_threads = True
        self.port = self._server.server_address[1]
        threading.Thread(target=self._server.serve_forever, name="wifi-setup-portal", daemon=True).start()
        log.info("setup page listening on %s:%d", self.bind, self.port)

    def stop(self) -> None:
        if self._server is None:
            return
        self._server.shutdown()
        self._server.server_close()
        self._server = None

    def wait_request(self, timeout: float) -> JoinRequest | None:
        try:
            return self._requests.get(timeout=timeout)
        except queue.Empty:
            return None
