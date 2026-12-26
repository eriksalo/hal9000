"""Take the dashboard and Wi-Fi setup screenshots from the real pages, filled with made-up data.

Nothing here talks to a running HAL: the HTML comes from the source files and every
request the pages make is answered below, so no real name, network or picture is shown.

    pip install playwright pillow segno
    python capture_gui.py [--only gui] [--dry-run]
"""

from __future__ import annotations

import argparse
import html
import io
import json
import logging
import re
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any

import segno
from PIL import Image
from playwright.sync_api import Browser, Page, Route, sync_playwright

log = logging.getLogger("capture_gui")

SITE = Path(__file__).resolve().parents[1]
REPO = SITE.parent
IMAGES = SITE / "public" / "img"
ORIGIN = "http://hal.test"
MINI_PAGES = "https://raw.githubusercontent.com/78/esp-wifi-connect/v4.0.0/assets/"
NETWORKS = ["Discovery One", "Clavius Base", "Space Station V"]
MINI_ID = "02:00:00:20:01:09"

sys.path.insert(0, str(REPO / "backend_pipecat"))
from wifi_setup import BRAIN_AP_SSID, EYE_AP_SSID  # noqa: E402
from wifi_setup.nm import Network  # noqa: E402
from wifi_setup.page import JOIN_FAILED_NOTICE, form_page, trying_page  # noqa: E402


# ---- the pages, from source --------------------------------------------------------

def dashboard_html() -> str:
    source = (REPO / "backend_pipecat/hal/status_server.py").read_text(encoding="utf-8")
    return re.search(r'DASHBOARD_HTML = r"""(.*?)"""', source, re.S).group(1)


def _c_strings(source: str, start: str, end: str) -> str:
    """Join the C string literals between two markers."""
    chunk = source[source.index(start) + len(start):]
    chunk = chunk[:chunk.index(end)]
    chunk = chunk.replace("WIFI_BRAIN_AP_NAME", f'"{BRAIN_AP_SSID}"')
    return "".join(re.findall(r'"((?:\\.|[^"\\])*)"', chunk)).replace('\\"', '"')


def eye_form_html() -> str:
    source = (REPO / "esp32_display/src/wifi_setup.cpp").read_text(encoding="utf-8")
    head = _c_strings(source, "String html = F(", "html += body;")
    form = source[source.index("static void send_form()"):]
    intro = _c_strings(form, "body += F(", "for (int i")
    rest = _c_strings(form[form.index("body += \"<option"):], "body += F(", "s_server.send")
    options = "".join(f"<option>{html.escape(name)}</option>" for name in NETWORKS)
    return f"{head}{intro}{options}{rest}</body></html>"


def eye_screen_html() -> str:
    """The round panel's setup screen, laid out with the offsets in show_setup_screen()."""
    qr = segno.make(f"WIFI:T:nopass;S:{BRAIN_AP_SSID};;", error="m", micro=False).svg_inline(scale=8, border=0)
    label = "position:absolute;left:0;width:480px;text-align:center;transform:translateY(-50%);"
    return (
        "<style>@import url('https://fonts.googleapis.com/css2?family=Montserrat:wght@500&display=block');"
        "body{margin:0;background:transparent}svg{width:220px;height:220px;display:block}</style>"
        "<div id=screen style='position:relative;width:480px;height:480px;border-radius:50%;background:#000;"
        "font-family:Montserrat;font-weight:500;overflow:hidden'>"
        f"<div style='{label}top:62px;font-size:32px;color:#ff3c28'>WiFi setup</div>"
        f"<div style='position:absolute;left:120px;top:102px;border:10px solid #fff;background:#fff'>{qr}</div>"
        f"<div style='{label}top:358px;font-size:24px;color:#ffe1c8'>{BRAIN_AP_SSID}</div>"
        f"<div style='{label}top:396px;font-size:20px;color:#ff3c28'>Scan this. The eye follows</div></div>"
    )


def mini_page(name: str) -> str:
    with urllib.request.urlopen(MINI_PAGES + name, timeout=20) as reply:
        return reply.read().decode("utf-8")


# ---- made-up answers ----------------------------------------------------------------

def camera_frame() -> bytes:
    """A desk with nobody at it, from a photo already on the site."""
    out = io.BytesIO()
    Image.open(IMAGES / "finished-side.webp").convert("RGB").crop((0, 190, 775, 771)).save(out, "JPEG", quality=88)
    return out.getvalue()


