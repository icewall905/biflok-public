"""DB-21: the settings window (04 §4.5) — fields, validation, the keyring and the red debug option.

Every setting 04 §4.5 lists is loaded from a real `config.toml` in the test's own directory and
saved back into it, with a fake `keyring` in place of the Secret Service so a token can be
checked without touching the user's wallet. The window's own rule — that a value is accepted or
refused by `config.py`, never by a hand-written check here — is what most of these tests drive:
an insecure URL, a title pattern that is not a regular expression and a voice name that is too
long all have to come back as `config.py`'s own sentence, and nothing may be written.

Headless: `QT_QPA_PLATFORM=offscreen` (see desktop-bee-plan/PROGRESS.md).
"""

from __future__ import annotations

from datetime import timedelta

import pytest

try:
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QLabel, QLineEdit
except Exception as error:  # pragma: no cover - depends on the shell, see PROGRESS.md
    pytest.skip(
        f"PySide6 cannot load in this process ({error}); "
        "run the suite with `env -u LD_LIBRARY_PATH QT_QPA_PLATFORM=offscreen`",
        allow_module_level=True,
    )

from biflok_desktop_bee import app as bee_app
from biflok_desktop_bee.config import (
    DEFAULT_PRIVACY_TITLE_PATTERNS,
    DEFAULT_PRIVACY_WINDOW_CLASSES,
    OBSERVE_INTERVAL_MAX_SECONDS,
    OBSERVE_INTERVAL_MIN_SECONDS,
    RETENTION_DAYS_MAX,
    RETENTION_DAYS_MIN,
    Config,
    config_path,
    debug_frames_dir,
    load_config,
)
from biflok_desktop_bee.notes import NotesStore, utc_now
from biflok_desktop_bee.secrets import SERVICE_NAME, TOKEN_USERNAME, TokenStore
from biflok_desktop_bee.ui.tray import Tray
from biflok_desktop_bee.ui.settings_window import (
    CONFIG_KEYS,
    RESULT_BAD_COLOUR,
    RESULT_OK_COLOUR,
    SETTINGS_TITLE,
    SettingsWindow,
    config_to_toml,
    write_config,
)

#: A config file the window has never written, with a value in every section.
SEEDED_TOML = """\
biflok_url = "wss://biflok.example"
observe_interval_seconds = 45
allow_actions = false
speak_replies = true
voice = "nova"
send_immediately = true
grid_hint = true
debug_save_frames = false
retention_days = 7
autostart = true
privacy_window_classes = ["org.kde.kate", "pinentry*"]
privacy_title_patterns = ["(?i)secret"]
confirm_type_classes = ["firefox"]
"""


class FakeKeyring:
    """A `keyring` stand-in: a dict, and the three methods `TokenStore` uses."""

    def __init__(self) -> None:
        self.data: dict[tuple[str, str], str] = {}
        self.fail_set = False

    def get_password(self, service: str, username: str) -> str | None:
        return self.data.get((service, username))

    def set_password(self, service: str, username: str, value: str) -> None:
        if self.fail_set:
            raise RuntimeError("the wallet is locked")
        self.data[(service, username)] = value

    def delete_password(self, service: str, username: str) -> None:
        self.data.pop((service, username), None)


@pytest.fixture(scope="module")
def application():
    """The one `QApplication` the widgets need."""
    return bee_app.create_application(["biflok-desktop-bee-tests"])


@pytest.fixture
def keyring():
    return FakeKeyring()


@pytest.fixture
def tokens(keyring):
    return TokenStore(keyring)


@pytest.fixture
def path(tmp_path):
    return tmp_path / "config" / "config.toml"


@pytest.fixture
def build(application, tokens):
    """A factory for shown windows over one config path, closed again when the test ends."""
    made: list[SettingsWindow] = []

    def factory(config_file, **kwargs) -> SettingsWindow:
        window = SettingsWindow(config_file, tokens=kwargs.pop("tokens", tokens), **kwargs)
        window.show_window()
        application.processEvents()
        made.append(window)
        return window

    try:
        yield factory
    finally:
        for window in made:
            window.close()
            window.deleteLater()
        application.processEvents()


