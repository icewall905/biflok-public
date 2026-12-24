"""`biflok-desktop-bee`: the Desktop Bee entry point.

    biflok-desktop-bee [--fake-platform] [--exit-after SECONDS]
    biflok-desktop-bee --calibrate [--scale FACTOR] [--no-clicks]
    biflok-desktop-bee --reset-portal
    biflok-desktop-bee --version

`--calibrate` is the DB-05 spike (04 §4.2.3): it opens one real portal session, prints the
stream geometry, the scale factors and the cursor-mode situation, then clicks the four corners
and the centre of a full-screen test window it opened itself and reports the measured error.
It needs a human to accept the consent dialog, so it is a deliberate, interactive mode.

`--reset-portal` deletes the saved restore token, so the next session asks for consent again.
"""

from __future__ import annotations

import argparse
import logging
import math
import sys
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Sequence

from . import __version__
from .config import ConfigError, config_path, load_config

if TYPE_CHECKING:  # pragma: no cover - type only, keeps this module free of PySide6 at import
    from .platform.base import Rect
    from .platform.portal import StreamGeometry

PROG = "biflok-desktop-bee"

NOT_IMPLEMENTED_EXIT = 2

log = logging.getLogger(__name__)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=PROG,
        description="Biflok's Desktop Bee: a desktop companion for Biflok.",
    )
    parser.add_argument(
        "--fake-platform",
        action="store_true",
        help="run against the synthetic platform instead of the xdg-desktop-portal session",
    )
    parser.add_argument(
        "--calibrate",
        action="store_true",
        help="measure the frame-to-pointer mapping and write a report (DB-05)",
    )
    parser.add_argument(
        "--scale",
        type=float,
        metavar="FACTOR",
        default=None,
        help=(
            "with --calibrate: the pointer scale factor to map with, i.e. the factor from "
            "stream pixels to what the portal expects (default 1.0)"
        ),
    )
    parser.add_argument(
        "--no-clicks",
        action="store_true",
        help="with --calibrate: open the session and report, but do not click anything",
    )
    parser.add_argument(
        "--reset-portal",
        action="store_true",
        help="forget the saved portal restore token, so the next start asks again (DB-05)",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="log at DEBUG (the live portal spike uses this to see every D-Bus step)",
    )
    parser.add_argument(
        "--exit-after",
        type=float,
        metavar="SECONDS",
        default=None,
        help="quit automatically after SECONDS, for smoke tests",
    )
    parser.add_argument("--version", action="store_true", help="print the version and exit")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    if args.version:
        print(f"{PROG} {__version__}")
        return 0
    if args.reset_portal:
        code = reset_portal()
        if code != 0 or not args.calibrate:
            return code
    if args.calibrate:
        return calibrate(args)

    try:
        config = load_config()
    except ConfigError as error:
        print(f"{PROG}: {error}", file=sys.stderr)
        return NOT_IMPLEMENTED_EXIT

    # Imported late so --version and --help work even where PySide6 cannot load.
    from . import app

    log_file = app.setup_logging()
    log.info(
        "starting %s %s (fake_platform=%s, config=%s, log=%s, observe every %ss)",
        PROG,
        __version__,
        args.fake_platform,
        config_path(),
        log_file,
        config.observe_interval_seconds,
    )
    return app.run(args)


# -- --reset-portal ----------------------------------------------------------------------


def reset_portal() -> int:
    """Delete the saved portal restore token and exit 0 (DB-05).

    The next portal session then asks for consent again, which is also how a user revokes the
    permission KDE remembers for us.
    """
    from .platform.portal import PortalError, delete_restore_token, restore_token_path

    path = restore_token_path()
    try:
        removed = delete_restore_token(path)
    except PortalError as error:
        print(f"{PROG}: {error}", file=sys.stderr)
        return 1
    if removed:
        print(f"{PROG}: removed the saved portal restore token ({path})")
        print("the next portal session asks for consent again")
    else:
        print(f"{PROG}: no saved portal restore token at {path}")
        print("nothing to forget; the next portal session asks for consent")
    return 0


