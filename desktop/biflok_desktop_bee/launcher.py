"""`desktop.open`: start a program by name, or open a web page, without hunting for its icon.

Finding a launcher icon in a 1280-pixel frame of a panel is the slowest and least reliable thing
a desktop turn does (a whole turn once spent its 25 steps clicking at the top panel trying to
start a browser). The freedesktop way is one command: the desktop entry of the program, or the
default handler of an http(s) URL.

What is opened is bounded on purpose:

* a URL must be `http://` or `https://` — never `file:`, a custom scheme or a command;
* a program is only ever an installed desktop entry, found by its id, name, generic name or
  keywords; nothing the model writes is run as a command line;
* "browser" (and "web browser") means the user's default browser.
"""

from __future__ import annotations

import configparser
import logging
import os
import re
import shlex
import shutil
import subprocess
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

log = logging.getLogger(__name__)

#: Longest target `desktop.open` takes, matching the server's argument limit.
TARGET_MAX_LENGTH = 200

#: What a program name may hold: letters, digits, spaces and a few separators. No path, no
#: shell metacharacters — the name only ever selects an installed desktop entry.
_APP_NAME = re.compile(r"^[\w .+-]{1,80}$")

#: Words that mean "the default web browser".
_BROWSER_WORDS = frozenset({"browser", "web browser", "internet", "the browser", "webbrowser"})


class LaunchError(Exception):
    """The target cannot be opened; the message is safe to send to the server."""


@dataclass(frozen=True, slots=True)
class DesktopEntry:
    """One installed application, as far as choosing it goes."""

    id: str
    path: Path
    name: str
    generic_name: str
    keywords: tuple[str, ...]
    categories: tuple[str, ...]
    #: A browser's "install as app" shortcut (Chrome, Vivaldi, Brave, Edge): a web page, not a
    #: program, so a real program of the same name wins.
    web_app: bool = False
    #: `StartupWMClass`, and the program file's name: how its windows are recognised.
    wm_class: str = ""
    program: str = ""

    def window_names(self) -> tuple[str, ...]:
        """Lower-case names a window of this program may carry (KWin's class or file name)."""
        names = [self.id.removesuffix(".desktop"), self.wm_class, self.program]
        stem = self.id.removesuffix(".desktop")
        if "_" in stem:  # a snap: firefox_firefox.desktop is the class "firefox"
            names.append(stem.split("_", 1)[0])
        if "." in stem:  # org.kde.dolphin
            names.append(stem.rsplit(".", 1)[-1])
        seen: list[str] = []
        for name in names:
            name = name.strip().lower()
            if name and name not in seen:
                seen.append(name)
        return tuple(seen)


@dataclass(frozen=True)
class Opened:
    """What `launch` did: a note for the model and how to recognise the program's windows."""

    note: str
    label: str
    window_names: tuple[str, ...] = ()


def is_url(target: str) -> bool:
    """Whether the target is meant as a web address (it carries a scheme)."""
    return "://" in target or target.lower().startswith(("http:", "https:"))


def check_target(target: object) -> str:
    """The target, stripped, or `LaunchError` when it can never be opened."""
    if not isinstance(target, str) or not target.strip():
        raise LaunchError("give the program name or the web address to open")
    text = target.strip()
    if len(text) > TARGET_MAX_LENGTH:
        raise LaunchError("the target is too long")
    if is_url(text):
        parts = urlsplit(text)
        if parts.scheme.lower() not in ("http", "https") or not parts.netloc:
            raise LaunchError("only http and https web addresses can be opened")
        if any(ch.isspace() for ch in text):
            raise LaunchError("a web address has no spaces")
        return text
    if not _APP_NAME.match(text):
        raise LaunchError("a program name is letters, digits and spaces only")
    return text


# -- Desktop entries ------------------------------------------------------------------------


