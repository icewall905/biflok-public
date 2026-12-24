"""Retirement environment contract: only canonical BIFLOK_* settings are read.

Every value is a synthetic fixture. Old prefix names appear only as retired-input fixtures so
the tests can prove they no longer configure startup or colony flags.
"""

import asyncio
import os
from unittest.mock import patch

import pytest
from pydantic import ValidationError

from biflok import api, jobs, model_settings
from biflok.config import Backend, Settings
from biflok.env_aliases import resolve_environment, resolve_setting
from biflok.settings_store import SecretBox

MINIMAL_ENV = {
    "BIFLOK_API_KEY": "fixture-api-key",
    "BIFLOK_PRIMARY_URL": "http://primary.fixture/v1",
    "BIFLOK_PRIMARY_MODEL": "fixture-primary-model",
    "POSTGRES_USER": "fixture",
    "POSTGRES_PASSWORD": "fixture-not-a-secret",
    "POSTGRES_DB": "fixture",
}

RETIRED_ENV = {
    "RETINUE_API_KEY": "fixture-retired-key",
    "RETINUE_PRIMARY_URL": "http://retired.fixture/v1",
    "RETINUE_PRIMARY_MODEL": "fixture-retired-model",
    "BIFOLK_API_KEY": "fixture-interim-key",
    "BIFOLK_PRIMARY_URL": "http://interim.fixture/v1",
    "BIFOLK_PRIMARY_MODEL": "fixture-interim-model",
}


def loaded(env: dict[str, str]) -> Settings:
    with patch.dict(os.environ, env, clear=True):
        return Settings.from_env(warn=True)


def test_canonical_settings_load_and_keep_the_existing_parser_rules():
    settings = loaded({
        **MINIMAL_ENV,
        "BIFLOK_SECRET_KEY": "fixture-secret",
        "BIFLOK_AGENT_TOKEN": "a" * 24,
        "BIFLOK_ATTEMPT_TIMEOUT": "12",
        "BIFLOK_TOOLS_ENABLED": "true",
        "BIFLOK_TOOL_ROUNDS": "6",
        "BIFLOK_TIMEZONE": "Europe/Copenhagen",
        "BIFLOK_TOOL_ADULTS": "fixture-one,fixture-two",
        "BIFLOK_WEB_FETCH_USER_AGENT": "FixtureBot/1.0",
        "BIFLOK_CONSOLE_URL": "https://fixture.example/console",
    })
    assert settings.api_key.get_secret_value() == "fixture-api-key"
    assert settings.secret_key.get_secret_value() == "fixture-secret"
    assert settings.agent_token.get_secret_value() == "a" * 24
    assert str(settings.primary.url).rstrip("/") == "http://primary.fixture/v1"
    assert settings.primary.model == "fixture-primary-model"
    assert settings.attempt_timeout == 12
    assert settings.tools_enabled is True
    assert settings.tool_rounds == 6
    assert settings.timezone == "Europe/Copenhagen"
    assert settings.tool_adults == frozenset({"fixture-one", "fixture-two"})
    assert settings.web_fetch_user_agent == "FixtureBot/1.0"
    assert settings.console_url == "https://fixture.example/console"


def test_the_canonical_resolver_returns_a_copy_and_does_not_mutate_the_environment():
    env = dict(MINIMAL_ENV)
    with patch.dict(os.environ, env, clear=True):
        resolved = resolve_environment(os.environ)
        assert resolved == env
        assert dict(os.environ) == env
    assert resolve_environment(env) is not env
    assert resolve_setting(env, "API_KEY") == "fixture-api-key"
    assert resolve_setting(env, "ABSENT", "fallback") == "fallback"


def test_a_retired_prefix_only_deployment_cannot_start():
    with pytest.raises(KeyError):
        loaded(RETIRED_ENV)


