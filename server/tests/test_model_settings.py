import asyncio
import json
from datetime import datetime, timezone
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from cryptography.fernet import Fernet
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from biflok import auth, model_settings
from biflok.api import create_app
from biflok.colony import budget
from biflok.config import Backend, Settings
from biflok.db import database_url
from biflok.jobs import refresh_watch_models
from biflok.llm import endpoint_slots
from biflok.settings_store import SecretBox


def test_saving_model_settings_updates_the_active_endpoint_and_can_restore_defaults(monkeypatch):
    async def scenario():
        settings = Settings(
            api_key="fixture",
            primary=Backend(url="http://model.test/v1", model="fixture", api_key="never-return-this", max_streams=2),
        )
        app = create_app()
        state = app.state
        state.settings = state.deployment_settings = settings
        state.db = None
        state.secret_box = SecretBox(Fernet.generate_key().decode())
        state.model_overrides = model_settings.ModelSettings()
        state.model_settings_lock = asyncio.Lock()
        saved_row = {"value": {}, "updated_at": datetime.now(timezone.utc), "updated_by": "fixture"}
        save = AsyncMock(return_value=saved_row)
        monkeypatch.setattr(model_settings, "save", save)

        async def admin():
            return {"username": "fixture", "role": "admin"}

        app.dependency_overrides[auth.require_admin] = admin
        slots = endpoint_slots(settings.primary)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://biflok.test") as client:
            path = "/admin/api/settings/models"
            draft = {"url": "http://model.test/v1", "model": "updated", "max_streams": 4,
                     "disable_thinking": True}
            updated = await client.put(path, json={"primary": draft, "attempt_timeout": 15, "tools_enabled": True})
            assert updated.status_code == 200
            assert updated.json()["primary"] == {
                "model": "updated", "url": "http://model.test/v1", "has_key": True, "disable_thinking": True,
                "thinking_effort": None,
                "max_streams": 4, "deployment_max_streams": 2, "stream_override": 4,
            }
            assert updated.json()["updated_by"] == "fixture"
            assert updated.json()["updated_at"] == saved_row["updated_at"].isoformat()
            assert state.settings.attempt_timeout == 15 and state.settings.tools_enabled
            assert settings.primary.model == "fixture"
            assert endpoint_slots(state.settings.primary) is slots and slots.capacity == 4
            assert endpoint_slots(settings.primary).capacity == 4
            assert (await client.put(path, json={"primary": {**draft, "max_streams": 17}})).status_code == 422
            replacement = {**draft, "url": "https://other.test/v1"}
            assert (await client.put(path, json={"primary": replacement})).status_code == 409
            replacement["api_key"] = "new-key"
            rotated = await client.put(path, json={"primary": replacement, "fallback_mode": "disabled"})
            assert rotated.status_code == 200
            assert "new-key" not in rotated.text
            assert state.settings.primary.api_key.get_secret_value() == "new-key"
            stored = save.await_args.args[-1]
            assert stored.primary.encrypted_key != "new-key"
            assert state.secret_box.decrypt(stored.primary.encrypted_key) == "new-key"
            reset = await client.put(path, json={})
            assert reset.json()["primary"]["max_streams"] == 2
            assert slots.capacity == 2
            assert save.await_count == 3

    asyncio.run(scenario())


