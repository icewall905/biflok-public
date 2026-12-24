"""DB-03: the Desktop settings group, its console routes and the 0062 migration.

The settings model is exercised without a database; the routes run through the real app; the
migration is exercised against the disposable database inside a transaction that is rolled
back, so the schema every other test in this suite uses is exactly as it found it.
"""

import importlib.util
import os
from pathlib import Path
import unittest
from uuid import uuid4

from alembic.migration import MigrationContext
from alembic.operations import Operations
import httpx
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from biflok import auth, db, model_settings


def migrations_head() -> str:
    """The revision the migration graph ends on, by reading the versions directory.

    The database the suite uses is migrated to head by the runner, and head moves as later
    tickets add revisions, so a test that names one revision would fail the day another lands.
    """
    versions = Path(__file__).resolve().parents[1] / "migrations" / "versions"
    revisions: dict[str, str | None] = {}
    for path in versions.glob("*.py"):
        source = path.read_text(encoding="utf-8")
        revision = _literal(source, "revision")
        down = _literal(source, "down_revision")
        if revision is not None:
            revisions[revision] = down
    parents = {down for down in revisions.values() if down}
    heads = [revision for revision in revisions if revision not in parents]
    assert len(heads) == 1, f"expected one head, found {heads}"
    return heads[0]


def _literal(source: str, name: str) -> str | None:
    import ast

    for node in ast.parse(source).body:
        if isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == name for target in node.targets
        ):
            return node.value.value if isinstance(node.value, ast.Constant) else None
    return None
from biflok.api import create_app
from biflok.config import Backend, Settings
from biflok.desktop import settings as desktop_settings
from biflok.settings_store import SecretBox

SERVER = Path(__file__).resolve().parents[1]
ROUTE = "/admin/api/settings/desktop"
DESKTOP_COLUMNS = {
    "id": ("uuid", "NO", None),
    "token_id": ("bigint", "YES", None),
    "person_key": ("text", "YES", None),
    "started_at": ("timestamp with time zone", "NO", "now()"),
    "ended_at": ("timestamp with time zone", "YES", None),
    "client_version": ("text", "NO", "''::text"),
    "platform": ("text", "NO", "''::text"),
    "turns": ("integer", "NO", "0"),
    "actions": ("integer", "NO", "0"),
    "observations": ("integer", "NO", "0"),
    "declined": ("integer", "NO", "0"),
    "end_reason": ("text", "YES", None),
}
# When the app was last heard from (notifications only go to one that is connected).
HEAD_COLUMNS = {**DESKTOP_COLUMNS, "seen_at": ("timestamp with time zone", "YES", None)}
DEFAULTS = {
    "enabled": True,
    "max_steps": 25,
    "observe_min_seconds": 20,
    "confirm_tools": ["desktop.type_submit"],
    "allowed_server_tools": [],
    "allow_server_writes": False,
    "retain_turn_text": False,
    "remote_enabled": True,
}
SAVED = {
    "enabled": False,
    "max_steps": 40,
    "observe_min_seconds": 45,
    "confirm_tools": ["desktop.type_submit", "desktop.click"],
    "allowed_server_tools": ["web_search"],
    "allow_server_writes": True,
    "retain_turn_text": True,
    "remote_enabled": False,
}