def test_retired_prefixes_cannot_override_or_conflict_with_canonical_values():
    settings = loaded({
        **MINIMAL_ENV,
        **RETIRED_ENV,
        "BIFLOK_TOOL_ROUNDS": "5",
        "RETINUE_TOOL_ROUNDS": "99",
        "BIFOLK_TOOL_ROUNDS": "98",
    })
    assert settings.tool_rounds == 5
    assert str(settings.primary.url).rstrip("/") == "http://primary.fixture/v1"


def test_retired_optional_settings_are_ignored():
    settings = loaded({
        **MINIMAL_ENV,
        "RETINUE_TOOLS_ENABLED": "true",
        "BIFOLK_TOOLS_ENABLED": "true",
        "RETINUE_ATTEMPT_TIMEOUT": "99",
    })
    assert settings.tools_enabled is False
    assert settings.attempt_timeout == 8


def test_an_absent_canonical_key_keeps_its_default_or_required_failure():
    settings = loaded(MINIMAL_ENV)
    assert settings.fallback is None
    assert settings.routing is None
    assert settings.web_fetch_user_agent == "BiflokBot/1.0"
    assert settings.console_url == "https://biflok.example"
    assert settings.tool_rounds == 4
    with pytest.raises(KeyError):
        loaded({"BIFLOK_PRIMARY_URL": "http://primary.fixture/v1",
                "BIFLOK_PRIMARY_MODEL": "fixture-primary-model"})


def test_empty_canonical_values_are_present_and_still_validated():
    with pytest.raises(ValidationError):
        loaded({**MINIMAL_ENV, "BIFLOK_WEB_FETCH_USER_AGENT": ""})
    with pytest.raises(ValidationError):
        loaded({**MINIMAL_ENV, "BIFLOK_PRIMARY_URL": ""})
    assert loaded({**MINIMAL_ENV, "BIFLOK_FALLBACK_URL": ""}).fallback is None


@pytest.mark.parametrize(("env", "expected"), [
    ({"BIFLOK_TIMEZONE": "Europe/Copenhagen"}, "Europe/Copenhagen"),
    ({"BIFLOK_TIMEZONE": "Europe/Copenhagen", "TZ": "Europe/Paris"}, "Europe/Copenhagen"),
    ({"TZ": "Europe/Paris"}, "Europe/Paris"),
    ({"BIFLOK_TIMEZONE": "", "TZ": "Europe/Paris"}, "Europe/Paris"),
    ({}, "UTC"),
])
def test_timezone_is_canonical_then_tz_then_utc(env, expected):
    assert loaded({**MINIMAL_ENV, **env}).timezone == expected


def test_only_canonical_colony_flags_are_read():
    names = {
        "BIFLOK_COLONY_PLANNING": "colony_planning",
        "BIFLOK_COLONY_EXECUTION": "colony_execution",
        "BIFLOK_COLONY_UI": "colony_ui",
        "BIFLOK_COLONY_LIVE_ACTIONS": "colony_live_actions",
    }
    for key, field in names.items():
        settings = loaded({**MINIMAL_ENV, key: "true"})
        assert getattr(settings, field) is True
        for retired in (
            "RETINUE_" + key.removeprefix("BIFLOK_"),
            "BIFOLK_" + key.removeprefix("BIFLOK_"),
        ):
            assert getattr(loaded({**MINIMAL_ENV, retired: "true"}), field) is False
    with pytest.raises(ValueError, match="Invalid BIFLOK_COLONY_UI: expected true or false"):
        loaded({**MINIMAL_ENV, "BIFLOK_COLONY_UI": "maybe"})


class _Stop(Exception):
    pass


class _Reached:
    def __init__(self, name, reached):
        self.name = name
        self.reached = reached
        self.calls = []

    def __call__(self, *args, **kwargs):
        self.reached.append(self.name)
        self.calls.append((args, kwargs))
        raise _Stop(self.name)


