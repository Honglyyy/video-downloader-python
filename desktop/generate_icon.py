#!/usr/bin/env python3
"""Generate crisp multi-resolution MediaDrop Windows (.ico) and PNG icons."""

from __future__ import annotations

from pathlib import Path
from PIL import Image, ImageDraw

DESKTOP_DIR = Path(__file__).resolve().parent


def render_icon_image(size: int = 256) -> Image.Image:
    im = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(im)
    pad = max(2, size // 32)
    rad = max(6, size // 5)
    stroke = max(2, size // 22)
    draw.rounded_rectangle(
        [pad, pad, size - pad, size - pad],
        radius=rad,
        fill=(17, 26, 46, 255),
        outline=(99, 102, 241, 255),
        width=stroke,
    )
    cx = size // 2
    arrow_w = max(3, size // 14)
    # Vertical shaft
    draw.line([(cx, int(size * 0.22)), (cx, int(size * 0.62))], fill=(255, 255, 255, 255), width=arrow_w)
    # Arrow head
    draw.line(
        [(int(size * 0.33), int(size * 0.47)), (cx, int(size * 0.64)), (int(size * 0.67), int(size * 0.47))],
        fill=(6, 182, 212, 255),
        width=arrow_w,
    )
    # Base tray line
    draw.line(
        [(int(size * 0.25), int(size * 0.78)), (int(size * 0.75), int(size * 0.78))],
        fill=(16, 185, 129, 255),
        width=arrow_w,
    )
    return im


def generate_icons() -> tuple[Path, Path]:
    im = render_icon_image(256)
    ico_path = DESKTOP_DIR / "mediadrop.ico"
    png_path = DESKTOP_DIR / "mediadrop.png"
    im.save(png_path, format="PNG")
    im.save(
        ico_path,
        format="ICO",
        sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)],
    )
    return ico_path, png_path


if __name__ == "__main__":
    ico, png = generate_icons()
    print(f"Generated {ico} and {png}")
