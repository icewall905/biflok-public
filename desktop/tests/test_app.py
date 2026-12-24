"""The Qt bootstrap, headless: the overlay window and the qasync binding."""

from __future__ import annotations

import pytest

try:
    from biflok_desktop_bee import app as bee_app
except Exception as error:  # pragma: no cover - depends on the shell, see PROGRESS.md
    pytest.skip(
        f"PySide6 cannot load in this process ({error}); "
        "run the suite with `env -u LD_LIBRARY_PATH QT_QPA_PLATFORM=offscreen`",
        allow_module_level=True,
    )


def test_the_overlay_title_is_exactly_the_planned_one():
    application = bee_app.create_application(["biflok-desktop-bee-tests"])
    overlay = bee_app.OverlayPlaceholder()
    try:
        assert overlay.windowTitle() == "Desktop Bee — overlay"
        assert application.applicationName() == "biflok-desktop-bee"
        assert application.desktopFileName() == "org.biflok.DesktopBee"
    finally:
        overlay.close()


def test_the_overlay_shows_offscreen():
    application = bee_app.create_application(["biflok-desktop-bee-tests"])
    overlay = bee_app.OverlayPlaceholder()
    try:
        overlay.show()
        application.processEvents()
        assert overlay.isVisible()
    finally:
        overlay.close()


def test_qasync_binds_to_pyside6_not_the_distribution_pyqt5():
    # qasync picks the first Qt wrapper it can import (PyQt5 before PySide6); this machine has
    # both, and binding to PyQt5 leaves timers and socket notifiers dead in our process.
    import qasync

    assert qasync.QtCore.__name__ == "PySide6.QtCore"
