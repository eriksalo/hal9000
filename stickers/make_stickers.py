"""Film-style HAL 9000 nameplate stickers as vector PDFs.

Writes a full-sheet version and two that use a single label of a white Avery 5160 sheet
(the filament label stock): one sticker centred on the label, or two filling it.

A laser prints no white: the letters are bare stock, so use white labels, not clear ones.
"""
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
TICK_LEN = 1.5

# Avery 5160, 3 columns x 10 rows, mm. Rows touch; columns have a gap.
LABEL_W = 2.625 * 25.4
LABEL_H = 25.4
LABEL_LEFT = 0.1875 * 25.4
LABEL_TOP = 0.5 * 25.4
LABEL_PITCH_X = 2.75 * 25.4
COLUMNS = ("left", "center", "right")
ROWS = 10


@dataclass(frozen=True)
class Size:
    width: float  # mm, finished
    height: float


# label_full_w x label_full_h in mini_case.py, and that times its 0.70 scale
FULL = Size(93.0, 18.0)
MINI = Size(65.1, 12.6)


def draw_text(c: Canvas, text: str, center_x: float, center_y: float, cap_height: float) -> None:
    c.setFillColor(WHITE)
    c.setFont(FONT, cap_height * mm / ARIAL_CAP_HEIGHT)
    c.drawCentredString(center_x * mm, (center_y - cap_height / 2) * mm, text)


def draw_ticks(c: Canvas, size: Size, rows: int) -> None:
    c.setStrokeColor(BLACK)
    c.setLineWidth(0.25)
    near, far = BLEED + TICK_GAP, BLEED + TICK_GAP + TICK_LEN
    height = rows * size.height
    for x in (0.0, size.width):
        c.line(x * mm, -near * mm, x * mm, -far * mm)
        c.line(x * mm, (height + near) * mm, x * mm, (height + far) * mm)
    for row in range(rows + 1):
        y = row * size.height
        c.line(-near * mm, y * mm, -far * mm, y * mm)
        c.line((size.width + near) * mm, y * mm, (size.width + far) * mm, y * mm)


def draw_stack(c: Canvas, x: float, y: float, size: Size, rows: int) -> None:
    """Draw `rows` plates that share cut lines, finished lower-left corner at (x, y) mm."""
    c.saveState()
    c.translate(x * mm, y * mm)
    half, height = size.width / 2, rows * size.height
    c.setFillColor(BLACK)
    c.rect(half * mm, -BLEED * mm, (half + BLEED) * mm, (height + 2 * BLEED) * mm, stroke=0, fill=1)
    c.setFillColor(BLUE)
    c.rect(-BLEED * mm, -BLEED * mm, (half + BLEED) * mm, (height + 2 * BLEED) * mm, stroke=0, fill=1)
    for row in range(rows):
        middle = (row + 0.5) * size.height
        draw_text(c, "HAL", half / 2, middle, size.height * CAP_FRACTION)
        draw_text(c, "9000", half * 1.5, middle, size.height * CAP_FRACTION)
    draw_ticks(c, size, rows)
    c.restoreState()


def label_origin(row: int, column: str) -> tuple[float, float]:
    """Lower-left corner of a label, mm from the page's lower left; rows count from 1 at the top."""
    return LABEL_LEFT + COLUMNS.index(column) * LABEL_PITCH_X, letter[1] / mm - LABEL_TOP - row * LABEL_H


def fill_label(c: Canvas, x: float, y: float, count: int) -> None:
    """Centre `count` stickers on the label at (x, y); colour is clipped to the label's rows."""
    c.saveState()
    clip = c.beginPath()
    clip.rect(0, y * mm, letter[0], LABEL_H * mm)
    c.clipPath(clip, stroke=0, fill=0)
    draw_stack(c, x + (LABEL_W - MINI.width) / 2, y + (LABEL_H - count * MINI.height) / 2, MINI, rows=count)
    c.restoreState()


def draw_label_outlines(c: Canvas) -> None:
    c.setStrokeColor(BLACK)
    c.setLineWidth(0.4)
    for row in range(1, ROWS + 1):
        for column in COLUMNS:
            x, y = label_origin(row, column)
            c.roundRect(x * mm, y * mm, LABEL_W * mm, LABEL_H * mm, 2 * mm)


def new_canvas(output: Path, title: str) -> Canvas:
    c = Canvas(str(output), pagesize=letter)
    c.setTitle(title)
    c.setViewerPreference("PrintScaling", "None")
    return c


def draw_ruler(c: Canvas, x: float, y: float) -> None:
    c.setFillColor(BLACK)
    c.rect(x * mm, y * mm, 50 * mm, 0.3 * mm, stroke=0, fill=1)
    c.setFont("Helvetica", 7)
    c.drawString((x + 52) * mm, (y - 0.7) * mm, "50 mm - if this measures short, print at 100 % / Actual size")


def write_full_sheet(output: Path) -> None:
    c = new_canvas(output, "HAL 9000 nameplates, full sheet")
    draw_stack(c, 20, 145, MINI, rows=9)
    draw_stack(c, 110, 145, MINI, rows=9)
    draw_stack(c, 20, 30, FULL, rows=5)
    draw_ruler(c, 20, 12)
    c.save()


def write_label_sheet(output: Path, x: float, y: float, count: int, outlines: bool = False) -> None:
    c = new_canvas(output, f"HAL 9000 nameplate, {count} on one Avery 5160 label")
    fill_label(c, x, y, count)
    if outlines:
        draw_label_outlines(c)
        draw_ruler(c, 20, 6)
    c.save()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", type=Path, default=Path(__file__).parent)
    parser.add_argument("--font", type=Path, default=Path("C:/Windows/Fonts/arialbd.ttf"))
    parser.add_argument("--row", type=int, choices=range(1, ROWS + 1), default=1, help="label row, 1 = top")
    parser.add_argument("--col", choices=COLUMNS, default="center", help="outer columns lose cut marks at the page edge")
    parser.add_argument("--offset-x", type=float, default=0.0, help="move the label art right, mm")
    parser.add_argument("--offset-y", type=float, default=0.0, help="move the label art up, mm")
    parser.add_argument("--dry-run", action="store_true", help="print what would be written")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")

    full = args.out / "hal9000_stickers_letter.pdf"
    one = args.out / "hal9000_avery5160_1_per_label.pdf"
    two = args.out / "hal9000_avery5160_2_per_label.pdf"
    test = args.out / "hal9000_avery5160_TEST_plain_paper.pdf"
    log.info(f"{full}: 18 mini, 5 full-size")
    log.info(f"{one}, {two}, {test}: label at row {args.row} {args.col}")
    if args.dry_run:
        return
    pdfmetrics.registerFont(TTFont(FONT, str(args.font)))
    write_full_sheet(full)
    x, y = label_origin(args.row, args.col)
    x, y = x + args.offset_x, y + args.offset_y
    write_label_sheet(one, x, y, count=1)
    write_label_sheet(two, x, y, count=2)
    write_label_sheet(test, x, y, count=1, outlines=True)


if __name__ == "__main__":
    main()
