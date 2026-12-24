"""Configuration file and data directory for Desktop Bee.

The config file is TOML and holds **no secrets** (06 §6.5): the Biflok token lives in the
Secret Service through `keyring` (`secrets.py`), never here, never in a log.

Two environment variables relocate everything, so tests and packaging never touch the real
user directories:

    BIFLOK_DESKTOP_CONFIG   the config *file* to read
    BIFLOK_DESKTOP_DATA     the data *directory* to use

The defaults follow the XDG base directory specification with the documented fallbacks
`~/.config/biflok-desktop-bee/config.toml` and `~/.local/share/biflok-desktop-bee/` (04 §4.1).

Every setting the settings window shows (04 §4.5) has a field here and a bound: a value that is
unknown, of the wrong type or out of range is refused with `ConfigError` naming the file rather
than silently corrected. The privacy defaults are 06 §6.3's, the confirmation classes are
06 §6.2's, and `biflok_url` must be a TLS URL unless it points at this machine (06 §6.5).
"""

from __future__ import annotations

import os
import re
import socket
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

APP_DIR_NAME = "biflok-desktop-bee"

CONFIG_PATH_ENV = "BIFLOK_DESKTOP_CONFIG"
DATA_DIR_ENV = "BIFLOK_DESKTOP_DATA"

OBSERVE_INTERVAL_DEFAULT_SECONDS = 20
OBSERVE_INTERVAL_MIN_SECONDS = 10
OBSERVE_INTERVAL_MAX_SECONDS = 300

RETENTION_DAYS_DEFAULT = 30
RETENTION_DAYS_MIN = 1
RETENTION_DAYS_MAX = 365

#: The longest TTS voice name accepted; the server names its own voices (04 §4.6).
VOICE_MAX_LENGTH = 120

#: The longest device name: what the phone app and Biflok call this computer.
DEVICE_NAME_MAX_LENGTH = 64

#: Where the red "save frames to disk" debug option writes (06 §6.5); purged after 24 h.
DEBUG_FRAMES_DIR = "debug-frames"

#: Hosts where a plain `ws://` is allowed (06 §6.5). `::1` is the IPv6 loopback.
LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})

#: 06 §6.3 privacy blocklist, by window class. Matched case-insensitively by the SafetyGate;
#: `pinentry*` is a wildcard over the pinentry programs, as 06 writes it.
DEFAULT_PRIVACY_WINDOW_CLASSES = (
    "org.keepassxc.KeePassXC",
    "1password",
    "bitwarden",
    "org.kde.kwalletmanager5",
    "org.kde.kwalletmanager",
    "polkit-kde-authentication-agent-1",
    "org.kde.polkit-kde-authentication-agent-1",
    "pinentry*",
    "ksecretd",
)

#: 06 §6.3 privacy blocklist, by window title. These are regular expressions.
DEFAULT_PRIVACY_TITLE_PATTERNS = ("(?i)private browsing|incognito|inprivate",)

#: 06 §6.2: window classes where typing and then Return needs the confirm card.
DEFAULT_CONFIRM_TYPE_CLASSES = (
    "firefox",
    "chromium",
    "google-chrome",
    "thunderbird",
    "org.kde.kmail2",
    "element",
    "discord",
    "slack",
    "signal",
    "telegram",
)

#: Settings › screen capture bounds (the protocol refuses frames past 3840×2400).
#: 1920 and not 1280: on a Full HD screen the model hit about one target in ten more.
FRAME_MAX_WIDTH_DEFAULT = 1920
FRAME_MAX_WIDTH_MIN = 640
FRAME_MAX_WIDTH_MAX = 3840
CAPTURE_FPS_DEFAULT = 1.0
CAPTURE_FPS_MIN = 0.1
CAPTURE_FPS_MAX = 2.0

_URL_SCHEMES = frozenset({"http", "https", "ws", "wss"})
_SECURE_URL_SCHEMES = frozenset({"https", "wss"})


class ConfigError(ValueError):
    """The config file exists but cannot be used."""


def is_local_host(host: str) -> bool:
    """Whether `host` is this machine, where a plain `ws://` is allowed (06 §6.5)."""
    return host.strip().lower().strip("[]") in LOCAL_HOSTS


