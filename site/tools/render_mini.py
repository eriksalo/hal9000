"""Render stills of the mini from its CAD meshes (needs `npx vite` running in tools/render)."""
from __future__ import annotations

import argparse
import base64
import io
import json
import logging
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from PIL import Image
from playwright.sync_api import Page, sync_playwright

log = logging.getLogger("render_mini")
OUT_DIR = Path(__file__).parent.parent / "public" / "img"

SHOTS: dict[str, tuple[tuple[int, int], dict[str, object]]] = {
    "mini-hero": ((1100, 1500), {"az": -24, "el": 9, "dist": 760, "ty": 122}),
    "mini-front": ((900, 1500), {"az": 0, "el": 2, "dist": 740, "ty": 122, "floorOn": False}),
    "mini-back": ((1100, 1500), {"az": 152, "el": 14, "dist": 780, "ty": 120}),
    "mini-exploded": ((1800, 1250), {"az": -62, "el": 16, "dist": 1010, "ty": 112, "tz": 4, "explode": 1, "floorOn": False}),
    "mini-step-eye": ((1400, 1100), {"az": 148, "el": 22, "dist": 640, "ty": 104, "explode": 0.55, "show": ["faceplate", "dome", "display", "holder", "eyering"], "floorOn": False, "pale": True}),
    "mini-step-camera": ((1400, 1100), {"az": 150, "el": 18, "dist": 330, "ty": 200, "explode": 0.42, "show": ["faceplate", "camera", "camclip", "camcradle"], "floorOn": False, "pale": True}),
    "mini-step-shell": ((1400, 1100), {"az": -38, "el": 14, "dist": 830, "ty": 125, "explode": 0.75, "show": ["shell", "faceplate", "eyering", "dome", "grill", "display"], "floorOn": False, "pale": True}),
    "mini-step-speaker": ((1400, 1100), {"az": 154, "el": 26, "dist": 430, "ty": 48, "explode": 0.6, "show": ["shell", "grill", "speaker", "faceplate"], "floorOn": False, "pale": True}),
    "mini-step-back": ((1400, 1100), {"az": 145, "el": 14, "dist": 830, "ty": 125, "explode": 0.5, "show": ["shell", "faceplate", "backplate", "holder", "grill", "speaker", "camclip", "camcradle", "camera", "display"], "floorOn": False, "pale": True}),
    "mini-step-stand": ((1400, 1100), {"az": -30, "el": 6, "dist": 640, "ty": 40, "explode": 0.0}),
}


def snap(page: Page, size: tuple[int, int], options: dict[str, object]) -> Image.Image:
    page.set_viewport_size({"width": size[0], "height": size[1]})
    page.reload()
    page.wait_for_function("window.ready === true", timeout=15_000)
    data = page.evaluate(f"(shot({json.dumps(options)}), document.querySelector('canvas').toDataURL('image/png'))")
    return Image.open(io.BytesIO(base64.b64decode(data.split(",")[1])))


def render(name: str, url: str, dry_run: bool) -> str:
    size, options = SHOTS[name]
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(args=["--use-angle=d3d11", "--enable-gpu"])
        page = browser.new_page()
        page.on("pageerror", lambda error: log.error(f"page error: {error}"))
        page.goto(url)
        image = snap(page, size, options)
        browser.close()
    image = image.convert("RGBA")
    left, top, right, bottom = image.getbbox()
    image = image.crop((max(left - 30, 0), max(top - 30, 0), min(right + 30, image.width), min(bottom + 30, image.height)))
    if not dry_run:
        image.save(OUT_DIR / f"{name}.webp", quality=86, method=4)
    return f"{name}: {image.size}"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://localhost:5199/")
    parser.add_argument("--only", nargs="*", default=None)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    names = [name for name in SHOTS if not args.only or name in args.only]
    with ThreadPoolExecutor(3) as pool:
        for line in pool.map(lambda name: render(name, args.url, args.dry_run), names):
            log.info(line)


if __name__ == "__main__":
    main()
