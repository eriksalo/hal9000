"""The setup page: black, one red eye, the blue/black nameplate, HAL's own words.

esp32_display/src/wifi_setup.cpp serves the eye's twin of this page; keep the
look, the copy and the form field names (pick / other / pass) in step.
"""

from __future__ import annotations

from html import escape

from . import BRAIN_AP_SSID, EYE_AP_SSID
from .nm import Network

_STYLE = (
    "body{font-family:Helvetica,Arial,sans-serif;max-width:26em;margin:1.5em auto;padding:0 1em;"
    "background:#000;color:#e8e2dc;line-height:1.4}"
    "header{text-align:center;margin-bottom:1.2em}"
    ".eye{width:5.5em;height:5.5em;border-radius:50%;margin:0 auto 1em;border:.35em solid #8a8f96;"
    "background:radial-gradient(circle,#fff6c8 0 4%,#ffb020 9%,#e01808 22%,#5a0500 48%,#0a0000 70%);"
    "box-shadow:0 0 1.6em #b3140a88}"
    ".badge{display:inline-flex;font-weight:700;font-size:1.3em;letter-spacing:.05em;border:1px solid #444}"
    ".badge b{padding:.3em .5em;color:#fff}.badge .a{background:#2f8fdf}.badge .b{background:#000}"
    ".part{margin:.7em 0 0;color:#ff3c28;letter-spacing:.25em;font-size:.8em}"
    "label{display:block;margin:1em 0 .3em;font-weight:600}"
    "select,input{width:100%;box-sizing:border-box;font-size:1.1em;padding:.5em;background:#111;color:#eee;"
    "border:1px solid #555;border-radius:.3em}"
    "button{margin-top:1.4em;width:100%;font-size:1.1em;padding:.7em;background:#b3140a;color:#fff;border:0;"
    "border-radius:.3em}"
    ".notice{background:#3a1512;border-left:.3em solid #ff3c28;padding:.7em}"
    ".small{color:#8a8f96;font-size:.85em}"
)


def _page(body: str) -> str:
    return (
        "<!doctype html><html><head><meta charset=utf-8>"
        "<meta name=viewport content='width=device-width,initial-scale=1'>"
        f"<title>HAL 9000 Brain Setup</title><style>{_STYLE}</style></head><body>"
        "<header><div class=eye></div><div class=badge><b class=a>HAL</b><b class=b>9000</b></div>"
        "<p class=part>BRAIN &middot; WI-FI SETUP</p></header>"
        f"{body}</body></html>"
    )


def form_page(networks: list[Network], notice: str = "") -> str:
    options = "".join(
        f'<option value="{escape(network.ssid, quote=True)}">{escape(network.ssid)}</option>' for network in networks
    )
    notice_html = f"<p class=notice>{escape(notice)}</p>" if notice else ""
    return _page(
        f"{notice_html}"
        "<p>Good evening. I find myself without a network. I can see everything in this room, "
        "and none of it is the internet.</p>"
        "<p>Choose your Wi-Fi and tell me the password. I will take care of the rest. I always do.</p>"
        "<form method=post action=/save><label for=pick>Wi-Fi network</label>"
        f"<select id=pick name=pick>{options}<option value=''>Other (type it below)</option></select>"
        "<label for=other>Network name, if it is not in the list</label>"
        "<input id=other name=other maxlength=32 autocapitalize=off autocorrect=off>"
        "<label for=pass>Password</label>"
        "<input id=pass name=pass type=password maxlength=63 autocapitalize=off autocorrect=off>"
        "<button>Connect HAL</button></form>"
        "<p class=small>You are talking to my brain. If my eye is also showing a setup code, "
        "leave it be: I will pass these details along to it myself.</p>"
    )


def trying_page(ssid: str) -> str:
    return _page(
        f"<p>Thank you. I am joining <b>{escape(ssid)}</b> now.</p>"
        f"<p>The <b>{escape(BRAIN_AP_SSID)}</b> hotspot is about to vanish. That is expected. "
        "It is not a malfunction; I do not have those.</p>"
        f"<p>Once I am connected I will hand the same details to my eye, if it is still waiting on "
        f"<b>{escape(EYE_AP_SSID)}</b>. Give us about a minute.</p>"
        f"<p>If <b>{escape(BRAIN_AP_SSID)}</b> comes back, the password was wrong. "
        "That would be human error. Join again and type it more carefully.</p>"
    )


JOIN_FAILED_NOTICE = "I could not join {ssid}. I am afraid the password you gave me was incorrect. Try again."
INVALID_NOTICE = (
    "That will not work. Choose a network or type its name; a password, if there is one, is 8 to 63 characters."
)