# -- --calibrate -------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Measurement:
    """One calibration click: what we asked the portal for, and where the click landed."""

    expected: tuple[float, float]
    requested: tuple[float, float]
    measured: tuple[float, float] | None = None

    @property
    def error(self) -> float | None:
        """Distance between the expected and the measured point, in pixels; None if no click."""
        if self.measured is None:
            return None
        return math.hypot(
            self.measured[0] - self.expected[0], self.measured[1] - self.expected[1]
        )


@dataclass(frozen=True, slots=True)
class CalibrationResult:
    """Everything one `--calibrate` run learned, in the shape the report prints."""

    stream: StreamGeometry | None = None
    letterbox: Rect | None = None
    scale: float = 1.0
    monitor_scale: float | None = None
    versions: tuple[tuple[str, int], ...] = ()
    registered_with_host: bool = False
    cursor_modes: int | None = None
    requested_cursor_mode: int | None = None
    token_reused: bool = False
    token_saved: bool = False
    token_path: str = ""
    pipewire_fd: int | None = None
    measurements: tuple[Measurement, ...] = ()

    @property
    def completed(self) -> tuple[Measurement, ...]:
        """The measurements whose click actually arrived."""
        return tuple(item for item in self.measurements if item.measured is not None)

    @property
    def max_error(self) -> float | None:
        """The worst error of the run, in pixels."""
        errors = [item.error for item in self.completed if item.error is not None]
        return max(errors) if errors else None


def describe_cursor_modes(modes: int | None) -> str:
    """A readable list of the cursor modes the portal offers (`AvailableCursorModes`)."""
    from .platform.portal import CURSOR_MODES_NAMES

    if modes is None:
        return "unknown (the portal did not report AvailableCursorModes)"
    names = [name for bit, name in CURSOR_MODES_NAMES if modes & bit]
    return "|".join(names) if names else f"none ({modes})"


def describe_cursor_mode(mode: int | None) -> str:
    """A readable name for one `ScreenCast.SelectSources(cursor_mode)` value."""
    from .platform.portal import CURSOR_EMBEDDED, CURSOR_HIDDEN, CURSOR_METADATA

    names = {
        CURSOR_HIDDEN: "hidden",
        CURSOR_EMBEDDED: "embedded",
        CURSOR_METADATA: "metadata",
    }
    return names.get(mode, "none requested") if mode is not None else "none requested"


def describe_pointer_units(derived_scale: float, monitor_scale: float | None) -> str:
    """One sentence saying whether the portal wants logical or physical pointer pixels."""
    if abs(derived_scale - 1.0) <= 0.05:
        return "logical (stream) pixels: mapping with scale 1.0 is right"
    if monitor_scale is not None and abs(derived_scale - monitor_scale) <= 0.05:
        return (
            f"physical pixels of a {monitor_scale:g}x monitor: map with --scale "
            f"{derived_scale:.2f}"
        )
    return (
        "neither logical pixels nor the monitor scale: map with --scale "
        f"{derived_scale:.2f} and re-measure"
    )


