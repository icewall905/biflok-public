"""The settings window: everything 04 §4.5 lets the user change, and nothing it does not.

Sections, in the plan's order:

============================  ==============================================================
**Biflok**                    the URL, the device name, the token (a write-only field: it goes to the Secret
                              Service through `secrets.TokenStore` and is never read back into
                              the window), **Test connection**, and the monitor choice by
                              re-running the portal's own selection dialog
**Observing**                 the observe interval (10–300 s) and the coordinate grid hint
**Voice**                     speak replies, and the server's voice name
**Privacy**                   06 §6.3's blocklist — window classes and title regular expressions —
                              with its defaults one click away, and the retention in days
**System**                    autostart
**Debug**                     the red "save frames to disk" option, off by default (06 §6.5)
============================  ==============================================================

**Validation is `config.py`'s.** The window builds the same TOML table `config.toml` holds and
hands it to `Config.from_table`, so a URL without TLS, an out-of-range interval, a title pattern
that is not a regular expression or a voice name that is too long is refused with the sentence
`config.py` wrote, before anything is written. Nothing here re-implements a rule by hand; the
widgets only narrow what a user can type in the first place (the spin boxes take their bounds
from the same constants). Saving writes the validated `Config` back as TOML — atomically, mode
600, no secrets in it (06 §6.5).

**What this window does not do** is talk to Biflok or to the portal: it emits
`connection_test_requested` and `monitor_reselect_requested`, and the app answers through
`show_connection_result()` / `show_monitor_result()`. That keeps the window free of asyncio, of
`websockets` and of the platform, and lets a test drive both answers without a server.

**The token.** `TokenStore.get()` is only ever used for a yes/no: the field is a password field
that starts empty, saving clears it again, and no label, log line or exception in this module
ever holds the token (06 §6.5).
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from ..config import (
    CAPTURE_FPS_MAX,
    CAPTURE_FPS_MIN,
    DEFAULT_PRIVACY_TITLE_PATTERNS,
    DEFAULT_PRIVACY_WINDOW_CLASSES,
    DEVICE_NAME_MAX_LENGTH,
    OBSERVE_INTERVAL_MAX_SECONDS,
    OBSERVE_INTERVAL_MIN_SECONDS,
    RETENTION_DAYS_MAX,
    RETENTION_DAYS_MIN,
    VOICE_MAX_LENGTH,
    Config,
    ConfigError,
    config_path,
    debug_frames_dir,
    device_label,
    load_config,
)
from ..secrets import SecretError, TokenStore, validate_token

log = logging.getLogger(__name__)

#: The window title, in the app's own style (`Desktop Bee — overlay`).
SETTINGS_TITLE = "Desktop Bee — settings"

WINDOW_WIDTH = 620
WINDOW_HEIGHT = 760

#: The config file's keys, in the order the window writes them. `config.Config.from_table`
#: rejects anything unknown, so this list is the whole file.
CONFIG_KEYS = (
    "biflok_url",
    "device_name",
    "observe_interval_seconds",
    "allow_actions",
    "speak_replies",
    "voice",
    "send_immediately",
    "grid_hint",
    "frame_max_width",
    "capture_fps",
    "debug_save_frames",
    "retention_days",
    "autostart",
    "confirm_actions",
    "remote_allowed",
    "remote_may_drive",
    "privacy_window_classes",
    "privacy_title_patterns",
    "confirm_type_classes",
)

#: Settings › screen capture › frame size: (max width, label); 0 is the screen's own width.
FRAME_SIZE_CHOICES = (
    (1280, "1280 wide — fastest"),
    (1920, "1920 wide — clicks land better (default)"),
    (2560, "2560 wide"),
    (3440, "3440 wide — ultrawide native"),
    (0, "Full screen resolution (up to 3840)"),
)

#: The mode of the written config file: it holds no secret, but it is still the user's own.
CONFIG_MODE = 0o600

#: What the debug warning says (06 §6.5).
DEBUG_WARNING_TEXT = (
    "Debug only. Every captured frame is written unencrypted to {path} and deleted after 24 h. "
    "Frames show whatever is on your screen, so leave this off unless you are diagnosing capture."
)

_STYLE = """
#errorLabel { color: #b3261e; }
#errorLabel { font-size: 12px; }
#statusLabel, #tokenStatus, #monitorLabel { color: #4a5160; font-size: 11px; }
#sectionTitle { font-weight: 600; }
#settingsSection { border: 1px solid #e3e6ec; border-radius: 8px; }
#loadError { color: #b3261e; font-size: 11px; }
"""

#: 06 §6.5's debug option is red wherever it appears.
DEBUG_WARNING_COLOUR = "color: #b3261e; font-size: 11px;"
DEBUG_CHECK_COLOUR = "QCheckBox:checked { color: #b3261e; font-weight: 600; }"

RESULT_OK_COLOUR = "color: #1e6b2f; font-size: 11px;"
RESULT_BAD_COLOUR = "color: #b3261e; font-size: 11px;"


# -- The config file, written the way config.py reads it ---------------------------------------


def _toml_value(value: object) -> str:
    """One TOML value. A string is JSON-escaped, which is a subset of TOML's basic strings."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(int(value))
    if isinstance(value, float):
        return repr(float(value))
    if isinstance(value, str):
        return json.dumps(value)
    if isinstance(value, list | tuple):
        return "[" + ", ".join(json.dumps(str(item)) for item in value) + "]"
    raise TypeError(f"cannot write {type(value).__name__} to the config file")


