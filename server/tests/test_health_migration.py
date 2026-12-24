"""Health tables: their shape, the exactly-once slot key and the widened kind CHECKs.

The migration creates the nine ``health_*`` tables, widens the ``person_accounts.kind`` CHECK
with ``healthhub`` and ``lifehub_mcp`` and the ``jobs.kind`` CHECK with ``health_message``.
These checks run against the disposable test database, insert an account, a profile, a routine
with runs and a ``health_message`` job, then walk the migration down and back up to prove the
tables drop, the job kinds return and the new accounts become ``custom``.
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
HEAD = "0073_health"
BEFORE = "0072_mail_triage"
TABLES = {
    "health_profiles", "health_routines", "health_routine_runs", "health_principles",
    "health_person_principles", "health_facts", "health_goals", "health_documents",
    "health_knowledge_chunks",
}
INDEXES = {
    "health_profiles_subject_idx",
    "health_routine_runs_routine_idx",
    "health_documents_person_idx",
    "health_documents_pending_idx",
    "health_principles_owner_idx",
    "health_facts_person_idx",
    "health_goals_person_idx",
    "health_knowledge_chunks_document_idx",
    "health_knowledge_chunks_tsv_idx",
    "health_knowledge_chunks_embedding_idx",
}
JOBS_KINDS_BEFORE = ("CHECK ((kind = ANY (ARRAY['timer'::text, 'reminder'::text, "
                     "'intention'::text, 'mail_alert'::text])))")
ACCOUNT_KINDS_BEFORE = ("CHECK ((kind = ANY (ARRAY['imap'::text, 'caldav'::text, 'carddav'::text, "
                        "'matrix'::text, 'nextcloud'::text, 'plex'::text, 'custom'::text, "
                        "'ntfy'::text, 'gotify'::text, 'jellyfin'::text, 'jellyseerr'::text, "
                        "'syndex'::text, 'pantrynanny'::text])))")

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
    must not break these checks: what matters is that 0073 is applied, not that it is the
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
                    "AND tablename LIKE 'health_%'"))}
                jobs_kind = await connection.scalar(text(
                    "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
                    "WHERE conrelid = 'jobs'::regclass AND contype = 'c' "
                    "AND pg_get_constraintdef(oid) LIKE '%intention%'"))
                account_kind = await connection.scalar(text(
                    "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
                    "WHERE conrelid = 'person_accounts'::regclass AND contype = 'c' "
                    "AND pg_get_constraintdef(oid) LIKE '%pantrynanny%'"))
            return {"head": head, "tables": tables, "indexes": indexes,
                    "jobs_kind": jobs_kind, "account_kind": account_kind}
        finally:
            await engine.dispose()
    return asyncio.run(read())


def insert_job(owner: str, kind: str) -> int | None:
    """Insert one job of ``kind`` owned by ``owner`` and return its id."""
    async def run():
        engine = create_async_engine(database_url())
        try:
            async with engine.begin() as connection:
                return await connection.scalar(text("""
                    INSERT INTO jobs (owner, idempotency_key, request_hash, kind, message, due_at)
                    VALUES (:owner, :key, '\\x00', :kind, 'Health', now())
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


def account_kind(account_id: int) -> str | None:
    async def read():
        engine = create_async_engine(database_url())
        try:
            async with engine.connect() as connection:
                return await connection.scalar(
                    text("SELECT kind FROM person_accounts WHERE id = :id"), {"id": account_id})
        finally:
            await engine.dispose()
    return asyncio.run(read())


def insert_account(owner: str, kind: str, label: str) -> int | None:
    async def run():
        engine = create_async_engine(database_url())
        try:
            async with engine.begin() as connection:
                return await connection.scalar(text("""
                    INSERT INTO person_accounts (person_key, kind, label)
                    VALUES (:owner, :kind, :label)
                    RETURNING id
                """), {"owner": owner, "kind": kind, "label": label})
        finally:
            await engine.dispose()
    return asyncio.run(run())


