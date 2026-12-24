"""Cut the navy tile out of web/brand/logo.png and emit the console icon set.

Usage: python3 tools/make_icons.py web/brand/logo.png .   (writes web/brand, web/public, web/src/assets)
"""
import sys
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

src, root = Path(sys.argv[1]), Path(sys.argv[2])
rgb = np.asarray(Image.open(src).convert("RGB")).astype(np.float32)
h, w, _ = rgb.shape

# Background = dark pixels connected to the corners (navy tile + black outside).
dark = (rgb.max(axis=2) < 70).astype(np.uint8) * 255
mask = Image.fromarray(dark).copy()
for seed in [(0, 0), (w - 1, 0), (0, h - 1), (w - 1, h - 1), (w // 2, 40), (w // 2, h - 40), (40, h // 2), (w - 40, h // 2)]:
    if mask.getpixel(seed) == 255:
        ImageDraw.floodfill(mask, seed, 128)
bg = np.asarray(mask) == 128

# Soft edge: in a 3px band around the background, alpha from distance to the navy.
navy = np.array([7, 14, 35], np.float32)
band = np.asarray(Image.fromarray((bg * 255).astype(np.uint8)).filter(ImageFilter.MaxFilter(7))) > 0
band &= ~bg
dist = np.abs(rgb - navy).max(axis=2)
alpha = np.ones((h, w), np.float32)
alpha[bg] = 0
alpha[band] = np.clip(dist[band] / 110.0, 0, 1)
a = alpha[..., None]
color = np.where(a > 0.01, (rgb - (1 - a) * navy) / np.maximum(a, 0.01), 0)
rgba = np.dstack([np.clip(color, 0, 255), alpha * 255]).astype(np.uint8)
art = Image.fromarray(rgba, "RGBA")

# Crop to the artwork and centre it on a square canvas.
box = art.getbbox()
art = art.crop(box)
side = max(art.size)
square = Image.new("RGBA", (side, side), (0, 0, 0, 0))
square.paste(art, ((side - art.width) // 2, (side - art.height) // 2))
square.save(root / "web/brand/logo-transparent.png")


def fit(size: int, scale: float = 1.0, background=None) -> Image.Image:
    canvas = Image.new("RGBA", (size, size), background or (0, 0, 0, 0))
    inner = max(1, round(size * scale))
    art_small = square.resize((inner, inner), Image.LANCZOS)
    canvas.alpha_composite(art_small, ((size - inner) // 2, (size - inner) // 2))
    return canvas


public, assets = root / "web/public", root / "web/src/assets"
public.mkdir(parents=True, exist_ok=True)
tile = (11, 17, 32, 255)  # close to the original tile and the console's dark ground
fit(16).save(public / "favicon-16.png")
fit(32).save(public / "favicon-32.png")
fit(48).save(public / "favicon.ico", sizes=[(16, 16), (32, 32), (48, 48)])
fit(192).save(public / "icon-192.png")
fit(512).save(public / "icon-512.png")
fit(512, 0.72, tile).save(public / "icon-maskable-512.png")
fit(192, 0.72, tile).save(public / "icon-maskable-192.png")
fit(180, 0.82, tile).convert("RGB").save(public / "apple-touch-icon.png")
fit(112).save(assets / "biflok-logo-112.png")
for stale in ("biflok-logo-16.png", "biflok-logo-32.png"):
    (assets / stale).unlink(missing_ok=True)
print("bbox", box, "square", side, "transparent px", int(bg.sum()))