def config_home() -> Path:
    """`$XDG_CONFIG_HOME`, or `~/.config`."""
    override = os.environ.get("XDG_CONFIG_HOME")
    return Path(override).expanduser() if override else Path.home() / ".config"


def data_home() -> Path:
    """`$XDG_DATA_HOME`, or `~/.local/share`."""
    override = os.environ.get("XDG_DATA_HOME")
    return Path(override).expanduser() if override else Path.home() / ".local" / "share"


def config_path() -> Path:
    """The config file to read: `$BIFLOK_DESKTOP_CONFIG`, else the XDG location."""
    override = os.environ.get(CONFIG_PATH_ENV)
    if override:
        return Path(override).expanduser()
    return config_home() / APP_DIR_NAME / "config.toml"


def data_dir() -> Path:
    """The data directory: `$BIFLOK_DESKTOP_DATA`, else the XDG location."""
    override = os.environ.get(DATA_DIR_ENV)
    if override:
        return Path(override).expanduser()
    return data_home() / APP_DIR_NAME


def data_path(*parts: str) -> Path:
    """A path inside the data directory (notes DB, portal restore token, logs, ...)."""
    return data_dir().joinpath(*parts)


def debug_frames_dir() -> Path:
    """Where the debug "save frames to disk" option writes, `debug-frames/` (06 §6.5)."""
    return data_path(DEBUG_FRAMES_DIR)


def ensure_data_dir() -> Path:
    """Create the data directory if needed and return it. Private to the user (0700)."""
    directory = data_dir()
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    return directory


@dataclass(frozen=True, slots=True)
class Config:
    """What `config.toml` holds. Every field has a default, so no config file is also valid."""

    biflok_url: str = ""
    # What Biflok and the phone app call this computer; empty means its hostname.
    device_name: str = ""
    observe_interval_seconds: int = OBSERVE_INTERVAL_DEFAULT_SECONDS
    allow_actions: bool = False
    speak_replies: bool = False
    voice: str = ""
    send_immediately: bool = True
    grid_hint: bool = False
    # Settings › screen capture: the widest frame sent (0 = the screen's own width, capped at
    # 3840) and how often a frame is taken, 0.1–2 per second. A turn always captures at 2 fps.
    frame_max_width: int = FRAME_MAX_WIDTH_DEFAULT
    capture_fps: float = CAPTURE_FPS_DEFAULT
    debug_save_frames: bool = False
    retention_days: int = RETENTION_DAYS_DEFAULT
    autostart: bool = False
    # While "Let it drive" is on, ask before sends, Return-after-typing, long runs and anything
    # Biflok flags. Off by default: switching drive on is the permission. Refusals still apply.
    confirm_actions: bool = False
    # android-app-plan/04 §4.1: the owner's phone may run turns here only when this is on.
    remote_allowed: bool = False
    # ...and may switch on "Let it drive" for its own turn only when this is on too.
    remote_may_drive: bool = True
    privacy_window_classes: tuple[str, ...] = DEFAULT_PRIVACY_WINDOW_CLASSES
    privacy_title_patterns: tuple[str, ...] = DEFAULT_PRIVACY_TITLE_PATTERNS
    confirm_type_classes: tuple[str, ...] = DEFAULT_CONFIRM_TYPE_CLASSES

    @classmethod
    def from_table(cls, table: Mapping[str, Any], *, source: object = "<config>") -> Config:
        """Build a config from a parsed TOML table, rejecting anything unknown or invalid."""
        unknown = sorted(set(table) - _KNOWN_KEYS)
        if unknown:
            raise ConfigError(
                f"{source}: unknown setting(s): {', '.join(unknown)}; "
                f"known: {', '.join(sorted(_KNOWN_KEYS))}"
            )
        title_patterns = _as_str_tuple(
            table, "privacy_title_patterns", source, DEFAULT_PRIVACY_TITLE_PATTERNS
        )
        _check_patterns(title_patterns, "privacy_title_patterns", source)
        return cls(
            biflok_url=_as_url(table, "biflok_url", source),
            device_name=_as_short_str(table, "device_name", source, DEVICE_NAME_MAX_LENGTH),
            observe_interval_seconds=_as_int(
                table,
                "observe_interval_seconds",
                source,
                OBSERVE_INTERVAL_DEFAULT_SECONDS,
                OBSERVE_INTERVAL_MIN_SECONDS,
                OBSERVE_INTERVAL_MAX_SECONDS,
            ),
            allow_actions=_as_bool(table, "allow_actions", source),
            speak_replies=_as_bool(table, "speak_replies", source),
            voice=_as_short_str(table, "voice", source, VOICE_MAX_LENGTH),
            send_immediately=_as_bool(table, "send_immediately", source, True),
            grid_hint=_as_bool(table, "grid_hint", source),
            frame_max_width=_as_frame_width(table, "frame_max_width", source),
            capture_fps=_as_float(
                table, "capture_fps", source, CAPTURE_FPS_DEFAULT, CAPTURE_FPS_MIN, CAPTURE_FPS_MAX
            ),
            debug_save_frames=_as_bool(table, "debug_save_frames", source),
            retention_days=_as_int(
                table,
                "retention_days",
                source,
                RETENTION_DAYS_DEFAULT,
                RETENTION_DAYS_MIN,
                RETENTION_DAYS_MAX,
            ),
            autostart=_as_bool(table, "autostart", source),
            confirm_actions=_as_bool(table, "confirm_actions", source),
            remote_allowed=_as_bool(table, "remote_allowed", source),
            remote_may_drive=_as_bool(table, "remote_may_drive", source, True),
            privacy_window_classes=_as_str_tuple(
                table, "privacy_window_classes", source, DEFAULT_PRIVACY_WINDOW_CLASSES
            ),
            privacy_title_patterns=title_patterns,
            confirm_type_classes=_as_str_tuple(
                table, "confirm_type_classes", source, DEFAULT_CONFIRM_TYPE_CLASSES
            ),
        )


