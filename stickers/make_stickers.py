"""Film-style HAL 9000 nameplate stickers as vector PDFs.

Writes a full-sheet version and two that use a single label of a white Avery 5160 sheet
(the filament label stock): one sticker centred on the label, or two filling it.

The art (hal_label_art.json) is traced from a photo of the kit decal: outlined letters, HAL against
the divide, black field framed in blue on three sides.

A laser prints no white: the letters are bare stock. White labels go on any faceplate. The clear
version (one 4 x 3.33" label of a 6-up sheet) is for the faceplate with the white inlay: the inlay is
the visible label, and the sticker is larger all round so its edge disappears on the black.
"""
from __future__ import annotations

import argparse
import json
import logging
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from reportlab.lib.colors import Color, HexColor, black, white
from reportlab.lib.pagesizes import letter
from reportlab.lib.units import mm
from reportlab.pdfgen.canvas import Canvas

log = logging.getLogger("stickers")

BLUE: Color = HexColor(0x5C9EDA)  # decal blue, white-balanced against its white letters
BLACK: Color = black
WHITE: Color = white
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


# Clear 6-up sheet of 4 x 3.33" labels (Avery 5164 layout), mm
CLEAR_W = 4.0 * 25.4
CLEAR_H = 10.0 / 3 * 25.4
CLEAR_LEFT = 0.15625 * 25.4
CLEAR_TOP = 0.5 * 25.4
CLEAR_PITCH_X = 4.1875 * 25.4


@dataclass(frozen=True)
class Size:
    width: float  # mm, finished
    height: float


# label_full_w x label_full_h in mini_case.py, and that times its 0.70 scale
FULL = Size(93.0, 18.0)
MINI = Size(65.1, 12.6)
CLEAR_OVERLAP = Size(1.0, 0.5)  # per side past the white inlay, label_overlap in mini_case.py
CLEAR = Size(MINI.width + 2 * CLEAR_OVERLAP.width, MINI.height + 2 * CLEAR_OVERLAP.height)


@dataclass(frozen=True)
class Art:
    """Label art in mm on the full-size decal, y down."""

    width: float
    height: float
    stroke: float
    black: tuple[float, float, float, float]  # x0, y0, x1, y1
    outlines: tuple[tuple[tuple[float, float], ...], ...]  # closed stroke centrelines


def load_art(path: Path) -> Art:
    raw = json.loads(path.read_text(encoding="utf-8"))
    outlines = tuple(tuple(map(tuple, ring)) for rings in raw["glyphs"].values() for ring in rings)
    return Art(raw["width"], raw["height"], raw["stroke"], tuple(raw["black"]), outlines)


def draw_art(c: Canvas, art: Art, size: Size, y: float) -> None:
    """Black field and outlined letters of one plate; the blue is already down."""
    c.saveState()
    c.translate(0, (y + size.height) * mm)
    c.scale(size.width / art.width * mm, -size.height / art.height * mm)
    x0, y0, x1, y1 = art.black
    c.setFillColor(BLACK)
    c.rect(x0, y0, x1 - x0, y1 - y0, stroke=0, fill=1)
    c.setStrokeColor(WHITE)
    c.setLineWidth(art.stroke)
    c.setLineJoin(0)
    path = c.beginPath()
    for ring in art.outlines:
        path.moveTo(*ring[0])
        for point in ring[1:]:
            path.lineTo(*point)
        path.close()
    c.drawPath(path, stroke=1, fill=0)
    c.restoreState()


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


def draw_stack(c: Canvas, art: Art, x: float, y: float, size: Size, rows: int) -> None:
    """Draw `rows` plates that share cut lines, finished lower-left corner at (x, y) mm."""
    c.saveState()
    c.translate(x * mm, y * mm)
    c.setFillColor(BLUE)
    full_height = rows * size.height + 2 * BLEED
    c.rect(-BLEED * mm, -BLEED * mm, (size.width + 2 * BLEED) * mm, full_height * mm, stroke=0, fill=1)
    for row in range(rows):
        draw_art(c, art, size, row * size.height)
    draw_ticks(c, size, rows)
    c.restoreState()


def label_origin(row: int, column: str) -> tuple[float, float]:
    """Lower-left corner of a label, mm from the page's lower left; rows count from 1 at the top."""
    return LABEL_LEFT + COLUMNS.index(column) * LABEL_PITCH_X, letter[1] / mm - LABEL_TOP - row * LABEL_H


def fill_label(c: Canvas, art: Art, x: float, y: float, count: int) -> None:
    """Centre `count` stickers on the label at (x, y); colour is clipped to the label's rows."""
    c.saveState()
    clip = c.beginPath()
    clip.rect(0, y * mm, letter[0], LABEL_H * mm)
    c.clipPath(clip, stroke=0, fill=0)
    draw_stack(c, art, x + (LABEL_W - MINI.width) / 2, y + (LABEL_H - count * MINI.height) / 2, MINI, rows=count)
    c.restoreState()


def draw_label_outlines(c: Canvas) -> None:
    c.setStrokeColor(BLACK)
    c.setLineWidth(0.4)
    for row in range(1, ROWS + 1):
        for column in COLUMNS:
            x, y = label_origin(row, column)
            c.roundRect(x * mm, y * mm, LABEL_W * mm, LABEL_H * mm, 2 * mm)