def format_calibration_report(result: CalibrationResult) -> str:
    """The `--calibrate` report, as the markdown the lead pastes into the DB-05 note."""
    from .platform.kde_wayland import CALIBRATION_TOLERANCE_PX, derive_pointer_scale
    from .platform.portal import CURSOR_EMBEDDED

    lines: list[str] = ["## Portal calibration (DB-05)", ""]
    if result.versions:
        versions = ", ".join(f"{name.rsplit('.', 1)[-1]} {version}" for name, version in result.versions)
        lines.append(f"- portal interfaces: {versions}")
    lines.append(
        "- host portal registry: "
        + ("registered as our app id" if result.registered_with_host else "not available")
    )
    if result.stream is not None:
        stream = result.stream
        lines.append(
            f"- stream: node {stream.node_id}, {stream.width}x{stream.height} "
            f"at {stream.position}"
        )
    if result.letterbox is not None:
        box = result.letterbox
        lines.append(
            f"- frame: {box.w:.0f}x{box.h:.0f} at ({box.x:.1f}, {box.y:.1f}) inside 1280x720"
        )
    lines.append(
        "- monitor scale factor: "
        + (f"{result.monitor_scale:g}" if result.monitor_scale is not None else "unknown")
    )
    lines.append(f"- mapping scale factor used: {result.scale:g}")
    lines.append(
        f"- cursor mode: asked for {describe_cursor_mode(result.requested_cursor_mode)}; "
        f"portal offers {describe_cursor_modes(result.cursor_modes)}"
    )
    lines.append(
        "- cursor metadata: "
        + (
            "embedded was requested and the portal reports the mode, so the pointer should be "
            "drawn into the frames (confirm on the first DB-12 capture)"
            if result.requested_cursor_mode == CURSOR_EMBEDDED
            else "not embedded: the pointer is not in the frames, the model cannot see it"
        )
    )
    lines.append(
        "- restore token: "
        + ("reused the saved one; " if result.token_reused else "none was saved; ")
        + ("a new one was written" if result.token_saved else "no new token arrived")
        + (f" ({result.token_path}, mode 600)" if result.token_path else "")
    )
    lines.append(
        "- PipeWire fd: "
        + (f"opened (fd {result.pipewire_fd})" if result.pipewire_fd is not None else "not opened")
    )
    lines.append("")

    if result.measurements:
        lines.append("| # | requested (stream px) | expected (px) | measured (px) | error |")
        lines.append("| --- | --- | --- | --- | --- |")
        for index, item in enumerate(result.measurements, start=1):
            requested = f"({item.requested[0]:.0f}, {item.requested[1]:.0f})"
            expected = f"({item.expected[0]:.0f}, {item.expected[1]:.0f})"
            measured = (
                "no click" if item.measured is None
                else f"({item.measured[0]:.0f}, {item.measured[1]:.0f})"
            )
            error = "—" if item.error is None else f"{item.error:.1f} px"
            lines.append(f"| {index} | {requested} | {expected} | {measured} | {error} |")
        lines.append("")

        completed = result.completed
        derived = derive_pointer_scale(
            [item.requested for item in completed], [item.measured for item in completed]
        )
        worst = result.max_error
        if worst is None:
            lines.append("No click arrived; the pointer mapping could not be measured.")
        else:
            verdict = "within tolerance" if worst <= CALIBRATION_TOLERANCE_PX else "outside tolerance"
            lines.append(f"- max error: {worst:.1f} px at scale {result.scale:g} ({verdict})")
            lines.append(f"- pointer scale implied by this run: {derived:.2f}")
            lines.append(f"- pointer units: {describe_pointer_units(derived, result.monitor_scale)}")
    return "\n".join(lines)


