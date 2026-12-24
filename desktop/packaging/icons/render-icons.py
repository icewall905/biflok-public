"""Render the Desktop Bee icon into the PNG sizes an icon theme asks for.

`install.sh` runs this with the virtual environment's Python: QtSvg is the one SVG rasteriser
the install is known to have (it comes with PySide6, 04 §4.1). The scalable SVG alone is enough
for KDE, which reads `hicolor/scalable/apps/`; the PNGs are for launchers and panels that ask
for a fixed size, and for anything that has no SVG loader.

    render-icons.py <source.svg> <hicolor-dir> <app-id> [SIZE ...]

Writes `<hicolor-dir>/<SIZE>x<SIZE>/apps/<app-id>.png`, one line per size written, and exits
non-zero when the SVG cannot be read, so `install.sh` can fall back and say what it did.

It never talks to the session's compositor: `QT_QPA_PLATFORM` is forced to `offscreen` unless
the caller set it, so rendering an icon can never open a window on the user's desktop.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import Sequence

#: The sizes freedesktop launchers and KDE look for; 256 covers the task switcher thumbnails.
DEFAULT_SIZES = (16, 22, 24, 32, 48, 64, 128, 256)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="render-icons.py",
        description="render one SVG to the PNG sizes of a hicolor icon theme",
    )
    parser.add_argument("source", type=Path, help="the SVG to render")
    parser.add_argument("hicolor", type=Path, help="the hicolor icon theme directory to write into")
    parser.add_argument("app_id", help="the icon name, e.g. org.biflok.DesktopBee")
    parser.add_argument(
        "sizes",
        nargs="*",
        type=int,
        metavar="SIZE",
        help=f"pixel sizes to write (default: {' '.join(map(str, DEFAULT_SIZES))})",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    # Set before any Qt object exists: the rasteriser needs a GUI application object, and this
    # keeps it off the user's Wayland session.
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

    from PySide6.QtCore import Qt
    from PySide6.QtGui import QGuiApplication, QImage, QPainter
    from PySide6.QtSvg import QSvgRenderer

    sizes = tuple(args.sizes) or DEFAULT_SIZES
    bad = [size for size in sizes if size <= 0]
    if bad:
        print(f"render-icons.py: sizes must be positive: {bad}", file=sys.stderr)
        return 2
    if not args.source.is_file():
        print(f"render-icons.py: no such SVG: {args.source}", file=sys.stderr)
        return 1

    # QPainter needs a GUI application object to exist; it is not otherwise used.
    _application = QGuiApplication([])
    renderer = QSvgRenderer(str(args.source))
    if not renderer.isValid():
        print(f"render-icons.py: not a readable SVG: {args.source}", file=sys.stderr)
        return 1

    for size in sizes:
        image = QImage(size, size, QImage.Format.Format_ARGB32_Premultiplied)
        image.fill(Qt.GlobalColor.transparent)
        painter = QPainter(image)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        renderer.render(painter)
        painter.end()

        directory = args.hicolor / f"{size}x{size}" / "apps"
        directory.mkdir(parents=True, exist_ok=True)
        target = directory / f"{args.app_id}.png"
        if not image.save(str(target)):
            print(f"render-icons.py: could not write {target}", file=sys.stderr)
            return 1
        print(target)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
