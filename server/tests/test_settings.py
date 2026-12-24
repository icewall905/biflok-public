"""Admin settings storage, secret handling and the integration bundle."""

from datetime import datetime, timezone
from io import BytesIO
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import uuid4
from zipfile import ZIP_DEFLATED, ZipFile

import httpx
from cryptography.fernet import Fernet
from pydantic import SecretStr, ValidationError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from biflok import admin, auth, conversation_settings, memory_v2_settings, model_settings
from biflok.api import create_app
from biflok.config import Backend, Settings
from biflok.db import database_url
from biflok.integration_bundle import (
    BundleUnavailable,
    build_integration_zip,
    bundle_filename,
    bundle_root,
    integration_version,
)
from biflok.settings_store import (
    HomeAssistantSettings,
    HomeControlSettings,
    SecretBox,
    SecretStorageUnavailable,
    public_home_assistant,
    public_home_assistant_sections,
    public_home_assistant_value,
    public_home_control_value,
    read_home_assistant,
    recent_settings_revisions,
    save_home_assistant,
    save_home_control,
    test_home_assistant as probe_home_assistant,
)

ROOT = Path(__file__).resolve().parents[2]
INTEGRATION = ROOT / "ha-integration"
PUBLIC_FIELDS = {"url", "has_token", "verify_tls", "updated_at", "updated_by"}


def key() -> str:
    return Fernet.generate_key().decode()


class SecretBoxTests(unittest.TestCase):
    def test_a_generated_key_round_trips(self):
        box = SecretBox(key())
        self.assertTrue(box.available)
        token = box.encrypt("shared-secret")
        self.assertNotEqual(token, "shared-secret")
        self.assertNotIn("shared-secret", token)
        self.assertEqual(box.decrypt(token), "shared-secret")

    def test_the_same_secret_encrypts_differently_each_time(self):
        box = SecretBox(key())
        first, second = box.encrypt("shared-secret"), box.encrypt("shared-secret")
        self.assertNotEqual(first, second)
        self.assertEqual(box.decrypt(first), "shared-secret")
        self.assertEqual(box.decrypt(second), "shared-secret")

    def test_a_missing_blank_or_broken_key_is_unavailable(self):
        for candidate in (None, "", "   ", "not-a-fernet-key"):
            box = SecretBox(candidate)
            self.assertFalse(box.available)
            with self.assertRaises(SecretStorageUnavailable) as raised:
                box.encrypt("shared-secret")
            self.assertNotIn("shared-secret", str(raised.exception))
            with self.assertRaises(SecretStorageUnavailable):
                box.decrypt("whatever")

    def test_a_token_from_another_key_is_refused_without_the_token(self):
        token = SecretBox(key()).encrypt("shared-secret")
        box = SecretBox(key())
        with self.assertRaises(SecretStorageUnavailable) as raised:
            box.decrypt(token)
        self.assertNotIn("shared-secret", str(raised.exception))
        self.assertNotIn(token, str(raised.exception))


