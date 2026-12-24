"""Letter-size sheet of film-style HAL 9000 nameplate stickers, as vector PDF."""
from __future__ import annotations

import argparse
import logging
from dataclasses import dataclass
from pathlib import Path

from reportlab.lib.colors import CMYKColor, Color
from reportlab.lib.pagesizes import letter
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas

log = logging.getLogger("stickers")

BLUE: Color = CMYKColor(1.0, 0.65, 0.0, 0.10)
BLACK: Color = CMYKColor(0, 0, 0, 1)
WHITE: Color = CMYKColor(0, 0, 0, 0)
FONT = "NameplateBold"
ARIAL_CAP_HEIGHT = 0.716
CAP_FRACTION = 0.58  # letter height / plate height
BLEED = 1.0  # mm of colour past the cut line
TICK_GAP = 0.5
TICK_LEN = 3.0
PAGE_MARGIN = 14.0


@dataclass(frozen=True)
class Size:
    width: float  # mm, finished
    height: float
    columns: int
    rows: int
    note: str


SIZES: tuple[Size, ...] = (
    Size(40, 8, 3, 4, "mini case"),
    Size(35, 7, 3, 2, "mini case, smaller"),
    Size(50, 10, 3, 2, "mini case, large"),
    Size(60, 12, 2, 3, "full-size HAL"),
)


def draw_text(c: Canvas, text: str, center_x: float, center_y: float, cap_height: float) -> None:
    font_size = cap_height * mm / ARIAL_CAP_HEIGHT
    c.setFillColor(WHITE)
    c.setFont(FONT, font_size)
    c.drawCentredString(center_x * mm, (center_y - cap_height / 2) * mm, text)


def draw_ticks(c: Canvas, x: float, y: float, size: Size) -> None:
    c.setStrokeColor(BLACK)
    c.setLineWidth(0.25)
    offset = BLEED + TICK_GAP
    for edge_x in (x, x + size.width):
        for start, sign in ((y - offset, -1), (y + size.height + offset, 1)):
            c.line(edge_x * mm, start * mm, edge_x * mm, (start + sign * TICK_LEN) * mm)
    for edge_y in (y, y + size.height):
        for start, sign in ((x - offset, -1), (x + size.width + offset, 1)):
            c.line(start * mm, edge_y * mm, (start + sign * TICK_LEN) * mm, edge_y * mm)


def draw_plate(c: Canvas, x: float, y: float, size: Size) -> None:
    """Draw one plate whose finished lower-left corner is at (x, y) mm."""
    half = size.width / 2
    full_height = size.height + 2 * BLEED
    c.setFillColor(BLACK)
    c.rect((x + half) * mm, (y - BLEED) * mm, (half + BLEED) * mm, full_height * mm, stroke=0, fill=1)
    c.setFillColor(BLUE)
    c.rect((x - BLEED) * mm, (y - BLEED) * mm, (half + BLEED) * mm, full_height * mm, stroke=0, fill=1)
    cap_height = size.height * CAP_FRACTION
    middle = y + size.height / 2
    draw_text(c, "HAL", x + half / 2, middle, cap_height)
    draw_text(c, "9000", x + half * 1.5, middle, cap_height)
    draw_ticks(c, x, y, size)


def draw_sheet(output: Path, font_path: Path) -> None:
    pdfmetrics.registerFont(TTFont(FONT, str(font_path)))
    c = Canvas(str(output), pagesize=letter)
    c.setTitle("HAL 9000 nameplate stickers")
    c.setViewerPreference("PrintScaling", "None")
    page_height = letter[1] / mm
    pitch_gap = 2 * (BLEED + TICK_GAP + TICK_LEN) + 1
    top = page_height - PAGE_MARGIN
    for size in SIZES:
        c.setFillColor(BLACK)
        c.setFont("Helvetica", 7)
        c.drawString(PAGE_MARGIN * mm, top * mm, f"{size.width:g} x {size.height:g} mm  -  {size.note}")
        top -= 6
        for row in range(size.rows):
            for column in range(size.columns):
                x = PAGE_MARGIN + 5 + column * (size.width + pitch_gap)
                draw_plate(c, x, top - size.height - row * (size.height + pitch_gap), size)
        top -= size.rows * (size.height + pitch_gap) + 1
    if top < 14:
        raise ValueError(f"sheet overflows: {top:.1f} mm left at the bottom")
    c.setFillColor(BLACK)
    c.setFont("Helvetica", 7)
    c.rect(PAGE_MARGIN * mm, 9 * mm, 50 * mm, 0.3 * mm, stroke=0, fill=1)
    c.drawString((PAGE_MARGIN + 52) * mm, 8.3 * mm, "50 mm - if this measures short, print at 100 % / Actual size")
    c.save()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path(__file__).with_name("hal9000_stickers_letter.pdf"))
    parser.add_argument("--font", type=Path, default=Path("C:/Windows/Fonts/arialbd.ttf"))
    parser.add_argument("--dry-run", action="store_true", help="list the sizes without writing the PDF")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    for size in SIZES:
        log.info("%d x %g x %g mm (%s)", size.columns * size.rows, size.width, size.height, size.note)
    if args.dry_run:
        return
    draw_sheet(args.output, args.font)
    log.info("wrote %s", args.output)


if __name__ == "__main__":
    main()