def test_api_startup_fails_on_a_retired_only_environment_before_creating_side_effects():
    reached = []
    app = api.create_app()
    with patch.dict(os.environ, RETIRED_ENV, clear=True), \
            patch.object(api, "create_async_engine", _Reached("create_async_engine", reached)), \
            patch.object(api, "SecretBox", _Reached("SecretBox", reached)):
        with pytest.raises(KeyError):
            asyncio.run(_startup(app))
    assert reached == []


async def _startup(app):
    async with app.router.lifespan_context(app):
        pass


def test_api_startup_reads_canonical_settings_once():
    reached = []
    app = api.create_app()
    with patch.dict(os.environ, MINIMAL_ENV, clear=True), \
            patch.object(api, "create_async_engine", _Reached("create_async_engine", reached)):
        with pytest.raises(_Stop) as stopped:
            asyncio.run(_startup(app))
    assert str(stopped.value) == "create_async_engine"
    assert reached == ["create_async_engine"]
    assert app.state.settings.api_key.get_secret_value() == "fixture-api-key"


@pytest.mark.parametrize("key", ["BIFLOK_SECRET_KEY", "RETINUE_SECRET_KEY", "BIFOLK_SECRET_KEY"])
def test_worker_secret_box_uses_only_the_canonical_secret_key(key):
    reached = []
    secret_box = _Reached("SecretBox", reached)
    env = {**MINIMAL_ENV, key: "fixture-worker-secret"}
    with patch.dict(os.environ, env, clear=True), \
            patch.object(jobs, "database_url", lambda: "postgresql+asyncpg://fixture"), \
            patch.object(jobs, "create_async_engine", lambda *args, **kwargs: object()), \
            patch.object(jobs, "JobQueue", lambda *args, **kwargs: object()), \
            patch.object(jobs, "SecretBox", secret_box):
        with pytest.raises(_Stop):
            asyncio.run(jobs.run_worker())
    expected = "fixture-worker-secret" if key == "BIFLOK_SECRET_KEY" else None
    assert secret_box.calls == [((expected,), {})]


def test_worker_with_a_retired_only_secret_key_gets_no_secret_box_key():
    reached = []
    secret_box = _Reached("SecretBox", reached)
    with patch.dict(os.environ, {**MINIMAL_ENV, "RETINUE_SECRET_KEY": "retired-only"}, clear=True), \
            patch.object(jobs, "database_url", lambda: "postgresql+asyncpg://fixture"), \
            patch.object(jobs, "create_async_engine", lambda *args, **kwargs: object()), \
            patch.object(jobs, "JobQueue", lambda *args, **kwargs: object()), \
            patch.object(jobs, "SecretBox", secret_box):
        with pytest.raises(_Stop):
            asyncio.run(jobs.run_worker())
    assert secret_box.calls == [((None,), {})]


def test_persisted_model_overrides_stay_in_the_model_settings_layer():
    deployment = loaded(MINIMAL_ENV)
    saved = model_settings.ModelSettings(primary=model_settings.SavedEndpoint(
        url="http://saved.fixture/v1", model="fixture-saved-model"))
    configured = model_settings.resolve(deployment, saved, SecretBox(None))
    assert str(configured.primary.url).rstrip("/") == "http://saved.fixture/v1"
    assert str(deployment.primary.url).rstrip("/") == "http://primary.fixture/v1"


def test_alert_target_uses_only_canonical_keys():
    from biflok import telemetry
    with patch.dict(os.environ, {"BIFLOK_ALERT_NTFY_URL": "http://ntfy.fixture",
                                 "BIFLOK_ALERT_NTFY_TOPIC": "biflok-fixture"}, clear=True):
        assert telemetry.alert_target() == ("http://ntfy.fixture", "biflok-fixture", None)
    with patch.dict(os.environ, {"RETINUE_ALERT_NTFY_URL": "http://old.fixture",
                                 "RETINUE_ALERT_NTFY_TOPIC": "old-topic"}, clear=True):
        assert telemetry.alert_target() is None