class HomeAssistantSettingsTests(unittest.TestCase):
    def test_a_base_url_keeps_its_port_and_loses_its_trailing_slash(self):
        for raw, expected in (
            ("https://ha.example:8123/", "https://ha.example:8123"),
            ("http://192.168.1.10:8123", "http://192.168.1.10:8123"),
            (" https://ha.example/ ", "https://ha.example"),
            ("https://ha.example/sub/", "https://ha.example/sub"),
        ):
            self.assertEqual(HomeAssistantSettings(url=raw).url, expected)

    def test_a_blank_url_is_unset_and_tls_is_verified_by_default(self):
        for raw in (None, "", "   "):
            self.assertIsNone(HomeAssistantSettings(url=raw).url)
        settings = HomeAssistantSettings()
        self.assertTrue(settings.verify_tls)
        self.assertIsNone(settings.token)

    def test_a_url_that_cannot_be_a_base_is_refused(self):
        for raw in (
            "ftp://ha.example",
            "ha.example:8123",
            "https://",
            "https:///api",
            "https://admin:secret@ha.example",
            "https://ha.example/?token=1",
            "https://ha.example/#fragment",
            "https://ha.example:port",
            "https://ha.example/bad path",
            "https://" + "x" * 2048,
        ):
            with self.assertRaises(ValidationError, msg=raw):
                HomeAssistantSettings(url=raw)

    def test_a_token_is_secret_and_bounded(self):
        settings = HomeAssistantSettings(url="https://ha.example", token="shared-secret")
        self.assertIsInstance(settings.token, SecretStr)
        self.assertEqual(settings.token.get_secret_value(), "shared-secret")
        self.assertNotIn("shared-secret", repr(settings))
        self.assertNotIn("shared-secret", settings.model_dump_json())
        with self.assertRaises(ValidationError):
            HomeAssistantSettings(token="x" * 4097)

    def test_an_empty_token_is_unset(self):
        self.assertIsNone(HomeAssistantSettings(token="").token)
        self.assertIsNone(HomeAssistantSettings(token="   ").token)


class PublicMaskingTests(unittest.TestCase):
    def test_the_public_view_reports_only_that_a_token_is_stored(self):
        encrypted = SecretBox(key()).encrypt("shared-secret")
        stored = {"url": "https://ha.example:8123", "verify_tls": False, "token": encrypted}
        public = public_home_assistant_value(stored, datetime(2026, 1, 1, tzinfo=timezone.utc), "admin")
        self.assertEqual(set(public), PUBLIC_FIELDS)
        self.assertEqual(public["url"], "https://ha.example:8123")
        self.assertEqual((public["has_token"], public["verify_tls"]), (True, False))
        self.assertEqual((public["updated_at"], public["updated_by"]), ("2026-01-01T00:00:00+00:00", "admin"))
        rendered = json.dumps(public)
        self.assertNotIn("shared-secret", rendered)
        self.assertNotIn(encrypted, rendered)

    def test_an_unset_section_reports_defaults(self):
        self.assertEqual(public_home_assistant_value(None), {
            "url": None,
            "has_token": False,
            "verify_tls": True,
            "updated_at": None,
            "updated_by": None,
        })


class SaveValidationTests(unittest.IsolatedAsyncioTestCase):
    async def test_an_invalid_url_is_refused_before_the_database(self):
        box = SecretBox(key())
        for url in ("ftp://ha.example", "https://admin:secret@ha.example", "https://"):
            with self.assertRaises(ValueError, msg=url):
                await save_home_assistant(
                    None, "admin", url=url, token=None, clear_token=False, verify_tls=True, box=box,
                )

    async def test_an_oversized_token_is_refused(self):
        box = SecretBox(key())
        with self.assertRaises(ValueError):
            await save_home_assistant(
                None, "admin", url="https://ha.example", token="x" * 4097,
                clear_token=False, verify_tls=True, box=box,
            )

    async def test_a_token_without_a_usable_key_is_refused(self):
        with self.assertRaises(SecretStorageUnavailable) as raised:
            await save_home_assistant(
                None, "admin", url="https://ha.example", token="shared-secret",
                clear_token=False, verify_tls=True, box=SecretBox(None),
            )
        self.assertEqual(str(raised.exception), "Set BIFLOK_SECRET_KEY before storing a token.")
        self.assertNotIn("shared-secret", str(raised.exception))


class HomeAssistantProbeTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_healthy_instance_reports_its_version_and_entities(self):
        def answer(request: httpx.Request) -> httpx.Response:
            self.assertEqual(request.headers["authorization"], "Bearer shared-secret")
            if request.url.path == "/api/config":
                return httpx.Response(200, json={"version": "2026.8.2", "location_name": "Fixture Home"})
            return httpx.Response(200, json=[{"entity_id": "light.kitchen"}, {"entity_id": "media_player.lounge"}])

        result = await probe_home_assistant(
            "https://ha.example:8123", "shared-secret", True, transport=httpx.MockTransport(answer),
        )
        self.assertEqual(result, {
            "ok": True,
            "message": "Connected to Home Assistant 2026.8.2.",
            "version": "2026.8.2",
            "location_name": "Fixture Home",
            "entity_count": 2,
        })

    async def test_a_rejected_token_is_reported_without_the_token(self):
        def answer(request: httpx.Request) -> httpx.Response:
            self.assertEqual(request.headers["authorization"], "Bearer shared-secret")
            return httpx.Response(401)

        result = await probe_home_assistant(
            "https://ha.example:8123", "shared-secret", True, transport=httpx.MockTransport(answer),
        )
        self.assertFalse(result["ok"])
        self.assertEqual(result["message"], "Home Assistant rejected the token.")
        self.assertIsNone(result["version"])
        self.assertIsNone(result["entity_count"])
        self.assertNotIn("shared-secret", json.dumps(result))

    async def test_an_unreachable_instance_is_reported_without_leaking(self):
        def answer(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("fixture refusal", request=request)

        result = await probe_home_assistant(
            "https://ha.example:8123", "shared-secret", True, transport=httpx.MockTransport(answer),
        )
        self.assertFalse(result["ok"])
        self.assertEqual(result["message"], "Could not reach Home Assistant.")
        self.assertNotIn("shared-secret", json.dumps(result))
        self.assertNotIn("fixture refusal", result["message"])

    async def test_a_timeout_is_reported(self):
        def answer(request: httpx.Request) -> httpx.Response:
            raise httpx.ReadTimeout("fixture timeout", request=request)

        result = await probe_home_assistant(
            "http://ha.example:8123", "shared-secret", False, transport=httpx.MockTransport(answer),
        )
        self.assertFalse(result["ok"])
        self.assertEqual(result["message"], "Home Assistant did not answer in time.")

    async def test_an_unexpected_answer_is_reported(self):
        def answer(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"detail": "not a list"})

        result = await probe_home_assistant(
            "https://ha.example:8123", "shared-secret", True, transport=httpx.MockTransport(answer),
        )
        self.assertFalse(result["ok"])
        self.assertEqual(result["message"], "Home Assistant answered with something unreadable.")

    async def test_a_missing_token_reports_reachability_without_claiming_success(self):
        asked: list[str] = []

        def answer(request: httpx.Request) -> httpx.Response:
            asked.append(request.url.path)
            self.assertNotIn("authorization", request.headers)
            return httpx.Response(200, json={"version": "2026.8.2"})

        result = await probe_home_assistant(
            "https://ha.example:8123", None, True, transport=httpx.MockTransport(answer),
        )
        self.assertFalse(result["ok"])
        self.assertEqual(result["message"], "Reached Home Assistant 2026.8.2, but no access token is stored.")
        self.assertEqual(result["version"], "2026.8.2")
        self.assertIsNone(result["entity_count"])
        self.assertIsNone(result["location_name"])
        self.assertEqual(asked, ["/api/config"])


class ModelCatalogProbeTests(unittest.IsolatedAsyncioTestCase):
    async def test_probe_uses_configured_catalog_without_exposing_credentials_or_running_completion(self):
        from fastapi import FastAPI
        from biflok import auth
        from biflok.admin import router
        from biflok.config import Backend, Settings

        app = FastAPI()
        app.include_router(router)
        app.dependency_overrides[auth.require_admin] = lambda: {"username": "fixture"}
        app.state.settings = Settings(api_key="fixture", primary=Backend(
            url="https://model.fixture/v1", model="fixture-model", api_key="fixture-secret",
        ))

        def upstream(request):
            self.assertEqual((request.method, request.url.path), ("GET", "/v1/models"))
            self.assertEqual(request.headers["Authorization"], "Bearer fixture-secret")
            return httpx.Response(200, json={"data": [{"id": "fixture-model"}]})

        async with (
            httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as backend_client,
            httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://fixture.test") as api,
        ):
            app.state.client = backend_client
            response = await api.post("/admin/api/settings/models/primary/probe")
            self.assertTrue(response.json()["ok"])
            self.assertNotIn("fixture-secret", response.text)
            self.assertEqual((await api.post("/admin/api/settings/models/fallback/probe")).status_code, 404)
            app.state.settings.primary.model = "not-listed"
            self.assertFalse((await api.post("/admin/api/settings/models/primary/probe")).json()["ok"])


