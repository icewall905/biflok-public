"""`desktop.open`: what it opens, what it refuses, and how the gate and controller use it."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from biflok_desktop_bee import launcher
from biflok_desktop_bee.launcher import LaunchError, check_target, open_target


def _entry(root: Path, file: str, body: str) -> None:
    path = root / "applications" / file
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("[Desktop Entry]\nType=Application\n" + body, encoding="utf-8")


@pytest.fixture
def apps(tmp_path: Path) -> list[Path]:
    _entry(tmp_path, "firefox_firefox.desktop",
           "Name=Firefox Web Browser\nGenericName=Web Browser\nExec=firefox %u\n"
           "Categories=Network;WebBrowser;\nKeywords=Internet;WWW;\n")
    _entry(tmp_path, "google-chrome.desktop",
           "Name=Google Chrome\nExec=google-chrome %U\nCategories=Network;WebBrowser;\n")
    _entry(tmp_path, "org.kde.dolphin.desktop",
           "Name=Dolphin\nGenericName=File Manager\nExec=dolphin %u\nKeywords=files;folder;\n")
    _entry(tmp_path, "org.kde.konsole.desktop",
           "Name=Konsole\nGenericName=Terminal\nExec=konsole\n")
    _entry(tmp_path, "vivaldi-abc-Default.desktop",
           "Name=Files - Nextcloud\nExec=vivaldi --profile-directory=Default --app-id=abc\n")
    _entry(tmp_path, "hidden.desktop", "Name=Secret Tool\nExec=secret\nNoDisplay=true\n")
    return [tmp_path / "applications"]


def _spawned() -> tuple[list[list[str]], launcher.Spawn]:
    calls: list[list[str]] = []
    return calls, calls.append


def _no_default(*_args: object, **_kwargs: object) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess([], 0, stdout="", stderr="")


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("firefox", "firefox_firefox.desktop"),
        ("Firefox", "firefox_firefox.desktop"),
        ("chrome", "google-chrome.desktop"),
        ("files", "org.kde.dolphin.desktop"),
        ("file manager", "org.kde.dolphin.desktop"),
        ("terminal", "org.kde.konsole.desktop"),
        ("dolphin", "org.kde.dolphin.desktop"),
    ],
)
def test_a_program_is_found_by_name_generic_name_or_keyword(
    apps: list[Path], name: str, expected: str
) -> None:
    calls, spawn = _spawned()
    open_target(name, dirs=apps, spawn=spawn, run=_no_default)
    assert len(calls) == 1
    assert Path(calls[0][-1]).name == expected or calls[0][-1] == expected.removesuffix(".desktop")


@pytest.mark.parametrize(("name", "expected"), [
    # What a model asked for on KDE: another desktop's program, or an everyday word for its kind.
    ("gnome-control-center", "System Settings"),
    ("control panel", "System Settings"),
    ("nautilus", "Dolphin"),
    ("word", "Writer"),  # and not "Passwords and Keys"
    ("microsoft word", "Writer"),
])
def test_other_names_for_a_kind_of_program_find_the_one_that_is_installed(
    apps: list[Path], name: str, expected: str | None
) -> None:
    root = apps[0].parent
    _entry(root, "systemsettings.desktop", "Name=System Settings\nExec=systemsettings\n")
    _entry(root, "seahorse.desktop",
           "Name=Passwords and Keys\nExec=seahorse\nKeywords=password;\n")
    _entry(root, "writer.desktop", "Name=Writer\nGenericName=Word Processor\nExec=writer\n")
    entries = launcher.installed_entries(apps)
    found = launcher.find_entry(name, entries)
    assert (found.name if found else None) == expected
    _entry(root, "nautilus.desktop", "Name=Nautilus\nExec=nautilus\n")
    found = launcher.find_entry("nautilus", launcher.installed_entries(apps))
    assert found is not None and found.name == "Nautilus"  # an installed program wins


def test_browser_means_the_default_browser(apps: list[Path]) -> None:
    calls, spawn = _spawned()

    def default(*_args: object, **_kwargs: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess([], 0, stdout="google-chrome.desktop\n", stderr="")

    note = open_target("browser", dirs=apps, spawn=spawn, run=default)
    assert "google-chrome" in calls[0][-1]
    assert note == "started Google Chrome"


def test_browser_falls_back_to_any_web_browser(apps: list[Path]) -> None:
    calls, spawn = _spawned()
    note = open_target("web browser", dirs=apps, spawn=spawn, run=_no_default)
    assert len(calls) == 1
    assert note in ("started Firefox Web Browser", "started Google Chrome")


def test_a_web_address_goes_to_xdg_open(apps: list[Path]) -> None:
    calls, spawn = _spawned()
    open_target("https://example.org/page?q=1", dirs=apps, spawn=spawn, run=_no_default)
    assert calls == [["xdg-open", "https://example.org/page?q=1"]]


def test_a_hidden_entry_is_never_started(apps: list[Path]) -> None:
    _calls, spawn = _spawned()
    with pytest.raises(LaunchError):
        open_target("secret tool", dirs=apps, spawn=spawn, run=_no_default)


def test_an_unknown_program_is_an_error_not_a_guess(apps: list[Path]) -> None:
    calls, spawn = _spawned()
    with pytest.raises(LaunchError, match="no installed program"):
        open_target("photoshop", dirs=apps, spawn=spawn, run=_no_default)
    assert calls == []


@pytest.mark.parametrize(
    "target",
    [
        "",
        "   ",
        "file:///etc/passwd",
        "javascript:alert(1)",
        "ftp://example.org",
        "https://",
        "https://exa mple.org",
        "firefox; rm -rf ~",
        "/usr/bin/firefox",
        "$(reboot)",
        "x" * 201,
        None,
    ],
)
def test_anything_else_is_refused(target: object) -> None:
    with pytest.raises(LaunchError):
        check_target(target)


def test_the_safety_gate_refuses_a_bad_target_and_needs_drive() -> None:
    from biflok_desktop_bee.safety import (
        REASON_ACTIONS_OFF,
        REASON_OPEN_TARGET,
        SafetyGate,
    )

    gate = SafetyGate()
    context = _context(allow_actions=True)
    assert not gate.decide("desktop.open", {"target": "firefox"}, context=context).refused
    refused = gate.decide("desktop.open", {"target": "file:///etc"}, context=context)
    assert refused.refused and refused.reason == REASON_OPEN_TARGET
    off = gate.decide("desktop.open", {"target": "firefox"}, context=_context(allow_actions=False))
    assert off.refused and off.reason == REASON_ACTIONS_OFF


def _context(*, allow_actions: bool):
    from biflok_desktop_bee.safety import ActionContext

    return ActionContext(allow_actions=allow_actions)


def test_window_names_cover_snaps_flatpaks_and_reverse_dns(tmp_path):
    from biflok_desktop_bee.launcher import read_entry

    def entry(name: str, body: str):
        path = tmp_path / name
        path.write_text("[Desktop Entry]\nType=Application\nName=X\n" + body)
        return read_entry(tmp_path, path)

    assert "firefox" in entry("firefox_firefox.desktop", "Exec=/snap/bin/firefox %u\n").window_names()
    assert entry("librewolf.desktop", "Exec=/usr/share/librewolf/librewolf %u\n").window_names() == (
        "librewolf",
    )
    dolphin = entry("org.kde.dolphin.desktop", "Exec=dolphin %u\nStartupWMClass=Dolphin\n")
    assert {"org.kde.dolphin", "dolphin"} <= set(dolphin.window_names())
    flat = entry("org.gimp.GIMP.desktop", "Exec=/usr/bin/flatpak run --branch=stable org.gimp.GIMP\n")
    assert "gimp" in flat.window_names()


def test_launch_of_a_url_names_the_default_browser(tmp_path):
    from biflok_desktop_bee import launcher

    apps = tmp_path / "applications"
    apps.mkdir()
    (apps / "librewolf.desktop").write_text(
        "[Desktop Entry]\nType=Application\nName=LibreWolf\nExec=librewolf %u\n"
        "Categories=Network;WebBrowser;\n"
    )
    spawned: list[list[str]] = []

    class Done:
        stdout = "librewolf.desktop\n"

    opened = launcher.launch(
        "https://example.org/", dirs=[apps], spawn=spawned.append, run=lambda *a, **k: Done()
    )
    assert spawned and spawned[0][0] == "xdg-open"
    assert opened.label == "LibreWolf"
    assert opened.window_names == ("librewolf",)


def test_a_program_gets_the_session_settings_the_bee_was_started_without(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = "XDG_CONFIG_DIRS=/session/xdg\nLANG=da_DK.UTF-8\nSECRET=x\nKDE_ODD=$'a b'\n"
    monkeypatch.setattr(
        launcher.subprocess, "run",
        lambda argv, **_: subprocess.CompletedProcess(argv, 0, stdout=session),
    )
    monkeypatch.delenv("XDG_CONFIG_DIRS", raising=False)
    monkeypatch.delenv("KDE_ODD", raising=False)
    monkeypatch.delenv("SECRET", raising=False)
    monkeypatch.setenv("LANG", "en_DK.UTF-8")
    environment = launcher.session_environment()
    assert environment["XDG_CONFIG_DIRS"] == "/session/xdg"
    assert environment["LANG"] == "en_DK.UTF-8"
    assert "SECRET" not in environment and "KDE_ODD" not in environment


def test_a_program_still_starts_without_systemd(monkeypatch: pytest.MonkeyPatch) -> None:
    def missing(*_: object, **__: object) -> None:
        raise FileNotFoundError("systemctl")

    monkeypatch.setattr(launcher.subprocess, "run", missing)
    monkeypatch.setenv("LANG", "en_DK.UTF-8")
    assert launcher.session_environment()["LANG"] == "en_DK.UTF-8"
