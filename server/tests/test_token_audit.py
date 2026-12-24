"""Token write audit: redaction, bounded rows, and the 0048 schema on disposable PostgreSQL."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import unittest
from uuid import uuid4

from sqlalchemy import text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from biflok import api_tokens

from migration_head import migration_head

SERVER = Path(__file__).resolve().parents[1]
OFFERED = "BIFLOK_FRESH_INSTALL_URL"
DATABASE_NAME = re.compile(r"bf_t43_token_audit_[0-9a-f]{12}")
SECRET_TOKEN = "rtn_syntheticSecretValue1234567890abcdef"
HEADER_SECRET = "Bearer synthetic-header-secret-abcdefghijklmnop"
PASSWORD_SECRET = "super-secret-password-123"
QUERY_SECRET = "query-token-synthetic-12345"


def json_value(value):
    return json.loads(value) if isinstance(value, str) else value


class RedactionTests(unittest.TestCase):
    def test_audit_args_redact_nested_secrets_and_keep_plain_fields(self):
        args = {
            "slug": "watch-fixture",
            "limit": 5,
            "authorization": HEADER_SECRET,
            "nested": {
                "password": PASSWORD_SECRET,
                "items": [{"secret_ref": "synthetic-secret-ref", "title": "Keep me"}],
            },
            "url": f"https://example.test/hook?token={QUERY_SECRET}",
            "note": f"token {SECRET_TOKEN} and {HEADER_SECRET}",
        }
        cleaned = api_tokens.redact_audit_args(args)
        self.assertEqual(cleaned["slug"], "watch-fixture")
        self.assertEqual(cleaned["limit"], 5)
        self.assertEqual(cleaned["authorization"], "[redacted]")
        self.assertEqual(cleaned["nested"]["password"], "[redacted]")
        self.assertEqual(cleaned["nested"]["items"][0]["secret_ref"], "[redacted]")
        self.assertEqual(cleaned["nested"]["items"][0]["title"], "Keep me")
        encoded = json.dumps(cleaned)
        for secret in (SECRET_TOKEN, HEADER_SECRET, PASSWORD_SECRET, QUERY_SECRET, "synthetic-secret-ref"):
            self.assertNotIn(secret, encoded)

    def test_audit_args_and_result_are_bounded(self):
        cleaned = api_tokens.redact_audit_args({
            "payload": "x" * 20000,
            "token": SECRET_TOKEN,
            "items": [{"index": index, "text": "y" * 100} for index in range(100)],
        })
        self.assertTrue(cleaned["truncated"])
        self.assertGreater(cleaned["bytes"], api_tokens.MAX_AUDIT_ARGS_BYTES)
        self.assertLessEqual(len(json.dumps(cleaned).encode("utf-8")),
                             api_tokens.MAX_AUDIT_ARGS_BYTES)
        encoded = api_tokens.audit_args_json({"payload": "x" * 20000, "token": SECRET_TOKEN})
        self.assertLessEqual(len(encoded.encode("utf-8")), api_tokens.MAX_AUDIT_ARGS_BYTES)
        self.assertNotIn(SECRET_TOKEN, encoded)

        summary = api_tokens.redact_audit_result(f"{SECRET_TOKEN} {HEADER_SECRET} " + "z" * 5000)
        self.assertIsNotNone(summary)
        self.assertLessEqual(len(summary), api_tokens.MAX_AUDIT_RESULT_CHARS)
        self.assertNotIn(SECRET_TOKEN, summary)
        self.assertNotIn(HEADER_SECRET, summary)
        self.assertIsNone(api_tokens.redact_audit_result(None))


@unittest.skipUnless(os.getenv("POSTGRES_DB") == "biflok_tool_test", "requires the disposable test database")
class TokenAuditTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        engine = create_async_engine(api_tokens_engine_url())
        self.engine = engine
        self.addAsyncCleanup(engine.dispose)
        self.tokens: list[int] = []
        self.audit_ids: list[int] = []
        self.addAsyncCleanup(self.cleanup_rows)

    async def create_token(self, *, name: str | None = None, scope: str = "full", can_write: bool = False):
        created = await api_tokens.create(
            self.engine, name=name or f"audit fixture {uuid4().hex[:8]}", scope=scope,
            person_key=None, created_by="audit-fixture", can_write=can_write)
        self.tokens.append(created["id"])
        return created

    async def cleanup_rows(self):
        async with self.engine.begin() as connection:
            if self.audit_ids:
                await connection.execute(text("DELETE FROM api_token_audit WHERE id = ANY(:ids)"),
                                         {"ids": self.audit_ids})
            if self.tokens:
                await connection.execute(text("DELETE FROM api_tokens WHERE id = ANY(:ids)"),
                                         {"ids": self.tokens})

    async def test_a_recorded_row_is_redacted_and_reads_back(self):
        token = await self.create_token(can_write=True)
        audit_id = await api_tokens.record_audit(
            self.engine, token["id"], "hive.automation.update",
            {
                "slug": "watch-fixture",
                "limit": 5,
                "authorization": HEADER_SECRET,
                "nested": {
                    "password": PASSWORD_SECRET,
                    "items": [{"secret_ref": "synthetic-secret-ref", "title": "Keep me"}],
                },
                "url": f"https://example.test/hook?token={QUERY_SECRET}",
                "note": f"token {SECRET_TOKEN} and {HEADER_SECRET}",
            },
            False,
            result_summary=f"failed for {SECRET_TOKEN} using {HEADER_SECRET} and {PASSWORD_SECRET}",
        )
        self.audit_ids.append(audit_id)
        try:
            async with self.engine.connect() as connection:
                row = (await connection.execute(text("""
                    SELECT token_id, action, args, ok, result_summary, at
                    FROM api_token_audit WHERE id = :id
                """), {"id": audit_id})).mappings().one()
            self.assertEqual(row["token_id"], token["id"])
            self.assertEqual(row["action"], "hive.automation.update")
            self.assertFalse(row["ok"])
            self.assertIsNotNone(row["at"])
            args = json_value(row["args"])
            self.assertEqual(args["slug"], "watch-fixture")
            self.assertEqual(args["limit"], 5)
            self.assertEqual(args["authorization"], "[redacted]")
            self.assertEqual(args["nested"]["password"], "[redacted]")
            self.assertEqual(args["nested"]["items"][0]["secret_ref"], "[redacted]")
            self.assertEqual(args["nested"]["items"][0]["title"], "Keep me")
            stored = json.dumps(args)
            for secret in (SECRET_TOKEN, HEADER_SECRET, PASSWORD_SECRET, QUERY_SECRET, "synthetic-secret-ref"):
                self.assertNotIn(secret, stored)
                self.assertNotIn(secret, row["result_summary"] or "")
            self.assertIn("failed for", row["result_summary"])
        finally:
            await self.cleanup_rows()

    async def test_large_arguments_and_result_are_stored_bounded(self):
        token = await self.create_token()
        audit_id = await api_tokens.record_audit(
            self.engine, token["id"], "hive.automation.update",
            {"payload": "x" * 20000, "token": SECRET_TOKEN,
             "items": [{"index": index, "text": "y" * 100} for index in range(100)]},
            True,
            result_summary=f"{SECRET_TOKEN} {HEADER_SECRET} " + "z" * 5000,
        )
        self.audit_ids.append(audit_id)
        try:
            async with self.engine.connect() as connection:
                row = (await connection.execute(text("""
                    SELECT args::text AS args, result_summary, octet_length(args::text) AS size
                    FROM api_token_audit WHERE id = :id
                """), {"id": audit_id})).mappings().one()
            args = json.loads(row["args"])
            self.assertTrue(args["truncated"])
            self.assertGreater(args["bytes"], api_tokens.MAX_AUDIT_ARGS_BYTES)
            self.assertLessEqual(len(json.dumps(args).encode("utf-8")),
                                 api_tokens.MAX_AUDIT_ARGS_BYTES)
            self.assertLessEqual(row["size"], api_tokens.MAX_AUDIT_ARGS_BYTES + 64)
            self.assertLessEqual(len(row["result_summary"]), api_tokens.MAX_AUDIT_RESULT_CHARS)
            self.assertNotIn(SECRET_TOKEN, row["args"])
            self.assertNotIn(SECRET_TOKEN, row["result_summary"])
            self.assertNotIn(HEADER_SECRET, row["result_summary"])
        finally:
            await self.cleanup_rows()

    async def test_audit_history_survives_token_deletion(self):
        token = await self.create_token()
        audit_id = await api_tokens.record_audit(
            self.engine, token["id"], "hive.prompt.set", {"key": "assistant"}, True)
        self.audit_ids.append(audit_id)
        try:
            async with self.engine.begin() as connection:
                await connection.execute(text("DELETE FROM api_tokens WHERE id = :id"),
                                         {"id": token["id"]})
            self.tokens.remove(token["id"])
            async with self.engine.connect() as connection:
                token_id = await connection.scalar(text(
                    "SELECT token_id FROM api_token_audit WHERE id = :id"), {"id": audit_id})
            self.assertIsNone(token_id)
        finally:
            await self.cleanup_rows()


def api_tokens_engine_url():
    from biflok.db import database_url
    return database_url()


requires_database = unittest.skipUnless(
    os.getenv(OFFERED) is not None,
    f"set {OFFERED} to a disposable PostgreSQL server (tools/fresh_install_db.py offers one)",
)


def maintenance_url() -> URL:
    value = os.environ.get(OFFERED)
    if value is None:
        unittest.SkipTest(f"no disposable database")
    url = make_url(value).set(drivername="postgresql+asyncpg")
    assert url.database == "postgres"
    return url


async def _admin(url: URL, statement: str) -> None:
    engine = create_async_engine(url, isolation_level="AUTOCOMMIT", poolclass=NullPool)
    try:
        async with engine.connect() as connection:
            await connection.execute(text(statement))
    finally:
        await engine.dispose()


def _alembic(url: URL, database: str, *command: str) -> None:
    environment = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": os.environ.get("HOME", ""),
        "LANG": os.environ.get("LANG", "C.UTF-8"),
        "PYTHONDONTWRITEBYTECODE": "1",
        "POSTGRES_USER": url.username or "",
        "POSTGRES_PASSWORD": url.password or "",
        "BIFLOK_DB_HOST": url.host or "",
        "POSTGRES_DB": database,
    }
    result = subprocess.run(
        [sys.executable, "-m", "alembic", *command],
        cwd=SERVER, env=environment, capture_output=True, text=True, timeout=300,
    )
    assert result.returncode == 0, result.stderr or result.stdout


def _fetch(url: URL, statement: str, values: dict | None = None) -> list[dict]:
    async def run():
        engine = create_async_engine(url, poolclass=NullPool)
        try:
            async with engine.connect() as connection:
                result = await connection.execute(text(statement), values or {})
                return [dict(row) for row in result.mappings()]
        finally:
            await engine.dispose()
    return asyncio.run(run())


def _execute_error(url: URL, statement: str, values: dict | None = None) -> str:
    async def run():
        engine = create_async_engine(url, poolclass=NullPool)
        try:
            async with engine.begin() as connection:
                await connection.execute(text(statement), values or {})
        finally:
            await engine.dispose()
    try:
        asyncio.run(run())
    except Exception as error:  # noqa: BLE001 - the database message is the assertion
        return str(error)
    raise AssertionError("the statement was accepted")


@requires_database
class TokenAuditMigrationTests(unittest.TestCase):
    def test_0048_upgrades_downgrades_and_upgrades_again(self):
        url = maintenance_url()
        name = f"bf_t43_token_audit_{uuid4().hex[:12]}"
        assert DATABASE_NAME.fullmatch(name)
        db_url = url.set(database=name)
        asyncio.run(_admin(url, f'CREATE DATABASE "{name}" TEMPLATE template0'))
        try:
            _alembic(url, name, "upgrade", "0047_hive_automations")
            before_columns = {row["column_name"] for row in _fetch(
                db_url, "SELECT column_name FROM information_schema.columns "
                        "WHERE table_schema = 'public' AND table_name = 'api_tokens'")}
            self.assertNotIn("can_write", before_columns)
            before_tables = {row["table_name"] for row in _fetch(
                db_url, "SELECT table_name FROM information_schema.tables "
                        "WHERE table_schema = 'public'")}
            self.assertNotIn("api_token_audit", before_tables)

            _alembic(url, name, "upgrade", "head")
            version = _fetch(db_url, "SELECT version_num FROM alembic_version")[0]["version_num"]
            self.assertEqual(version, migration_head())
            columns = {row["column_name"]: row for row in _fetch(
                db_url, "SELECT column_name, data_type, column_default, is_nullable "
                        "FROM information_schema.columns WHERE table_schema = 'public' "
                        "AND table_name = 'api_tokens'")}
            self.assertEqual(columns["can_write"]["data_type"], "boolean")
            self.assertEqual(columns["can_write"]["is_nullable"], "NO")
            self.assertEqual(columns["can_write"]["column_default"], "false")
            constraints = _fetch(db_url, """
                SELECT conname, pg_get_constraintdef(oid) AS definition
                FROM pg_constraint WHERE conname IN
                    ('api_tokens_can_write_check', 'api_token_audit_token_id_fkey')
            """)
            by_name = {row["conname"]: row["definition"] for row in constraints}
            self.assertIn("api_tokens_can_write_check", by_name)
            self.assertIn("can_write", by_name["api_tokens_can_write_check"])
            self.assertIn("api_token_audit_token_id_fkey", by_name)
            self.assertIn("ON DELETE SET NULL", by_name["api_token_audit_token_id_fkey"])
            indexes = {row["indexname"] for row in _fetch(
                db_url, "SELECT indexname FROM pg_indexes WHERE schemaname = 'public' "
                        "AND tablename = 'api_token_audit'")}
            self.assertTrue({"api_token_audit_token_idx", "api_token_audit_at_idx"} <= indexes)

            refused = _execute_error(db_url, """
                INSERT INTO api_tokens (name, token_hash, scope, person_key, created_by, can_write)
                VALUES ('Bad write row', :hash, 'limited', NULL, 'fixture', true)
            """, {"hash": uuid4().hex})
            self.assertIn("api_tokens_can_write_check", refused)

            full_id = asyncio.run(self._insert(db_url, """
                INSERT INTO api_tokens (name, token_hash, scope, person_key, created_by, can_write)
                VALUES ('Fixture full writer', :hash, 'full', NULL, 'fixture', true) RETURNING id
            """, {"hash": uuid4().hex}))
            asyncio.run(self._execute(db_url, """
                INSERT INTO people (key, display_name, kind)
                VALUES ('fixture-t43', 'Fixture T43', 'adult')
            """, {}))
            limited_id = asyncio.run(self._insert(db_url, """
                INSERT INTO api_tokens (name, token_hash, scope, person_key, created_by)
                VALUES ('Fixture limited', :hash, 'limited', 'fixture-t43', 'fixture') RETURNING id
            """, {"hash": uuid4().hex}))
            stored = {row["id"]: row["can_write"] for row in _fetch(
                db_url, "SELECT id, can_write FROM api_tokens ORDER BY id")}
            self.assertTrue(stored[full_id])
            self.assertFalse(stored[limited_id])

            engine = create_async_engine(db_url, poolclass=NullPool)
            try:
                audit_id = asyncio.run(api_tokens.record_audit(
                    engine, full_id, "hive.automation.update", {"slug": "fixture"},
                    True, "ok"))
            finally:
                asyncio.run(engine.dispose())
            audit = _fetch(db_url, "SELECT * FROM api_token_audit WHERE id = :id", {"id": audit_id})
            self.assertEqual(len(audit), 1)
            self.assertEqual(audit[0]["token_id"], full_id)
            self.assertEqual(audit[0]["ok"], True)
            self.assertEqual(json_value(audit[0]["args"]), {"slug": "fixture"})

            _alembic(url, name, "downgrade", "0047_hive_automations")
            tables = {row["table_name"] for row in _fetch(
                db_url, "SELECT table_name FROM information_schema.tables "
                        "WHERE table_schema = 'public'")}
            self.assertNotIn("api_token_audit", tables)
            columns = {row["column_name"] for row in _fetch(
                db_url, "SELECT column_name FROM information_schema.columns "
                        "WHERE table_schema = 'public' AND table_name = 'api_tokens'")}
            self.assertNotIn("can_write", columns)
            constraints = {row["conname"] for row in _fetch(
                db_url, "SELECT conname FROM pg_constraint WHERE conname = 'api_tokens_can_write_check'")}
            self.assertEqual(constraints, set())
            self.assertEqual(len(_fetch(db_url, "SELECT id FROM api_tokens")), 2)

            _alembic(url, name, "upgrade", "head")
            columns = {row["column_name"] for row in _fetch(
                db_url, "SELECT column_name FROM information_schema.columns "
                        "WHERE table_schema = 'public' AND table_name = 'api_tokens'")}
            self.assertIn("can_write", columns)
            self.assertEqual(
                _fetch(db_url, "SELECT count(*) AS count FROM api_token_audit")[0]["count"], 0)
            stored = {row["id"]: row["can_write"] for row in _fetch(
                db_url, "SELECT id, can_write FROM api_tokens ORDER BY id")}
            self.assertEqual(stored, {full_id: False, limited_id: False})
        finally:
            asyncio.run(_admin(url, f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))

    @staticmethod
    async def _insert(url: URL, statement: str, values: dict) -> int:
        engine = create_async_engine(url, poolclass=NullPool)
        try:
            async with engine.begin() as connection:
                return int(await connection.scalar(text(statement), values))
        finally:
            await engine.dispose()

    @staticmethod
    async def _execute(url: URL, statement: str, values: dict) -> None:
        engine = create_async_engine(url, poolclass=NullPool)
        try:
            async with engine.begin() as connection:
                await connection.execute(text(statement), values)
        finally:
            await engine.dispose()


if __name__ == "__main__":
    unittest.main()
