"""Check the built site: internal links, anchors and files, page errors, sideways overflow, external links.

    npm run build && npx astro preview --port 4399 &
    python tools/check_site.py [--external] [--shots DIR]
"""
from __future__ import annotations

import argparse
import logging
import re
import sys
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from html import unescape
from pathlib import Path
from urllib.parse import unquote, urldefrag

from playwright.sync_api import sync_playwright

log = logging.getLogger("check_site")
DIST = Path(__file__).parent.parent / "dist"
WIDTHS = {"desktop": (1440, 900), "tablet": (820, 1100), "phone": (375, 812)}


def page_url(path: Path) -> str:
    relative = path.relative_to(DIST).as_posix()
    return "/" + relative.removesuffix("index.html")


def target_file(url: str) -> Path:
    path = DIST / unquote(url).lstrip("/")
    return path / "index.html" if url.endswith("/") else path


def check_links(pages: list[Path]) -> tuple[list[str], set[str]]:
    problems: list[str] = []
    external: set[str] = set()
    for page in pages:
        html = page.read_text(encoding="utf-8")
        for raw in re.findall(r'(?:href|src|poster)="([^"]+)"', html):
            link = unescape(raw)
            if link.startswith("http"):
                external.add(urldefrag(link).url)
                continue
            if link.startswith(("mailto:", "data:")):
                continue
            url, anchor = urldefrag(link)
            target = target_file(url) if url else page
            if not target.is_file():
                problems.append(f"{page_url(page)}: missing {link}")
            elif anchor and f'id="{anchor}"' not in target.read_text(encoding="utf-8"):
                problems.append(f"{page_url(page)}: no anchor {link}")
    return problems, external


def check_external(url: str) -> str | None:
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (site link check)"})
    try:
        with urllib.request.urlopen(request, timeout=15):
            return None
    except urllib.error.HTTPError as error:
        return f"{error.code} {url}"
    except (urllib.error.URLError, TimeoutError, ConnectionError) as error:
        return f"{error} {url}"


def check_width(job: tuple[str, list[str], str, Path | None]) -> list[str]:
    name, urls, base, shots = job
    width, height = WIDTHS[name]
    problems: list[str] = []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": width, "height": height})
        page.on("pageerror", lambda error: problems.append(f"{name} {page.url}: {error}"))
        page.on("console", lambda message: problems.append(f"{name} {page.url}: {message.text}") if message.type == "error" else None)
        for url in urls:
            page.goto(base + url, wait_until="load")
            overflow = page.evaluate("document.documentElement.scrollWidth - innerWidth")
            if overflow > 0:
                problems.append(f"{name} {url}: {overflow}px too wide")
            if shots:
                page.evaluate("document.querySelectorAll('img[loading=lazy]').forEach((i) => { i.loading = 'eager'; })")
                page.wait_for_function("[...document.images].filter((i) => i.src).every((i) => i.complete)", timeout=8000)
                page.screenshot(path=shots / f"{name}{url.replace('/', '_')}.png", full_page=True)
        browser.close()
    return problems


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--base", default="http://localhost:4399")
    parser.add_argument("--external", action="store_true", help="also request every external link")
    parser.add_argument("--shots", type=Path, help="save full-page screenshots here")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    pages = sorted(DIST.rglob("*.html"))
    problems, external = check_links(pages)
    urls = [page_url(page) for page in pages if page.name == "index.html"]
    if args.shots:
        args.shots.mkdir(parents=True, exist_ok=True)
    with ThreadPoolExecutor(len(WIDTHS)) as pool:
        for found in pool.map(check_width, [(name, urls, args.base, args.shots) for name in WIDTHS]):
            problems += found
    if args.external:
        with ThreadPoolExecutor(12) as pool:
            for result in pool.map(check_external, sorted(external)):
                if result:
                    log.warning(f"external: {result}")
    for problem in problems:
        log.error(problem)
    log.info(f"{len(pages)} pages, {len(external)} external links, {len(problems)} problems")
    sys.exit(1 if problems else 0)


if __name__ == "__main__":
    main()
