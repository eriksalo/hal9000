"""Cut the finished HAL out of its desk photo for the dark hero (transparent WebP, no EXIF).

    python cutout_hero.py --src "path/to/photos" [--dry-run]
"""
from __future__ import annotations

import argparse
import logging
from pathlib import Path

from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageOps

log = logging.getLogger("cutout_hero")
PHOTO = Path("2026_12_19_Hal9000") / "2026_12_19_Hal9000_2.jpg"
OUT_DIR = Path(__file__).parent.parent / "public" / "img"
# Outline of the device, traced at 1650 x 2200.
TRACE_SIZE = (1650, 2200)
OUTLINE: tuple[tuple[float, float], ...] = (
    (521, 155), (1068, 143), (1057, 420), (1031, 930), (1005, 1450), (1008, 1563), (1009, 1645), (1007, 1687),
    (1001, 1691), (997, 1795), (1000, 1823), (1002, 1850), (1002, 1882), (986, 1941), (954, 1995), (904, 2044),
    (845, 2078), (778, 2094), (714, 2094), (642, 2075), (574, 2034), (525, 1981), (500, 1927), (494, 1868),
    (502, 1804), (512, 1770), (512, 1755), (559, 1608), (564, 1606), (561, 1450), (544, 930), (527, 420),
)


def cut_out(source: Path) -> Image.Image:
    image = ImageOps.exif_transpose(Image.open(source)).convert("RGB")
    scale = image.width / TRACE_SIZE[0]
    mask = Image.new("L", image.size, 0)
    ImageDraw.Draw(mask).polygon([(x * scale, y * scale) for x, y in OUTLINE], fill=255)
    mask = mask.filter(ImageFilter.MinFilter(5)).filter(ImageFilter.GaussianBlur(1.6))
    image = ImageEnhance.Contrast(image).enhance(1.16)
    image = ImageEnhance.Brightness(image).enhance(0.88)
    image.putalpha(mask)
    return image.crop(tuple(int(v * scale) for v in (480, 130, 1085, 2110)))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--src", type=Path, required=True)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    image = cut_out(args.src / PHOTO)
    image.thumbnail((900, 1900), Image.Resampling.LANCZOS)
    log.info(f"hal-cutout: {image.size}")
    if not args.dry_run:
        clean = Image.new("RGBA", image.size)
        clean.paste(image)
        clean.save(OUT_DIR / "hal-cutout.webp", quality=88, method=5)


if __name__ == "__main__":
    main()
