"""What the server works out from a Desktop frame: the grid, a close-up, and what changed.

The model points on a 0-1000 grid over the whole frame, not in pixels. The Qwen3-VL family and
its successors are trained to answer that way whatever the picture's size, and asked for pixels
they answer in a mix of the two, which lands beside the target. Everything that turns the grid
into the pixels the client wants, and back, is here.

Nothing here stores or logs a picture, and every function that cannot read one answers None:
a frame that does not decode costs a hint, never a turn.
"""

from __future__ import annotations

import base64
import binascii
import io
import math
from dataclasses import dataclass

from PIL import Image, ImageChops, ImageDraw, ImageStat

#: The grid the model points on: 0 is the left or top edge, this is the right or bottom one.
GRID = 1000
#: A close-up shows this share of the frame's width and height around its centre...
CLOSE_UP_SHARE = 1 / 3
#: ...scaled up to this width, so small text and icons get more of the model's attention.
CLOSE_UP_WIDTH = 1280
JPEG_QUALITY = 85

#: Two frames are compared at this size; a cell counts when its grey level moved this much.
COMPARE_SIZE = (320, 180)
COMPARE_LEVELS = 16
#: Up to this many cells is noise; under this share of them only a detail changed (the
#: pointer, a caret, one checkbox).
NOISE_CELLS = 1
DETAIL_SHARE = 0.003

#: How far from its middle a radio button is measured: inside the ring of the smallest ones.
RADIO_RADIUS = 3

UNCHANGED = "unchanged"
DETAIL = "detail"
CHANGED = "changed"


@dataclass(frozen=True)
class CloseUp:
    """A scaled-up part of a frame, and where that part sits on the frame's grid."""

    url: str
    left: float
    top: float
    width: float
    height: float

    def to_grid(self, x: float, y: float) -> tuple[float, float]:
        """A point on the close-up's own 0-1000 grid, as a point on the whole frame's."""
        return self.left + x / GRID * self.width, self.top + y / GRID * self.height


def to_pixels(x: float, y: float, size: tuple[int, int]) -> tuple[int, int]:
    """A grid point as a pixel of a frame this big, always inside it."""
    width, height = size
    return (min(max(round(x / GRID * width), 0), width - 1),
            min(max(round(y / GRID * height), 0), height - 1))


def _open(url: str) -> Image.Image | None:
    try:
        content = base64.b64decode(url.partition(",")[2])
        return Image.open(io.BytesIO(content)).convert("RGB")
    except (OSError, ValueError, binascii.Error, Image.DecompressionBombError):
        return None


def close_up(url: str, x: float, y: float) -> CloseUp | None:
    """The part of a frame around a grid point, scaled up."""
    image = _open(url)
    if image is None:
        return None
    width = max(1, round(image.width * CLOSE_UP_SHARE))
    height = max(1, round(image.height * CLOSE_UP_SHARE))
    left = min(max(round(x / GRID * image.width - width / 2), 0), image.width - width)
    top = min(max(round(y / GRID * image.height - height / 2), 0), image.height - height)
    part = image.crop((left, top, left + width, top + height))
    if width < CLOSE_UP_WIDTH:
        part = part.resize((CLOSE_UP_WIDTH, max(1, round(height * CLOSE_UP_WIDTH / width))),
                           Image.Resampling.LANCZOS)
    buffer = io.BytesIO()
    part.save(buffer, "JPEG", quality=JPEG_QUALITY)
    return CloseUp(
        "data:image/jpeg;base64," + base64.b64encode(buffer.getvalue()).decode("ascii"),
        left / image.width * GRID, top / image.height * GRID,
        width / image.width * GRID, height / image.height * GRID,
    )


def cut(url: str, area: tuple[int, int, int, int]) -> str | None:
    """One part of a frame at its own size; the area is x, y, width and height in pixels."""
    image = _open(url)
    if image is None:
        return None
    x, y, width, height = area
    box = (x, y, min(x + width, image.width), min(y + height, image.height))
    if box[2] <= box[0] or box[3] <= box[1]:
        return None
    buffer = io.BytesIO()
    image.crop(box).save(buffer, "JPEG", quality=JPEG_QUALITY)
    return "data:image/jpeg;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")


def unevenness(url: str, x: int, y: int) -> float | None:
    """How much the grey level varies in the middle of a radio button: little when it is off."""
    image = _open(url)
    if image is None:
        return None
    box = (x - RADIO_RADIUS, y - RADIO_RADIUS, x + RADIO_RADIUS + 1, y + RADIO_RADIUS + 1)
    if box[0] < 0 or box[1] < 0 or box[2] > image.width or box[3] > image.height:
        return None
    part = image.crop(box).convert("L")
    disc = Image.new("L", part.size, 0)
    ImageDraw.Draw(disc).ellipse((0, 0, 2 * RADIO_RADIUS, 2 * RADIO_RADIUS), fill=255)
    return ImageStat.Stat(part, disc).stddev[0]


def difference(before: str, after: str, area: tuple[int, int, int, int] | None = None,
               ) -> tuple[str, bool] | None:
    """How much of the screen changed: UNCHANGED, DETAIL or CHANGED, and whether ``area`` did.

    ``area`` is x, y, width and height in frame pixels. A clock, a level meter or another
    program moves all the time; only what is in the window says whether an action worked.
    Without an area the second answer is the whole screen's.
    """
    if before == after:
        return UNCHANGED, False
    old, new = _open(before), _open(after)
    if old is None or new is None:
        return None
    if old.size != new.size:
        return CHANGED, True
    size = old.size
    old, new = (image.convert("L").resize(COMPARE_SIZE, Image.Resampling.BOX)
                for image in (old, new))
    cells = ImageChops.difference(old, new)
    moved = sum(cells.histogram()[COMPARE_LEVELS:])
    if moved <= NOISE_CELLS:
        return UNCHANGED, False
    amount = DETAIL if moved < DETAIL_SHARE * COMPARE_SIZE[0] * COMPARE_SIZE[1] else CHANGED
    if area is None:
        return amount, True
    # Whole cells inside the window only: one on its edge also holds what is beside it.
    across, down = COMPARE_SIZE[0] / size[0], COMPARE_SIZE[1] / size[1]
    x, y, width, height = area
    box = (math.ceil(x * across), math.ceil(y * down),
           min(math.floor((x + width) * across), COMPARE_SIZE[0]),
           min(math.floor((y + height) * down), COMPARE_SIZE[1]))
    if box[2] <= box[0] or box[3] <= box[1]:
        return amount, True
    return amount, sum(cells.crop(box).histogram()[COMPARE_LEVELS:]) > NOISE_CELLS