class IntegrationBundleTests(unittest.TestCase):
    def test_the_checked_out_integration_builds_a_versioned_archive(self):
        archive, version = build_integration_zip(INTEGRATION)
        self.assertEqual(version, integration_version(INTEGRATION))
        self.assertEqual(bundle_filename(version), f"biflok-home-assistant-{version}.zip")
        with ZipFile(BytesIO(archive)) as bundle:
            names = set(bundle.namelist())
            manifest = json.loads(bundle.read("custom_components/biflok/manifest.json"))
        self.assertEqual(manifest["domain"], "biflok")
        self.assertEqual(manifest["version"], version)
        self.assertIn("custom_components/biflok/__init__.py", names)
        self.assertIn("README.md", names)

    def test_every_component_file_is_included_and_caches_are_not(self):
        archive, _ = build_integration_zip(INTEGRATION)
        with ZipFile(BytesIO(archive)) as bundle:
            names = set(bundle.namelist())
            self.assertEqual({entry.date_time for entry in bundle.infolist()}, {(2026, 1, 1, 0, 0, 0)})
            self.assertEqual({entry.compress_type for entry in bundle.infolist()}, {ZIP_DEFLATED})
        component = INTEGRATION / "custom_components" / "biflok"
        expected = {
            f"custom_components/biflok/{path.relative_to(component).as_posix()}"
            for path in component.rglob("*")
            if path.is_file() and "__pycache__" not in path.parts
        }
        self.assertEqual(names - {"README.md"}, expected)
        scripts = {name for name in expected if name.endswith(".py")}
        self.assertTrue(scripts)
        self.assertLessEqual(scripts, names)
        self.assertFalse([name for name in names if "__pycache__" in name or name.endswith(".pyc")])

    def test_the_archive_is_identical_across_builds(self):
        first, version = build_integration_zip(INTEGRATION)
        second, second_version = build_integration_zip(INTEGRATION)
        self.assertEqual(first, second)
        self.assertEqual(version, second_version)

    def test_caches_hidden_files_and_a_missing_readme_are_handled(self):
        with TemporaryDirectory() as place:
            root = Path(place)
            component = root / "custom_components" / "biflok"
            component.mkdir(parents=True)
            (component / "manifest.json").write_text(
                json.dumps({"domain": "biflok", "version": "9.9.9"}), encoding="utf-8",
            )
            (component / "sensor.py").write_text("FIXTURE = 1\n", encoding="utf-8")
            (component / ".hidden.py").write_text("FIXTURE = 2\n", encoding="utf-8")
            (component / "translations").mkdir()
            (component / "translations" / "en.json").write_text("{}", encoding="utf-8")
            (component / "__pycache__").mkdir()
            (component / "__pycache__" / "sensor.pyc").write_bytes(b"fixture")
            archive, version = build_integration_zip(root)
        self.assertEqual(version, "9.9.9")
        with ZipFile(BytesIO(archive)) as bundle:
            self.assertEqual(sorted(bundle.namelist()), [
                "custom_components/biflok/manifest.json",
                "custom_components/biflok/sensor.py",
                "custom_components/biflok/translations/en.json",
            ])

    def test_the_bundle_root_follows_the_environment(self):
        with patch.dict(os.environ, {"BIFLOK_HA_ROOT": str(INTEGRATION)}):
            self.assertEqual(bundle_root(), INTEGRATION)
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(bundle_root(), Path("/app/ha-integration"))

    def test_a_missing_manifest_is_reported(self):
        with TemporaryDirectory() as place:
            with self.assertRaises(BundleUnavailable):
                build_integration_zip(Path(place))

    def test_a_foreign_domain_is_refused(self):
        with TemporaryDirectory() as place:
            component = Path(place) / "custom_components" / "biflok"
            component.mkdir(parents=True)
            (component / "manifest.json").write_text(
                json.dumps({"domain": "someone_else", "version": "1.0.0"}), encoding="utf-8",
            )
            with self.assertRaises(BundleUnavailable):
                build_integration_zip(Path(place))

    def test_an_unusable_version_falls_back_to_a_safe_filename(self):
        with TemporaryDirectory() as place:
            component = Path(place) / "custom_components" / "biflok"
            component.mkdir(parents=True)
            (component / "manifest.json").write_text(
                json.dumps({"domain": "biflok", "version": '1.0"x'}), encoding="utf-8",
            )
            archive, version = build_integration_zip(Path(place))
        self.assertEqual(version, "0.0.0")
        self.assertEqual(bundle_filename(version), "biflok-home-assistant-0.0.0.zip")
        self.assertTrue(archive)