@pytest.fixture
def window(build, path):
    return build(path)


# -- Fields load from the file --------------------------------------------------------


def test_the_window_is_the_one_04_section_4_5_asks_for(build, path):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(SEEDED_TOML, encoding="utf-8")
    window = build(path)
    assert window.windowTitle() == SETTINGS_TITLE
    assert window.url_edit.text() == "wss://biflok.example"
    assert window.interval_spin.value() == 45
    assert window.grid_check.isChecked() is True
    assert window.speak_check.isChecked() is True
    assert window.voice_edit.text() == "nova"
    assert window.classes_edit.toPlainText().splitlines() == ["org.kde.kate", "pinentry*"]
    assert window.patterns_edit.toPlainText().splitlines() == ["(?i)secret"]
    assert window.retention_spin.value() == 7
    assert window.autostart_check.isChecked() is True
    assert window.debug_check.isChecked() is False
    assert window.test_button.text() == "Test connection"
    assert window.monitor_button.isEnabled() is True


def test_without_a_config_file_every_default_is_the_plans(window):
    assert window.url_edit.text() == ""
    assert window.interval_spin.value() == 20
    assert window.classes_edit.toPlainText().splitlines() == list(
        DEFAULT_PRIVACY_WINDOW_CLASSES
    )
    assert window.patterns_edit.toPlainText().splitlines() == list(DEFAULT_PRIVACY_TITLE_PATTERNS)
    assert window.retention_spin.value() == 30
    assert window.autostart_check.isChecked() is False
    assert window.debug_check.isChecked() is False


def test_the_bounds_come_from_the_same_constants_config_uses(window):
    assert window.interval_spin.minimum() == OBSERVE_INTERVAL_MIN_SECONDS == 10
    assert window.interval_spin.maximum() == OBSERVE_INTERVAL_MAX_SECONDS == 300
    assert window.retention_spin.minimum() == RETENTION_DAYS_MIN
    assert window.retention_spin.maximum() == RETENTION_DAYS_MAX


def test_a_config_file_that_cannot_be_read_is_reported(build, path):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("this is not toml =", encoding="utf-8")
    window = build(path)
    assert window.load_error.isVisible() is True
    assert str(path) in window.load_error.text()
    assert window.classes_edit.toPlainText().splitlines() == list(DEFAULT_PRIVACY_WINDOW_CLASSES)
    assert window.collect().privacy_window_classes == DEFAULT_PRIVACY_WINDOW_CLASSES


# -- Validation is config.py's --------------------------------------------------------


def test_an_insecure_url_is_refused_with_configs_own_sentence(window, path):
    window.url_edit.setText("ws://biflok.example")
    assert window.save() is False
    assert "TLS" in window.error.text()
    assert "config.py" not in window.error.text()
    assert "06 §6.5" in window.error.text()
    assert window.status.text() == "Not saved."
    assert path.exists() is False


def test_a_url_with_a_password_in_it_is_refused(window, path):
    window.url_edit.setText("wss://user:secret@biflok.example")
    assert window.save() is False
    assert "must not carry a username or password" in window.error.text()
    assert path.exists() is False


def test_a_title_pattern_that_is_not_a_regular_expression_is_refused(window, path):
    window.url_edit.setText("wss://biflok.example")
    window.patterns_edit.setPlainText("(?i)private browsing\n([")
    assert window.save() is False
    assert "regular expression" in window.error.text()
    assert path.exists() is False
    window.patterns_edit.setPlainText("(?i)private browsing")
    assert window.save() is True
    assert path.exists() is True


def test_a_voice_name_that_is_too_long_is_refused(window, path):
    window.url_edit.setText("wss://biflok.example")
    window.voice_edit.setText("v" * 200)
    assert window.save() is False
    assert "120 characters" in window.error.text()
    assert path.exists() is False


