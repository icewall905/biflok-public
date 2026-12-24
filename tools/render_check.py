#!/usr/bin/env python3
"""Render-check contact sheet for the Biflok brand marks (SW-A05).

Rasterises every logo in ``web/brand/`` (and the simple mark in
``web/src/assets/biflok-mark-simple.svg``) at
16/32/48/64/128/192/512 px with cairosvg and composes
``docs/brand/render-check.png``: one row per asset, and for every size a group
of three background columns (transparent checkerboard, light, dark).

Sizes are true 1:1 rasterisations: no supersampling, so a 16 px cell shows the
pixels cairosvg actually produced at 16 px.  "Size" is the longest side of the
SVG's own canvas, so a 760x256 wordmark at 16 px is 16x5 px.

Run:
    uv run --with cairosvg --with pillow --python 3.12 tools/render_check.py
    optipng -o2 docs/brand/render-check.png

Offline and deterministic: reads only the checked-in SVGs, writes one PNG
(2960 px wide, ~0.8 MiB after optipng).  No lossy step anywhere.
"""

from __future__ import annotations

import argparse
import io
import re
import sys
from pathlib import Path

import cairosvg
from PIL import Image, ImageDraw, ImageFont

# --- assets --------------------------------------------------------------
# Order: primary mark, small-size mark, single-ink marks, stacked lockups,
# wide wordmarks.  Biflok palette (docs/brand/contrast.md, SOL-9).
ASSETS = [
    ("mark.svg", "primary lockup", "dark", ""),
    ("mark-simple.svg", "small sizes, console shell", "any", ""),
    ("mark-monochrome-dark.svg", "single ink, light grounds", "light", "dark ink - fades on D"),
    ("mark-monochrome-light.svg", "single ink, dark grounds", "dark", "cream ink - fades on L"),
    ("stacked-dark.svg", "stacked lockup", "dark", ""),
    ("stacked-light.svg", "stacked lockup", "light", ""),
    ("wordmark-dark.svg", "wide lockup", "dark", ""),
    ("wordmark-light.svg", "wide lockup", "light", ""),
]

SIZES = [16, 32, 48, 64, 128, 192, 512]
# 512 px is drawn at 50 % so the sheet stays under 3 MB; labelled in the header.
DISPLAY_SCALE = {512: 0.5}

LIGHT_BG = "#FAF8F2"
DARK_BG = "#0C252B"

# --- sheet geometry (logical px, fixed width) ----------------------------
WIDTH = 2960
MARGIN = 28
GUTTER = 280            # row label column
CELL_PAD = 6            # padding inside a swatch column
COL_GAP = 2             # gap between the three swatches of one size group
ROW_H = 278             # 256 px render + padding
TITLE_H = 162
HEADER_H = 58
CHECKER = 6             # checkerboard square size

REPO = Path(__file__).resolve().parent.parent
SIMPLE_MARK = REPO / "web" / "src" / "assets" / "biflok-mark-simple.svg"
FONT_DIR = Path("/usr/share/fonts/truetype/dejavu")
FONT_FILES = {
    "sans": "DejaVuSans.ttf",
    "bold": "DejaVuSans-Bold.ttf",
    "mono": "DejaVuSansMono.ttf",
}

INK = "#0C252B"
INK_MUTED = "#435959"
INK_FAINT = "#7C8B8B"
RULE = "#E4DFD2"
BORDER_LIGHT = "#D6CFBE"
BORDER_CHECKER = "#B8B8B8"