def test_a_role_only_save_keeps_the_rest_of_the_saved_settings():
    # An old console that only knows the role map (or only the endpoints) must not reset
    # the household's endpoints, timeout, tools, fallback or roles by omitting them.
    deployment = Settings(
        api_key="fixture",
        primary=Backend(url="http://model.test/v1", model="deployment", max_streams=2),
        fallback=Backend(url="http://fallback.test/v1", model="deployment-fallback"),
    )
    box = SecretBox(Fernet.generate_key().decode())
    current = deployment.model_copy(deep=True)
    current.primary.api_key = SecretStr("stored-key")
    saved = model_settings.ModelSettings(
        primary=model_settings.SavedEndpoint(url="http://model.test/v1", model="first", max_streams=5,
                                             encrypted_key=box.encrypt("stored-key")),
        fallback_mode="custom",
        fallback=model_settings.SavedEndpoint(url="http://fallback.test/v1", model="second"),
        attempt_timeout=15, tools_enabled=True, tool_selection="all",
        role_endpoints={"primary": "primary", "fallback": "fallback", "mood": "fallback"},
    )

    update = model_settings.ModelUpdate.model_validate({"fallback_mode": "custom",
                                                        "fallback": {"url": "http://fallback.test/v1", "model": "second"},
                                                        "attempt_timeout": 30, "tools_enabled": False,
                                                        "tool_selection": "keywords",
                                                        "primary": {"url": "http://model.test/v1", "model": "first",
                                                                    "max_streams": 5}})
    assert update.role_endpoints is None
    kept = model_settings.update(update, current, saved, deployment, box)
    assert kept.role_endpoints == saved.role_endpoints
    assert kept.primary is not None and kept.primary.encrypted_key == saved.primary.encrypted_key
    assert kept.primary.max_streams == 5 and kept.primary.model == "first"

    # An explicit map replaces it, and an explicit empty one returns to the default answer.
    replaced = model_settings.update(
        model_settings.ModelUpdate.model_validate({"role_endpoints": {"mood": "primary"}}),
        current, saved, deployment, box,
    )
    assert replaced.role_endpoints == {"mood": "primary"}
    cleared = model_settings.update(
        model_settings.ModelUpdate.model_validate({"role_endpoints": {}}), current, saved, deployment, box,
    )
    assert cleared.role_endpoints == {}
    resolved = model_settings.resolve(deployment, cleared, box)
    assert model_settings.endpoint_for_role("mood", resolved, cleared) == (resolved.primary, "primary")

    # A map that names a third endpoint is still refused.
    with pytest.raises(ValueError):
        model_settings.ModelUpdate.model_validate({"role_endpoints": {"mood": "tertiary"}})


def test_role_endpoints_is_an_optional_request_field_on_the_settings_route():
    schema = create_app().openapi()["components"]["schemas"]["ModelUpdate"]
    assert "role_endpoints" not in (schema.get("required") or [])
    assert schema["properties"]["role_endpoints"]["x-biflok-versioned"] is True
    settings = model_settings.ModelSettings.model_json_schema()
    assert "role_endpoints" in settings["properties"]
    assert "role_endpoints" not in (settings.get("required") or [])


def test_lowering_capacity_keeps_active_requests_and_waits_for_room():
    async def scenario():
        backend = Backend(url="http://model.test/v1", model="fixture", max_streams=2)
        slots = endpoint_slots(backend)
        await slots.acquire()
        await slots.acquire()
        pending = asyncio.create_task(slots.acquire())
        backend.max_streams = 1
        assert endpoint_slots(backend) is slots
        slots.release()
        await asyncio.sleep(0)
        assert not pending.done()
        slots.release()
        await asyncio.wait_for(pending, 1)
        slots.release()

    asyncio.run(scenario())


def test_shared_endpoint_reports_the_lower_capacity():
    async def scenario():
        deployment = Settings(api_key="fixture", primary=Backend(url="http://model.test/v1", model="first"))
        saved = model_settings.ModelSettings(
            primary=model_settings.SavedEndpoint(url="http://model.test/v1", model="first", max_streams=5),
            fallback_mode="custom",
            fallback=model_settings.SavedEndpoint(url="http://model.test/v1/", model="second", max_streams=3),
        )
        resolved = model_settings.resolve(deployment, saved, SecretBox(None))
        public = model_settings.public(SimpleNamespace(settings=resolved, deployment_settings=deployment,
                                                      model_overrides=saved))
        assert public["primary"]["max_streams"] == public["fallback"]["max_streams"] == 3
        assert public["primary"]["stream_override"] == 5

    asyncio.run(scenario())