_KNOWN_KEYS = frozenset(
    {
        "allow_actions",
        "autostart",
        "biflok_url",
        "capture_fps",
        "confirm_actions",
        "confirm_type_classes",
        "debug_save_frames",
        "device_name",
        "frame_max_width",
        "grid_hint",
        "observe_interval_seconds",
        "privacy_title_patterns",
        "privacy_window_classes",
        "remote_allowed",
        "remote_may_drive",
        "retention_days",
        "send_immediately",
        "speak_replies",
        "voice",
    }
)


def device_label(config: Config) -> str:
    """What this computer is called: the configured device name, else its short hostname."""
    name = config.device_name.strip()
    if name:
        return name
    host = socket.gethostname().split(".", 1)[0].strip()
    return host[:DEVICE_NAME_MAX_LENGTH]


def load_config(path: Path | None = None) -> Config:
    """Read `config.toml` (default: `config_path()`). A missing file yields the defaults."""
    target = config_path() if path is None else Path(path)
    try:
        raw = target.read_bytes()
    except FileNotFoundError:
        return Config()
    except OSError as exc:
        raise ConfigError(f"cannot read {target}: {exc}") from exc
    try:
        table = tomllib.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise ConfigError(f"{target} is not valid TOML: {exc}") from exc
    return Config.from_table(table, source=target)


def _as_str(table: Mapping[str, Any], key: str, source: object) -> str:
    value = table.get(key, "")
    if not isinstance(value, str):
        raise ConfigError(f"{source}: {key} must be a string, not {type(value).__name__}")
    return value


def _as_short_str(table: Mapping[str, Any], key: str, source: object, limit: int) -> str:
    value = _as_str(table, key, source).strip()
    if len(value) > limit:
        raise ConfigError(f"{source}: {key} must be at most {limit} characters")
    if any(character in "\r\n\t" for character in value):
        raise ConfigError(f"{source}: {key} must be one line")
    return value


def _as_bool(table: Mapping[str, Any], key: str, source: object, default: bool = False) -> bool:
    value = table.get(key, default)
    if not isinstance(value, bool):
        raise ConfigError(f"{source}: {key} must be true or false, not {type(value).__name__}")
    return value


def _as_int(
    table: Mapping[str, Any], key: str, source: object, default: int, low: int, high: int
) -> int:
    value = table.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError(f"{source}: {key} must be a whole number, not {type(value).__name__}")
    if not low <= value <= high:
        raise ConfigError(f"{source}: {key} must be between {low} and {high}, not {value}")
    return value