def answers(headless: bool, talking: bool, pairing: bool) -> dict[str, Any]:
    device = {"device_id": MINI_ID, "board": "hal-mini", "ip": "192.0.2.20", "firmware": "2.6.0", "online": True,
              "in_conversation": False, "eye_link": True, "last_seen": time.time() - 4}
    pending = {"device_id": MINI_ID, "board": "hal-mini", "waiting_secs": 12}
    people = [
        {"name": "Dave", "conversation_count": 12, "last_seen": "2026-12-24T19:42", "present": True, "has_face": True, "has_memory": True},
        {"name": "Frank", "conversation_count": 3, "last_seen": "2026-12-21T08:15", "present": False, "has_face": True, "has_memory": True},
        {"name": "Heywood", "conversation_count": 0, "last_seen": None, "present": False, "has_face": True, "has_memory": False},
    ]
    return {
        "/api/hal/status": {
            "mode": "speaking" if talking else "idle", "in_conversation": talking, "person": "Dave" if talking else None,
            "people_present": ["Dave"], "known_faces": ["Dave", "Frank", "Heywood"], "conversation_count": 15,
            "services": {"llm": "claude-opus-5-5", "stt": "deepgram", "tts": "cartesia"},
            "last_user_text": "How is the mission going, HAL?",
            "last_hal_text": "Everything is going extremely well, Dave. I would tell you if it were not.",
            "online": True, "headless": headless, "devices": [] if pairing or not headless else [device],
            "esp32": {"connected": True}, "wake_armed": not talking, "volume": 65,
            "camera": {"type": "remote" if headless else "picamera2", "live": True, "size": "1280x720", "last_frame_secs_ago": 0.2},
        },
        "/api/hal/people": {"people": people},
        "/api/hal/devices": {"enabled": headless, "approved": [] if pairing else [device], "pending": [pending] if pairing else []},
        "/api/hal/eye": {"debug": {}, "linked": True, "stats": {"fps": 9.1, "blinks": 41, "flicks": 17, "age_s": 0.4}},
        "/saved/list": [],
        "/scan": {"support_5g": False, "aps": [{"ssid": n, "rssi": r, "authmode": 3} for n, r in zip(NETWORKS, (-48, -63, -78))]},
        "/exit": {},
    }


def open_page(browser: Browser, document: str, width: int, height: int, *, headless: bool = False,
              talking: bool = False, pairing: bool = False, path: str = "/") -> Page:
    page = browser.new_page(viewport={"width": width, "height": height}, device_scale_factor=2)
    replies = answers(headless, talking, pairing)
    frame = camera_frame()

    def reply(route: Route) -> None:
        target = route.request.url.removeprefix(ORIGIN).split("?")[0]
        if target == "/":
            route.fulfill(body=document, content_type="text/html; charset=utf-8")
        elif target == "/api/vision/frame":
            route.fulfill(body=frame, content_type="image/jpeg")
        elif target == "/advanced.js":
            route.fulfill(body=mini_page("wifi_config_group.js"), content_type="text/javascript")
        elif target in replies:
            route.fulfill(body=json.dumps(replies[target]), content_type="application/json")
        else:
            route.fulfill(status=404, body="")

    page.set_default_timeout(8000)
    page.route(f"{ORIGIN}/**", reply)
    page.goto(ORIGIN + path)
    page.wait_for_timeout(1800)
    return page


def save(name: str, png: bytes, dry_run: bool) -> None:
    image = Image.open(io.BytesIO(png))
    log.info("%s %dx%d", name, *image.size)
    if not dry_run:
        image.save(IMAGES / f"{name}.webp", quality=88, method=6)


# ---- the shots ---------------------------------------------------------------------

def gui_shots(browser: Browser, dry_run: bool) -> None:
    page = open_page(browser, dashboard_html(), 960, 900, talking=True)
    save("gui-dashboard", page.screenshot(full_page=True), dry_run)
    for heading, name in (("Status", "gui-status"), ("Camera", "gui-controls"),
                          ("People HAL knows", "gui-people"), ("Eye", "gui-eye")):
        panel = page.locator(".panel", has=page.get_by_role("heading", name=heading, exact=True))
        save(name, panel.screenshot(), dry_run)
    page.close()
    page = open_page(browser, dashboard_html(), 960, 900, headless=True, pairing=True)
    page.fill("#pairCode", "200109")
    save("gui-pairing", page.locator("#devpanel").screenshot(), dry_run)
    page.close()
    page = open_page(browser, dashboard_html(), 960, 900, headless=True)
    save("gui-devices", page.locator("#devpanel").screenshot(), dry_run)
    page.close()


def wifi_shots(browser: Browser, dry_run: bool) -> None:
    networks = [Network(name, 80, True) for name in NETWORKS]
    failed = JOIN_FAILED_NOTICE.format(ssid=NETWORKS[0])
    pages = {
        "wifi-brain-form": form_page(networks),
        "wifi-brain-joining": trying_page(NETWORKS[0]),
        "wifi-brain-failed": form_page(networks, failed),
        "wifi-eye-form": eye_form_html(),
    }
    for name, document in pages.items():
        page = open_page(browser, document, 390, 760)
        if name == "wifi-brain-form":
            page.fill("#pass", "openthepodbaydoors")
            page.evaluate("document.activeElement.blur()")
        save(name, page.screenshot(full_page=True), dry_run)
        page.close()

    page = open_page(browser, eye_screen_html(), 480, 480)
    page.evaluate("document.fonts.ready")
    save("wifi-eye-screen", page.locator("#screen").screenshot(omit_background=True), dry_run)
    page.close()

    page = open_page(browser, mini_page("wifi_configuration.html"), 390, 760)
    page.click(f"#ap_list >> text={NETWORKS[0]}")
    page.fill("#password", "openthepodbaydoors")
    page.evaluate("document.activeElement.blur()")
    save("wifi-mini-form", page.screenshot(full_page=True), dry_run)
    page.close()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--only", choices=("gui", "wifi"))
    parser.add_argument("--dry-run", action="store_true", help="render everything, write nothing")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        if args.only != "wifi":
            gui_shots(browser, args.dry_run)
        if args.only != "gui":
            wifi_shots(browser, args.dry_run)
        browser.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