async def drop_person(key: str) -> None:
    engine = create_async_engine(database_url())
    try:
        async with engine.begin() as connection:
            await connection.execute(
                text("DELETE FROM jobs WHERE owner = :owner"), {"owner": key})
            await connection.execute(
                text("DELETE FROM people WHERE key = :key"), {"key": key})
    finally:
        await engine.dispose()


class HealthFixture(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.engine = create_async_engine(database_url())
        self.addAsyncCleanup(self.engine.dispose)
        self.person = f"health-{uuid4().hex[:8]}"
        async with self.engine.begin() as connection:
            await connection.execute(text(
                "INSERT INTO people (key, display_name, kind) VALUES (:key, 'Health Fixture', 'adult')"),
                {"key": self.person})
        self.addAsyncCleanup(self.remove_fixture)

    async def remove_fixture(self):
        await drop_person(self.person)

    async def account(self, connection, kind: str = "healthhub", label: str = "HealthHub") -> int:
        return await connection.scalar(text("""
            INSERT INTO person_accounts (person_key, kind, label)
            VALUES (:person, :kind, :label)
            RETURNING id
        """), {"person": self.person, "kind": kind, "label": label})

    async def profile(self, connection, **overrides) -> None:
        values = {"person": self.person, "account": None, "subject": None, **overrides}
        await connection.execute(text("""
            INSERT INTO health_profiles (person_key, healthhub_account_id, healthhub_subject)
            VALUES (:person, :account, :subject)
        """), values)

    async def routine(self, connection, routine: str = "morning", **overrides) -> int:
        values = {"person": self.person, "routine": routine, **overrides}
        return await connection.scalar(text("""
            INSERT INTO health_routines (person_key, routine, at_time, weekday, delivery)
            VALUES (:person, :routine, :at_time, :weekday, :delivery)
            RETURNING id
        """), {"at_time": None, "weekday": None, "delivery": "notify", **values})

    async def run_row(self, connection, routine_id: int, slot: str = "2026-12-20",
                      status: str = "running") -> int:
        return await connection.scalar(text("""
            INSERT INTO health_routine_runs (routine_id, slot, status)
            VALUES (:routine, :slot, :status)
            RETURNING id
        """), {"routine": routine_id, "slot": slot, "status": status})


@requires_database
class HealthMigrationTests(unittest.TestCase):
    def test_the_migration_creates_the_tables_and_their_indexes(self):
        found = schema()
        self.assertIn(HEAD, applied_revisions(found["head"]))
        self.assertLessEqual(TABLES, found["tables"])
        self.assertLessEqual(INDEXES, found["indexes"])
        self.assertIn("'health_message'::text", found["jobs_kind"])
        self.assertIn("'mail_alert'::text", found["jobs_kind"])
        self.assertIn("'healthhub'::text", found["account_kind"])
        self.assertIn("'lifehub_mcp'::text", found["account_kind"])
        self.assertIn("'pantrynanny'::text", found["account_kind"])


@requires_database
class HealthDataTests(HealthFixture):
    async def test_a_healthhub_account_and_a_health_message_job_can_be_inserted(self):
        async with self.engine.begin() as connection:
            account_id = await self.account(connection)
            mcp_id = await self.account(connection, kind="lifehub_mcp", label="Life Hub")
            await self.profile(connection, account=account_id)
            job_id = await connection.scalar(text("""
                INSERT INTO jobs (owner, idempotency_key, request_hash, kind, message, due_at)
                VALUES (:owner, :key, '\\x00', 'health_message', 'Health', now())
                RETURNING id
            """), {"owner": self.person, "key": str(uuid4())})
        async with self.engine.connect() as connection:
            linked = await connection.scalar(text(
                "SELECT healthhub_account_id FROM health_profiles WHERE person_key = :person"),
                {"person": self.person})
            kind = await connection.scalar(
                text("SELECT kind FROM jobs WHERE id = :id"), {"id": job_id})
            mcp_kind = await connection.scalar(
                text("SELECT kind FROM person_accounts WHERE id = :id"), {"id": mcp_id})
        self.assertEqual(linked, account_id)
        self.assertEqual(kind, "health_message")
        self.assertEqual(mcp_kind, "lifehub_mcp")

    async def test_a_profile_routine_and_run_take_their_defaults(self):
        async with self.engine.begin() as connection:
            await self.profile(connection)
            routine_id = await self.routine(connection, "morning")
            run_id = await self.run_row(connection, routine_id)
        async with self.engine.connect() as connection:
            profile = (await connection.execute(text("""
                SELECT enabled, coach_tone, reply_length, share_with_partner, notes, version,
                       healthhub_account_id, lifehub_account_id, healthhub_subject,
                       partner_person_key, matrix_room, quiet_start, quiet_end
                FROM health_profiles WHERE person_key = :person
            """), {"person": self.person})).mappings().one()
            routine = (await connection.execute(text("""
                SELECT enabled, at_time, weekday, config::text AS config, delivery, last_run_at,
                       last_ok_at, last_status, last_error, failures, version
                FROM health_routines WHERE id = :id
            """), {"id": routine_id})).mappings().one()
            run = (await connection.execute(text("""
                SELECT status, reason, trace_id, message_md, job_id,
                       started_at IS NOT NULL AS started, finished_at
                FROM health_routine_runs WHERE id = :id
            """), {"id": run_id})).mappings().one()
        self.assertEqual(
            dict(profile),
            {"enabled": True, "coach_tone": "balanced", "reply_length": "normal",
             "share_with_partner": False, "notes": "", "version": 1,
             "healthhub_account_id": None, "lifehub_account_id": None, "healthhub_subject": None,
             "partner_person_key": None, "matrix_room": None, "quiet_start": None,
             "quiet_end": None})
        self.assertEqual(
            dict(routine),
            {"enabled": True, "at_time": None, "weekday": None, "config": "{}",
             "delivery": "notify", "last_run_at": None, "last_ok_at": None, "last_status": None,
             "last_error": None, "failures": 0, "version": 1})
        self.assertEqual(
            dict(run),
            {"status": "running", "reason": None, "trace_id": None, "message_md": None,
             "job_id": None, "started": True, "finished_at": None})

    async def test_the_same_slot_twice_is_rejected(self):
        async with self.engine.begin() as connection:
            routine_id = await self.routine(connection, "morning")
            await self.run_row(connection, routine_id, slot="2026-12-20")
        with self.assertRaises(IntegrityError):
            async with self.engine.begin() as connection:
                await self.run_row(connection, routine_id, slot="2026-12-20")
        async with self.engine.begin() as connection:
            other = await self.run_row(connection, routine_id, slot="2026-12-20T08:41@weighin")
        self.assertIsNotNone(other)

    async def test_the_same_routine_twice_is_rejected(self):
        async with self.engine.begin() as connection:
            await self.routine(connection, "morning")
        with self.assertRaises(IntegrityError):
            async with self.engine.begin() as connection:
                await self.routine(connection, "morning")

    async def test_the_healthhub_subject_is_unique_when_set(self):
        other = f"health-{uuid4().hex[:8]}"
        self.addAsyncCleanup(drop_person, other)
        async with self.engine.begin() as connection:
            await connection.execute(text(
                "INSERT INTO people (key, display_name, kind) VALUES (:key, 'Other', 'adult')"),
                {"key": other})
            await self.profile(connection, subject="@a:example.test")
        with self.assertRaises(IntegrityError):
            async with self.engine.begin() as connection:
                await connection.execute(text(
                    "INSERT INTO health_profiles (person_key, healthhub_subject) "
                    "VALUES (:key, :subject)"),
                    {"key": other, "subject": "@a:example.test"})
        async with self.engine.begin() as connection:
            await connection.execute(text(
                "INSERT INTO health_profiles (person_key) VALUES (:key)"), {"key": other})

    async def test_the_checks_reject_values_outside_their_lists(self):
        pack = f"base-{uuid4().hex[:8]}"
        async with self.engine.begin() as connection:
            routine_id = await self.routine(connection, "morning")
            document_id = await connection.scalar(text("""
                INSERT INTO health_documents (person_key, title, mime)
                VALUES (:person, 'Guide', 'text/plain') RETURNING id
            """), {"person": self.person})
            await connection.execute(text("""
                INSERT INTO health_principles (id, kind, owner_person, title, category)
                VALUES (:pack, 'custom', :person, 'Base', 'diet')
            """), {"pack": pack, "person": self.person})
        rejections = [
            ("bad routine", "INSERT INTO health_routines (person_key, routine) VALUES (:person, 'brunch')",
             {"person": self.person}),
            ("bad weekday", "INSERT INTO health_routines (person_key, routine, weekday) VALUES (:person, 'weekly', 7)",
             {"person": self.person}),
            ("bad delivery", "INSERT INTO health_routines (person_key, routine, delivery) VALUES (:person, 'evening', 'shout')",
             {"person": self.person}),
            ("bad run status", "INSERT INTO health_routine_runs (routine_id, slot, status) VALUES (:routine, '2026-12-21', 'done')",
             {"routine": routine_id}),
            ("bad coach tone", "INSERT INTO health_profiles (person_key, coach_tone) VALUES (:person, 'harsh')",
             {"person": self.person}),
            ("bad fact kind", "INSERT INTO health_facts (person_key, kind, title) VALUES (:person, 'vitamin', 'D')",
             {"person": self.person}),
            ("bad fact visibility", "INSERT INTO health_facts (person_key, kind, title, visibility) VALUES (:person, 'note', 'n', 'household')",
             {"person": self.person}),
            ("bad goal metric", "INSERT INTO health_goals (person_key, metric, title, start_on, target_on) VALUES (:person, 'calories', 'c', '2026-01-01', '2026-02-01')",
             {"person": self.person}),
            ("bad document mime", "INSERT INTO health_documents (person_key, title, mime) VALUES (:person, 'Page', 'text/html')",
             {"person": self.person}),
            ("bad chunk text", "INSERT INTO health_knowledge_chunks (document_id, ord, text) VALUES (:doc, 0, '')",
             {"doc": document_id}),
            ("bad principle slug", "INSERT INTO health_principles (id, kind, title, category) VALUES ('Mediterranean', 'builtin', 'M', 'diet')",
             {}),
            ("bad principle category", "INSERT INTO health_principles (id, kind, title, category) VALUES ('odd-pack', 'builtin', 'O', 'fitness')",
             {}),
            ("bad strictness", "INSERT INTO health_person_principles (person_key, principle_id, strictness) VALUES (:person, :pack, 'strict')",
             {"person": self.person, "pack": pack}),
        ]
        for name, statement, parameters in rejections:
            with self.subTest(name=name):
                with self.assertRaises(IntegrityError):
                    async with self.engine.begin() as connection:
                        await connection.execute(text(statement), parameters)

    async def test_deleting_the_person_cascades_their_health_rows(self):
        pack = f"pack-{uuid4().hex[:8]}"
        async with self.engine.begin() as connection:
            account_id = await self.account(connection)
            await self.profile(connection, account=account_id)
            routine_id = await self.routine(connection, "morning")
            run_id = await self.run_row(connection, routine_id)
            fact_id = await connection.scalar(text("""
                INSERT INTO health_facts (person_key, kind, title) VALUES (:person, 'allergy', 'Peanut')
                RETURNING id
            """), {"person": self.person})
            goal_id = await connection.scalar(text("""
                INSERT INTO health_goals (person_key, metric, title, start_on, target_on)
                VALUES (:person, 'weight_kg', 'Weigh less', '2026-01-01', '2026-06-01')
                RETURNING id
            """), {"person": self.person})
            document_id = await connection.scalar(text("""
                INSERT INTO health_documents (person_key, title, mime) VALUES (:person, 'Guide', 'text/plain')
                RETURNING id
            """), {"person": self.person})
            chunk_id = await connection.scalar(text("""
                INSERT INTO health_knowledge_chunks (document_id, ord, text)
                VALUES (:doc, 0, 'A chunk of text') RETURNING id
            """), {"doc": document_id})
            await connection.execute(text("""
                INSERT INTO health_principles (id, kind, owner_person, title, category)
                VALUES (:pack, 'custom', :person, 'Pack', 'diet')
            """), {"pack": pack, "person": self.person})
            await connection.execute(text("""
                INSERT INTO health_person_principles (person_key, principle_id)
                VALUES (:person, :pack)
            """), {"person": self.person, "pack": pack})
        async with self.engine.begin() as connection:
            await connection.execute(
                text("DELETE FROM people WHERE key = :person"), {"person": self.person})
        async with self.engine.connect() as connection:
            counts = []
            for statement, parameters in [
                ("SELECT count(*) FROM person_accounts WHERE id = :id", {"id": account_id}),
                ("SELECT count(*) FROM health_profiles WHERE person_key = :person", {"person": self.person}),
                ("SELECT count(*) FROM health_routines WHERE id = :id", {"id": routine_id}),
                ("SELECT count(*) FROM health_routine_runs WHERE id = :id", {"id": run_id}),
                ("SELECT count(*) FROM health_facts WHERE id = :id", {"id": fact_id}),
                ("SELECT count(*) FROM health_goals WHERE id = :id", {"id": goal_id}),
                ("SELECT count(*) FROM health_documents WHERE id = :id", {"id": document_id}),
                ("SELECT count(*) FROM health_knowledge_chunks WHERE id = :id", {"id": chunk_id}),
                ("SELECT count(*) FROM health_principles WHERE id = :pack", {"pack": pack}),
                ("SELECT count(*) FROM health_person_principles WHERE person_key = :person",
                 {"person": self.person}),
            ]:
                counts.append(await connection.scalar(text(statement), parameters))
        self.assertEqual(counts, [0] * 10)

@requires_database
class HealthRoundTripTests(unittest.TestCase):
    def test_the_migration_downgrades_and_upgrades_again(self):
        started_at = schema()["head"]
        owner = f"health-rt-{uuid4().hex[:8]}"
        self.addCleanup(lambda: asyncio.run(drop_person(owner)))
        try:
            upgraded = schema()
            assert HEAD in applied_revisions(upgraded["head"])
            assert TABLES <= upgraded["tables"]
            assert "'health_message'::text" in upgraded["jobs_kind"]
            assert "'healthhub'::text" in upgraded["account_kind"]

            async def seed():
                engine = create_async_engine(database_url())
                try:
                    async with engine.begin() as connection:
                        await connection.execute(text(
                            "INSERT INTO people (key, display_name, kind) "
                            "VALUES (:key, 'Round Trip', 'adult')"), {"key": owner})
                finally:
                    await engine.dispose()
            asyncio.run(seed())
            account = insert_account(owner, "healthhub", "HealthHub")
            assert account is not None
            message = insert_job(owner, "health_message")
            assert message is not None

            # Explicit revisions, not "-1"/"head": a later migration in the tree must not
            # change what this round trip walks or proves.
            alembic_call("downgrade", BEFORE)
            downgraded = schema()
            assert downgraded["head"] == BEFORE
            assert not TABLES & downgraded["tables"]
            assert downgraded["jobs_kind"] == JOBS_KINDS_BEFORE
            assert downgraded["account_kind"] == ACCOUNT_KINDS_BEFORE
            assert job_kind(message) is None
            assert account_kind(account) == "custom"
            with pytest.raises(IntegrityError):
                insert_job(owner, "health_message")
            with pytest.raises(IntegrityError):
                insert_account(owner, "healthhub", "Again")

            alembic_call("upgrade", HEAD)
            restored = schema()
            assert restored["head"] == HEAD
            assert TABLES <= restored["tables"]
            assert "'health_message'::text" in restored["jobs_kind"]
            assert "'healthhub'::text" in restored["account_kind"]
            assert insert_job(owner, "health_message") is not None
            assert account_kind(account) == "custom"
        finally:
            alembic_call("upgrade", started_at or "head")


if __name__ == "__main__":
    pytest.main([__file__])