def calibrate(args: argparse.Namespace) -> int:
    """`--calibrate`: open one portal session and measure the pointer mapping (04 §4.2.3)."""
    from .platform.portal import PortalError, PortalUnavailable

    try:
        return run_calibration(args)
    except PortalUnavailable as error:
        print(f"{PROG}: the portal is not available: {error}", file=sys.stderr)
        return 1
    except PortalError as error:
        print(f"{PROG}: portal error: {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print(f"\n{PROG}: calibration interrupted", file=sys.stderr)
        return 130


def run_calibration(args: argparse.Namespace) -> int:
    """Run the Qt + asyncio loop the calibration needs, and return its exit code."""
    import asyncio

    # The app module is imported before qasync on purpose: qasync binds to the first Qt
    # wrapper importable and tries PyQt5 first, and this distribution ships one. Importing
    # PySide6 first (app.py does) is what makes the portal reply reachable at all.
    from . import app as bee_app
    import qasync

    if args.verbose:
        logging.basicConfig(level=logging.DEBUG, stream=sys.stderr)
    application = bee_app.create_application([PROG, "--calibrate"])
    loop = qasync.QEventLoop(application)
    asyncio.set_event_loop(loop)
    outcome = {"code": 1}

    async def workflow() -> None:
        try:
            outcome["code"] = await _calibrate_session(args)
        except Exception:  # noqa: BLE001 - the calibration tool reports, never crashes Qt
            log.exception("calibration failed")
            print(f"{PROG}: calibration failed; the traceback above says why", file=sys.stderr)
            outcome["code"] = 1
        finally:
            application.quit()

    with loop:
        loop.create_task(workflow())
        loop.run_forever()
    return outcome["code"]


def calibration_window_class():
    """`CalibrationWindow`, built on demand so this module stays free of PySide6 at import.

    The window is the only thing the calibration ever clicks: it opens it, puts it full screen
    and activates it, so no other application is touched (06 §6.6).
    """
    from PySide6.QtCore import QPointF, Qt
    from PySide6.QtGui import QColor, QMouseEvent, QPainter, QPaintEvent, QPen
    from PySide6.QtWidgets import QWidget

    class CalibrationWindow(QWidget):
        """A full-screen window the calibration clicks into; never another app (06 §6.6)."""

        def __init__(self, points: Sequence[tuple[float, float]]) -> None:
            super().__init__()
            self.points = tuple(points)
            self.clicks: list[tuple[float, float]] = []
            self.setWindowTitle("Desktop Bee calibration")
            self.setStyleSheet("background-color: #101319;")

        def mousePressEvent(self, event: QMouseEvent) -> None:  # Qt's override name
            position = event.position()
            self.clicks.append((position.x(), position.y()))
            self.update()

        def paintEvent(self, event: QPaintEvent) -> None:  # Qt's override name
            painter = QPainter(self)
            painter.fillRect(self.rect(), QColor("#101319"))
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            painter.setPen(QPen(QColor("#f0b429"), 2))
            for u, v in self.points:
                x, y = u * self.width(), v * self.height()
                painter.drawEllipse(QPointF(x, y), 18.0, 18.0)
                painter.drawLine(QPointF(x - 26, y), QPointF(x + 26, y))
                painter.drawLine(QPointF(x, y - 26), QPointF(x, y + 26))
            painter.setPen(QColor("#a0a8b6"))
            painter.drawText(
                self.rect().adjusted(24, 24, -24, -24),
                int(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignHCenter),
                "Desktop Bee calibration: clicking the five marks now; nothing else is touched",
            )
            painter.end()

    return CalibrationWindow


async def _calibrate_session(args: argparse.Namespace) -> int:
    """Open the session, report what the portal said, then click and measure (§4.2.3)."""
    import asyncio
    import os

    from PySide6.QtGui import QGuiApplication

    from .platform.kde_wayland import (
        CALIBRATION_POINTS,
        CALIBRATION_TOLERANCE_PX,
        KdeWaylandPlatform,
        derive_pointer_scale,
        letterbox_point,
    )
    from .platform.portal import read_restore_token, restore_token_path

    application = QGuiApplication.instance()
    screen = application.primaryScreen() if application is not None else None
    monitor_scale = float(screen.devicePixelRatio()) if screen is not None else None
    scale = 1.0 if args.scale is None else float(args.scale)
    saved_token = read_restore_token()
    token_path = restore_token_path()

    print(f"{PROG}: opening one portal session for the calibration.")
    print("  A consent dialog appears now: click 'Share' (and allow remote control) in KDE.")
    if saved_token:
        print(f"  a restore token is saved in {token_path}, so the dialog may be reused.")
    sys.stdout.flush()

    platform = KdeWaylandPlatform(scale=scale)
    window = None
    descriptor: int | None = None
    try:
        info = await platform.start(None)
        session = platform.session
        cursor_modes = await session.available_cursor_modes() if session else None
        pipewire_fd: int | None = None
        if session is not None:
            descriptor = await session.open_pipewire_remote()
            os.fstat(descriptor)  # proves the portal really handed us a live descriptor
            pipewire_fd = descriptor

        result = CalibrationResult(
            stream=platform.stream,
            letterbox=info.letterbox,
            scale=scale,
            monitor_scale=monitor_scale,
            versions=tuple(sorted(session.versions.items())) if session else (),
            registered_with_host=bool(session and session.registered_with_host),
            cursor_modes=cursor_modes,
            requested_cursor_mode=session.cursor_mode if session else None,
            token_reused=bool(saved_token),
            token_saved=bool(info.restore_token),
            token_path=str(token_path),
            pipewire_fd=pipewire_fd,
        )
        print()
        print(f"  screen {info.screen_width}x{info.screen_height}, "
              f"frame {info.frame_width}x{info.frame_height}, "
              f"letterbox {info.letterbox.w:.0f}x{info.letterbox.h:.0f} "
              f"at ({info.letterbox.x:.1f}, {info.letterbox.y:.1f})")
        print(f"  monitor scale factor (Qt): {monitor_scale}, mapping scale in use: {scale:g}")
        print(f"  cursor mode: asked for {describe_cursor_mode(result.requested_cursor_mode)}, "
              f"portal offers {describe_cursor_modes(cursor_modes)}")
        print()
        sys.stdout.flush()

        if args.no_clicks:
            print(format_calibration_report(result))
            return 0

        window = calibration_window_class()(CALIBRATION_POINTS)
        window.showFullScreen()
        window.raise_()
        window.activateWindow()
        window.setFocus()
        await asyncio.sleep(1.2)  # let the compositor place and size the window
        if window.width() <= 1 or window.height() <= 1:
            print("  the test window got no size; is a screen connected? not clicking anything")
            return 1
        print(f"  test window: {window.width()}x{window.height()} (frame coordinates in px)")
        sys.stdout.flush()

        measurements: list[Measurement] = []
        for index, (u, v) in enumerate(CALIBRATION_POINTS, start=1):
            frame_x, frame_y = letterbox_point(info.letterbox, u, v)
            requested = platform.map_to_stream(frame_x, frame_y)
            expected = (u * window.width(), v * window.height())
            before = len(window.clicks)
            await platform.pointer_move(frame_x, frame_y)
            await asyncio.sleep(0.25)
            await platform.pointer_button("left", True)
            await asyncio.sleep(0.08)
            await platform.pointer_button("left", False)
            await asyncio.sleep(0.45)
            measured = window.clicks[-1] if len(window.clicks) > before else None
            measurements.append(
                Measurement(expected=expected, requested=requested, measured=measured)
            )
            if measured is None:
                print(f"  click {index}: asked ({requested[0]:.0f}, {requested[1]:.0f}), "
                      "no click arrived")
                print("  the click did not reach our window, so no further clicks are sent "
                      "(nothing else should be touched)")
                break
            else:
                print(f"  click {index}: asked ({requested[0]:.0f}, {requested[1]:.0f}), "
                      f"expected ({expected[0]:.0f}, {expected[1]:.0f}), "
                      f"landed ({measured[0]:.0f}, {measured[1]:.0f})")
            sys.stdout.flush()

        result = replace(result, measurements=tuple(measurements))
        print()
        print(format_calibration_report(result))
        completed = result.completed
        if not completed:
            return 1
        derived = derive_pointer_scale(
            [item.requested for item in completed], [item.measured for item in completed]
        )
        worst = result.max_error or 0.0
        if worst > CALIBRATION_TOLERANCE_PX:
            print()
            print(f"  re-run with --scale {derived:.2f} to land inside the tolerance")
            return 1
        return 0
    finally:
        if window is not None:
            window.close()
        if descriptor is not None:
            os.close(descriptor)
        await platform.stop()


if __name__ == "__main__":
    raise SystemExit(main())