class HomeControlViewTests(unittest.TestCase):
    def test_the_device_control_view_says_when_and_by_whom_it_was_saved(self):
        saved_at = datetime(2026, 12, 10, 9, 30, tzinfo=timezone.utc)
        view = public_home_control_value(
            HomeControlSettings(enabled=True, mode="all"), saved_at, "hugo",
        )
        self.assertEqual((view["updated_at"], view["updated_by"]), (saved_at.isoformat(), "hugo"))
        self.assertEqual(view["connection_revision"], saved_at.isoformat())
        self.assertEqual((view["enabled"], view["mode"]), (True, "all"))

    def test_an_unsaved_device_control_view_stamps_nothing(self):
        view = public_home_control_value(HomeControlSettings())
        self.assertEqual((view["updated_at"], view["updated_by"], view["connection_revision"]),
                         (None, None, None))


@unittest.skipUnless(os.getenv("POSTGRES_DB") == "biflok_tool_test", "requires the disposable test database")
class SettingsStoreDatabaseTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.author = f"settings-fixture-{uuid4()}"
        self.engine = create_async_engine(database_url())
        self.box = SecretBox(key())
        self.addAsyncCleanup(self.engine.dispose)
        self.addAsyncCleanup(self.remove_rows)
        await self.clear_section()

    async def clear_section(self):
        async with self.engine.begin() as connection:
            await connection.execute(text("DELETE FROM settings WHERE key = 'home_assistant'"))

    async def remove_rows(self):
        await self.clear_section()
        async with self.engine.begin() as connection:
            await connection.execute(
                text("DELETE FROM settings_revisions WHERE author LIKE :prefix"), {"prefix": f"{self.author}%"},
            )

    async def test_a_saved_token_is_encrypted_at_rest_and_never_public(self):
        saved = await save_home_assistant(
            self.engine, self.author, url="https://ha.example:8123/", token="shared-secret",
            verify_tls=False, box=self.box,
        )
        self.assertEqual(saved["url"], "https://ha.example:8123")
        self.assertEqual((saved["has_token"], saved["verify_tls"]), (True, False))
        self.assertEqual(saved["updated_by"], self.author)
        self.assertNotIn("shared-secret", json.dumps(saved))
        self.assertNotIn("shared-secret", json.dumps(await public_home_assistant(self.engine)))
        async with self.engine.connect() as connection:
            stored = await connection.scalar(
                text("SELECT value::text FROM settings WHERE key = 'home_assistant'"),
            )
        self.assertNotIn("shared-secret", stored)
        self.assertTrue(json.loads(stored)["token"])
        settings = await read_home_assistant(self.engine, self.box)
        self.assertEqual(settings.token.get_secret_value(), "shared-secret")
        self.assertFalse(settings.verify_tls)

    async def test_a_token_is_kept_replaced_and_cleared(self):
        await save_home_assistant(
            self.engine, self.author, url="https://ha.example", token="shared-secret", box=self.box,
        )
        kept = await save_home_assistant(self.engine, self.author, url="https://ha.example:8123", box=self.box)
        self.assertTrue(kept["has_token"])
        self.assertEqual((await read_home_assistant(self.engine, self.box)).url, "https://ha.example:8123")
        replaced = await save_home_assistant(
            self.engine, self.author, url="https://ha.example", token="another-secret", box=self.box,
        )
        self.assertTrue(replaced["has_token"])
        settings = await read_home_assistant(self.engine, self.box)
        self.assertEqual(settings.token.get_secret_value(), "another-secret")
        cleared = await save_home_assistant(
            self.engine, self.author, url="https://ha.example", clear_token=True, box=self.box,
        )
        self.assertFalse(cleared["has_token"])
        self.assertIsNone((await read_home_assistant(self.engine, self.box)).token)

    async def test_saves_append_snapshots_and_revisions_carry_no_snapshot(self):
        await save_home_assistant(
            self.engine, self.author, url="https://ha.example", token="shared-secret", box=self.box,
        )
        await save_home_assistant(self.engine, self.author, url="https://ha.example", clear_token=True, box=self.box)
        revisions = await recent_settings_revisions(self.engine, limit=20)
        mine = [revision for revision in revisions if revision["author"] == self.author]
        self.assertEqual(len(mine), 2)
        self.assertEqual(set(mine[0]), {"id", "created_at", "author", "section"})
        self.assertEqual({revision["section"] for revision in mine}, {"home_assistant"})
        self.assertGreater(mine[0]["id"], mine[1]["id"])
        self.assertIsInstance(mine[0]["created_at"], str)
        self.assertNotIn("shared-secret", json.dumps(revisions))

    async def test_an_unset_section_reads_as_defaults(self):
        self.assertEqual(await public_home_assistant(self.engine), {
            "url": None,
            "has_token": False,
            "verify_tls": True,
            "updated_at": None,
            "updated_by": None,
        })
        unset = await read_home_assistant(self.engine, self.box)
        self.assertIsNone(unset.url)
        self.assertIsNone(unset.token)
        self.assertTrue(unset.verify_tls)