def load_migration():
    """The 0062 revision module, loaded by path: ``migrations`` is not an importable package."""
    path = SERVER / "migrations" / "versions" / "0062_desktop_bee.py"
    spec = importlib.util.spec_from_file_location("desktop_bee_migration", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class DesktopSettingsModelTests(unittest.TestCase):
    """The keys, their defaults and the bounds 03 §3.1 names."""

    def test_the_defaults_are_the_ones_the_plan_names(self):
        self.assertEqual(desktop_settings.DesktopSettings().model_dump(), DEFAULTS)
        # On in development, off only when an owner turns it off.
        self.assertTrue(DEFAULTS["enabled"])
        self.assertFalse(DEFAULTS["retain_turn_text"])

    def test_a_value_outside_its_bounds_is_refused(self):
        for overrides in (
            {"max_steps": 0}, {"max_steps": 61}, {"max_steps": 1.5},
            {"observe_min_seconds": 9}, {"observe_min_seconds": 301},
            {"unknown": True}, {"confirm_tools": ["x" * 65]},
        ):
            with self.subTest(overrides=overrides), self.assertRaises(ValidationError):
                desktop_settings.DesktopSettings.model_validate({**DEFAULTS, **overrides})

    def test_each_number_accepts_the_edges_of_its_bounds(self):
        for steps, seconds in ((1, 10), (60, 300)):
            saved = desktop_settings.DesktopSettings.model_validate(
                {"max_steps": steps, "observe_min_seconds": seconds},
            )
            self.assertEqual((saved.max_steps, saved.observe_min_seconds), (steps, seconds))

    def test_a_stored_value_outside_its_bounds_is_clamped_not_fatal(self):
        saved = desktop_settings.from_value({
            "max_steps": 500, "observe_min_seconds": 1, "enabled": "yes", "retain_turn_text": 1,
            "confirm_tools": ["desktop.type_submit", "  ", 7, "desktop.click", "desktop.click"],
            "allowed_server_tools": "web_search", "extra": "dropped",
        })
        self.assertEqual(saved.max_steps, 60)
        self.assertEqual(saved.observe_min_seconds, 10)
        self.assertTrue(saved.enabled)  # not a switch, so the default stays, which is on
        self.assertFalse(saved.retain_turn_text)
        self.assertEqual(saved.confirm_tools, ["desktop.type_submit", "desktop.click"])
        self.assertEqual(saved.allowed_server_tools, [])  # not a list at all: the default
        self.assertEqual(set(saved.model_dump()), set(DEFAULTS))

    def test_a_stored_section_that_cannot_be_read_falls_back_to_the_defaults(self):
        for stored in (None, {}, {"max_steps": None}, "not-a-section"):
            self.assertEqual(desktop_settings.from_value(stored).model_dump(), DEFAULTS)
        # One unreadable key keeps only that key's default; the rest of the section survives.
        survived = desktop_settings.from_value({"max_steps": "big", "enabled": False})
        self.assertEqual(survived.model_dump(), {**DEFAULTS, "enabled": False})
        # Junk in the confirmation list must not quietly turn confirmations off.
        self.assertEqual(desktop_settings.from_value({"confirm_tools": [{}]}).confirm_tools,
                         DEFAULTS["confirm_tools"])
        # An owner's own empty list does stay empty: that is a deliberate choice.
        self.assertEqual(desktop_settings.from_value({"confirm_tools": []}).confirm_tools, [])

    def test_the_console_view_fills_the_defaults_and_carries_the_saved_stamp(self):
        view = desktop_settings.public_value(None)
        self.assertEqual({key: view[key] for key in DEFAULTS}, DEFAULTS)
        self.assertEqual((view["updated_at"], view["updated_by"]), (None, None))
        self.assertEqual(desktop_settings.public_value(SAVED, None, "desk-admin")["updated_by"],
                         "desk-admin")


@unittest.skipUnless(os.getenv("POSTGRES_DB") == "biflok_tool_test", "requires the disposable test database")
class DesktopSettingsRouteTests(unittest.IsolatedAsyncioTestCase):
    """``GET``/``PUT /admin/api/settings/desktop`` behind the admin console's own dependency."""

    async def asyncSetUp(self):
        self.app = create_app()
        self.engine = create_async_engine(db.database_url())
        self.addAsyncCleanup(self.engine.dispose)
        self.addAsyncCleanup(self.remove_rows)
        self.app.state.db = self.engine
        self.app.state.settings = Settings(
            api_key="service-key", primary=Backend(url="http://model.test/v1", model="fixture"),
        )
        # What the lifespan would install; the overview route reads these.
        self.app.state.secret_box = SecretBox(None)
        self.app.state.deployment_settings = self.app.state.settings
        self.app.state.model_overrides = model_settings.ModelSettings()
        self.app.state.model_settings_warning = ""
        self.user = {"username": f"desktop-admin-{uuid4().hex[:8]}", "role": "admin"}
        self.app.dependency_overrides[auth.session_user] = lambda: self.user
        self.api = await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="https://biflok.test",
        ))
        await self.remove_rows()

    async def remove_rows(self):
        async with self.engine.begin() as connection:
            await connection.execute(text("DELETE FROM settings WHERE key = 'desktop'"))
            await connection.execute(
                text("DELETE FROM settings_revisions WHERE author = :author"),
                {"author": self.user["username"]},
            )

    async def stored(self):
        async with self.engine.connect() as connection:
            return await connection.scalar(
                text("SELECT value FROM settings WHERE key = 'desktop'"),
            )

    async def test_the_console_reads_the_defaults_before_anything_is_saved(self):
        response = await self.api.get(ROUTE)
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual({key: body[key] for key in DEFAULTS}, DEFAULTS)
        self.assertIsNone(body["updated_at"])
        self.assertIsNone(body["updated_by"])
        self.assertIsNone(await self.stored())

    async def test_a_save_round_trips_and_is_stamped_with_its_author(self):
        saved = await self.api.put(ROUTE, json=SAVED)
        self.assertEqual(saved.status_code, 200, saved.text)
        body = saved.json()
        self.assertEqual({key: body[key] for key in DEFAULTS}, SAVED)
        self.assertEqual(body["updated_by"], self.user["username"])
        self.assertIsNotNone(body["updated_at"])

        again = await self.api.get(ROUTE)
        self.assertEqual({key: again.json()[key] for key in DEFAULTS}, SAVED)
        self.assertEqual(await self.stored(), SAVED)
        # The revision history the other settings groups write comes along for free.
        async with self.engine.connect() as connection:
            sections = [row[0] for row in await connection.execute(text(
                "SELECT section FROM settings_revisions WHERE author = :author ORDER BY id"),
                {"author": self.user["username"]})]
        self.assertEqual(sections, ["desktop"])

    async def test_the_settings_a_session_reads_are_the_saved_ones(self):
        await self.api.put(ROUTE, json=SAVED)
        self.assertEqual((await desktop_settings.read(self.engine)).model_dump(), SAVED)

    async def test_the_overview_carries_the_group_like_the_other_sections(self):
        await self.api.put(ROUTE, json=SAVED)
        overview = (await self.api.get("/admin/api/settings")).json()
        self.assertEqual({key: overview["desktop"][key] for key in DEFAULTS}, SAVED)
        self.assertEqual(overview["desktop"]["updated_by"], self.user["username"])
        self.assertIsNotNone(overview["desktop"]["updated_at"])

    async def test_a_value_outside_its_bounds_is_refused_and_nothing_is_stored(self):
        await self.api.put(ROUTE, json=SAVED)
        for overrides in ({"max_steps": 61}, {"max_steps": 0}, {"observe_min_seconds": 9},
                          {"observe_min_seconds": 301}, {"unknown": True}):
            with self.subTest(overrides=overrides):
                refused = await self.api.put(ROUTE, json={**SAVED, **overrides})
                self.assertEqual(refused.status_code, 422, refused.text)
        self.assertEqual(await self.stored(), SAVED)

    async def test_a_body_that_leaves_keys_out_saves_their_defaults(self):
        # The console posts the whole section; a short body is a full replacement, the way
        # the memory v2 and standing task limit sections already are.
        saved = await self.api.put(ROUTE, json={"max_steps": 10})
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertEqual(await self.stored(), {**DEFAULTS, "max_steps": 10})

    async def test_a_non_admin_cannot_read_or_save_the_group(self):
        self.user = {"username": self.user["username"], "role": "viewer"}
        self.assertEqual((await self.api.get(ROUTE)).status_code, 403)
        self.assertEqual((await self.api.put(ROUTE, json=SAVED)).status_code, 403)
        self.assertIsNone(await self.stored())

    async def test_the_routes_need_a_session(self):
        self.app.dependency_overrides.pop(auth.session_user)
        try:
            self.assertEqual((await self.api.get(ROUTE)).status_code, 401)
            self.assertEqual((await self.api.put(ROUTE, json=SAVED)).status_code, 401)
        finally:
            self.app.dependency_overrides[auth.session_user] = lambda: self.user


