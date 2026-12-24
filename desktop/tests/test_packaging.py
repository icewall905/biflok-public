"""The packaging layer: the `.desktop` template, `install.sh`, the icons and the README (DB-23).

Every check runs against a throwaway `HOME`, so a test can never write to the real
`~/.local/share/applications`, `~/.config/autostart` or anywhere else the user's session reads.
The virtual environment is a stub (see `fake_venv`) and `BIFLOK_DESKTOP_SKIP_VENV=1` keeps `uv`
out of the tests: the real install from a clean venv is the DB-23 acceptance run, done by hand
and recorded in `desktop-bee-plan/PROGRESS.md`.

The app id is not a detail: the portal refuses `Registry.Register` with "App info not found"
until `~/.local/share/applications/org.biflok.DesktopBee.desktop` exists (04 §4.2.1, notes/
DB-05-calibration.md), so the entry, `Icon=` and `StartupWMClass=` all have to carry it.
"""

from __future__ import annotations

import os
import shutil
import struct
import subprocess
import sys
import xml.etree.ElementTree as ElementTree
from pathlib import Path

import pytest

PACKAGING_DIR = Path(__file__).resolve().parents[1] / "packaging"
INSTALL_SH = PACKAGING_DIR / "install.sh"
TEMPLATE = PACKAGING_DIR / "biflok-desktop-bee.desktop"
ICONS_DIR = PACKAGING_DIR / "icons"
README = PACKAGING_DIR / "README.md"

APP_ID = "org.biflok.DesktopBee"
DESKTOP_FILE_NAME = f"{APP_ID}.desktop"
CONSOLE_SCRIPT = "biflok-desktop-bee"
EXEC_PLACEHOLDER = "@EXEC@"

REQUIRED_KEYS = ("Type", "Name", "Exec", "Icon", "StartupWMClass", "Categories")

#: The sizes install.sh renders PNGs for; the launcher reads whichever it asks for.
ICON_SIZES = (16, 22, 24, 32, 48, 64, 128, 256)


# -- Reading desktop files ------------------------------------------------------------------


def parse_desktop_file(path: Path) -> dict[str, dict[str, str]]:
    """Parse a desktop file into `{group: {key: value}}`, skipping comments and blank lines."""
    groups: dict[str, dict[str, str]] = {}
    current: dict[str, str] | None = None
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("[") and line.endswith("]"):
            current = groups.setdefault(line[1:-1], {})
            continue
        if current is None:
            continue
        key, _, value = line.partition("=")
        current[key.strip()] = value.strip()
    return groups


def png_size(path: Path) -> tuple[int, int]:
    """The width and height from a PNG's IHDR chunk, without any image library."""
    header = path.read_bytes()[:24]
    assert header[:8] == b"\x89PNG\r\n\x1a\n", f"{path} is not a PNG"
    width, height = struct.unpack(">II", header[16:24])
    return width, height


# -- Running install.sh in a throwaway HOME -------------------------------------------------


@pytest.fixture
def throwaway_home(tmp_path: Path) -> Path:
    """A private HOME that install.sh may write everything into."""
    home = tmp_path / "home"
    home.mkdir()
    return home


@pytest.fixture
def fake_venv(throwaway_home: Path) -> Path:
    """A stand-in for the installed virtual environment.

    `bin/python` forwards to the interpreter running the tests (it has PySide6, so the icons are
    really rendered), and `bin/biflok-desktop-bee` is what `Exec=` has to point at. The path has
    a space in it on purpose: install.sh must quote its paths.
    """
    bin_dir = throwaway_home / "venv with a space" / "bin"
    bin_dir.mkdir(parents=True)
    python = bin_dir / "python"
    python.write_text(f'#!/bin/sh\nexec "{sys.executable}" "$@"\n', encoding="utf-8")
    console_script = bin_dir / CONSOLE_SCRIPT
    console_script.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    for path in (python, console_script):
        path.chmod(0o755)
    return bin_dir.parent