def test_a_good_save_writes_the_file_and_reloads_equal(window, path):
    saved: list[Config] = []
    window.saved.connect(saved.append)
    window.url_edit.setText("https://biflok.example")
    window.interval_spin.setValue(120)
    window.grid_check.setChecked(True)
    window.speak_check.setChecked(True)
    window.voice_edit.setText("nova")
    window.retention_spin.setValue(14)
    window.autostart_check.setChecked(False)
    assert window.save() is True
    assert window.error.text() == ""
    assert window.status.text().startswith("Saved to")
    assert path.exists() is True
    assert path.stat().st_mode & 0o777 == 0o600

    reloaded = load_config(path)
    assert reloaded == window.config
    assert reloaded.biflok_url == "https://biflok.example"
    assert reloaded.observe_interval_seconds == 120
    assert reloaded.grid_hint is True
    assert reloaded.retention_days == 14
    assert len(saved) == 1 and saved[0] == reloaded


def test_every_config_key_is_written_in_a_stable_order(window, path):
    window.url_edit.setText("wss://biflok.example")
    assert window.save() is True
    text = path.read_text(encoding="utf-8")
    order = [line.split(" = ")[0] for line in text.splitlines() if " = " in line]
    assert order == list(CONFIG_KEYS)
    assert config_to_toml(window.config) == text
    assert "Bearer" not in text


def test_saving_keeps_the_settings_the_window_does_not_show(build, path):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        'allow_actions = true\nsend_immediately = false\nconfirm_type_classes = ["xterm"]\n',
        encoding="utf-8",
    )
    window = build(path)
    window.url_edit.setText("wss://biflok.example")
    assert window.save() is True
    reloaded = load_config(path)
    assert reloaded.allow_actions is True
    assert reloaded.send_immediately is False
    assert reloaded.confirm_type_classes == ("xterm",)


def test_reopening_the_window_shows_what_was_saved(build, path):
    window = build(path, tokens=TokenStore(FakeKeyring()))
    window.url_edit.setText("wss://biflok.example")
    window.patterns_edit.setPlainText("(?i)private")
    assert window.save() is True
    again = build(path)
    assert again.url_edit.text() == "wss://biflok.example"
    assert again.patterns_edit.toPlainText() == "(?i)private"


def test_restore_the_defaults_puts_the_blocklist_of_06_section_6_3_back(window):
    window.classes_edit.setPlainText("something")
    window.patterns_edit.setPlainText("else")
    window.restore_privacy_defaults()
    assert window.classes_edit.toPlainText().splitlines() == list(
        DEFAULT_PRIVACY_WINDOW_CLASSES
    )
    assert window.patterns_edit.toPlainText().splitlines() == list(DEFAULT_PRIVACY_TITLE_PATTERNS)


# -- The token: write-only, in the keyring ---------------------------------------------


def test_the_token_field_is_a_password_field_that_starts_empty(window, path, keyring):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('biflok_url = "wss://biflok.example"\n', encoding="utf-8")
    keyring.data[(SERVICE_NAME, TOKEN_USERNAME)] = "a-stored-token"
    window.reload()
    assert window.token_edit.echoMode() == QLineEdit.EchoMode.Password
    assert window.token_edit.text() == ""
    assert window.token_edit.text() != keyring.data[(SERVICE_NAME, TOKEN_USERNAME)]
    assert window.token_status.text() == "A token is stored in the keyring."


