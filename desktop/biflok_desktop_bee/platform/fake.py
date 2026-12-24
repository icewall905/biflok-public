"""A synthetic desktop: renders a fake 1280×720 screen and records every input event.

Used by unit tests and by `biflok-desktop-bee --fake-platform`, so the whole app can run
without a portal, a consent dialog or a real display (04 §4.2).

Nothing here is a stub that pretends success: pointer, button, scroll and key calls are
recorded verbatim and repainted into the synthetic screen, so a later ticket's action test
can assert what the bee would have done.
"""

from __future__ import annotations

import io
import time
from typing import Literal

from PIL import Image, ImageDraw, ImageFont

from .base import (
    BUTTONS,
    FRAME_HEIGHT,
    FRAME_WIDTH,
    HOTKEYS,
    Frame,
    FrameMeta,
    Rect,
    Signal,
    StartInfo,
    WindowInfo,
)

EventKind = Literal["key", "move", "scroll", "button"]

_SCREEN_BACKGROUND = (30, 34, 40)
_BAR_BACKGROUND = (44, 50, 59)
_BUTTON_FILL = (58, 66, 78)
_BUTTON_BORDER = (96, 108, 126)
_BUTTON_TEXT = (236, 239, 244)
_FIELD_FILL = (18, 20, 24)
_FIELD_BORDER = (110, 120, 140)
_MUTED_TEXT = (150, 160, 175)
_POINTER = (255, 190, 60)

#: The labelled buttons on the synthetic screen: caption and (x0, y0, x1, y1).
_SCREEN_BUTTONS: tuple[tuple[str, tuple[int, int, int, int]], ...] = (
    ("Files", (60, 150, 300, 214)),
    ("Terminal", (60, 240, 300, 304)),
    ("Settings", (60, 330, 300, 394)),
)

DEFAULT_ACTIVE_WINDOW = WindowInfo(app="org.kde.dolphin", title="Home - Dolphin")
DEFAULT_OVERLAY_RECT = Rect(x=880.0, y=180.0, w=380.0, h=520.0)


class InputEvent:
    """One injected input event, as the fake platform received it.

    Two events are equal when everything except the timestamp matches, so a test can compare an
    expected event with a recorded one.
    """

    __slots__ = ("at", "button", "dx", "dy", "keysym", "kind", "pressed", "x", "y")

    def __init__(
        self,
        kind: EventKind,
        *,
        x: float | None = None,
        y: float | None = None,
        button: str | None = None,
        pressed: bool | None = None,
        keysym: int | None = None,
        dx: int = 0,
        dy: int = 0,
        at: float | None = None,
    ) -> None:
        self.kind = kind
        self.x = x
        self.y = y
        self.button = button
        self.pressed = pressed
        self.keysym = keysym
        self.dx = dx
        self.dy = dy
        self.at = time.monotonic() if at is None else at

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, InputEvent):
            return NotImplemented
        return self._fields() == other._fields()

    def __hash__(self) -> int:
        return hash(self._fields())

    def _fields(self) -> tuple[object, ...]:
        return (self.kind, self.x, self.y, self.button, self.pressed, self.keysym, self.dx, self.dy)

    def __repr__(self) -> str:
        parts = [f"kind={self.kind!r}"]
        for key in ("x", "y", "button", "pressed", "keysym", "dx", "dy"):
            value = getattr(self, key)
            if value not in (None, 0):
                parts.append(f"{key}={value!r}")
        return f"InputEvent({', '.join(parts)})"


