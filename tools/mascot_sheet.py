#!/usr/bin/env python3
"""Render check for the Hive mascots and their moods (UP-61).

Rasterises every ``web/src/assets/mascots/*.svg`` in the four moods (the eyes inside each file's
``visor`` group are swapped for the paths in ``web/src/ui/mood.ts``) on the dark and light
grounds, at 48 and 128 px, and writes ``docs/brand/mascot-moods.png``.

Run:
    uv run --with cairosvg --with pillow --python 3.12 tools/mascot_sheet.py

Offline and deterministic: it reads only checked-in files.
"""

from __future__ import annotations

import io
import re
from pathlib import Path

import cairosvg
from PIL import Image, ImageDraw, ImageFont

REPO = Path(__file__).resolve().parent.parent
MASCOTS = REPO / "web" / "src" / "assets" / "mascots"
MOOD_TS = REPO / "web" / "src" / "ui" / "mood.ts"
OUT = REPO / "docs" / "brand" / "mascot-moods.png"
FONT = Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf")

GROUNDS = (("dark", "#0C252B", "#FFF1D2"), ("light", "#FAF8F2", "#0C252B"))
SIZES = (48, 128)
LABEL_W = 150
PAD = 10


def mood_eyes() -> dict[str, str]:
    block = MOOD_TS.read_text(encoding="utf-8").split("export const EYES", 1)[1].split("};", 1)[0]
    return dict(re.findall(r'(\w+): "([^"]+)"', block))


def with_eyes(svg: str, eyes: str) -> str:
    return re.sub(r'(<path id="eyes"[^>]* d=")[^"]+(")', lambda m: m.group(1) + eyes + m.group(2), svg, count=1)


def render(svg: str, size: int, background: str) -> Image.Image:
    png = cairosvg.svg2png(bytestring=svg.encode(), output_width=size, output_height=size,
                           background_color=background)
    return Image.open(io.BytesIO(png)).convert("RGB")


def main() -> None:
    eyes = mood_eyes()
    moods = list(eyes)
    files = sorted(MASCOTS.glob("*.svg"))
    font = ImageFont.truetype(str(FONT), 14) if FONT.exists() else ImageFont.load_default()
    cell = sum(SIZES) + PAD * (len(SIZES) + 1)
    row_h = max(SIZES) + 2 * PAD
    width = LABEL_W + len(GROUNDS) * len(moods) * cell
    height = 30 + len(files) * row_h
    sheet = Image.new("RGB", (width, height), "#FFFFFF")
    draw = ImageDraw.Draw(sheet)
    x = LABEL_W
    for ground, _, _ in GROUNDS:
        for mood in moods:
            draw.text((x + PAD, 8), f"{mood} / {ground}", fill="#0C252B", font=font)
            x += cell
    for row, path in enumerate(files):
        svg = path.read_text(encoding="utf-8")
        if 'id="eyes"' not in svg:
            raise SystemExit(f"{path.name}: no eyes path in a visor group")
        y = 30 + row * row_h
        draw.text((PAD, y + row_h // 2 - 8), path.stem, fill="#0C252B", font=font)
        x = LABEL_W
        for _, bg, _ in GROUNDS:
            for mood in moods:
                draw.rectangle((x, y, x + cell - 1, y + row_h - 1), fill=bg)
                cx = x + PAD
                for size in SIZES:
                    sheet.paste(render(with_eyes(svg, eyes[mood]), size, bg), (cx, y + PAD + max(SIZES) - size))
                    cx += size + PAD
                x += cell
    OUT.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(OUT, optimize=True)
    print(f"wrote {OUT.relative_to(REPO)} ({len(files)} mascots x {len(moods)} moods)")


if __name__ == "__main__":
    main()
