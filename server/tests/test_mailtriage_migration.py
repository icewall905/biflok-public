"""Mail triage tables: their shape, the exactly-once unique key and the mail_alert job kind.

The migration creates ``mail_triage_profiles``, ``_items``, ``_decisions`` and ``_events`` and
widens the ``jobs.kind`` CHECK with ``mail_alert``. These checks run against the disposable test
database, insert one profile + item + decision + event and a ``mail_alert`` job, then walk the
migration down and back up to prove the tables drop and the old job kinds return.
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
HEAD = "0072_mail_triage"
BEFORE = "0071_person_locations"
TABLES = {
    "mail_triage_profiles", "mail_triage_items", "mail_triage_decisions", "mail_triage_events",
}
IMPORTANT_RULES = (
    "Personal messages written by a real person to me, including casual ones with no deadline "
    "or action required — a personal message is important even if it could safely wait hours "
    "or days; legitimate one-time passwords and verification codes; account or security "
    "alerts; messages with a real deadline or expiring opportunity; appointments, "
    "cancellations, travel changes, order confirmations, or shipping notifications, delivery "
    "notifications which might require someone be home; urgent work or family matters."
)
NOT_IMPORTANT_RULES = (
    "Newsletters and digests; marketing and promotions; product follow-ups, review requests, "
    "onboarding drip campaigns and feature announcements; social notifications; routine "
    "automated reports; ordinary receipts or confirmations requiring no action; cold "
    "outreach; spam, phishing and scams."
)
INDEXES = {
    "mail_triage_profiles_due_idx",
    "mail_triage_items_profile_idx",
    "mail_triage_items_retry_idx",
    "mail_triage_items_important_idx",
    "mail_triage_items_corrected_idx",
    "mail_triage_decisions_item_idx",
    "mail_triage_events_item_idx",
    "mail_triage_events_profile_idx",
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


def insert_job(owner: str, kind: str) -> int | None:
    """Insert one job of ``kind`` owned by ``owner`` and return its id."""
    async def run():
        engine = create_async_engine(database_url())
        try:
            async with engine.begin() as connection:
                return await connection.scalar(text("""
                    INSERT INTO jobs (owner, idempotency_key, request_hash, kind, message, due_at)
                    VALUES (:owner, :key, '\\x00', :kind, 'Mail', now())
                    RETURNING id
                """), {"owner": owner, "key": str(uuid4()), "kind": kind})
        finally:
            await engine.dispose()
    return asyncio.run(run())


def job_kind(job_id: int) -> str | None:
    async def read():
        engine = create_async_engine(database_url())
        try:
            async with engine.connect() as connection:
                return await connection.scalar(
                    text("SELECT kind FROM jobs WHERE id = :id"), {"id": job_id})
        finally:
            await engine.dispose()
    return asyncio.run(read())


def delete_jobs(owner: str) -> None:
    async def run():
        engine = create_async_engine(database_url())
        try:
            async with engine.begin() as connection:
                await connection.execute(
                    text("DELETE FROM jobs WHERE owner = :owner"), {"owner": owner})
        finally:
            await engine.dispose()
    asyncio.run(run())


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
                    "AND tablename LIKE 'mail_triage_%'"))}
                kind = await connection.scalar(text(
                    "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
                    "WHERE conrelid = 'jobs'::regclass AND contype = 'c' "
                    "AND pg_get_constraintdef(oid) LIKE '%intention%'"))
            return {"head": head, "tables": tables, "indexes": indexes, "kind": kind}
        finally:
            await engine.dispose()
    return asyncio.run(read())


def applied_revisions(head: str | None) -> set[str]:
    """Every revision from ``head`` back to the base, per the migration scripts in the tree.

    A later migration (another feature's, possibly still uncommitted in a shared checkout)
    must not break these checks: what matters is that 0072 is applied, not that it is the
    newest revision, and the round trip below walks to explicit revisions for the same reason.
    """
    if not head:
        return set()
    scripts = ScriptDirectory.from_config(Config(str(SERVER / "alembic.ini")))
    try:
        return {script.revision for script in scripts.walk_revisions(base="base", head=head)}
    except ResolutionError:
        return set()


class MailTriageFixture(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.engine = create_async_engine(database_url())
        self.addAsyncCleanup(self.engine.dispose)
        self.person = f"mailtriage-{uuid4().hex[:8]}"
        async with self.engine.begin() as connection:
            await connection.execute(text(
                "INSERT INTO people (key, display_name, kind) VALUES (:key, 'Mail Fixture', 'adult')"),
                {"key": self.person})
        self.addAsyncCleanup(self.remove_fixture)

    async def remove_fixture(self):
        async with self.engine.begin() as connection:
            await connection.execute(
                text("DELETE FROM jobs WHERE owner = :owner"), {"owner": self.person})
            await connection.execute(
                text("DELETE FROM mail_triage_profiles WHERE person_key = :person"),
                {"person": self.person})
            await connection.execute(
                text("DELETE FROM people WHERE key = :person"), {"person": self.person})

    async def profile(self, connection, **overrides) -> int:
        values = {"person": self.person, "name": "Personal mail", **overrides}
        return await connection.scalar(text("""
            INSERT INTO mail_triage_profiles (person_key, name, account_id, folder)
            VALUES (:person, :name, :account_id, :folder)
            RETURNING id
        """), {"account_id": None, "folder": "INBOX", **values})

    async def item(self, connection, profile_id: int, uid: int = 42) -> int:
        return await connection.scalar(text("""
            INSERT INTO mail_triage_items (profile_id, uidvalidity, uid, subject)
            VALUES (:profile, 1234, :uid, 'Fixture subject')
            RETURNING id
        """), {"profile": profile_id, "uid": uid})


@requires_database
class MailTriageMigrationTests(unittest.TestCase):
    def test_the_migration_creates_the_tables_and_their_indexes(self):
        found = schema()
        self.assertIn(HEAD, applied_revisions(found["head"]))
        self.assertLessEqual(TABLES, found["tables"])
        self.assertLessEqual(INDEXES, found["indexes"])
        self.assertIn("'mail_alert'::text", found["kind"])
@requires_database
class MailTriageDataTests(MailTriageFixture):
    async def test_a_profile_and_item_take_their_defaults(self):
        async with self.engine.begin() as connection:
            profile_id = await self.profile(connection)
            item_id = await self.item(connection, profile_id)
            profile = (await connection.execute(text("""
                SELECT enabled, dry_run, poll_seconds, uncertain_threshold, model_role,
                       channels, rules::text AS rules, next_poll_at IS NOT NULL AS scheduled,
                       important_rules, not_important_rules
                FROM mail_triage_profiles WHERE id = :id
            """), {"id": profile_id})).mappings().one()
            item = (await connection.execute(text("""
                SELECT state, attempts, has_attachments, suspicious, upgraded,
                       link_hosts, images::text AS images, notify_detail::text AS notify_detail
                FROM mail_triage_items WHERE id = :id
            """), {"id": item_id})).mappings().one()
        self.assertEqual(
            dict(profile),
            {"enabled": True, "dry_run": True, "poll_seconds": 60, "uncertain_threshold": pytest.approx(0.8),
             "model_role": "primary", "channels": [], "rules": "[]", "scheduled": True,
             "important_rules": IMPORTANT_RULES, "not_important_rules": NOT_IMPORTANT_RULES})
        self.assertEqual(
            dict(item),
            {"state": "new", "attempts": 0, "has_attachments": False, "suspicious": False,
             "upgraded": False, "link_hosts": [], "images": "{}", "notify_detail": "{}"})

    async def test_the_same_uid_twice_is_rejected(self):
        async with self.engine.begin() as connection:
            profile_id = await self.profile(connection)
            await self.item(connection, profile_id, uid=7)
            with self.assertRaises(IntegrityError):
                await self.item(connection, profile_id, uid=7)

    async def test_a_mail_alert_job_can_be_inserted_and_cascades_from_the_profile(self):
        async with self.engine.begin() as connection:
            profile_id = await self.profile(connection)
            item_id = await self.item(connection, profile_id)
            job_id = await connection.scalar(text("""
                INSERT INTO jobs (owner, idempotency_key, request_hash, kind, message, due_at)
                VALUES (:owner, :key, '\\x00', 'mail_alert', 'Mail', now())
                RETURNING id
            """), {"owner": self.person, "key": str(uuid4())})
            await connection.execute(
                text("UPDATE mail_triage_items SET job_id = :job WHERE id = :item"),
                {"job": job_id, "item": item_id})
            await connection.execute(text("""
                INSERT INTO mail_triage_decisions (item_id, kind, important) VALUES (:item, 'initial', true)
            """), {"item": item_id})
            await connection.execute(text("""
                INSERT INTO mail_triage_events (item_id, profile_id, kind) VALUES (:item, :profile, 'classified')
            """), {"item": item_id, "profile": profile_id})

        async with self.engine.begin() as connection:
            await connection.execute(
                text("DELETE FROM mail_triage_profiles WHERE id = :id"), {"id": profile_id})
            kept = await connection.scalar(
                text("SELECT count(*) FROM mail_triage_items WHERE profile_id = :id"),
                {"id": profile_id})
            decision = await connection.scalar(text(
                "SELECT count(*) FROM mail_triage_decisions WHERE item_id = :id"), {"id": item_id})
            event = await connection.scalar(text(
                "SELECT count(*) FROM mail_triage_events WHERE profile_id = :id"),
                {"id": profile_id})
            job = await connection.scalar(
                text("SELECT kind FROM jobs WHERE id = :id"), {"id": job_id})
        self.assertEqual((kept, decision, event), (0, 0, 0))
        self.assertEqual(job, "mail_alert")


@requires_database
class MailTriageRoundTripTests(unittest.TestCase):
    def test_the_migration_downgrades_to_the_old_job_kinds_and_upgrades_again(self):
        started_at = schema()["head"]
        try:
            upgraded = schema()
            assert HEAD in applied_revisions(upgraded["head"])
            assert TABLES <= upgraded["tables"]
            assert "mail_alert" in upgraded["kind"]

            owner = f"mailtriage-rt-{uuid4().hex[:8]}"
            self.addCleanup(delete_jobs, owner)
            alert = insert_job(owner, "mail_alert")

            # Explicit revisions, not "-1"/"head": a later migration in the tree must not
            # change what this round trip walks or proves.
            alembic_call("downgrade", BEFORE)
            downgraded = schema()
            assert downgraded["head"] == BEFORE
            assert not TABLES & downgraded["tables"]
            assert downgraded["kind"] == (
                "CHECK ((kind = ANY (ARRAY['timer'::text, 'reminder'::text, 'intention'::text])))")
            assert job_kind(alert) is None
            with pytest.raises(IntegrityError):
                insert_job(owner, "mail_alert")

            alembic_call("upgrade", HEAD)
            restored = schema()
            assert restored["head"] == HEAD
            assert TABLES <= restored["tables"]
            assert "'mail_alert'::text" in restored["kind"]
            assert insert_job(owner, "mail_alert") is not None
        finally:
            alembic_call("upgrade", started_at or "head")


if __name__ == "__main__":
    pytest.main([__file__])