class FakePlatform:
    """A `Platform` with no portals: a drawn screen, recorded input, settable window state."""

    name = "fake"

    def __init__(
        self,
        *,
        width: int = FRAME_WIDTH,
        height: int = FRAME_HEIGHT,
        active_window: WindowInfo | None = DEFAULT_ACTIVE_WINDOW,
        overlay_rect: Rect | None = DEFAULT_OVERLAY_RECT,
    ) -> None:
        self.hotkey_activated: Signal[str] = Signal("hotkey_activated")
        self.hotkey_deactivated: Signal[str] = Signal("hotkey_deactivated")
        self.events: list[InputEvent] = []
        self.started = False
        self.start_count = 0
        self.restore_token: str | None = None
        self._width = width
        self._height = height
        self._pointer: tuple[float, float] = (width / 2.0, height / 2.0)
        self._active_window = active_window
        self._overlay_rect = overlay_rect
        self._frame: Frame | None = None
        self._dirty = True

    # -- Platform interface -------------------------------------------------------------

    async def start(self, restore_token: str | None = None) -> StartInfo:
        self.started = True
        self.start_count += 1
        self.restore_token = restore_token
        self._dirty = True
        return StartInfo(
            platform=self.name,
            screen_width=self._width,
            screen_height=self._height,
            frame_width=FRAME_WIDTH,
            frame_height=FRAME_HEIGHT,
            letterbox=Rect(0.0, 0.0, float(FRAME_WIDTH), float(FRAME_HEIGHT)),
        )

    async def stop(self) -> None:
        self.started = False
        self._frame = None

    def latest_frame(self) -> Frame | None:
        if not self.started:
            return None
        if self._frame is None or self._dirty:
            self._frame = self._render()
            self._dirty = False
        return self._frame

    async def pointer_move(self, x: float, y: float) -> None:
        self.events.append(InputEvent("move", x=x, y=y))
        self._pointer = (x, y)
        self._dirty = True

    async def pointer_button(self, button: str, pressed: bool) -> None:
        if button not in BUTTONS:
            raise ValueError(f"button must be one of {BUTTONS}, not {button!r}")
        self.events.append(
            InputEvent(
                "button",
                x=self._pointer[0],
                y=self._pointer[1],
                button=button,
                pressed=pressed,
            )
        )
        self._dirty = True

    async def scroll(self, dx: int, dy: int) -> None:
        self.events.append(
            InputEvent("scroll", x=self._pointer[0], y=self._pointer[1], dx=dx, dy=dy)
        )
        self._dirty = True

    async def key(self, keysym: int, pressed: bool) -> None:
        self.events.append(InputEvent("key", keysym=keysym, pressed=pressed))

    def active_window(self) -> WindowInfo | None:
        return self._active_window

    def overlay_rect(self) -> Rect | None:
        return self._overlay_rect

    # -- Fake-only controls -------------------------------------------------------------

    def press_hotkey(self, name: str) -> None:
        """Fire `hotkey_activated` as the GlobalShortcuts portal would (04 §4.2.5)."""
        _check_hotkey(name)
        self.hotkey_activated.emit(name)

    def release_hotkey(self, name: str) -> None:
        """Fire `hotkey_deactivated` (push-to-talk release)."""
        _check_hotkey(name)
        self.hotkey_deactivated.emit(name)

    def set_active_window(self, window: WindowInfo | None) -> None:
        self._active_window = window
        self._dirty = True

    def set_overlay_rect(self, rect: Rect | None) -> None:
        self._overlay_rect = rect
        self._dirty = True

    def set_pointer(self, x: float, y: float) -> None:
        """Move the synthetic pointer without recording an event (screen state only)."""
        self._pointer = (x, y)
        self._dirty = True

    @property
    def pointer(self) -> tuple[float, float]:
        return self._pointer

    def events_of(self, kind: EventKind) -> list[InputEvent]:
        return [event for event in self.events if event.kind == kind]

    def clear_events(self) -> None:
        self.events.clear()

    # -- Rendering ----------------------------------------------------------------------

    def _render(self) -> Frame:
        image = self._draw_screen()
        buffer = io.BytesIO()
        image.save(buffer, format="JPEG", quality=70)
        return Frame(
            jpeg=buffer.getvalue(),
            dhash=_dhash(image),
            timestamp=time.monotonic(),
            meta=FrameMeta(
                screen_width=self._width,
                screen_height=self._height,
                frame_width=FRAME_WIDTH,
                frame_height=FRAME_HEIGHT,
                letterbox=Rect(0.0, 0.0, float(FRAME_WIDTH), float(FRAME_HEIGHT)),
            ),
        )

    def _draw_screen(self) -> Image.Image:
        image = Image.new("RGB", (FRAME_WIDTH, FRAME_HEIGHT), _SCREEN_BACKGROUND)
        draw = ImageDraw.Draw(image)
        small = _font(14)
        medium = _font(20)

        # Title bar with the (fake) active window caption.
        draw.rectangle((0, 0, FRAME_WIDTH, 44), fill=_BAR_BACKGROUND)
        draw.text((16, 14), "Desktop Bee - fake screen", font=small, fill=_BUTTON_TEXT)
        caption = "no active window"
        if self._active_window is not None:
            window = self._active_window
            caption = f"{window.app} - {window.title}" if window.title else window.app
        draw.text(
            (FRAME_WIDTH - 16 - _text_width(draw, caption, small), 14),
            caption,
            font=small,
            fill=_MUTED_TEXT,
        )

        for caption, (x0, y0, x1, y1) in _SCREEN_BUTTONS:
            draw.rounded_rectangle(
                (x0, y0, x1, y1), radius=10, fill=_BUTTON_FILL, outline=_BUTTON_BORDER, width=2
            )
            draw.text(
                (x0 + 24, (y0 + y1) / 2 - 11), caption, font=medium, fill=_BUTTON_TEXT
            )

        draw.rounded_rectangle(
            (60, 440, 660, 560), radius=10, fill=_FIELD_FILL, outline=_FIELD_BORDER, width=2
        )
        draw.text((80, 458), "Text field", font=small, fill=_MUTED_TEXT)
        draw.text((80, 492), "type here", font=medium, fill=_MUTED_TEXT)

        draw.rounded_rectangle(
            (740, 150, 1220, 560), radius=10, fill=_FIELD_FILL, outline=_FIELD_BORDER, width=2
        )
        draw.text((764, 172), "Today", font=medium, fill=_BUTTON_TEXT)
        for index, row in enumerate(("Inbox (12)", "Draft the reply", "Ship the scaffold")):
            y = 220 + index * 44
            draw.rectangle((764, y, 784, y + 20), outline=_BUTTON_BORDER, width=2)
            draw.text((800, y + 1), row, font=small, fill=_MUTED_TEXT)

        # Pointer marker and its frame coordinates.
        px, py = self._pointer
        draw.ellipse((px - 7, py - 7, px + 7, py + 7), outline=_POINTER, width=2)
        coordinate_label = f"{px:.0f}, {py:.0f}"
        draw.text((px + 12, py - 8), coordinate_label, font=small, fill=_POINTER)
        return image


def _check_hotkey(name: str) -> None:
    if name not in HOTKEYS:
        raise ValueError(f"hotkey must be one of {HOTKEYS}, not {name!r}")


def _font(size: int) -> ImageFont.ImageFont:
    try:
        return ImageFont.load_default(size=size)
    except TypeError:  # Pillow < 10.1 has no sized default font
        return ImageFont.load_default()


def _text_width(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.ImageFont) -> int:
    return int(draw.textlength(text, font=font))


def _dhash(image: Image.Image) -> int:
    """A 64-bit difference hash: 9×8 greyscale, one bit per horizontal neighbour pair."""
    pixels = image.convert("L").resize((9, 8), Image.Resampling.BILINEAR).tobytes()
    bits = 0
    for row in range(8):
        row_start = row * 9
        for column in range(8):
            left = pixels[row_start + column]
            right = pixels[row_start + column + 1]
            bits = (bits << 1) | (1 if left > right else 0)
    return bits


__all__ = ["DEFAULT_ACTIVE_WINDOW", "DEFAULT_OVERLAY_RECT", "FakePlatform", "InputEvent"]
