"""Mail send table: its shape, the CHECKs, the foreign-key actions and the round trip.

The migration creates ``mail_sent`` with every column, CHECK, foreign key and index of
02 §2.1 and widens nothing else: ``mail_triage_events.kind`` carries no CHECK (0072 declares
it ``text NOT NULL``), so there is no ``replied`` value to add and no CHECK for the downgrade
to restore. These checks run against the disposable test database, insert a person, an imap
account, a triage profile with an item and a ``mail_sent`` row, hold each CHECK to reject a
bad value and the item delete to set ``item_id`` NULL, then walk the migration down and back
up to prove the table drops and returns.
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import unittest
from pathlib import Path
from uuid import uuid4

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from alembic.script.revision import ResolutionError
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import create_async_engine

from biflok.db import database_url

SERVER = Path(__file__).resolve().parents[1]
HEAD = "0074_mail_send"
BEFORE = "0073_health"
TABLE = "mail_sent"
INDEXES = {"mail_sent_person_idx", "mail_sent_item_idx"}
COLUMNS = {
    "id", "person_key", "account_id", "item_id", "kind", "origin", "composed_by",
    "instruction", "in_reply_to", "original_uid", "original_folder", "original_uidvalidity",
    "to_addrs", "cc_addrs", "bcc_addrs", "subject", "body_excerpt", "body_chars",
    "message_id", "status", "error", "saved_to_sent", "model_name", "latency_ms",
    "created_by", "created_at",
}
CHECK_CONSTRAINTS = {
    "mail_sent_kind_check", "mail_sent_origin_check", "mail_sent_composed_by_check",
    "mail_sent_status_check",
}

requires_database = unittest.skipUnless(
    os.getenv("POSTGRES_DB") == "biflok_tool_test", "requires the disposable test database",
)


def alembic_call(*arguments: str) -> None:
    result = subprocess.run(
        [sys.executable, "-m", "alembic", *arguments],
        check=False, cwd=SERVER, capture_output=True, text=True, timeout=300,
        env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
    )
    assert result.returncode == 0, result.stderr or result.stdout


def applied_revisions(head: str | None) -> set[str]:
    """Every revision from ``head`` back to the base, per the migration scripts in the tree.

    A later migration (another feature's, possibly still uncommitted in a shared checkout)
    must not break these checks: what matters is that 0074 is applied, not that it is the
    newest revision, and the round trip below walks to explicit revisions for the same reason.
    """
    if not head:
        return set()
    scripts = ScriptDirectory.from_config(Config(str(SERVER / "alembic.ini")))
    try:
        return {script.revision for script in scripts.walk_revisions(base="base", head=head)}
    except ResolutionError:
        return set()


def schema() -> dict:
    async def read():
        engine = create_async_engine(database_url())
        try:
            async with engine.connect() as connection:
                head = await connection.scalar(text("SELECT version_num FROM alembic_version"))
                tables = {row[0] for row in await connection.execute(text(
                    "SELECT tablename FROM pg_tables WHERE schemaname = 'public'"))}
                indexes = {row[0] for row in await connection.execute(text(
                    "SELECT indexname FROM pg_indexes WHERE schemaname = 'public' "
                    "AND tablename = 'mail_sent'"))}
                columns = {row[0] for row in await connection.execute(text(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_schema = 'public' AND table_name = 'mail_sent'"))}
                checks = {row[0] for row in await connection.execute(text(
                    "SELECT conname FROM pg_constraint "
                    "WHERE conrelid = to_regclass('public.mail_sent') AND contype = 'c'"))}
            return {"head": head, "tables": tables, "indexes": indexes,
                    "columns": columns, "checks": checks}
        finally:
            await engine.dispose()
    return asyncio.run(read())


def insert_person(key: str) -> None:
    async def run():
        engine = create_async_engine(database_url())
        try:
            async with engine.begin() as connection:
                await connection.execute(text(
                    "INSERT INTO people (key, display_name, kind) "
                    "VALUES (:key, 'Mail Send Round Trip', 'adult')"), {"key": key})
        finally:
            await engine.dispose()
    asyncio.run(run())


def drop_person(key: str) -> None:
    """Delete the person; ``mail_sent`` and the triage rows cascade away with them."""
    async def run():
        engine = create_async_engine(database_url())
        try:
            async with engine.begin() as connection:
                await connection.execute(
                    text("DELETE FROM people WHERE key = :key"), {"key": key})
        finally:
            await engine.dispose()
    asyncio.run(run())


def insert_sent(person: str) -> int | None:
    """Insert one minimal ``mail_sent`` row for ``person`` and return its id."""
    async def run():
        engine = create_async_engine(database_url())
        try:
            async with engine.begin() as connection:
                return await connection.scalar(text("""
                    INSERT INTO mail_sent (person_key, kind, origin, composed_by, subject,
                                           body_chars, message_id, status)
                    VALUES (:person, 'new', 'console', 'person', 'Fixture subject', 12,
                            '<fixture@example.test>', 'sent')
                    RETURNING id
                """), {"person": person})
        finally:
            await engine.dispose()
    return asyncio.run(run())


class MailsendFixture(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.engine = create_async_engine(database_url())
        self.addAsyncCleanup(self.engine.dispose)
        self.person = f"mailsend-{uuid4().hex[:8]}"
        async with self.engine.begin() as connection:
            await connection.execute(text(
                "INSERT INTO people (key, display_name, kind) "
                "VALUES (:key, 'Mail Send Fixture', 'adult')"), {"key": self.person})
        self.addAsyncCleanup(self.remove_fixture)

    async def remove_fixture(self):
        async with self.engine.begin() as connection:
            await connection.execute(
                text("DELETE FROM people WHERE key = :person"), {"person": self.person})

    async def account(self, connection, label: str = "Mail") -> int:
        return await connection.scalar(text("""
            INSERT INTO person_accounts (person_key, kind, label)
            VALUES (:person, 'imap', :label)
            RETURNING id
        """), {"person": self.person, "label": label})

    async def profile(self, connection, account_id: int | None = None) -> int:
        return await connection.scalar(text("""
            INSERT INTO mail_triage_profiles (person_key, name, account_id)
            VALUES (:person, 'Personal mail', :account)
            RETURNING id
        """), {"person": self.person, "account": account_id})

    async def item(self, connection, profile_id: int, uid: int = 42) -> int:
        return await connection.scalar(text("""
            INSERT INTO mail_triage_items (profile_id, uidvalidity, uid, subject)
            VALUES (:profile, 1234, :uid, 'Fixture subject')
            RETURNING id
        """), {"profile": profile_id, "uid": uid})

    async def sent(self, connection, **overrides) -> int:
        values = {
            "person": self.person, "account": None, "item": None, "kind": "reply",
            "origin": "console", "composed_by": "postmaster",
            "instruction": "Tell him I got it", "in_reply_to": "<original@example.test>",
            "original_uid": 42, "original_folder": "INBOX", "original_uidvalidity": 1234,
            "to_addrs": ["hugo@example.test"], "cc_addrs": [], "bcc_addrs": [],
            "subject": "Re: Fixture subject", "body_excerpt": "Got it, thanks",
            "body_chars": 15, "message_id": "<reply@example.test>", "status": "sent",
            "error": None, "saved_to_sent": True, "model_name": "fixture-model",
            "latency_ms": 123, "created_by": "fixture",
            **overrides,
        }
        return await connection.scalar(text("""
            INSERT INTO mail_sent (person_key, account_id, item_id, kind, origin, composed_by,
                instruction, in_reply_to, original_uid, original_folder, original_uidvalidity,
                to_addrs, cc_addrs, bcc_addrs, subject, body_excerpt, body_chars, message_id,
                status, error, saved_to_sent, model_name, latency_ms, created_by)
            VALUES (:person, :account, :item, :kind, :origin, :composed_by, :instruction,
                :in_reply_to, :original_uid, :original_folder, :original_uidvalidity,
                CAST(:to_addrs AS text[]), CAST(:cc_addrs AS text[]), CAST(:bcc_addrs AS text[]),
                :subject, :body_excerpt, :body_chars, :message_id, :status, :error,
                :saved_to_sent, :model_name, :latency_ms, :created_by)
            RETURNING id
        """), values)


@requires_database
class MailsendMigrationTests(unittest.TestCase):
    def test_the_migration_creates_the_table_with_its_columns_checks_and_indexes(self):
        found = schema()
        self.assertIn(HEAD, applied_revisions(found["head"]))
        self.assertIn(TABLE, found["tables"])
        self.assertEqual(found["columns"], COLUMNS)
        self.assertLessEqual(INDEXES, found["indexes"])
        self.assertLessEqual(CHECK_CONSTRAINTS, found["checks"])


@requires_database
class MailsendDataTests(MailsendFixture):
    async def test_a_minimal_row_takes_its_defaults(self):
        async with self.engine.begin() as connection:
            sent_id = await connection.scalar(text("""
                INSERT INTO mail_sent (person_key, kind, origin, composed_by, subject,
                                       body_chars, message_id, status)
                VALUES (:person, 'new', 'console', 'person', 'Fixture subject', 12,
                        '<fixture@example.test>', 'sent')
                RETURNING id
            """), {"person": self.person})
        async with self.engine.connect() as connection:
            row = (await connection.execute(text("""
                SELECT account_id, item_id, instruction, in_reply_to, original_uid,
                       original_folder, original_uidvalidity, to_addrs, cc_addrs, bcc_addrs,
                       body_excerpt, error, saved_to_sent, model_name, latency_ms, created_by,
                       created_at IS NOT NULL AS stamped
                FROM mail_sent WHERE id = :id
            """), {"id": sent_id})).mappings().one()
        self.assertEqual(
            dict(row),
            {"account_id": None, "item_id": None, "instruction": None, "in_reply_to": None,
             "original_uid": None, "original_folder": None, "original_uidvalidity": None,
             "to_addrs": [], "cc_addrs": [], "bcc_addrs": [], "body_excerpt": None,
             "error": None, "saved_to_sent": False, "model_name": None, "latency_ms": None,
             "created_by": None, "stamped": True})

    async def test_a_full_row_round_trips_every_column(self):
        async with self.engine.begin() as connection:
            account_id = await self.account(connection)
            profile_id = await self.profile(connection, account_id)
            item_id = await self.item(connection, profile_id)
            sent_id = await self.sent(connection, account=account_id, item=item_id)
        async with self.engine.connect() as connection:
            row = (await connection.execute(text("""
                SELECT person_key, account_id, item_id, kind, origin, composed_by, instruction,
                       in_reply_to, original_uid, original_folder, original_uidvalidity,
                       to_addrs, cc_addrs, bcc_addrs, subject, body_excerpt, body_chars,
                       message_id, status, error, saved_to_sent, model_name, latency_ms,
                       created_by
                FROM mail_sent WHERE id = :id
            """), {"id": sent_id})).mappings().one()
        self.assertEqual(
            dict(row),
            {"person_key": self.person, "account_id": account_id, "item_id": item_id,
             "kind": "reply", "origin": "console", "composed_by": "postmaster",
             "instruction": "Tell him I got it", "in_reply_to": "<original@example.test>",
             "original_uid": 42, "original_folder": "INBOX", "original_uidvalidity": 1234,
             "to_addrs": ["hugo@example.test"], "cc_addrs": [], "bcc_addrs": [],
             "subject": "Re: Fixture subject", "body_excerpt": "Got it, thanks",
             "body_chars": 15, "message_id": "<reply@example.test>", "status": "sent",
             "error": None, "saved_to_sent": True, "model_name": "fixture-model",
             "latency_ms": 123, "created_by": "fixture"})

    async def test_each_check_rejects_a_value_outside_its_list(self):
        rejections = [
            ("bad kind", "kind", "draft"),
            ("bad origin", "origin", "email"),
            ("bad composed_by", "composed_by", "model"),
            ("bad status", "status", "queued"),
        ]
        for name, column, bad in rejections:
            with self.subTest(name=name):
                with self.assertRaises(IntegrityError):
                    async with self.engine.begin() as connection:
                        await self.sent(connection, **{column: bad})

    async def test_every_listed_value_is_accepted(self):
        async with self.engine.begin() as connection:
            for kind in ("reply", "reply_all", "forward", "new"):
                for origin in ("console", "android", "matrix", "chat", "voice"):
                    for composed_by in ("person", "postmaster"):
                        for status in ("sent", "failed", "refused"):
                            await self.sent(connection, kind=kind, origin=origin,
                                            composed_by=composed_by, status=status)
            count = await connection.scalar(text(
                "SELECT count(*) FROM mail_sent WHERE person_key = :person"),
                {"person": self.person})
        self.assertEqual(count, 4 * 5 * 2 * 3)

    async def test_deleting_the_item_sets_item_id_null(self):
        async with self.engine.begin() as connection:
            profile_id = await self.profile(connection)
            item_id = await self.item(connection, profile_id)
            sent_id = await self.sent(connection, item=item_id)
        async with self.engine.begin() as connection:
            await connection.execute(
                text("DELETE FROM mail_triage_items WHERE id = :id"), {"id": item_id})
        async with self.engine.connect() as connection:
            row = (await connection.execute(text(
                "SELECT item_id FROM mail_sent WHERE id = :id"), {"id": sent_id})
            ).mappings().one()
        self.assertIsNone(row["item_id"])

    async def test_deleting_the_account_sets_account_id_null(self):
        async with self.engine.begin() as connection:
            account_id = await self.account(connection)
            sent_id = await self.sent(connection, account=account_id)
        async with self.engine.begin() as connection:
            await connection.execute(
                text("DELETE FROM person_accounts WHERE id = :id"), {"id": account_id})
        async with self.engine.connect() as connection:
            row = (await connection.execute(text(
                "SELECT account_id FROM mail_sent WHERE id = :id"), {"id": sent_id})
            ).mappings().one()
        self.assertIsNone(row["account_id"])

    async def test_deleting_the_person_cascades_the_sent_rows(self):
        async with self.engine.begin() as connection:
            await self.sent(connection)
        async with self.engine.begin() as connection:
            await connection.execute(
                text("DELETE FROM people WHERE key = :person"), {"person": self.person})
        async with self.engine.connect() as connection:
            count = await connection.scalar(text(
                "SELECT count(*) FROM mail_sent WHERE person_key = :person"),
                {"person": self.person})
        self.assertEqual(count, 0)


@requires_database
class MailsendRoundTripTests(unittest.TestCase):
    def test_the_migration_downgrades_and_upgrades_again(self):
        started_at = schema()["head"]
        owner = f"mailsend-rt-{uuid4().hex[:8]}"
        self.addCleanup(drop_person, owner)
        try:
            upgraded = schema()
            assert HEAD in applied_revisions(upgraded["head"])
            assert TABLE in upgraded["tables"]
            assert INDEXES <= upgraded["indexes"]

            insert_person(owner)
            assert insert_sent(owner) is not None

            # Explicit revisions, not "-1"/"head": a later migration in the tree must not
            # change what this round trip walks or proves.
            alembic_call("downgrade", BEFORE)
            downgraded = schema()
            assert downgraded["head"] == BEFORE
            assert TABLE not in downgraded["tables"]
            assert not INDEXES & downgraded["indexes"]
            assert downgraded["columns"] == set()

            alembic_call("upgrade", HEAD)
            restored = schema()
            assert restored["head"] == HEAD
            assert TABLE in restored["tables"]
            assert restored["columns"] == COLUMNS
            assert INDEXES <= restored["indexes"]
            assert CHECK_CONSTRAINTS <= restored["checks"]
            assert insert_sent(owner) is not None
        finally:
            alembic_call("upgrade", started_at or "head")


if __name__ == "__main__":
    pytest.main([__file__])