def application_dirs(environ: os._Environ[str] | dict[str, str] | None = None) -> list[Path]:
    """XDG application directories, the user's own first (their entries win)."""
    env = os.environ if environ is None else environ
    home = Path(env.get("HOME") or Path.home())
    data_home = Path(env.get("XDG_DATA_HOME") or home / ".local" / "share")
    data_dirs = (env.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share").split(":")
    extra = ["/var/lib/snapd/desktop", "/var/lib/flatpak/exports/share",
             str(home / ".local/share/flatpak/exports/share")]
    seen: list[Path] = []
    for base in [str(data_home), *data_dirs, *extra]:
        if not base:
            continue
        path = Path(base) / "applications"
        if path not in seen:
            seen.append(path)
    return seen


def _entry_id(root: Path, path: Path) -> str:
    """The desktop-file id: the path under `applications/` with `/` turned into `-`."""
    return str(path.relative_to(root)).replace(os.sep, "-")


def read_entry(root: Path, path: Path) -> DesktopEntry | None:
    """One `.desktop` file as a launchable application, or None when it is not one."""
    parser = configparser.ConfigParser(interpolation=None, strict=False)
    try:
        with path.open(encoding="utf-8", errors="replace") as handle:
            parser.read_file(handle)
    except (OSError, configparser.Error):
        return None
    if not parser.has_section("Desktop Entry"):
        return None
    section = parser["Desktop Entry"]
    if section.get("Type", "Application") != "Application":
        return None
    if section.get("NoDisplay", "false").lower() == "true":
        return None
    if section.get("Hidden", "false").lower() == "true":
        return None
    if not section.get("Exec"):
        return None

    def split(value: str | None) -> tuple[str, ...]:
        return tuple(part.strip() for part in (value or "").split(";") if part.strip())

    return DesktopEntry(
        id=_entry_id(root, path),
        path=path,
        name=section.get("Name", ""),
        generic_name=section.get("GenericName", ""),
        keywords=split(section.get("Keywords")),
        categories=split(section.get("Categories")),
        web_app="--app-id=" in section.get("Exec", ""),
        wm_class=section.get("StartupWMClass", ""),
        program=_program_name(section.get("Exec", "")),
    )


def _program_name(command: str) -> str:
    """`/usr/share/librewolf/librewolf %u` → `librewolf`; `env A=1 foo` → `foo`; `flatpak run x.y.Z` → `Z`."""
    try:
        words = shlex.split(command)
    except ValueError:
        words = command.split()
    words = [word for word in words if not word.startswith("%")]
    while words and (words[0] == "env" or "=" in words[0]):
        words = words[1:]
    if not words:
        return ""
    if Path(words[0]).name == "flatpak" and "run" in words:
        rest = [word for word in words[words.index("run") + 1:] if not word.startswith("-")]
        return rest[0].rsplit(".", 1)[-1] if rest else ""
    return Path(words[0]).name


def installed_entries(dirs: Iterable[Path]) -> list[DesktopEntry]:
    """Every launchable entry; an id found earlier (the user's own) hides a later one."""
    entries: dict[str, DesktopEntry] = {}
    for root in dirs:
        if not root.is_dir():
            continue
        for path in sorted(root.rglob("*.desktop")):
            entry_id = _entry_id(root, path)
            if entry_id in entries:
                continue
            entry = read_entry(root, path)
            if entry is not None:
                entries[entry_id] = entry
    return list(entries.values())


#: Names people and models use for a kind of program, or for another desktop's program of that
#: kind, and the kind this desktop's own entry goes by. Only asked when the name itself has no
#: real match, so an installed program always wins.
_OTHER_NAMES = {
    "system settings": ("gnome control center", "control center", "control panel", "preferences",
                        "gnome settings", "kde settings"),
    "file manager": ("nautilus", "file explorer", "windows explorer", "finder", "gnome files",
                     "thunar", "nemo"),
    "text editor": ("notepad", "gedit", "gnome text editor", "textedit"),
    "calculator": ("gnome calculator",),
    "terminal": ("gnome terminal", "command prompt", "terminal emulator"),
    "system monitor": ("task manager", "gnome system monitor"),
    "document viewer": ("pdf viewer", "pdf reader", "evince"),
    "image viewer": ("eog", "photo viewer", "photos"),
    "archiving tool": ("archive manager", "file roller"),
    "word processor": ("word", "microsoft word"),
}
_KIND_OF = {name: kind for kind, names in _OTHER_NAMES.items() for name in names}
#: A score up to this is only a piece of a name or description: "word" in "Passwords and Keys".
_WEAK_SCORE = 40


def _norm(text: str) -> str:
    return " ".join(text.lower().replace("-", " ").replace("_", " ").split())


def _native_bonus(entry: DesktopEntry) -> int:
    """On KDE, KDE's own program wins a tie ("terminal" is Konsole, not another terminal)."""
    desktop = os.environ.get("XDG_CURRENT_DESKTOP", "").upper()
    return 5 if "KDE" in desktop and entry.id.startswith("org.kde.") else 0


def _score(query: str, entry: DesktopEntry) -> int:
    """How well one entry answers the name; 0 is no match at all."""
    stem = _norm(entry.id.removesuffix(".desktop"))
    name = _norm(entry.name)
    generic = _norm(entry.generic_name)
    keywords = [_norm(word) for word in entry.keywords]
    last = stem.split(".")[-1] if "." in stem else stem
    if query in (name, stem, last):
        return 100
    if query == generic:
        return 85 + _native_bonus(entry)
    words = name.split()
    if query in words and len(words) <= 2:
        return 80  # "chrome" is Google Chrome, not a program that lists "chrome" as a keyword
    if query in keywords:
        return 75 + _native_bonus(entry)
    if query in words or query in stem.split():
        return 70
    if name.startswith(query) or last.startswith(query) or stem.startswith(query):
        return 60
    if query in name or query in stem:
        return 40
    # From the start of a word: "word" is not in "password".
    if any(f" {query}" in f" {text}" for text in (generic, *keywords)):
        return 20
    return 0


def find_entry(query: str, entries: Sequence[DesktopEntry]) -> DesktopEntry | None:
    """The best-matching application for a name, or None."""
    wanted = _norm(query)
    score, entry = _best_match(wanted, entries)
    if score <= _WEAK_SCORE and wanted in _KIND_OF:
        entry = _best_match(_KIND_OF[wanted], entries)[1] or entry
    return entry


def _best_match(
    wanted: str, entries: Sequence[DesktopEntry]
) -> tuple[int, DesktopEntry | None]:
    best: tuple[int, DesktopEntry] | None = None
    for entry in entries:
        score = _score(wanted, entry)
        if score and entry.web_app:
            score = max(1, score - 50)
        if score and (best is None or score > best[0]):
            best = (score, entry)
    return (0, None) if best is None else best


def default_browser(
    entries: Sequence[DesktopEntry], run: Callable[..., subprocess.CompletedProcess[str]]
) -> DesktopEntry | None:
    """The user's default web browser, or the first installed one."""
    wanted: str | None = None
    if shutil.which("xdg-settings"):
        try:
            done = run(
                ["xdg-settings", "get", "default-web-browser"],
                capture_output=True, text=True, timeout=5, check=False,
            )
            wanted = (done.stdout or "").strip() or None
        except (OSError, subprocess.SubprocessError):
            wanted = None
    if wanted:
        for entry in entries:
            if entry.id == wanted:
                return entry
    for entry in entries:
        if "WebBrowser" in entry.categories:
            return entry
    return None


# -- Opening --------------------------------------------------------------------------------


Spawn = Callable[[list[str]], None]


#: The parts of the login session's environment a program must share with the desktop.
_SESSION_KEYS = ("XDG_", "KDE_", "LC_", "LANG", "QT_", "GTK_", "DESKTOP_SESSION")


def session_environment() -> dict[str, str]:
    """This process's environment, completed with what the login session has and it lacks.

    A bee started from a terminal, over SSH or by a script can miss `XDG_CONFIG_DIRS`. A KDE
    program started without it disagrees with the desktop about the shared application index
    (ksycoca); both rebuild it over and over, and every KDE program freezes for seconds.
    """
    environment = dict(os.environ)
    try:
        done = subprocess.run(
            ["systemctl", "--user", "show-environment"],
            capture_output=True, text=True, timeout=2, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return environment
    for line in (done.stdout or "").splitlines():
        key, separator, value = line.partition("=")
        # systemd writes a value with special characters as $'...'; none of these needs one.
        if separator and key.startswith(_SESSION_KEYS) and not value.startswith("$'"):
            environment.setdefault(key, value)
    return environment


def _spawn(argv: list[str]) -> None:
    """Start a program detached from Desktop Bee, so it outlives a restart of the bee."""
    subprocess.Popen(
        argv,
        env=session_environment(),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
        close_fds=True,
    )


def _launch_argv(entry: DesktopEntry) -> list[str]:
    """The command that starts a desktop entry the way the desktop itself does."""
    if shutil.which("gio"):
        return ["gio", "launch", str(entry.path)]
    if shutil.which("gtk-launch"):
        return ["gtk-launch", entry.id.removesuffix(".desktop")]
    if shutil.which("kioclient"):
        return ["kioclient", "exec", str(entry.path)]
    raise LaunchError("this desktop has no launcher command (gio, gtk-launch or kioclient)")


def launch(
    target: object,
    *,
    dirs: Iterable[Path] | None = None,
    spawn: Spawn = _spawn,
    run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> Opened:
    """Open a web address or start a program; say what was opened and how its windows look."""
    text = check_target(target)
    if is_url(text):
        if not shutil.which("xdg-open"):
            raise LaunchError("this desktop has no xdg-open")
        try:
            browser = default_browser(
                installed_entries(application_dirs() if dirs is None else dirs), run
            )
        except Exception:  # noqa: BLE001 - knowing the browser only helps bring it forward
            browser = None
        spawn(["xdg-open", text])
        log.info("opened a web address (browser %s)", browser.id if browser else "unknown")
        return Opened(
            note="opened the web address in the default browser",
            label=(browser.name or browser.id) if browser else "the browser",
            window_names=browser.window_names() if browser else (),
        )
    entries = installed_entries(application_dirs() if dirs is None else dirs)
    if _norm(text) in _BROWSER_WORDS:
        entry = default_browser(entries, run)
    else:
        entry = find_entry(text, entries)
    if entry is None:
        raise LaunchError("no installed program matches that name")
    spawn(_launch_argv(entry))
    log.info("started %s (windows: %s)", entry.id, ", ".join(entry.window_names()))
    label = entry.name or entry.id
    return Opened(note=f"started {label}", label=label, window_names=entry.window_names())


def open_target(
    target: object,
    *,
    dirs: Iterable[Path] | None = None,
    spawn: Spawn = _spawn,
    run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> str:
    """Open a web address or start a program; return a short note of what was opened."""
    return launch(target, dirs=dirs, spawn=spawn, run=run).note


__all__ = [
    "TARGET_MAX_LENGTH",
    "DesktopEntry",
    "LaunchError",
    "Opened",
    "application_dirs",
    "check_target",
    "default_browser",
    "find_entry",
    "installed_entries",
    "is_url",
    "launch",
    "open_target",
    "read_entry",
]
