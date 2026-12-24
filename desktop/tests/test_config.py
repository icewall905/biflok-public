"""The config loader: paths, defaults, validation and the environment overrides."""

from __future__ import annotations

import stat

import pytest

from biflok_desktop_bee import config as config_module
from biflok_desktop_bee.config import (
    Config,
    ConfigError,
    config_path,
    data_dir,
    data_path,
    ensure_data_dir,
    load_config,
)


def test_documented_default_paths(monkeypatch, tmp_path):
    monkeypatch.delenv("BIFLOK_DESKTOP_CONFIG")
    monkeypatch.delenv("BIFLOK_DESKTOP_DATA")
    monkeypatch.setenv("HOME", str(tmp_path))

    assert config_path() == tmp_path / ".config" / "biflok-desktop-bee" / "config.toml"
    assert data_dir() == tmp_path / ".local" / "share" / "biflok-desktop-bee"
    assert data_path("notes.sqlite3") == data_dir() / "notes.sqlite3"


def test_xdg_directories_are_honoured(monkeypatch, tmp_path):
    monkeypatch.delenv("BIFLOK_DESKTOP_CONFIG")
    monkeypatch.delenv("BIFLOK_DESKTOP_DATA")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg-config"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg-data"))

    assert config_path() == tmp_path / "xdg-config" / "biflok-desktop-bee" / "config.toml"
    assert data_dir() == tmp_path / "xdg-data" / "biflok-desktop-bee"


def test_environment_overrides_win_over_the_defaults(monkeypatch, tmp_path):
    monkeypatch.setenv("BIFLOK_DESKTOP_CONFIG", str(tmp_path / "elsewhere.toml"))
    monkeypatch.setenv("BIFLOK_DESKTOP_DATA", str(tmp_path / "elsewhere"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "ignored"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "ignored"))

    assert config_path() == tmp_path / "elsewhere.toml"
    assert data_dir() == tmp_path / "elsewhere"


def test_a_missing_file_yields_the_defaults(tmp_path):
    assert load_config(tmp_path / "absent.toml") == Config()
    # The default path from the environment, also absent.
    assert load_config() == Config()


def test_values_are_read_from_the_file(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text(
        "\n".join(
            [
                'biflok_url = "wss://biflok.example/v1/desktop"',
                "observe_interval_seconds = 45",
                "allow_actions = true",
                "speak_replies = true",
                "grid_hint = true",
                "debug_save_frames = true",
                "retention_days = 7",
                'privacy_window_classes = ["org.keepassxc.KeePassXC"]',
                'privacy_title_patterns = ["(?i)incognito"]',
            ]
        ),
        encoding="utf-8",
    )

    config = load_config(path)

    assert config.biflok_url == "wss://biflok.example/v1/desktop"
    assert config.observe_interval_seconds == 45
    assert config.allow_actions is True
    assert config.speak_replies is True
    assert config.grid_hint is True
    assert config.debug_save_frames is True
    assert config.retention_days == 7
    assert config.privacy_window_classes == ("org.keepassxc.KeePassXC",)
    assert config.privacy_title_patterns == ("(?i)incognito",)


def test_secrets_are_refused_in_the_config_file(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text('token = "rtn_secret"\n', encoding="utf-8")

    with pytest.raises(ConfigError, match="unknown setting"):
        load_config(path)


def test_out_of_range_observe_interval_is_refused(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text("observe_interval_seconds = 1\n", encoding="utf-8")

    with pytest.raises(ConfigError, match="observe_interval_seconds must be between 10 and 300"):
        load_config(path)


def test_wrong_type_is_refused(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text('allow_actions = "yes"\n', encoding="utf-8")

    with pytest.raises(ConfigError, match="allow_actions must be true or false"):
        load_config(path)


def test_invalid_toml_is_refused(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text("not toml at all\n", encoding="utf-8")

    with pytest.raises(ConfigError, match="is not valid TOML"):
        load_config(path)


def test_ensure_data_dir_creates_a_private_directory(tmp_path):
    directory = ensure_data_dir()

    assert directory == tmp_path / "data"
    assert directory.is_dir()
    assert stat.S_IMODE(directory.stat().st_mode) == 0o700


def test_the_config_module_exposes_no_secret_setting():
    # 06 §6.5: the token lives in the Secret Service, never in this file.
    assert not any("token" in key or "secret" in key for key in config_module._KNOWN_KEYS)