def draw_clear_stack(c: Canvas, art: Art, x: float, y: float, rows: int, upright: bool = False) -> None:
    """Oversize stickers for the white inlay, sharing cut lines; the edge of the blue is the cut line."""
    size = CLEAR
    c.saveState()
    c.translate((x + (rows * size.height if upright else 0)) * mm, y * mm)
    if upright:
        c.rotate(90)
    c.setFillColor(BLUE)
    c.rect(0, 0, size.width * mm, rows * size.height * mm, stroke=0, fill=1)
    c.setStrokeColor(BLACK)
    c.setLineWidth(0.25)
    for row in range(rows):
        c.saveState()
        c.translate(CLEAR_OVERLAP.width * mm, 0)
        draw_art(c, art, MINI, row * size.height + CLEAR_OVERLAP.height)
        c.restoreState()
        if row:
            for start, end in ((-1.3, -0.3), (size.width + 0.3, size.width + 1.3)):
                c.line(start * mm, row * size.height * mm, end * mm, row * size.height * mm)
    c.restoreState()


def clear_origin(position: int) -> tuple[float, float]:
    """Lower-left corner of clear label 1..6 (left to right, top to bottom), mm."""
    row, column = divmod(position - 1, 2)
    return CLEAR_LEFT + column * CLEAR_PITCH_X, letter[1] / mm - CLEAR_TOP - (row + 1) * CLEAR_H


def fill_clear_label(c: Canvas, art: Art, position: int, offset: tuple[float, float]) -> None:
    """Eight stickers, the most that fit: six lying down, two standing beside them."""
    x, y = clear_origin(position)
    x, y = x + offset[0], y + offset[1]
    side = 2.4
    draw_clear_stack(c, art, x + side, y + (CLEAR_H - 6 * CLEAR.height) / 2, rows=6)
    draw_clear_stack(c, art, x + CLEAR_W - side - 2 * CLEAR.height, y + (CLEAR_H - CLEAR.width) / 2, rows=2, upright=True)


def write_clear_sheet(
    output: Path, art: Art, positions: Sequence[int], offset: tuple[float, float], outlines: bool = False
) -> None:
    c = new_canvas(output, "HAL 9000 nameplates for the white inlay, clear 4 x 3.33 in label")
    for position in positions:
        fill_clear_label(c, art, position, offset)
    if outlines:
        c.setStrokeColor(BLACK)
        c.setLineWidth(0.4)
        for label in range(1, 7):
            left, bottom = clear_origin(label)
            c.roundRect(left * mm, bottom * mm, CLEAR_W * mm, CLEAR_H * mm, 2 * mm)
        draw_ruler(c, 20, 6)
    c.save()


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


def write_full_sheet(output: Path, art: Art) -> None:
    c = new_canvas(output, "HAL 9000 nameplates, full sheet")
    draw_stack(c, art, 20, 145, MINI, rows=9)
    draw_stack(c, art, 110, 145, MINI, rows=9)
    draw_stack(c, art, 20, 30, FULL, rows=5)
    draw_ruler(c, 20, 12)
    c.save()


def write_label_sheet(output: Path, art: Art, x: float, y: float, count: int, outlines: bool = False) -> None:
    c = new_canvas(output, f"HAL 9000 nameplate, {count} on one Avery 5160 label")
    fill_label(c, art, x, y, count)
    if outlines:
        draw_label_outlines(c)
        draw_ruler(c, 20, 6)
    c.save()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", type=Path, default=Path(__file__).parent)
    parser.add_argument("--art", type=Path, default=Path(__file__).with_name("hal_label_art.json"))
    parser.add_argument("--row", type=int, choices=range(1, ROWS + 1), default=1, help="label row, 1 = top")
    parser.add_argument("--col", choices=COLUMNS, default="center", help="outer columns lose cut marks at the page edge")
    parser.add_argument("--clear-position", type=int, choices=range(1, 7), default=1, help="clear label to fill, 1 = top left, 2 = top right")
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
    clear = args.out / "hal9000_clear_6up.pdf"
    clear_test = args.out / "hal9000_clear_6up_TEST_plain_paper.pdf"
    clear_full = args.out / "hal9000_clear_6up_FULL_SHEET.pdf"
    log.info(f"{clear}, {clear_test}: 8 on clear label {args.clear_position}; {clear_full}: 48 on all six")
    if args.dry_run:
        return
    art = load_art(args.art)
    write_full_sheet(full, art)
    x, y = label_origin(args.row, args.col)
    x, y = x + args.offset_x, y + args.offset_y
    write_label_sheet(one, art, x, y, count=1)
    write_label_sheet(two, art, x, y, count=2)
    write_label_sheet(test, art, x, y, count=1, outlines=True)
    offset = (args.offset_x, args.offset_y)
    write_clear_sheet(clear, art, [args.clear_position], offset)
    write_clear_sheet(clear_full, art, range(1, 7), offset)
    write_clear_sheet(clear_test, art, range(1, 7), offset, outlines=True)


if __name__ == "__main__":
    main()
