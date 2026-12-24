"""Shared test setup: headless Qt, and no test ever touches the real user directories."""

from __future__ import annotations

import os

import pytest

# The suite must run without a display; PySide6 itself still needs LD_LIBRARY_PATH unset in this
# shell (desktop-bee-plan/PROGRESS.md), which the documented check command does.
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture(autouse=True)
def isolated_user_dirs(tmp_path, monkeypatch):
    """Send the config file and the data directory to the test's own temporary directory."""
    monkeypatch.setenv("BIFLOK_DESKTOP_CONFIG", str(tmp_path / "config" / "config.toml"))
    monkeypatch.setenv("BIFLOK_DESKTOP_DATA", str(tmp_path / "data"))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
