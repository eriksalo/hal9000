"""Crop, downscale and strip metadata from the build photos.

The originals live in a private photo library and show monitors in the background, so every
published photo is an explicit crop of the build itself. Output has no EXIF (no GPS).

    python prep_photos.py --src "path/to/photos" [--dry-run]
"""
from __future__ import annotations

import argparse
import logging
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageOps

log = logging.getLogger("prep_photos")
OUT_DIR = Path(__file__).parent.parent / "public" / "img"


@dataclass(frozen=True)
class Photo:
    name: str
    folder: str
    index: int
    crop: tuple[float, float, float, float]  # left, top, right, bottom as fractions
    rotate: int = 0  # degrees counter-clockwise, after the crop
    max_side: int = 1500


PHOTOS: tuple[Photo, ...] = (
    Photo("kit-box", "2026_01_07_Hal9000", 1, (0.17, 0.0, 0.69, 0.87), 180),
    Photo("decal-caliper", "2026_01_16_Hal9000", 4, (0.0, 0.0, 1.0, 1.0)),
    Photo("frame-back-bare", "2026_01_17_Hal9000", 1, (0.0, 0.25, 1.0, 0.76)),
    Photo("frame-front-bare", "2026_01_17_Hal9000", 2, (0.0, 0.2, 1.0, 0.78)),
    Photo("carrier-front", "2026_01_21_Hal9000", 1, (0.0, 0.0, 0.85, 0.75)),
    Photo("carrier-back", "2026_01_21_Hal9000", 2, (0.1, 0.08, 0.9, 0.95)),
    Photo("inside-v1", "2026_01_23_Hal9000", 1, (0.36, 0.0, 0.85, 1.0)),
    Photo("display-back", "2026_01_24_Hal9000", 3, (0.0, 0.12, 0.95, 1.0)),
    Photo("mini-dome-test", "2026_02_17_MiniHal9000", 1, (0.1, 0.3, 0.9, 0.83)),
    Photo("paint-silver", "2026_11_25_HAL9000", 5, (0.17, 0.08, 0.82, 0.97)),
    Photo("speaker-fit", "2026_11_28_HAL9000", 1, (0.12, 0.0, 0.92, 1.0)),
    Photo("carrier-wired", "2026_12_19_Hal9000", 1, (0.12, 0.14, 0.655, 1.0)),
    Photo("finished-front", "2026_12_19_Hal9000", 2, (0.22, 0.03, 0.75, 0.97)),
    Photo("finished-back", "2026_12_19_Hal9000", 3, (0.12, 0.08, 0.7, 0.98)),
    Photo("finished-side", "2026_12_19_Hal9000", 4, (0.12, 0.08, 0.74, 0.98)),
    Photo("eye-close", "2026_12_19_Hal9000", 6, (0.22, 0.0, 0.76, 0.78)),
)


def prepare(photo: Photo, src: Path, dry_run: bool) -> str:
    source = src / photo.folder / f"{photo.folder}_{photo.index}.jpg"
    image = Image.open(source)
    image.draft("RGB", (3600, 3600))
    image = ImageOps.exif_transpose(image).convert("RGB")
    left, top, right, bottom = photo.crop
    image = image.crop((int(left * image.width), int(top * image.height), int(right * image.width), int(bottom * image.height)))
    if photo.rotate:
        image = image.rotate(photo.rotate, expand=True)
    image.thumbnail((photo.max_side, photo.max_side), Image.Resampling.LANCZOS)
    if not dry_run:
        # a fresh image carries no metadata over
        clean = Image.new("RGB", image.size)
        clean.paste(image)
        clean.save(OUT_DIR / f"{photo.name}.webp", quality=80, method=5)
    return f"{photo.name}: {image.width}x{image.height}"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--src", type=Path, required=True)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    with ThreadPoolExecutor(6) as pool:
        for line in pool.map(lambda photo: prepare(photo, args.src, args.dry_run), PHOTOS):
            log.info(line)


if __name__ == "__main__":
    main()