@pytest.mark.skipif(os.getenv("POSTGRES_DB") != "biflok_tool_test", reason="requires disposable PostgreSQL")
def test_model_settings_are_restored_from_storage_on_startup():
    async def scenario():
        engine = create_async_engine(database_url())
        settings = Settings(api_key="fixture", primary=Backend(url="http://model.test/v1", model="deployment"))
        saved = model_settings.ModelSettings(
            primary=model_settings.SavedEndpoint(url="https://new.test/v1", model="saved", max_streams=3),
        )
        try:
            await model_settings.save(engine, "model-settings-fixture", saved)
            app = create_app(settings)
            async with app.router.lifespan_context(app):
                assert app.state.settings.primary.model == "saved"
                assert app.state.settings.primary.max_streams == 3
            worker = SimpleNamespace(db=engine, settings=settings, deployment_settings=settings,
                                     secret_box=SecretBox(None))
            await refresh_watch_models(worker)
            assert worker.settings.primary.model == "saved"
            await model_settings.save(engine, "model-settings-fixture", model_settings.ModelSettings())
            await refresh_watch_models(worker)
            assert worker.settings.primary.model == "deployment"
            assert settings.primary.model == "deployment"
        finally:
            async with engine.begin() as conn:
                await conn.execute(text("DELETE FROM settings WHERE key=:key AND updated_by='model-settings-fixture'"),
                                   {"key": model_settings.KEY})
                await conn.execute(text("DELETE FROM settings_revisions WHERE author='model-settings-fixture'"))
            await engine.dispose()

    asyncio.run(scenario())


def test_the_console_view_of_the_models_says_when_and_by_whom_they_were_saved():
    deployment = Settings(api_key="fixture", primary=Backend(url="http://model.test/v1", model="first"))
    saved_at = "2026-12-10T09:30:00+00:00"
    public = model_settings.public(
        SimpleNamespace(settings=deployment, deployment_settings=deployment,
                        model_overrides=model_settings.ModelSettings()),
        datetime.fromisoformat(saved_at), "hugo",
    )
    assert (public["updated_at"], public["updated_by"]) == (saved_at, "hugo")


def test_an_unsaved_console_view_of_the_models_stamps_nothing():
    deployment = Settings(api_key="fixture", primary=Backend(url="http://model.test/v1", model="first"))
    public = model_settings.public(
        SimpleNamespace(settings=deployment, deployment_settings=deployment,
                        model_overrides=model_settings.ModelSettings()),
    )
    assert (public["updated_at"], public["updated_by"]) == (None, None)


def test_a_deployment_without_a_fallback_lists_one_colony_endpoint():
    deployment = Settings(api_key="fixture",
                          primary=Backend(url="http://model.test/v1", model="first", max_streams=4))
    public = model_settings.public(
        SimpleNamespace(settings=deployment, deployment_settings=deployment,
                        model_overrides=model_settings.ModelSettings()),
    )
    assert public["fallback"] is None
    assert public["colony"]["endpoints"] == [{
        "role": "primary", "pool": "primary", "max_streams": 4,
        "privacy_class": "unapproved", "capabilities": [],
    }]


def test_separate_colony_endpoints_keep_their_own_limits():
    deployment = Settings(
        api_key="fixture",
        primary=Backend(url="http://model.test/v1", model="first", max_streams=2),
        fallback=Backend(url="http://other.test/v1", model="second", max_streams=6),
    )
    public = model_settings.public(
        SimpleNamespace(settings=deployment, deployment_settings=deployment,
                        model_overrides=model_settings.ModelSettings()),
    )
    assert [(endpoint["role"], endpoint["pool"], endpoint["max_streams"])
            for endpoint in public["colony"]["endpoints"]] == [
        ("primary", "primary", 2), ("fallback", "fallback", 6),
    ]