def test_saving_a_token_writes_it_to_the_keyring_and_never_shows_it_again(
    window, path, keyring
):
    window.url_edit.setText("wss://biflok.example")
    window.token_edit.setText("tok-abc-123")
    assert window.save() is True
    assert keyring.data[(SERVICE_NAME, TOKEN_USERNAME)] == "tok-abc-123"
    assert window.token_edit.text() == ""
    assert window.token_status.text() == "A token is stored in the keyring."
    shown = " ".join(label.text() for label in window.findChildren(QLabel))
    assert "tok-abc-123" not in shown
    assert "tok-abc-123" not in window.status.text()
    assert "tok-abc-123" not in window.error.text()
    # Reopening the window reads the keyring only for a yes/no.
    window.reload()
    assert window.token_edit.text() == ""
    assert window.token_edit.echoMode() == QLineEdit.EchoMode.Password


def test_an_invalid_token_is_refused_before_anything_is_stored(window, path, keyring):
    window.url_edit.setText("wss://biflok.example")
    window.token_edit.setText("has a space")
    assert window.save() is False
    assert "whitespace" in window.error.text()
    assert keyring.data == {}
    assert path.exists() is False


def test_a_keyring_that_cannot_store_the_token_says_so_and_keeps_the_settings(
    window, path, keyring
):
    keyring.fail_set = True
    window.url_edit.setText("wss://biflok.example")
    window.token_edit.setText("tok-abc-123")
    assert window.save() is False
    assert path.exists() is True
    assert "cannot store the Biflok token" in window.error.text()
    assert window.status.text().startswith("Saved, but the token could not be stored")
    assert "tok-abc-123" not in window.error.text()


def test_the_stored_token_can_be_forgotten(window, keyring):
    keyring.data[(SERVICE_NAME, TOKEN_USERNAME)] = "a-stored-token"
    window.reload()
    assert window.forget_token_button.isEnabled() is True
    assert window.forget_token() is True
    assert keyring.data == {}
    assert window.token_status.text() == "No token is stored yet."
    assert window.forget_token_button.isEnabled() is False


# -- The debug option and its warning ---------------------------------------------------


def test_the_debug_option_is_off_by_default_and_warns_when_it_is_on(window):
    assert window.debug_check.isChecked() is False
    assert window.debug_warning.isVisible() is False
    window.debug_check.setChecked(True)
    assert window.debug_warning.isVisible() is True
    text = window.debug_warning.text()
    assert "Debug only" in text
    assert "24 h" in text
    assert str(debug_frames_dir()) in text
    assert window.debug_check.isChecked() is True
    window.debug_check.setChecked(False)
    assert window.debug_warning.isVisible() is False


def test_the_debug_warning_is_red(window):
    window.debug_check.setChecked(True)
    assert "#b3261e" in window.debug_warning.styleSheet()
    assert "#b3261e" in window.debug_check.styleSheet()


def test_the_debug_option_survives_a_save_and_a_reload(window, path):
    window.url_edit.setText("wss://biflok.example")
    window.debug_check.setChecked(True)
    assert window.save() is True
    assert load_config(path).debug_save_frames is True
    window.reload()
    assert window.debug_check.isChecked() is True
    assert window.debug_warning.isVisible() is True


# -- The two requests the app answers ---------------------------------------------------


def test_test_connection_asks_the_app_and_shows_the_answer(window):
    asked: list[int] = []
    window.connection_test_requested.connect(lambda: asked.append(1))
    window.request_connection_test()
    assert asked == [1]
    assert window.connection_label.text() == "Testing…"
    window.show_connection_result(False, "Biflok refused the session: no can_desktop")
    assert window.connection_label.text().startswith("Biflok refused")
    assert window.connection_label.styleSheet() == RESULT_BAD_COLOUR
    window.show_connection_result(True, "Connected: bee Biflok bee, session abc")
    assert window.connection_label.styleSheet() == RESULT_OK_COLOUR


def test_choose_monitor_asks_the_app_and_shows_the_answer(window):
    asked: list[int] = []
    window.monitor_reselect_requested.connect(lambda: asked.append(1))
    window.request_monitor_reselect()
    assert asked == [1]
    assert "dialog" in window.monitor_label.text()
    window.show_monitor_result(True, "Screen 1920×1080 selected.")
    assert window.monitor_label.text().startswith("Screen 1920×1080")
    assert window.monitor_label.styleSheet() == RESULT_OK_COLOUR
    window.show_monitor_result(False, "There is no live screen session in this run; ...")
    assert window.monitor_label.styleSheet() == RESULT_BAD_COLOUR