def config_to_toml(config: Config) -> str:
    """`config` as the text of `config.toml`; every known key, in `CONFIG_KEYS` order."""
    lines = [
        "# Desktop Bee settings (04 §4.1). No secrets: the Biflok token lives in the keyring.",
        "",
    ]
    for key in CONFIG_KEYS:
        lines.append(f"{key} = {_toml_value(getattr(config, key))}")
    return "\n".join(lines) + "\n"


def write_config(path: Path, config: Config) -> Path:
    """Write `config` to `path` atomically, mode 600, creating its directory if needed.

    A crash or a full disk leaves either the old file or the new one, never half of a TOML file
    `load_config` would then refuse.
    """
    target = Path(path)
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    text = config_to_toml(config)
    handle = tempfile.NamedTemporaryFile(
        "w",
        encoding="utf-8",
        dir=target.parent,
        prefix=f"{target.name}.",
        suffix=".tmp",
        delete=False,
    )
    temporary = Path(handle.name)
    try:
        with handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, CONFIG_MODE)
        os.replace(temporary, target)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
    return target


def _lines(widget: QPlainTextEdit) -> list[str]:
    """The non-empty, stripped lines of a text area — one blocklist entry per line."""
    return [line.strip() for line in widget.toPlainText().splitlines() if line.strip()]