def test_a_colony_fallback_on_the_primary_url_shares_that_pool_and_its_capacity():
    deployment = Settings(api_key="fixture", primary=Backend(url="http://model.test/v1", model="first"))
    saved = model_settings.ModelSettings(
        primary=model_settings.SavedEndpoint(url="http://model.test/v1", model="first", max_streams=5),
        fallback_mode="custom",
        fallback=model_settings.SavedEndpoint(url="http://model.test/v1/", model="second", max_streams=3),
    )
    resolved = model_settings.resolve(deployment, saved, SecretBox(None))
    public = model_settings.public(SimpleNamespace(settings=resolved, deployment_settings=deployment,
                                                   model_overrides=saved))
    assert [(endpoint["role"], endpoint["pool"], endpoint["max_streams"])
            for endpoint in public["colony"]["endpoints"]] == [
        ("primary", "primary", 3), ("fallback", "primary", 3),
    ]
    assert public["primary"]["max_streams"] == public["fallback"]["max_streams"] == 3


def test_colony_endpoints_stay_unapproved_with_no_capabilities_whoever_saved_them():
    deployment = Settings(api_key="fixture", primary=Backend(url="http://model.test/v1", model="first"))
    saved = model_settings.ModelSettings(
        primary=model_settings.SavedEndpoint(url="http://model.test/v1", model="answered-the-probe",
                                             max_streams=3),
        fallback_mode="custom",
        fallback=model_settings.SavedEndpoint(url="http://other.test/v1", model="second", max_streams=2),
    )
    resolved = model_settings.resolve(deployment, saved, SecretBox(None))
    endpoints = model_settings.public(SimpleNamespace(settings=resolved, deployment_settings=deployment,
                                                      model_overrides=saved))["colony"]["endpoints"]
    assert [endpoint["privacy_class"] for endpoint in endpoints] == ["unapproved", "unapproved"]
    assert [endpoint["capabilities"] for endpoint in endpoints] == [[], []]


def test_the_colony_mission_budget_is_the_four_colony_constants():
    deployment = Settings(api_key="fixture", primary=Backend(url="http://model.test/v1", model="first"))
    public = model_settings.public(
        SimpleNamespace(settings=deployment, deployment_settings=deployment,
                        model_overrides=model_settings.ModelSettings()),
    )
    assert public["colony"]["mission_budget"] == {
        "max_model_calls": budget.DEFAULT_MAX_MODEL_CALLS,
        "max_tool_calls": budget.DEFAULT_MAX_TOOL_CALLS,
        "max_output_tokens": budget.DEFAULT_MAX_OUTPUT_TOKENS,
        "deadline_seconds": budget.DEFAULT_DEADLINE_SECONDS,
    }


COLONY_FORBIDDEN = ("url", "model", "key", "has_key", "token")


def projection_keys(value):
    """Every key the projection carries, at any depth."""
    if isinstance(value, dict):
        for key, item in value.items():
            yield key
            yield from projection_keys(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from projection_keys(item)


def projection_strings(value):
    """Every string the projection carries as a value, at any depth."""
    if isinstance(value, dict):
        for item in value.values():
            yield from projection_strings(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from projection_strings(item)
    elif isinstance(value, str):
        yield value


def test_the_colony_projection_carries_no_url_model_key_or_token():
    deployment = Settings(
        api_key="fixture",
        primary=Backend(url="http://model.test/v1", model="first-model", api_key="never-return-this",
                        max_streams=2),
        fallback=Backend(url="http://other.test/v1", model="second-model", api_key="nor-this",
                         max_streams=3),
    )
    projection = model_settings.public(
        SimpleNamespace(settings=deployment, deployment_settings=deployment,
                        model_overrides=model_settings.ModelSettings()),
    )["colony"]
    assert set(projection_keys(projection)) == {
        "endpoints", "role", "pool", "max_streams", "privacy_class", "capabilities",
        "mission_budget", "max_model_calls", "max_tool_calls", "max_output_tokens",
        "deadline_seconds",
    }
    for key in projection_keys(projection):
        assert key.lower() not in COLONY_FORBIDDEN
    for carried in projection_strings(projection):
        for word in COLONY_FORBIDDEN:
            assert word not in carried.lower()
    dumped = json.dumps(projection)
    for secret in ("model.test", "other.test", "first-model", "second-model", "never-return-this",
                   "nor-this"):
        assert secret not in dumped