# -- Closing, and the app's own wiring --------------------------------------------------


def test_closing_the_settings_window_does_not_quit_the_app(application, path, tokens):
    fired: list[int] = []

    def record() -> None:
        fired.append(1)

    was_quit_on_close = application.quitOnLastWindowClosed()
    application.setQuitOnLastWindowClosed(False)
    application.lastWindowClosed.connect(record)
    window = SettingsWindow(path, tokens=tokens)
    try:
        assert window.testAttribute(Qt.WidgetAttribute.WA_QuitOnClose) is False
        window.show()
        application.processEvents()
        window.close()
        application.processEvents()
        assert fired == []
    finally:
        application.lastWindowClosed.disconnect(record)
        application.setQuitOnLastWindowClosed(was_quit_on_close)
        window.deleteLater()
        application.processEvents()


class StubObserver:
    """What `SessionController` calls: DB-19's `Observer`, without a server."""

    def __init__(self) -> None:
        self.observe_min_seconds = 20

    def observe_now(self) -> None:
        return None

    def note_task_turn(self, request: str, reply: str) -> None:
        return None

    @property
    def paused(self) -> bool:
        return False


def wired(application, note_store, config=None, observer=None):
    """A full wiring over `note_store`, with both windows connected (what `run()` builds)."""
    wiring = bee_app.build_wiring(
        platform=None,
        config=Config() if config is None else config,
        client=None,
        store=note_store,
        tray=Tray(),
        observer=observer,
    )
    bee_app.connect_windows(wiring, tokens=TokenStore(FakeKeyring()))
    return wiring


def close_quietly(application, wiring) -> None:
    for window in (wiring.notes_window, wiring.settings_window):
        if window is not None:
            window.close()
            window.deleteLater()
    wiring.overlay.close()
    wiring.overlay.deleteLater()
    application.processEvents()


def test_the_tray_settings_item_opens_this_window(application, tmp_path):
    note_store = NotesStore(tmp_path / "notes.db", purge_on_open=False)
    try:
        wiring = wired(application, note_store)
        try:
            assert wiring.settings_window is None
            wiring.tray.settings_requested.emit()
            application.processEvents()
            assert wiring.settings_window is not None
            assert wiring.settings_window.isVisible() is True
            assert "DB-21" not in wiring.overlay.transcript_view.toPlainText()
            wiring.tray.settings_requested.emit()
            application.processEvents()
            assert wiring.settings_window.isVisible() is True
        finally:
            close_quietly(application, wiring)
    finally:
        note_store.close()


def test_saving_a_shorter_retention_purges_through_the_store(application, tmp_path):
    note_store = NotesStore(tmp_path / "notes.db", purge_on_open=False)
    try:
        now = utc_now()
        old = note_store.start_session(now=now - timedelta(days=20), title="Twenty days ago")
        note_store.add_note("Twenty days ago", session_id=old.id, at=now - timedelta(days=20))
        note_store.end_session(old.id, now=now - timedelta(days=20) + timedelta(minutes=3))
        fresh = note_store.start_session(now=now - timedelta(minutes=20), title="Just now")
        note_store.add_note("Just now", session_id=fresh.id)

        wiring = wired(application, note_store)
        try:
            wiring.tray.settings_requested.emit()
            application.processEvents()
            window = wiring.settings_window
            window.url_edit.setText("wss://biflok.example")
            window.retention_spin.setValue(7)
            assert window.save() is True
            assert wiring.config.retention_days == 7
            assert [session.title for session in note_store.sessions()] == ["Just now"]
            assert [note.text for note in note_store.notes()] == ["Just now"]
        finally:
            close_quietly(application, wiring)
    finally:
        note_store.close()