@unittest.skipUnless(os.getenv("POSTGRES_DB") == "biflok_tool_test", "requires the disposable test database")
class DesktopSettingsMigrationTests(unittest.IsolatedAsyncioTestCase):
    """0062 up and down against the disposable database, inside a transaction rolled back."""

    async def asyncSetUp(self):
        self.engine = create_async_engine(db.database_url())
        self.addAsyncCleanup(self.engine.dispose)
        self.migration = load_migration()

    def migrate(self, direction: str):
        """One direction of the revision, run the way alembic runs it on a sync connection."""
        def apply(connection):
            with Operations.context(MigrationContext.configure(connection)):
                getattr(self.migration, direction)()
        return apply

    async def columns(self, connection, table: str):
        rows = await connection.execute(text("""
            SELECT column_name, data_type, is_nullable, column_default
            FROM information_schema.columns
            WHERE table_schema = 'public' AND table_name = :table
        """), {"table": table})
        return {row[0]: (row[1], row[2], row[3]) for row in rows}

    async def test_the_revision_is_the_one_the_plan_names(self):
        self.assertEqual(self.migration.revision, "0062_desktop_bee")
        self.assertEqual(self.migration.down_revision, "0061_usage_stats")

    async def test_the_migration_upgrades_and_downgrades_cleanly(self):
        async with self.engine.connect() as connection:
            transaction = await connection.begin()
            try:
                # Down: the table and the column are gone, and a second downgrade is quiet.
                await connection.run_sync(self.migrate("downgrade"))
                await connection.run_sync(self.migrate("downgrade"))
                self.assertIsNone(await connection.scalar(
                    text("SELECT to_regclass('public.desktop_sessions')")))
                self.assertNotIn("can_desktop", await self.columns(connection, "api_tokens"))

                # Up: exactly the table 03 §3.1 describes, and the token flag beside it.
                await connection.run_sync(self.migrate("upgrade"))
                self.assertEqual(await self.columns(connection, "desktop_sessions"),
                                 DESKTOP_COLUMNS)
                self.assertEqual((await self.columns(connection, "api_tokens"))["can_desktop"],
                                 ("boolean", "NO", "false"))
                indexes = {row[0] for row in await connection.execute(text(
                    "SELECT indexname FROM pg_indexes WHERE tablename = 'desktop_sessions'"))}
                self.assertEqual(indexes, {
                    "desktop_sessions_pkey", "desktop_sessions_started_idx",
                    "desktop_sessions_token_idx",
                })
                constraints = {row[0]: row[1] for row in await connection.execute(text("""
                    SELECT conname, pg_get_constraintdef(oid) FROM pg_constraint
                    WHERE conrelid = 'desktop_sessions'::regclass
                """))}
                self.assertEqual(constraints["desktop_sessions_token_fkey"],
                                 "FOREIGN KEY (token_id) REFERENCES api_tokens(id) "
                                 "ON DELETE SET NULL")
            finally:
                await transaction.rollback()

    async def test_the_schema_the_rest_of_the_suite_uses_is_at_head(self):
        async with self.engine.connect() as connection:
            version = await connection.scalar(text("SELECT version_num FROM alembic_version"))
            # The head moves as later migrations land, so the assertion follows the graph
            # rather than naming one revision; 0062 must still be an ancestor of it.
            self.assertEqual(version, migrations_head())
            self.assertEqual(await self.columns(connection, "desktop_sessions"),
                             HEAD_COLUMNS)

    async def test_a_session_row_needs_only_its_id_and_has_no_content_column(self):
        session_id = uuid4()
        async with self.engine.begin() as connection:
            await connection.execute(text(
                "INSERT INTO desktop_sessions (id, person_key) VALUES (:id, 'desktop-fixture')"),
                {"id": session_id})
        try:
            async with self.engine.connect() as connection:
                row = (await connection.execute(text(
                    "SELECT * FROM desktop_sessions WHERE id = :id"), {"id": session_id},
                )).mappings().one()
            # Nothing that was on screen has a column to live in.
            self.assertEqual(set(row), set(HEAD_COLUMNS))
            self.assertEqual((row["turns"], row["actions"], row["observations"],
                              row["declined"]), (0, 0, 0, 0))
            self.assertIsNotNone(row["started_at"])
            self.assertIsNone(row["ended_at"])
        finally:
            async with self.engine.begin() as connection:
                await connection.execute(text("DELETE FROM desktop_sessions WHERE id = :id"),
                                         {"id": session_id})