@unittest.skipUnless(os.getenv("POSTGRES_DB") == "biflok_tool_test", "requires the disposable test database")
class SettingsOverviewStampTests(unittest.IsolatedAsyncioTestCase):
    """Every console SaveBar shows "Last saved", so the overview stamps each section it can save."""

    async def asyncSetUp(self):
        self.author = f"settings-stamp-{uuid4()}"
        self.engine = create_async_engine(database_url())
        self.box = SecretBox(key())
        self.addAsyncCleanup(self.engine.dispose)
        self.addAsyncCleanup(self.clear)
        await self.clear()

    async def clear(self):
        async with self.engine.begin() as connection:
            await connection.execute(text("DELETE FROM settings WHERE key = ANY(CAST(:keys AS text[]))"), {
                "keys": ["home_assistant", "conversation", "memory_v2", "model_endpoints"],
            })
            await connection.execute(
                text("DELETE FROM settings_revisions WHERE author = :author"), {"author": self.author},
            )

    async def overview(self) -> dict:
        deployment = Settings(
            api_key="settings-stamp", primary=Backend(url="http://model.test/v1", model="fixture"),
        )
        state = SimpleNamespace(
            db=self.engine, settings=deployment, deployment_settings=deployment,
            model_overrides=model_settings.ModelSettings(), secret_box=self.box, model_settings_warning="",
        )
        return await admin.settings_overview(
            SimpleNamespace(app=SimpleNamespace(state=state)),
            {"username": self.author, "role": "admin"},
        )

    async def test_every_section_the_console_saves_says_when_and_by_whom(self):
        await conversation_settings.save(
            self.engine, self.author, conversation_settings.ConversationUpdate(history_turns=8), self.box,
        )
        await memory_v2_settings.save(self.engine, self.author, memory_v2_settings.MemoryV2Settings(enabled=True))
        await model_settings.save(self.engine, self.author, model_settings.ModelSettings())
        await save_home_assistant(self.engine, self.author, url="https://ha.example", token="shared-secret", box=self.box)
        _, control = await public_home_assistant_sections(self.engine)
        await save_home_control(
            self.engine, self.author, HomeControlSettings(enabled=True, mode="all"),
            control["connection_revision"], self.box,
        )

        view = await self.overview()
        for section in ("conversation", "memory_v2", "home_assistant_control", "models"):
            self.assertEqual(view[section]["updated_by"], self.author, section)
            self.assertIsInstance(view[section]["updated_at"], str, section)
        self.assertNotIn("shared-secret", json.dumps(view))