def test_saving_the_observe_interval_reaches_the_observer(application, tmp_path):
    """04 §4.5's interval is 05 §5.2's `observe_min_seconds`, applied by the app on save."""
    note_store = NotesStore(tmp_path / "notes.db", purge_on_open=False)
    observer = StubObserver()
    try:
        wiring = wired(application, note_store, observer=observer)
        try:
            wiring.tray.settings_requested.emit()
            application.processEvents()
            window = wiring.settings_window
            window.url_edit.setText("wss://biflok.example")
            window.interval_spin.setValue(90)
            assert window.save() is True
            assert observer.observe_min_seconds == 90
            assert wiring.config.observe_interval_seconds == 90
        finally:
            close_quietly(application, wiring)
    finally:
        note_store.close()


def test_the_autostart_setting_writes_and_removes_a_desktop_entry(tmp_path):
    """04 §4.5's autostart box is real: `app.sync_autostart` writes the entry it names."""
    target = tmp_path / "autostart" / "org.biflok.DesktopBee.desktop"
    assert bee_app.sync_autostart(True, path=target) == target
    entry = target.read_text(encoding="utf-8")
    assert entry.startswith("[Desktop Entry]")
    assert "-m biflok_desktop_bee" in entry
    assert bee_app.sync_autostart(False, path=target) == target
    assert target.exists() is False
    assert bee_app.sync_autostart(False, path=target) is None


def test_write_config_leaves_one_file_behind(path):
    config = Config(biflok_url="wss://biflok.example", retention_days=3)
    assert write_config(path, config) == path
    assert load_config(path) == config
    leftovers = [entry.name for entry in path.parent.iterdir() if entry.name != path.name]
    assert leftovers == []


def test_config_path_is_where_the_app_reads_it(path):
    """The window's default path is `config.config_path()`, the URL of the same file."""
    assert config_path().name == "config.toml"
    assert config_path() == path


# -- The phone app (android-app-plan/04 §4.5) ----------------------------------------------


def test_the_phone_checkboxes_default_off_and_on_and_the_second_follows_the_first(window):
    assert window.remote_check.isChecked() is False
    assert window.remote_drive_check.isChecked() is True
    assert window.remote_drive_check.isEnabled() is False
    window.remote_check.setChecked(True)
    assert window.remote_drive_check.isEnabled() is True


def test_the_phone_checkboxes_are_collected_into_the_config(window):
    window.remote_check.setChecked(True)
    window.remote_drive_check.setChecked(False)
    config = window.collect()
    assert (config.remote_allowed, config.remote_may_drive) == (True, False)


def test_the_capture_settings_save_and_reload(build, path):
    window = build(path)
    assert window.frame_size_combo.currentData() == 1920
    assert window.fps_spin.value() == 1.0
    assert window.fps_spin.minimum() == 0.1 and window.fps_spin.maximum() == 2.0

    window.frame_size_combo.setCurrentIndex(window.frame_size_combo.findData(3440))
    window.fps_spin.setValue(0.1)
    assert "every 10 s" in window.fps_hint.text()
    assert window.save() is True

    text = path.read_text(encoding="utf-8")
    assert "frame_max_width = 3440" in text
    assert "capture_fps = 0.1" in text
    again = build(path)
    assert again.frame_size_combo.currentData() == 3440
    assert again.fps_spin.value() == pytest.approx(0.1)


def test_capture_settings_out_of_range_are_refused():
    from biflok_desktop_bee.config import Config, ConfigError

    assert Config.from_table({"frame_max_width": 0}).frame_max_width == 0
    assert Config.from_table({"capture_fps": 2}).capture_fps == 2.0
    for table in ({"capture_fps": 0.05}, {"capture_fps": 3}, {"frame_max_width": 5000},
                  {"frame_max_width": 100}, {"capture_fps": True}):
        with pytest.raises(ConfigError):
            Config.from_table(table)
