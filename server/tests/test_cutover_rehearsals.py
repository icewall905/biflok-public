"""Cutover-candidate rehearsals: redirect, HA migration fixture, archive and DB rename."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import re
import subprocess
import sys
import uuid
from unittest.mock import patch
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

ROOT = Path(__file__).resolve().parents[2]
SERVER = ROOT / "server"
OFFERED = "BIFLOK_FRESH_INSTALL_URL"
requires_database = pytest.mark.skipif(
    os.getenv(OFFERED) is None,
    reason="set BIFLOK_FRESH_INSTALL_URL to a disposable PostgreSQL server",
)


def load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        sys.modules.pop(name, None)
        raise
    return module


def test_the_legacy_host_redirect_preserves_path_and_query_without_a_loop():
    config = (ROOT / "deploy/traefik/biflok.yml").read_text()
    rollback = (ROOT / "deploy/traefik/biflok.rollback.yml").read_text()
    assert not (ROOT / "deploy/redirect.retinue.example.conf").exists()
    assert 'rule: "Host(`retinue.example`)"' in config
    assert 'rule: "Host(`biflok.example`)"' in config
    assert "biflok-legacy-host-redirect-web:" in config
    assert "biflok-legacy-host-redirect-secure:" in config
    assert "biflok-canonical-web:" in config
    assert "biflok-canonical-secure:" in config
    assert "service: noop@internal" in config
    assert 'url: "http://192.0.2.166:5992"' in config
    assert "biflok-rollback-legacy-host-secure:" in rollback
    assert "biflok-legacy-host-redirect" not in rollback
    regex_match = re.search(r'regex: "([^"]+)"', config)
    replacement_match = re.search(r'replacement: "([^"]+)"', config)
    assert regex_match and replacement_match
    regex = json.loads('"' + regex_match.group(1) + '"')
    replacement = json.loads('"' + replacement_match.group(1) + '"')
    assert replacement == "https://biflok.example$2"

    def redirect(url: str) -> str | None:
        match = re.match(regex, url)
        if not match:
            return None
        return replacement.replace("$2", match.group(2))

    once = redirect("https://retinue.example/missions/42?tab=trace&q=a%20b")
    assert once == "https://biflok.example/missions/42?tab=trace&q=a%20b"
    assert redirect("http://retinue.example/missions/42?tab=trace&q=a%20b") == once
    assert redirect("https://retinue.example:8448/missions/42?tab=trace&q=a%20b") == once
    assert redirect(once) is None, "the canonical host must not redirect again"
    assert redirect("https://retinue.example/") == "https://biflok.example/"


def test_the_home_assistant_migration_fixture_preserves_entries_entities_and_bindings():
    component = ROOT / "ha-integration/custom_components/biflok"
    migration = load_module("biflok_ha_migration_fixture", component / "migration.py")
    const = load_module("biflok_ha_const_fixture", component / "const.py")

    assert const.DOMAIN == "biflok"
    assert const.DEFAULT_ASSISTANT == "biflok"
    assert const.normalize_assistant_id("") == "biflok"
    assert const.normalize_assistant_id("mycroft") == "mycroft"

    entry = {
        "entry_id": "fixture-entry-1",
        "domain": "retinue",
        "title": "House Assistant",
        "unique_id": "fixture-unique",
        "data": {"url": "https://biflok.example", "api_key": "fixture-key"},
        "options": {
            "assistant_id": "retinue",
            "prefer_local": True,
            "bridge_entities": ["light.office", "media_player.office"],
            "wake_words": ["hey biflok"],
        },
    }
    entities = [
        {"entity_id": "conversation.house_assistant", "unique_id": "fixture-entry-1",
         "platform": "retinue", "config_entry_id": "fixture-entry-1"},
        {"entity_id": "binary_sensor.house_assistant_backend", "unique_id": "fixture-entry-1_backend",
         "platform": "retinue", "config_entry_id": "fixture-entry-1"},
        {"entity_id": "sensor.house_assistant_last_turn_latency", "unique_id": "fixture-entry-1_latency",
         "platform": "retinue", "config_entry_id": "fixture-entry-1"},
    ]
    pipelines = [
        {"id": "pipeline-office", "name": "Office test", "conversation_engine": "conversation.house_assistant",
         "stt_engine": "stt.fixture", "tts_engine": "tts.fixture", "prefer_local_intents": True},
        {"id": "pipeline-doorbell", "name": "Doorbell", "conversation_engine": "conversation.retinue",
         "stt_engine": "stt.fixture", "tts_engine": "tts.fixture", "prefer_local_intents": False},
    ]
    mappings = {
        "satellites": {"assist_satellite.office": "Office"},
        "rooms": {"office": "Office"},
        "owners": {"fixture-user": "fixture-person"},
        "wake_words": {"hey biflok": "Office", "hey honey": "Kitchen"},
        "service_calls": ["retinue.ask", "retinue.reload", "light.turn_on"],
    }

    migrated_entry = migration.migrate_entry(entry)
    assert migrated_entry["domain"] == "biflok"
    for key in ("entry_id", "title", "unique_id", "data", "options"):
        assert migrated_entry[key] == entry[key]
    assert migration.migrate_assistant_option(entry["options"]) == {
        **entry["options"], "assistant_id": "biflok",
    }
    migrated_entities = migration.migrate_entity_registry(entities)
    assert [(item["entity_id"], item["unique_id"], item["platform"], item["config_entry_id"])
            for item in migrated_entities] == [
        ("conversation.house_assistant", "fixture-entry-1", "biflok", "fixture-entry-1"),
        ("binary_sensor.house_assistant_backend", "fixture-entry-1_backend", "biflok", "fixture-entry-1"),
        ("sensor.house_assistant_last_turn_latency", "fixture-entry-1_latency", "biflok", "fixture-entry-1"),
    ]
    preserved_conversations = {"conversation.house_assistant", "conversation.retinue"}
    migrated_pipelines = [migration.migrate_pipeline(item, preserved_conversation_entities=preserved_conversations)
                          for item in pipelines]
    assert migrated_pipelines[0]["id"] == "pipeline-office"
    assert migrated_pipelines[0]["conversation_engine"] == "conversation.house_assistant"
    assert migrated_pipelines[0]["stt_engine"] == "stt.fixture"
    assert migrated_pipelines[1]["conversation_engine"] == "conversation.retinue"
    assert [migration.migrate_service_call(item) for item in mappings["service_calls"]] == [
        "biflok.ask", "biflok.reload", "light.turn_on",
    ]
    assert mappings["satellites"] == {"assist_satellite.office": "Office"}
    assert mappings["rooms"] == {"office": "Office"}
    assert mappings["owners"] == {"fixture-user": "fixture-person"}
    assert mappings["wake_words"] == {"hey biflok": "Office", "hey honey": "Kitchen"}
    assert migration.rollback_entry(migrated_entry) == entry


def test_migration_backup_inside_config_is_excluded_from_rewrite_and_recursion(tmp_path):
    component = ROOT / "ha-integration/custom_components/biflok"
    migration = load_module("biflok_ha_migration_backup_dir", component / "migration.py")
    config = tmp_path / "config"
    storage = config / ".storage"
    storage.mkdir(parents=True)
    entry = {
        "entry_id": "fixture-entry-1", "domain": "retinue", "title": "Retinue",
        "data": {"url": "https://retinue.example", "api_key": "fixture-key"},
        "options": {"assistant_id": "retinue", "prefer_local": False},
    }
    (storage / "core.config_entries").write_text(
        json.dumps({"version": 1, "data": {"entries": [entry]}}), encoding="utf-8")
    (storage / "core.entity_registry").write_text(json.dumps({"version": 1, "data": {"entities": [{
        "entity_id": "conversation.retinue", "unique_id": "fixture-entry-1",
        "platform": "retinue", "config_entry_id": "fixture-entry-1",
    }]}}), encoding="utf-8")
    (storage / "assist_pipeline.pipelines").write_text(json.dumps({"version": 1, "data": {"items": [{
        "id": "pipeline-1", "name": "Retinue", "conversation_engine": "conversation.retinue",
    }]}}), encoding="utf-8")
    (config / "automations.yaml").write_text("- action: retinue.ask\n", encoding="utf-8")
    backup = config / "biflok-migration-backup"
    report = migration.migrate_config_dir(config, apply=True, backup_dir=backup)
    assert report.changed_files == [".storage/core.config_entries", ".storage/core.entity_registry",
                                    "automations.yaml"]
    assert (config / "automations.yaml").read_text(encoding="utf-8") == "- action: biflok.ask\n"
    assert (backup / "automations.yaml").read_text(encoding="utf-8") == "- action: retinue.ask\n"
    manifest = json.loads((backup / "manifest.json").read_text(encoding="utf-8"))
    assert not any(name.startswith(("biflok-migration-backup/", ".biflok-migration-backup"))
                   for name in manifest["files"])
    again = migration.migrate_config_dir(config, apply=False, backup_dir=backup)
    assert again.unchanged is True
    assert again.service_call_files == []
    migration.rollback_config_dir(config, backup)
    assert (config / "automations.yaml").read_text(encoding="utf-8") == "- action: retinue.ask\n"
    assert json.loads((storage / "core.config_entries").read_text(encoding="utf-8"))[
        "data"]["entries"][0]["domain"] == "retinue"


def test_the_new_home_assistant_archive_is_built_and_inspected_locally():
    from biflok.integration_bundle import build_integration_zip, bundle_filename, integration_version

    root = ROOT / "ha-integration"
    archive, version = build_integration_zip(root)
    assert bundle_filename(version) == f"biflok-home-assistant-{version}.zip"
    with ZipFile(BytesIO(archive)) as bundle:
        names = set(bundle.namelist())
        manifest = json.loads(bundle.read("custom_components/biflok/manifest.json"))
    assert manifest["domain"] == "biflok"
    assert manifest["name"] == "Biflok"
    assert manifest["documentation"] == "https://github.com/example/biflok-home-assistant"
    assert "custom_components/biflok/__init__.py" in names
    assert "custom_components/biflok/migration.py" in names
    assert "custom_components/biflok/services.yaml" in names
    assert not any(name.startswith("custom_components/retinue/") for name in names)
    assert names == {f"custom_components/biflok/{p.relative_to(root / 'custom_components/biflok').as_posix()}"
                     for p in (root / "custom_components/biflok").rglob("*")
                     if p.is_file() and "__pycache__" not in p.parts} | {"README.md"}


def test_new_entry_points_work_and_the_retirement_shim_is_gone():
    code = (
        "import importlib.util, biflok.api, biflok.jobs, biflok.config; "
        "assert callable(biflok.api.create_app) and callable(biflok.jobs.run_worker); "
        "assert importlib.util.find_spec('retinue') is None"
    )
    completed = subprocess.run(
        [sys.executable, "-c", code], cwd=SERVER, capture_output=True, text=True, timeout=60,
    )
    assert completed.returncode == 0, completed.stderr


def test_the_0045_identifier_cleanup_migration_is_a_data_only_child_of_0044():
    path = ROOT / "server/migrations/versions/0045_biflok_identifier_cleanup.py"
    module = load_module("biflok_identifier_cleanup_migration", path)
    assert module.revision == "0045_biflok_identifier_cleanup"
    assert module.down_revision == "0044_biflok_defaults"


def test_the_0044_default_migration_is_additive_and_restores_the_old_default():
    path = ROOT / "server/migrations/versions/0044_biflok_defaults.py"
    module = load_module("biflok_defaults_migration", path)
    assert module.revision == "0044_biflok_defaults"
    assert module.down_revision == "0043_biflok_stock_copy"
    statements: list[str] = []
    module.op = type("Op", (), {"execute": staticmethod(statements.append)})()
    module.downgrade()
    module.upgrade()
    assert statements == [
        "ALTER TABLE memories ALTER COLUMN assistant SET DEFAULT 'retinue'",
        "ALTER TABLE memories ALTER COLUMN assistant SET DEFAULT 'biflok'",
    ]


@requires_database
def test_a_disposable_db_and_role_rename_preserves_data_and_rolls_back():
    offered = make_url(os.environ[OFFERED]).set(drivername="postgresql+asyncpg")
    suffix = uuid.uuid4().hex[:12]
    old_role = f"legacy_rehearsal_{suffix}"
    new_role = f"biflok_rehearsal_{suffix}"
    old_db = f"legacy_rehearsal_{suffix}"
    new_db = f"biflok_rehearsal_{suffix}"
    password = f"fixture-password-{suffix}"

    async def admin(*statements):
        engine = create_async_engine(offered, isolation_level="AUTOCOMMIT")
        try:
            async with engine.connect() as connection:
                for statement in statements:
                    await connection.execute(text(statement))
        finally:
            await engine.dispose()

    async def exercise():
        await admin(
            f"CREATE ROLE {old_role} LOGIN PASSWORD '{password}'",
            f"CREATE DATABASE {old_db} OWNER {old_role}",
        )
        old_url = offered.set(username=old_role, password=password, database=old_db)
        new_url = offered.set(username=new_role, password=password, database=new_db)
        engine = create_async_engine(old_url)
        try:
            async with engine.begin() as connection:
                await connection.execute(text(
                    "CREATE TABLE fixture_rows (id int PRIMARY KEY, note text NOT NULL)"))
                await connection.execute(text(
                    "INSERT INTO fixture_rows (id, note) VALUES (1, 'preserve me')"))
        finally:
            await engine.dispose()

        await admin(
            f"ALTER DATABASE {old_db} RENAME TO {new_db}",
            f"ALTER ROLE {old_role} RENAME TO {new_role}",
        )
        new_engine = create_async_engine(new_url)
        try:
            async with new_engine.connect() as connection:
                rows = (await connection.execute(text(
                    "SELECT id, note FROM fixture_rows ORDER BY id"))).mappings().all()
            assert [dict(row) for row in rows] == [{"id": 1, "note": "preserve me"}]
        finally:
            await new_engine.dispose()

        await admin(
            f"ALTER ROLE {new_role} RENAME TO {old_role}",
            f"ALTER DATABASE {new_db} RENAME TO {old_db}",
        )
        restored = create_async_engine(old_url)
        try:
            async with restored.connect() as connection:
                assert await connection.scalar(text("SELECT note FROM fixture_rows WHERE id = 1")) == "preserve me"
        finally:
            await restored.dispose()
        await admin(
            f"DROP DATABASE {old_db} WITH (FORCE)",
            f"DROP ROLE {old_role}",
        )

    asyncio.run(exercise())


def test_settings_overview_exposes_only_the_canonical_biflok_key():
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, patch

    from biflok import admin
    from biflok.config import Backend, Settings

    settings = Settings(api_key="fixture-settings-key", tools_enabled=True,
                        primary=Backend(url="http://model.fixture/v1", model="fixture"))
    state = SimpleNamespace(db=object(), settings=settings, secret_box=SimpleNamespace(available=True),
                            deployment_settings=settings, model_overrides=None)
    request = SimpleNamespace(app=SimpleNamespace(state=state))

    async def scenario():
        with (
            patch.object(admin, "public_home_assistant_sections", AsyncMock(return_value=({}, {}))),
            patch.object(admin.model_settings, "saved_stamp", AsyncMock(return_value=(None, None))),
            patch.object(admin.music, "public_music", AsyncMock(return_value={})),
            patch.object(admin.conversation_settings, "public", AsyncMock(return_value={})),
            patch.object(admin.standing_task_settings, "public", AsyncMock(return_value={})),
            patch.object(admin.locale_settings, "public", AsyncMock(return_value={})),
            patch.object(admin.desktop_settings, "public", AsyncMock(return_value={})),
            patch.object(admin.memory_v2_settings, "public", AsyncMock(return_value={})),
            patch.object(admin, "public_matrix_bot", AsyncMock(return_value={})),
            patch.object(admin, "public_notifications", AsyncMock(return_value={})),
            patch.object(admin, "public_curation", AsyncMock(return_value={})),
            patch.object(admin, "integration_version", return_value="0.3.0"),
            patch.object(admin, "bundle_root", return_value=ROOT / "ha-integration"),
            patch.object(admin.model_settings, "public", return_value={}),
            patch.object(admin, "secret_box", return_value=SimpleNamespace(available=True)),
        ):
            return await admin.settings_overview(request, {"username": "fixture-admin", "role": "admin"})

    view = asyncio.run(scenario())
    assert view["biflok"] == {"api_key": "fixture-settings-key", "tools_enabled": True}
    assert "retinue" not in view


def test_console_url_is_configurable_and_defaults_to_the_biflok_host():
    from biflok.conversation import SETUP_GUIDANCE, SETUP_GUIDANCE_TEMPLATE
    from biflok.config import Backend, Settings

    minimal = {
        "BIFLOK_API_KEY": "fixture-api-key",
        "BIFLOK_PRIMARY_URL": "http://primary.fixture/v1",
        "BIFLOK_PRIMARY_MODEL": "fixture-model",
    }
    with patch.dict(os.environ, minimal, clear=True):
        settings = Settings.from_env()
    assert settings.console_url == "https://biflok.example"
    assert settings.web_fetch_user_agent == "BiflokBot/1.0"
    with patch.dict(os.environ, {**minimal, "BIFLOK_CONSOLE_URL": "https://console.fixture"}, clear=True):
        custom = Settings.from_env()
    assert custom.console_url == "https://console.fixture"
    assert "https://biflok.example" in SETUP_GUIDANCE
    assert "https://console.fixture" in SETUP_GUIDANCE_TEMPLATE.format(console_url="https://console.fixture")
    compose = (ROOT / "deploy/docker-compose.yml").read_text(encoding="utf-8")
    assert compose.count("BIFLOK_CONSOLE_URL: ${BIFLOK_CONSOLE_URL:-https://biflok.example}") == 2