def font(kind: str, size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(str(FONT_DIR / FONT_FILES[kind]), size)


def asset_path(src: Path, name: str) -> Path:
    if name == "mark-simple.svg" and not (src / name).exists():
        return SIMPLE_MARK
    return src / name


def intrinsic_size(svg_path: Path) -> tuple[int, int]:
    """Return the SVG canvas size in user units (width/height, else viewBox)."""
    text = svg_path.read_text(encoding="utf-8", errors="replace")
    root = text[: text.find(">") + 1]
    m = re.search(r'width="([\d.]+)"\s+height="([\d.]+)"', root)
    if m:
        return int(round(float(m.group(1)))), int(round(float(m.group(2))))
    m = re.search(r'viewBox="\s*([\d.-]+)[ ,]+([\d.-]+)[ ,]+([\d.-]+)[ ,]+([\d.-]+)', root)
    if m:
        return int(round(float(m.group(3)))), int(round(float(m.group(4))))
    raise ValueError(f"cannot read canvas size from {svg_path}")


def target_box(w: int, h: int, size: int, scale: float) -> tuple[int, int]:
    """Pixel box for a render whose longest side is ``size * scale``."""
    longest = max(1, int(round(size * scale)))
    if w >= h:
        return longest, max(1, int(round(longest * h / w)))
    return max(1, int(round(longest * w / h))), longest


def render(svg_path: Path, box: tuple[int, int]) -> Image.Image:
    png = cairosvg.svg2png(
        url=str(svg_path), output_width=box[0], output_height=box[1]
    )
    return Image.open(io.BytesIO(png)).convert("RGBA")


def checker_tile(size: tuple[int, int]) -> Image.Image:
    tile = Image.new("RGBA", size, "#FFFFFF")
    px = tile.load()
    for y in range(size[1]):
        for x in range(size[0]):
            if (x // CHECKER + y // CHECKER) % 2:
                px[x, y] = (220, 220, 220, 255)
    return tile


def swatch(render_img: Image.Image, kind: str) -> Image.Image:
    """Compose one render onto its background swatch, with 1 px quiet padding."""
    pad = CELL_PAD
    w, h = render_img.size
    size = (w + 2 * pad, h + 2 * pad)
    if kind == "transparent":
        tile = checker_tile(size)
    else:
        tile = Image.new("RGBA", size, LIGHT_BG if kind == "light" else DARK_BG)
    tile.alpha_composite(render_img, (pad, pad))
    return tile


def column_widths() -> tuple[list[int], float]:
    """Per-size swatch widths plus the gap that fills the fixed sheet width."""
    widths = []
    for size in SIZES:
        display = max(1, int(round(size * DISPLAY_SCALE.get(size, 1.0))))
        sub = max(display, 36) + 2 * CELL_PAD
        widths.append(3 * sub + 2 * COL_GAP)
    used = 2 * MARGIN + GUTTER + sum(widths)
    gap = (WIDTH - used) / (len(SIZES) - 1)
    if gap < 4:
        raise SystemExit(f"sheet too narrow for content: {used} > {WIDTH}")
    return widths, gap


def build(src: Path, out: Path) -> None:
    widths, gap = column_widths()
    row_h = ROW_H + CELL_PAD

    notes = [
        "Read the file, not the suffix. For wordmark and stacked, -dark means drawn for dark grounds (cream text); but mark-monochrome-dark is the dark-ink file for light grounds and"
        " mark-monochrome-light is cream ink for dark grounds. Hence mark-monochrome-dark fades on D, mark-monochrome-light fades on L, and wordmark/stacked-light lose their Biflok text on D."
        " Every file renders exactly as authored - no rasterisation defect - but the naming mismatch deserves a line in the brand-kit README.",
        "Transparent column: the checkerboard is this sheet's backdrop, not part of any asset. Cream ink (wordmark-dark, stacked-dark) has almost no contrast against it, which is why those"
        " text shapes look faint in T; the alpha is intact and the asset is meant for the D ground.",
        "16 px failure mode: outline-only marks lose the hexagon (mark 5-unit stroke = 0.31 device px, stacked = 0.19, wordmark = 0.10) and lockup text lands 1-3 px tall, so mark, both"
        " mark-monochrome files and both lockups read as a smudge at 16-32 px. mark-simple is the only variant that holds at 16 px, because its hexagon is filled.",
        "Use: mark-simple for favicons, the 28 px console BrandMark and any icon under 32 px; mark, stacked and wordmark from 48 px up; wordmark needs its own column of space."
        " Source: web/brand/*.svg, web/src/assets/biflok-mark-simple.svg and SOL-9.",
    ]

    # measure notes to size the canvas
    probe = ImageDraw.Draw(Image.new("RGB", (10, 10)))
    note_font = font("sans", 15.5)
    note_lines: list[str] = []
    body_w = WIDTH - 2 * MARGIN - 24
    for note in notes:
        words, line = note.split(" "), ""
        for word in words:
            trial = f"{line} {word}".strip()
            if probe.textlength(trial, font=note_font) <= body_w - 40 or not line:
                line = trial
            else:
                note_lines.append(line)
                line = word
        note_lines.append(line)

    notes_h = 34 + len(note_lines) * 21 + 16
    height = MARGIN + TITLE_H + HEADER_H + 8 + len(ASSETS) * row_h + 20 + notes_h + MARGIN

    page = Image.new("RGB", (WIDTH, height), "#FFFFFF")
    draw = ImageDraw.Draw(page)

    # --- title -----------------------------------------------------------
    y = MARGIN
    draw.text((MARGIN, y), "Biflok marks: render check, 16 to 512 px", font=font("bold", 34), fill=INK)
    y += 48
    for line in (
        "Source web/brand/*.svg and web/src/assets/biflok-mark-simple.svg  ·  cairosvg rasterisation, no weighting or hinting tweaks  ·  every cell is a true 1:1 render of the pixels",
        "produced at that size (no supersampling); size = longest side of the SVG canvas  ·  the 512 px column is rasterised at 512 px and shown here at 50% to keep this sheet under 3 MB",
    ):
        draw.text((MARGIN, y), line, font=font("sans", 16.5), fill=INK_MUTED)
        y += 23
    draw.text(
        (MARGIN, y),
        "Backgrounds:  T = transparent (checkerboard is this sheet's backdrop, not part of any asset)   ·   L = #FAF8F2   ·   D = #0C252B",
        font=font("sans", 16),
        fill=INK_MUTED,
    )
    y = MARGIN + TITLE_H

    # --- column headers --------------------------------------------------
    grid_top = MARGIN + TITLE_H
    grid_bottom = grid_top + HEADER_H + 1 + len(ASSETS) * row_h
    col_x: list[tuple[float, float]] = []
    x = MARGIN + GUTTER
    for w in widths:
        col_x.append((x, x + w))
        x += w + gap

    # faint bands so the eye can follow a size column past the small swatches
    for index, (x0, x1) in enumerate(col_x):
        if index % 2:
            draw.rectangle([int(x0) - 4, grid_top, int(x1) + 4, grid_bottom], fill="#F8F7F2")

    for size, (x0, x1) in zip(SIZES, col_x):
        w = x1 - x0
        draw.text(((x0 + x1) / 2, y), f"{size} px", font=font("bold", 17), fill=INK, anchor="ma")
        sub_cx = [x0 + (w - 2 * COL_GAP) / 3 * (i + 0.5) + COL_GAP * i / 2 for i in range(3)]
        for cx, letter in zip(sub_cx, ("T", "L", "D")):
            draw.text((cx, y + 22), letter, font=font("bold", 2.28), fill=INK_FAINT, anchor="ma")
        if size in DISPLAY_SCALE:
            draw.text(((x0 + x1) / 2, y + 37), "at 50%", font=font("sans", 12), fill=INK_FAINT, anchor="ma")
    y += HEADER_H
    draw.line([(MARGIN, y), (WIDTH - MARGIN, y)], fill=RULE, width=1)
    y += 1

    # --- rows ------------------------------------------------------------
    label_font = font("mono", 16.5)
    dims_font = font("sans", 14.5)
    use_font = font("sans", 14.5)
    for index, (name, use, ground, hint) in enumerate(ASSETS):
        svg = asset_path(src, name)
        iw, ih = intrinsic_size(svg)
        mid = y + row_h // 2
        draw.text((MARGIN, mid - 25), name, font=label_font, fill=INK, anchor="lm")
        draw.text(
            (MARGIN, mid + 2),
            f"canvas {iw} x {ih}  ·  {ground} ground",
            font=dims_font,
            fill=INK_MUTED,
            anchor="lm",
        )
        draw.text((MARGIN, mid + 25), use, font=use_font, fill=INK_FAINT, anchor="lm")
        if hint:
            draw.text((MARGIN, mid + 47), hint, font=use_font, fill=INK_FAINT, anchor="lm")

        for size, (x0, x1) in zip(SIZES, col_x):
            w = x1 - x0
            # always rasterise at the requested size, then scale only for display
            rendering = render(svg, target_box(iw, ih, size, 1.0))
            shown = target_box(iw, ih, size, DISPLAY_SCALE.get(size, 1.0))
            if shown != rendering.size:
                rendering = rendering.resize(shown, Image.LANCZOS)
            sub_w = (w - 2 * COL_GAP) / 3
            for offset, kind in ((0, "transparent"), (1, "light"), (2, "dark")):
                sx = int(round(x0 + offset * (sub_w + COL_GAP) + (sub_w - rendering.width) / 2))
                sw = swatch(rendering, kind)
                sy = int(round(mid - sw.height / 2))
                page.paste(sw.convert("RGB"), (sx, sy))
                border = BORDER_CHECKER if kind == "transparent" else (
                    BORDER_LIGHT if kind == "light" else DARK_BG
                )
                draw.rectangle([sx, sy, sx + sw.width - 1, sy + sw.height - 1], outline=border)
        y += row_h
        if index < len(ASSETS) - 1:
            draw.line([(MARGIN, y), (WIDTH - MARGIN, y)], fill=RULE, width=1)

    # --- notes -----------------------------------------------------------
    y += 12
    draw.line([(MARGIN, y), (WIDTH - MARGIN, y)], fill=RULE, width=1)
    y += 12
    draw.text((MARGIN, y), "Notes", font=font("bold", 17), fill=INK)
    y += 30
    for line in note_lines:
        draw.text((MARGIN + 16, y), line, font=note_font, fill=INK_MUTED)
        y += 21

    out.parent.mkdir(parents=True, exist_ok=True)
    page.save(out, format="PNG", optimize=True)

    # quick sanity report
    for name, *_ in ASSETS:
        iw, ih = intrinsic_size(asset_path(src, name))
        boxes = ", ".join(f"{s}->{target_box(iw, ih, s, 1.0)[0]}x{target_box(iw, ih, s, 1.0)[1]}" for s in SIZES)
        print(f"{name:26s} canvas {iw}x{ih}  {boxes}")
    print(f"sheet {page.width}x{page.height} -> {out} ({out.stat().st_size / 1024:.0f} KiB)")


def main(argv: list[str] | None = None) -> int:
    repo = Path(__file__).resolve().parent.parent
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--src",
        type=Path,
        default=repo / "web" / "brand",
        help="directory holding the logo SVGs",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=repo / "docs" / "brand" / "render-check.png",
        help="PNG to write",
    )
    args = parser.parse_args(argv)
    build(args.src, args.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