def run_install(
    home: Path,
    venv: Path,
    *args: str,
    script: Path = INSTALL_SH,
    env_overrides: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run install.sh with a clean environment that cannot reach the user's real directories."""
    env = {
        "HOME": str(home),
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "LANG": os.environ.get("LANG", "C.UTF-8"),
        "BIFLOK_DESKTOP_VENV": str(venv),
        "BIFLOK_DESKTOP_SKIP_VENV": "1",
        # XDG_* is left out on purpose: conftest.py clears it for the suite, and an inherited
        # value would send the launcher entry to a directory this test does not own.
    }
    env.update(env_overrides or {})
    return subprocess.run(
        ["bash", str(script), *args],
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )


def applications_dir(home: Path) -> Path:
    return home / ".local" / "share" / "applications"


def hicolor_dir(home: Path) -> Path:
    return home / ".local" / "share" / "icons" / "hicolor"


def autostart_dir(home: Path) -> Path:
    return home / ".config" / "autostart"


def installed_desktop_file(home: Path) -> Path:
    return applications_dir(home) / DESKTOP_FILE_NAME


# -- The template ---------------------------------------------------------------------------


def test_template_has_every_key_a_launcher_needs():
    groups = parse_desktop_file(TEMPLATE)

    assert "Desktop Entry" in groups
    entry = groups["Desktop Entry"]
    for key in REQUIRED_KEYS:
        assert key in entry, f"the template has no {key}= line"
        assert entry[key], f"{key}= is empty"

    assert entry["Type"] == "Application"
    assert entry["Name"] == "Desktop Bee"
    assert entry["Icon"] == APP_ID
    assert entry["StartupWMClass"] == APP_ID
    # Categories has to be a list, and the last item has to end with the separator.
    assert entry["Categories"].startswith("Utility;")
    assert entry["Categories"].endswith(";")


def test_template_leaves_the_absolute_path_to_the_installer():
    groups = parse_desktop_file(TEMPLATE)

    # The venv path is not knowable in a checkout: install.sh fills it in.
    assert groups["Desktop Entry"]["Exec"] == EXEC_PLACEHOLDER
    for name, group in groups.items():
        if "Exec" in group:
            assert EXEC_PLACEHOLDER in group["Exec"], f"{name} does not use the placeholder"
            assert CONSOLE_SCRIPT not in group["Exec"], f"{name} hardcodes the console script"


def test_the_app_id_is_in_the_template_and_in_the_installer():
    assert APP_ID in TEMPLATE.read_text(encoding="utf-8")
    assert APP_ID in INSTALL_SH.read_text(encoding="utf-8")


def test_template_offers_the_fake_platform_and_reset_actions():
    groups = parse_desktop_file(TEMPLATE)

    assert groups["Desktop Entry"]["Actions"] == "FakePlatform;ResetPortal;"
    for action in ("FakePlatform", "ResetPortal"):
        section = groups[f"Desktop Action {action}"]
        assert section["Name"]
        assert section["Exec"].startswith(f"{EXEC_PLACEHOLDER} --")
    assert "--fake-platform" in groups["Desktop Action FakePlatform"]["Exec"]
    assert "--reset-portal" in groups["Desktop Action ResetPortal"]["Exec"]


# -- The script -----------------------------------------------------------------------------


def test_install_sh_passes_bash_syntax_check():
    result = subprocess.run(
        ["bash", "-n", str(INSTALL_SH)], capture_output=True, text=True, check=False
    )

    assert result.returncode == 0, result.stderr


def test_install_sh_writes_the_launcher_entry(throwaway_home, fake_venv):
    result = run_install(throwaway_home, fake_venv)

    assert result.returncode == 0, result.stderr
    target = installed_desktop_file(throwaway_home)
    assert target.is_file()

    entry = parse_desktop_file(target)["Desktop Entry"]
    expected_exec = str(fake_venv / "bin" / CONSOLE_SCRIPT)
    assert entry["Exec"] == expected_exec
    assert entry["TryExec"] == expected_exec
    assert entry["Icon"] == APP_ID
    assert entry["StartupWMClass"] == APP_ID
    assert EXEC_PLACEHOLDER not in target.read_text(encoding="utf-8")
    assert target.stat().st_mode & 0o777 == 0o644


def test_installer_only_rewrites_the_exec_lines(throwaway_home, fake_venv):
    """The substitution is per key: a comment that mentions the placeholder must survive."""
    assert run_install(throwaway_home, fake_venv).returncode == 0

    comments = [
        line for line in TEMPLATE.read_text(encoding="utf-8").splitlines() if line.startswith("#")
    ]
    installed = installed_desktop_file(throwaway_home).read_text(encoding="utf-8").splitlines()

    assert comments, "the template has no header comment to check"
    for comment in comments:
        assert comment in installed


def test_installed_entry_passes_desktop_file_validate(throwaway_home, fake_venv):
    validator = shutil.which("desktop-file-validate")
    if validator is None:
        pytest.skip("desktop-file-validate is not installed")

    assert run_install(throwaway_home, fake_venv).returncode == 0
    result = subprocess.run(
        [validator, str(installed_desktop_file(throwaway_home))],
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stdout + result.stderr


def test_install_sh_installs_the_bee_icons(throwaway_home, fake_venv):
    assert run_install(throwaway_home, fake_venv).returncode == 0

    scalable = hicolor_dir(throwaway_home) / "scalable" / "apps" / f"{APP_ID}.svg"
    assert scalable.is_file()
    assert scalable.read_bytes() == (ICONS_DIR / f"{APP_ID}.svg").read_bytes()

    for size in ICON_SIZES:
        png = hicolor_dir(throwaway_home) / f"{size}x{size}" / "apps" / f"{APP_ID}.png"
        assert png.is_file(), f"no {size}x{size} PNG"
        assert png_size(png) == (size, size)


def test_the_icon_file_is_the_bee_art_named_after_the_app_id():
    icon = ICONS_DIR / f"{APP_ID}.svg"
    root = ElementTree.parse(icon).getroot()

    assert root.tag.endswith("svg")
    assert "viewBox" in root.attrib
    # The name of the file is what Icon= asks the theme for.
    assert parse_desktop_file(TEMPLATE)["Desktop Entry"]["Icon"] == icon.stem


@pytest.mark.parametrize("flag,expected", [("--autostart", True), ("--no-autostart", False)])
def test_autostart_is_opt_in_and_can_be_turned_off(throwaway_home, fake_venv, flag, expected):
    plain = run_install(throwaway_home, fake_venv)
    assert plain.returncode == 0, plain.stderr
    entry = autostart_dir(throwaway_home) / DESKTOP_FILE_NAME
    assert not entry.exists()

    on = run_install(throwaway_home, fake_venv, "--autostart")
    assert on.returncode == 0, on.stderr
    assert entry.is_file()
    assert entry.read_bytes() == installed_desktop_file(throwaway_home).read_bytes()

    changed = run_install(throwaway_home, fake_venv, flag)
    assert changed.returncode == 0, changed.stderr
    assert entry.exists() is expected


def test_running_the_installer_again_changes_nothing(throwaway_home, fake_venv):
    foreign = applications_dir(throwaway_home) / "someone-elses.desktop"
    assert run_install(throwaway_home, fake_venv, "--autostart").returncode == 0
    target = installed_desktop_file(throwaway_home)
    before = target.read_bytes()
    foreign.parent.mkdir(parents=True, exist_ok=True)
    foreign.write_text("[Desktop Entry]\nType=Application\nName=Not ours\n", encoding="utf-8")

    result = run_install(throwaway_home, fake_venv, "--autostart")

    assert result.returncode == 0, result.stderr
    assert target.read_bytes() == before
    assert foreign.read_text(encoding="utf-8").startswith("[Desktop Entry]")
    # No temporary file of the atomic write may survive.
    assert sorted(item.name for item in target.parent.iterdir()) == sorted(
        [DESKTOP_FILE_NAME, "someone-elses.desktop"]
    )


def test_uninstall_removes_only_what_the_installer_wrote(throwaway_home, fake_venv):
    assert run_install(throwaway_home, fake_venv, "--autostart").returncode == 0
    foreign = applications_dir(throwaway_home) / "someone-elses.desktop"
    foreign.write_text("[Desktop Entry]\nType=Application\nName=Not ours\n", encoding="utf-8")

    result = run_install(throwaway_home, fake_venv, "--uninstall")

    assert result.returncode == 0, result.stderr
    assert not installed_desktop_file(throwaway_home).exists()
    assert not (autostart_dir(throwaway_home) / DESKTOP_FILE_NAME).exists()
    assert not (hicolor_dir(throwaway_home) / "scalable" / "apps" / f"{APP_ID}.svg").exists()
    for size in ICON_SIZES:
        icon = hicolor_dir(throwaway_home) / f"{size}x{size}" / "apps" / f"{APP_ID}.png"
        assert not icon.exists()
    assert foreign.is_file()
    # The virtual environment is left alone: uninstalling the launcher entry is not a purge.
    assert (fake_venv / "bin" / CONSOLE_SCRIPT).is_file()


def test_installer_writes_nothing_but_launcher_files_and_the_venv(throwaway_home, fake_venv):
    assert run_install(throwaway_home, fake_venv, "--autostart").returncode == 0

    written = {
        path.relative_to(throwaway_home)
        for path in throwaway_home.rglob("*")
        if path.is_file() and fake_venv not in path.parents and path != fake_venv
    }
    expected = {
        Path(".local/share/applications") / DESKTOP_FILE_NAME,
        Path(".config/autostart") / DESKTOP_FILE_NAME,
        Path(".local/share/icons/hicolor/scalable/apps") / f"{APP_ID}.svg",
    }
    expected.update(
        Path(f".local/share/icons/hicolor/{size}x{size}/apps") / f"{APP_ID}.png"
        for size in ICON_SIZES
    )

    assert written == expected
    # 06 §6.5: the config file and the token are the app's and KWallet's business, not ours.
    assert not (throwaway_home / ".config" / "biflok-desktop-bee").exists()
    assert not (throwaway_home / ".local" / "share" / "biflok-desktop-bee").exists()


def test_installer_fails_loudly_when_the_console_script_is_missing(throwaway_home, tmp_path):
    empty_venv = tmp_path / "empty venv"
    (empty_venv / "bin").mkdir(parents=True)

    result = run_install(throwaway_home, empty_venv)

    assert result.returncode != 0
    assert "no executable" in result.stderr
    assert str(empty_venv / "bin" / CONSOLE_SCRIPT) in result.stderr
    assert not installed_desktop_file(throwaway_home).exists()


def test_installer_refuses_a_console_script_that_does_not_run(throwaway_home, fake_venv):
    console = fake_venv / "bin" / CONSOLE_SCRIPT
    console.write_text("#!/bin/sh\necho exploding >&2\nexit 3\n", encoding="utf-8")
    console.chmod(0o755)

    result = run_install(throwaway_home, fake_venv)

    assert result.returncode != 0
    assert "did not answer --version" in result.stderr
    assert "exploding" in result.stderr
    assert not installed_desktop_file(throwaway_home).exists()


def test_installer_fails_loudly_when_the_template_is_missing(throwaway_home, fake_venv, tmp_path):
    checkout = tmp_path / "checkout"
    shutil.copytree(PACKAGING_DIR, checkout / "packaging")
    (checkout / "packaging" / "biflok-desktop-bee.desktop").unlink()
    (checkout / "pyproject.toml").write_text("[project]\nname = 'x'\n", encoding="utf-8")

    result = run_install(
        throwaway_home, fake_venv, script=checkout / "packaging" / "install.sh"
    )

    assert result.returncode != 0
    assert "missing the .desktop template" in result.stderr
    assert not installed_desktop_file(throwaway_home).exists()


def test_installer_stops_loudly_when_a_location_cannot_be_written(
    throwaway_home, fake_venv, tmp_path
):
    blocker = tmp_path / "not a directory"
    blocker.write_text("", encoding="utf-8")

    result = run_install(
        throwaway_home,
        fake_venv,
        env_overrides={"BIFLOK_DESKTOP_APPLICATIONS_DIR": str(blocker / "applications")},
    )

    assert result.returncode != 0
    # The ERR trap names the line and the command, not just an exit status.
    assert "stopped at line" in result.stderr
    assert not installed_desktop_file(throwaway_home).exists()


def test_installer_rejects_an_unknown_option(throwaway_home, fake_venv):
    result = run_install(throwaway_home, fake_venv, "--not-an-option")

    assert result.returncode != 0
    assert "unknown argument" in result.stderr


# -- The README -----------------------------------------------------------------------------


def test_readme_says_how_to_install_uninstall_and_start():
    text = README.read_text(encoding="utf-8")
    for anchor in (
        "packaging/install.sh",
        "--autostart",
        "--uninstall",
        APP_ID,
        "config.toml",
        "notes.db",
        "--fake-platform",
        "KWallet",
        "PROGRESS.md",
    ):
        assert anchor in text, f"the README does not mention {anchor!r}"


def test_readme_carries_the_db23_live_checklist():
    text = README.read_text(encoding="utf-8")
    for anchor in (
        "What's on my screen?",
        "hello bee",
        "/tmp/",
        "5 min",
        "3",
        "15",
        "STOP",
        "screenshot",
        "Kate",
    ):
        assert anchor in text, f"the live checklist does not mention {anchor!r}"