class SettingsWindow(QWidget):
    """04 §4.5's settings window over `config.toml` and the keyring.

    `path` is the config file (default `config.config_path()`), `tokens` the Secret Service store
    (default the process's `keyring`, a fake in the tests). The two requests the window cannot
    answer itself are signals, `connection_test_requested` and `monitor_reselect_requested`;
    `saved(Config)` carries the validated settings after a successful save.
    """

    connection_test_requested = Signal()
    monitor_reselect_requested = Signal()
    saved = Signal(object)

    def __init__(
        self,
        path: Path | None = None,
        *,
        tokens: TokenStore | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("settingsWindow")
        self.setWindowTitle(SETTINGS_TITLE)
        self.resize(WINDOW_WIDTH, WINDOW_HEIGHT)
        self.setStyleSheet(_STYLE)
        # Closing settings must not count as closing the app's last window (04 §4.5).
        self.setAttribute(Qt.WidgetAttribute.WA_QuitOnClose, False)

        self.path = Path(path) if path is not None else config_path()
        self.tokens = TokenStore() if tokens is None else tokens
        self.config = Config()
        self.last_message = ""
        self._build()
        self.reload()

    # -- Layout -------------------------------------------------------------------------

    def _build(self) -> None:
        """Build the six sections, the error line and the Save/Close row."""
        self.load_error = QLabel("", self)
        self.load_error.setObjectName("loadError")
        self.load_error.setWordWrap(True)
        self.load_error.setVisible(False)

        content = QWidget(self)
        content.setObjectName("settingsContent")
        layout = QVBoxLayout(content)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(10)
        layout.addWidget(self._build_biflok())
        layout.addWidget(self._build_observing())
        layout.addWidget(self._build_capture())
        layout.addWidget(self._build_voice())
        layout.addWidget(self._build_privacy())
        layout.addWidget(self._build_system())
        layout.addWidget(self._build_debug())
        layout.addStretch(1)

        scroller = QScrollArea(self)
        scroller.setObjectName("settingsScroll")
        scroller.setWidgetResizable(True)
        scroller.setFrameShape(QFrame.Shape.NoFrame)
        scroller.setWidget(content)

        self.error = QLabel("", self)
        self.error.setObjectName("errorLabel")
        self.error.setWordWrap(True)
        self.save_button = QPushButton("Save", self)
        self.save_button.setObjectName("saveSettingsButton")
        self.save_button.setDefault(True)
        self.close_button = QPushButton("Close", self)
        self.close_button.setObjectName("closeSettingsButton")
        self.status = QLabel("", self)
        self.status.setObjectName("statusLabel")
        self.status.setWordWrap(True)

        buttons = QHBoxLayout()
        buttons.setContentsMargins(0, 0, 0, 0)
        buttons.setSpacing(6)
        buttons.addWidget(self.status, 1)
        buttons.addWidget(self.close_button)
        buttons.addWidget(self.save_button)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(10, 10, 10, 10)
        outer.setSpacing(8)
        outer.addWidget(self.load_error)
        outer.addWidget(scroller, 1)
        outer.addWidget(self.error)
        outer.addLayout(buttons)

        self.save_button.clicked.connect(lambda *_: self.save())
        self.close_button.clicked.connect(lambda *_: self.close())

    def _section(self, title: str) -> tuple[QFrame, QVBoxLayout]:
        """A titled box, so the window reads as the six groups of 04 §4.5."""
        frame = QFrame(self)
        frame.setObjectName("settingsSection")
        frame.setFrameShape(QFrame.Shape.StyledPanel)
        heading = QLabel(title, frame)
        heading.setObjectName("sectionTitle")
        inner = QVBoxLayout(frame)
        inner.setContentsMargins(10, 8, 10, 8)
        inner.setSpacing(6)
        inner.addWidget(heading)
        return frame, inner

    def _build_biflok(self) -> QFrame:
        """URL, the write-only token, Test connection and the monitor choice (04 §4.5)."""
        frame, inner = self._section("Biflok")
        self.url_edit = QLineEdit(frame)
        self.url_edit.setObjectName("urlEdit")
        self.url_edit.setPlaceholderText("https://biflok.example")

        self.device_edit = QLineEdit(frame)
        self.device_edit.setObjectName("deviceNameEdit")
        self.device_edit.setMaxLength(DEVICE_NAME_MAX_LENGTH)
        self.device_edit.setPlaceholderText(
            f"empty: this computer's hostname ({device_label(Config())})"
        )
        self.device_edit.setToolTip(
            "What Biflok and the phone app call this computer, e.g. Desktop or Laptop. "
            "Used from the next connection."
        )

        self.token_edit = QLineEdit(frame)
        self.token_edit.setObjectName("tokenEdit")
        self.token_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.token_edit.setPlaceholderText("Paste the token — it is stored in the keyring")
        self.token_status = QLabel("", frame)
        self.token_status.setObjectName("tokenStatus")
        self.token_status.setWordWrap(True)
        self.forget_token_button = QPushButton("Forget stored token", frame)
        self.forget_token_button.setObjectName("forgetTokenButton")
        token_row = QHBoxLayout()
        token_row.setContentsMargins(0, 0, 0, 0)
        token_row.setSpacing(6)
        token_row.addWidget(self.token_edit, 1)
        token_row.addWidget(self.forget_token_button)
        token_box = QWidget(frame)
        token_layout = QVBoxLayout(token_box)
        token_layout.setContentsMargins(0, 0, 0, 0)
        token_layout.setSpacing(3)
        token_layout.addLayout(token_row)
        token_layout.addWidget(self.token_status)

        self.test_button = QPushButton("Test connection", frame)
        self.test_button.setObjectName("testConnectionButton")
        self.connection_label = QLabel("", frame)
        self.connection_label.setObjectName("connectionLabel")
        self.connection_label.setWordWrap(True)
        test_row = QHBoxLayout()
        test_row.setContentsMargins(0, 0, 0, 0)
        test_row.setSpacing(6)
        test_row.addWidget(self.test_button)
        test_row.addWidget(self.connection_label, 1)

        self.monitor_button = QPushButton("Choose monitor…", frame)
        self.monitor_button.setObjectName("monitorButton")
        self.monitor_label = QLabel(
            "Re-runs the screen-sharing selection dialog of your desktop.", frame
        )
        self.monitor_label.setObjectName("monitorLabel")
        self.monitor_label.setWordWrap(True)
        monitor_row = QHBoxLayout()
        monitor_row.setContentsMargins(0, 0, 0, 0)
        monitor_row.setSpacing(6)
        monitor_row.addWidget(self.monitor_button)
        monitor_row.addWidget(self.monitor_label, 1)

        form = QFormLayout()
        form.addRow("Biflok URL", self.url_edit)
        form.addRow("Device name", self.device_edit)
        form.addRow("Token", token_box)
        inner.addLayout(form)
        inner.addLayout(test_row)
        inner.addLayout(monitor_row)

        self.test_button.clicked.connect(lambda *_: self.request_connection_test())
        self.monitor_button.clicked.connect(lambda *_: self.request_monitor_reselect())
        self.forget_token_button.clicked.connect(lambda *_: self.forget_token())
        return frame

    def _build_observing(self) -> QFrame:
        """The observe interval and the grid hint (04 §4.5)."""
        frame, inner = self._section("Observing")
        self.interval_spin = QSpinBox(frame)
        self.interval_spin.setObjectName("intervalSpin")
        self.interval_spin.setRange(OBSERVE_INTERVAL_MIN_SECONDS, OBSERVE_INTERVAL_MAX_SECONDS)
        self.interval_spin.setSuffix(" s")
        self.interval_spin.setToolTip(
            "At most one background note per this many seconds while watching (05 §5.2)."
        )
        self.grid_check = QCheckBox("Show a coordinate grid hint in the overlay", frame)
        self.grid_check.setObjectName("gridHintCheck")
        self.confirm_check = QCheckBox(
            "Ask before sending, submitting or long runs while it drives", frame
        )
        self.confirm_check.setObjectName("confirmActionsCheck")
        # android-app-plan/04 §4.5: the phone app, opt-in per PC.
        self.remote_check = QCheckBox("Allow control from my phone", frame)
        self.remote_check.setObjectName("remoteAllowedCheck")
        self.remote_check.setToolTip(
            "Your Biflok phone app may see this screen when you ask it to and run turns here."
        )
        self.remote_drive_check = QCheckBox("Phone may let it drive", frame)
        self.remote_drive_check.setObjectName("remoteMayDriveCheck")
        self.remote_check.toggled.connect(self.remote_drive_check.setEnabled)
        form = QFormLayout()
        form.addRow("Observe interval", self.interval_spin)
        inner.addLayout(form)
        inner.addWidget(self.grid_check)
        inner.addWidget(self.confirm_check)
        inner.addWidget(self.remote_check)
        inner.addWidget(self.remote_drive_check)
        return frame

    def _build_capture(self) -> QFrame:
        """Frame size and capture rate: sharper text on a big screen, or a slower refresh."""
        frame, inner = self._section("Screen capture")
        self.frame_size_combo = QComboBox(frame)
        self.frame_size_combo.setObjectName("frameSizeCombo")
        for width, label in FRAME_SIZE_CHOICES:
            self.frame_size_combo.addItem(label, width)
        self.frame_size_combo.setToolTip(
            "How wide the pictures sent to Biflok are. The height follows your screen's shape. "
            "Bigger frames make small text readable but cost more upload and model time. "
            "Takes effect the next time Desktop Bee starts."
        )
        self.fps_spin = QDoubleSpinBox(frame)
        self.fps_spin.setObjectName("fpsSpin")
        self.fps_spin.setRange(CAPTURE_FPS_MIN, CAPTURE_FPS_MAX)
        self.fps_spin.setDecimals(1)
        self.fps_spin.setSingleStep(0.1)
        self.fps_spin.setSuffix(" fps")
        self.fps_hint = QLabel("", frame)
        self.fps_hint.setObjectName("monitorLabel")
        self.fps_hint.setWordWrap(True)
        self.fps_spin.valueChanged.connect(self._on_fps_changed)
        form = QFormLayout()
        form.addRow("Frame size", self.frame_size_combo)
        form.addRow("Capture rate", self.fps_spin)
        inner.addLayout(form)
        inner.addWidget(self.fps_hint)
        return frame

    def _on_fps_changed(self, value: float) -> None:
        seconds = 1.0 / max(float(value), CAPTURE_FPS_MIN)
        every = f"{seconds:.1f}".rstrip("0").rstrip(".")
        self.fps_hint.setText(
            f"One frame every {every} s while idle. During a request it captures at 2 fps."
        )

    def _select_frame_width(self, width: int) -> None:
        index = self.frame_size_combo.findData(int(width))
        if index < 0:
            self.frame_size_combo.addItem(f"{width} px wide", int(width))
            index = self.frame_size_combo.count() - 1
        self.frame_size_combo.setCurrentIndex(index)

    def _build_voice(self) -> QFrame:
        """Speak replies and the voice to speak them with (04 §4.5, 04 §4.6)."""
        frame, inner = self._section("Voice")
        self.speak_check = QCheckBox("Speak the bee's replies", frame)
        self.speak_check.setObjectName("speakRepliesCheck")
        self.voice_edit = QLineEdit(frame)
        self.voice_edit.setObjectName("voiceEdit")
        self.voice_edit.setPlaceholderText(
            f"voice name (empty: the server's default, at most {VOICE_MAX_LENGTH} characters)"
        )
        form = QFormLayout()
        form.addRow("Voice", self.voice_edit)
        inner.addWidget(self.speak_check)
        inner.addLayout(form)
        return frame

    def _build_privacy(self) -> QFrame:
        """06 §6.3's blocklist and the retention, both editable (04 §4.5)."""
        frame, inner = self._section("Privacy")
        self.classes_edit = QPlainTextEdit(frame)
        self.classes_edit.setObjectName("privacyClassesEdit")
        self.classes_edit.setFixedHeight(96)
        self.classes_edit.setToolTip("One window class per line; a trailing * is a wildcard.")
        self.patterns_edit = QPlainTextEdit(frame)
        self.patterns_edit.setObjectName("privacyPatternsEdit")
        self.patterns_edit.setFixedHeight(56)
        self.patterns_edit.setToolTip("One regular expression per line, matched on the title.")
        self.restore_privacy_button = QPushButton("Restore the defaults", frame)
        self.restore_privacy_button.setObjectName("restorePrivacyButton")
        self.retention_spin = QSpinBox(frame)
        self.retention_spin.setObjectName("retentionSpin")
        self.retention_spin.setRange(RETENTION_DAYS_MIN, RETENTION_DAYS_MAX)
        self.retention_spin.setSuffix(" days")
        self.retention_spin.setToolTip(
            "Notes and sessions older than this are purged at startup and daily (05 §5.4)."
        )
        form = QFormLayout()
        form.addRow("Window classes", self.classes_edit)
        form.addRow("Title patterns", self.patterns_edit)
        form.addRow("Keep notes for", self.retention_spin)
        inner.addLayout(form)
        inner.addWidget(self.restore_privacy_button)
        self.restore_privacy_button.clicked.connect(lambda *_: self.restore_privacy_defaults())
        return frame

    def _build_system(self) -> QFrame:
        """Autostart (04 §4.5)."""
        frame, inner = self._section("System")
        self.autostart_check = QCheckBox("Start Desktop Bee when I log in", frame)
        self.autostart_check.setObjectName("autostartCheck")
        inner.addWidget(self.autostart_check)
        return frame

    def _build_debug(self) -> QFrame:
        """The red debug option and its warning (04 §4.5, 06 §6.5)."""
        frame, inner = self._section("Debug")
        self.debug_check = QCheckBox("Save frames to disk (debug)", frame)
        self.debug_check.setObjectName("debugFramesCheck")
        self.debug_check.setStyleSheet(DEBUG_CHECK_COLOUR)
        self.debug_warning = QLabel(
            DEBUG_WARNING_TEXT.format(path=debug_frames_dir()), frame
        )
        self.debug_warning.setObjectName("debugWarning")
        self.debug_warning.setStyleSheet(DEBUG_WARNING_COLOUR)
        self.debug_warning.setWordWrap(True)
        self.debug_warning.setVisible(False)
        inner.addWidget(self.debug_check)
        inner.addWidget(self.debug_warning)
        self.debug_check.toggled.connect(self._on_debug_toggled)
        return frame

    # -- Loading and saving --------------------------------------------------------------

    def reload(self) -> None:
        """Read the config file into the widgets; the token field always starts empty."""
        try:
            self.config = load_config(self.path)
        except ConfigError as error:
            self.config = Config()
            self._show_load_error(
                f"{self.path} cannot be read ({error}). The defaults are shown; saving replaces "
                "the file with the settings above."
            )
        else:
            self._show_load_error("")
        self._fill_widgets(self.config)
        self.token_edit.clear()
        self.refresh_token_status()
        self.error.setText("")
        self.status.setText("")

    def _fill_widgets(self, config: Config) -> None:
        """Put a validated `Config` on screen."""
        self.url_edit.setText(config.biflok_url)
        self.interval_spin.setValue(int(config.observe_interval_seconds))
        self.grid_check.setChecked(bool(config.grid_hint))
        self._select_frame_width(int(config.frame_max_width))
        self.fps_spin.setValue(float(config.capture_fps))
        self._on_fps_changed(self.fps_spin.value())
        self.confirm_check.setChecked(bool(config.confirm_actions))
        self.remote_check.setChecked(bool(config.remote_allowed))
        self.remote_drive_check.setChecked(bool(config.remote_may_drive))
        self.remote_drive_check.setEnabled(bool(config.remote_allowed))
        self.speak_check.setChecked(bool(config.speak_replies))
        self.voice_edit.setText(config.voice)
        self.device_edit.setText(config.device_name)
        self.classes_edit.setPlainText("\n".join(config.privacy_window_classes))
        self.patterns_edit.setPlainText("\n".join(config.privacy_title_patterns))
        self.retention_spin.setValue(int(config.retention_days))
        self.autostart_check.setChecked(bool(config.autostart))
        self.debug_check.setChecked(bool(config.debug_save_frames))
        self._on_debug_toggled(self.debug_check.isChecked())

    def collect(self) -> Config:
        """The settings on screen, validated by `config.py`; raises `ConfigError`.

        The three settings this window does not show (`allow_actions`, `send_immediately` and
        `confirm_type_classes`) keep the value they had, so saving here never resets them.
        """
        table = {
            "biflok_url": self.url_edit.text(),
            "device_name": self.device_edit.text(),
            "observe_interval_seconds": self.interval_spin.value(),
            "allow_actions": self.config.allow_actions,
            "speak_replies": self.speak_check.isChecked(),
            "voice": self.voice_edit.text(),
            "send_immediately": self.config.send_immediately,
            "grid_hint": self.grid_check.isChecked(),
            "frame_max_width": int(self.frame_size_combo.currentData()),
            "capture_fps": round(float(self.fps_spin.value()), 2),
            "confirm_actions": self.confirm_check.isChecked(),
            "remote_allowed": self.remote_check.isChecked(),
            "remote_may_drive": self.remote_drive_check.isChecked(),
            "debug_save_frames": self.debug_check.isChecked(),
            "retention_days": self.retention_spin.value(),
            "autostart": self.autostart_check.isChecked(),
            "privacy_window_classes": _lines(self.classes_edit),
            "privacy_title_patterns": _lines(self.patterns_edit),
            "confirm_type_classes": self.config.confirm_type_classes,
        }
        return Config.from_table(table, source=str(self.path))

    def save(self) -> bool:
        """Validate, write the config, store the token, and report what happened."""
        self.error.setText("")
        try:
            config = self.collect()
        except ConfigError as error:
            self._show_error(str(error))
            self.status.setText("Not saved.")
            return False
        token = self.pending_token()
        if token is not None:
            try:
                validate_token(token)
            except SecretError as error:
                self._show_error(str(error))
                self.status.setText("Not saved.")
                return False
        try:
            write_config(self.path, config)
        except OSError as error:
            log.warning("the settings could not be written (%s)", type(error).__name__)
            self._show_error(
                f"The settings could not be written to {self.path} ({type(error).__name__})."
            )
            self.status.setText("Not saved.")
            return False
        self.config = config
        self._show_load_error("")
        problems: list[str] = []
        if token is not None:
            try:
                self.tokens.set(token)
            except SecretError as error:
                problems.append(str(error))
            else:
                self.token_edit.clear()
        self.refresh_token_status()
        if problems:
            self._show_error(" ".join(problems))
            self.status.setText("Saved, but the token could not be stored.")
        else:
            self.status.setText(f"Saved to {self.path}.")
        log.info("settings saved")
        self.saved.emit(config)
        return not problems

    def url_text(self) -> str:
        """The URL in the field, stripped."""
        return self.url_edit.text().strip()

    def pending_token(self) -> str | None:
        """The token the user typed, or None when the field is empty (nothing to replace)."""
        text = self.token_edit.text()
        return text or None

    # -- The token ----------------------------------------------------------------------

    def refresh_token_status(self) -> None:
        """Say whether a token is stored, without ever reading it into the window."""
        try:
            stored = self.tokens.get()
        except SecretError as error:
            self.token_status.setText(f"The keyring cannot be read: {error}")
            self.forget_token_button.setEnabled(False)
            return
        self.forget_token_button.setEnabled(bool(stored))
        self.token_status.setText(
            "A token is stored in the keyring." if stored else "No token is stored yet."
        )

    def forget_token(self) -> bool:
        """Delete the stored token from the keyring."""
        try:
            removed = self.tokens.delete()
        except SecretError as error:
            self._show_error(str(error))
            return False
        self.refresh_token_status()
        self.status.setText("The stored token was deleted." if removed else "No token to delete.")
        log.info("the stored token was deleted" if removed else "there was no stored token")
        return removed

    # -- The two requests the app answers -----------------------------------------------

    def request_connection_test(self) -> None:
        """"Test connection": ask the app to try the URL and token that are on screen."""
        self.connection_label.setStyleSheet("")
        self.connection_label.setText("Testing…")
        self.connection_test_requested.emit()

    def request_monitor_reselect(self) -> None:
        """"Choose monitor": ask the app to re-run the portal's selection dialog."""
        self.monitor_label.setStyleSheet("")
        self.monitor_label.setText("Waiting for the screen-sharing dialog…")
        self.monitor_reselect_requested.emit()

    def show_connection_result(self, ok: bool, message: str) -> None:
        """Report what testing the connection did (the app's answer)."""
        self.connection_label.setStyleSheet(RESULT_OK_COLOUR if ok else RESULT_BAD_COLOUR)
        self.connection_label.setText(message)

    def show_monitor_result(self, ok: bool, message: str) -> None:
        """Report what the monitor selection did (the app's answer)."""
        self.monitor_label.setStyleSheet(RESULT_OK_COLOUR if ok else RESULT_BAD_COLOUR)
        self.monitor_label.setText(message)

    # -- Small pieces -------------------------------------------------------------------

    def restore_privacy_defaults(self) -> None:
        """Put 06 §6.3's defaults back into the two blocklist fields."""
        self.classes_edit.setPlainText("\n".join(DEFAULT_PRIVACY_WINDOW_CLASSES))
        self.patterns_edit.setPlainText("\n".join(DEFAULT_PRIVACY_TITLE_PATTERNS))

    def _on_debug_toggled(self, checked: bool) -> None:
        """Show the red warning exactly while the option is on (06 §6.5)."""
        self.debug_warning.setVisible(bool(checked))

    def _show_error(self, message: str) -> None:
        """Put a sentence in the red error line, and keep it for a caller that asks."""
        self.last_message = message
        self.error.setText(message)
        self.error.setVisible(bool(message))

    def _show_load_error(self, message: str) -> None:
        """The persistent line about a config file that could not be read."""
        self.load_error.setText(message)
        self.load_error.setVisible(bool(message))

    def show_window(self) -> None:
        """Reload from the file and show the window."""
        self.reload()
        self.show()
        self.raise_()
        self.activateWindow()

    def closeEvent(self, event) -> None:  # noqa: N802 - Qt's name
        """Closing only hides the window; the app keeps it for the next time (04 §4.5)."""
        event.accept()


__all__ = [
    "CONFIG_KEYS",
    "CONFIG_MODE",
    "DEBUG_CHECK_COLOUR",
    "DEBUG_WARNING_COLOUR",
    "DEBUG_WARNING_TEXT",
    "RESULT_BAD_COLOUR",
    "RESULT_OK_COLOUR",
    "SETTINGS_TITLE",
    "SettingsWindow",
    "config_to_toml",
    "write_config",
]