def _as_float(
    table: Mapping[str, Any], key: str, source: object, default: float, low: float, high: float
) -> float:
    value = table.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ConfigError(f"{source}: {key} must be a number, not {type(value).__name__}")
    if not low <= float(value) <= high:
        raise ConfigError(f"{source}: {key} must be between {low} and {high}, not {value}")
    return float(value)


def _as_frame_width(table: Mapping[str, Any], key: str, source: object) -> int:
    value = table.get(key, FRAME_MAX_WIDTH_DEFAULT)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError(f"{source}: {key} must be a whole number, not {type(value).__name__}")
    if value != 0 and not FRAME_MAX_WIDTH_MIN <= value <= FRAME_MAX_WIDTH_MAX:
        raise ConfigError(
            f"{source}: {key} must be 0 (the screen's width) or between "
            f"{FRAME_MAX_WIDTH_MIN} and {FRAME_MAX_WIDTH_MAX}, not {value}"
        )
    return value


def _as_str_tuple(
    table: Mapping[str, Any],
    key: str,
    source: object,
    default: tuple[str, ...] = (),
) -> tuple[str, ...]:
    value = table.get(key, default)
    # TOML gives a list; the 06 defaults above are tuples, so both are accepted.
    if not isinstance(value, list | tuple) or not all(isinstance(item, str) for item in value):
        raise ConfigError(f"{source}: {key} must be a list of strings")
    return tuple(value)


def _as_url(table: Mapping[str, Any], key: str, source: object) -> str:
    """A Biflok base URL: the scheme and host rules of 06 §6.5, and no credentials anywhere."""
    value = _as_str(table, key, source).strip()
    if not value:
        return ""
    parts = urlsplit(value)
    scheme = parts.scheme.lower()
    if scheme not in _URL_SCHEMES:
        raise ConfigError(
            f"{source}: {key} must start with https://, wss://, http:// or ws:// "
            f"(for example https://biflok.example)"
        )
    if not parts.hostname:
        raise ConfigError(f"{source}: {key} has no host")
    if parts.username or parts.password:
        raise ConfigError(
            f"{source}: {key} must not carry a username or password; the token lives in the "
            "keyring and never in a URL (06 §6.5)"
        )
    if parts.query or parts.fragment:
        raise ConfigError(
            f"{source}: {key} must not carry a query or a fragment; a secret never goes in a "
            "URL (06 §6.5)"
        )
    if scheme not in _SECURE_URL_SCHEMES and not is_local_host(parts.hostname):
        raise ConfigError(
            f"{source}: {key} must use TLS (https:// or wss://) for a host that is not "
            "localhost; change it to https:// in this file (06 §6.5)"
        )
    return value


def _check_patterns(patterns: tuple[str, ...], key: str, source: object) -> None:
    """Refuse a title pattern that is not a regular expression, before it reaches a matcher."""
    for index, pattern in enumerate(patterns):
        try:
            re.compile(pattern)
        except re.error as error:
            raise ConfigError(
                f"{source}: {key} entry {index} is not a valid regular expression: {error.msg}"
            ) from None


__all__ = [
    "APP_DIR_NAME",
    "CONFIG_PATH_ENV",
    "DATA_DIR_ENV",
    "DEBUG_FRAMES_DIR",
    "DEFAULT_CONFIRM_TYPE_CLASSES",
    "DEFAULT_PRIVACY_TITLE_PATTERNS",
    "DEFAULT_PRIVACY_WINDOW_CLASSES",
    "LOCAL_HOSTS",
    "OBSERVE_INTERVAL_DEFAULT_SECONDS",
    "OBSERVE_INTERVAL_MAX_SECONDS",
    "OBSERVE_INTERVAL_MIN_SECONDS",
    "RETENTION_DAYS_DEFAULT",
    "RETENTION_DAYS_MAX",
    "RETENTION_DAYS_MIN",
    "VOICE_MAX_LENGTH",
    "Config",
    "ConfigError",
    "config_home",
    "config_path",
    "data_dir",
    "data_home",
    "data_path",
    "debug_frames_dir",
    "ensure_data_dir",
    "is_local_host",
    "load_config",
]