class DeploymentAboutTests(unittest.IsolatedAsyncioTestCase):
    def settings(self) -> Settings:
        return Settings(
            api_key="about-fixture", secret_key=Fernet.generate_key().decode(),
            agent_token="agent-token-that-must-not-be-returned",
            primary=Backend(url="http://model.test/v1", model="fixture"),
            timezone="Europe/Copenhagen", fast_path_mode="shadow", conversation_routing=True,
            routing_shadow=True, tool_rounds=6, trace_retention_days=14, trace_retain_messages=True,
            secure_cookie=False,
            mcp_servers={
                "home": {"transport": "streamable-http", "url": "https://mcp.test/home",
                         "read_tools": ["state"]},
                "calendar": {"transport": "sse", "url": "https://mcp.test/calendar",
                             "read_tools": ["events"]},
            },
        )

    def about(self) -> dict:
        with patch.dict(os.environ, {"BIFLOK_RELEASE": "1.4.2", "BIFLOK_CURATOR_URL": "http://curator.test/v1"}):
            return admin.deployment_about(self.settings())

    def test_about_names_the_release_the_switch_modes_and_the_environment_servers(self):
        about = self.about()
        self.assertEqual(about["release"], "1.4.2")
        self.assertEqual(about["timezone"], "Europe/Copenhagen")
        self.assertEqual(about["fast_path_mode"], "shadow")
        self.assertTrue(about["conversation_routing"])
        self.assertTrue(about["routing_shadow"])
        self.assertEqual(about["tool_rounds"], 6)
        self.assertEqual(about["trace_retention_days"], 14)
        self.assertTrue(about["trace_retain_messages"])
        self.assertFalse(about["secure_cookie"])
        self.assertEqual(about["mcp_servers"], ["calendar", "home"])

    def test_about_says_which_secrets_are_set_and_never_what_they_are(self):
        settings, about = self.settings(), self.about()
        self.assertEqual((about["has_agent_token"], about["has_curator_url"], about["has_secret_key"]),
                         (True, True, True))
        printed = json.dumps(about)
        for secret in (settings.agent_token.get_secret_value(),
                       settings.secret_key.get_secret_value(), settings.api_key.get_secret_value()):
            self.assertNotIn(secret, printed)
        with patch.dict(os.environ, {"BIFLOK_CURATOR_URL": ""}):
            self.assertFalse(admin.deployment_about(settings)["has_curator_url"])
        self.assertFalse(admin.deployment_about(Settings(
            api_key="about-fixture", primary=Backend(url="http://model.test/v1", model="fixture"),
        ))["has_agent_token"])

    async def test_about_is_readable_by_an_administrator_and_refused_to_anybody_else(self):
        app = create_app()
        app.state.settings = self.settings()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                     base_url="http://console.test") as api:
            app.dependency_overrides[auth.session_user] = lambda: {"username": "viewer", "role": "viewer"}
            refused = await api.get("/admin/api/settings/about")
            self.assertEqual(refused.status_code, 403)
            app.dependency_overrides[auth.session_user] = lambda: {"username": "admin", "role": "admin"}
            answer = await api.get("/admin/api/settings/about")
        self.assertEqual(answer.status_code, 200)
        self.assertEqual(answer.json()["tool_rounds"], 6)
        self.assertNotIn("agent-token-that-must-not-be-returned", answer.text)
