"""Health journal tables: their shape, checks, foreign keys, indexes and round trip.

The migration creates ``health_journal``, ``health_accomplishments`` and ``health_about``
from 11 §11.5 after 0075_mail_cache. These checks run against the disposable test database,
verify the revision chain, columns, constraints and indexes, insert and reject rows, cascade
a person's rows away, then walk the migration down and back up.
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import unittest
from pathlib import Path
from uuid import uuid4

from alembic.config import Config
from alembic.script import ScriptDirectory
from alembic.script.revision import ResolutionError
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import create_async_engine

from biflok.db import database_url

SERVER = Path(__file__).resolve().parents[1]
HEAD = "0076_health_journal"
BEFORE = "0075_mail_cache"
TABLES = ("health_journal", "health_accomplishments", "health_about")
TS = "timestamp with time zone"
COLUMNS = {
    "health_journal": [
        ("id", "bigint", True, None, "a"), ("person_key", "text", True, None, ""),
        ("entry_on", "date", True, None, ""), ("entry", "text", True, None, ""),
        ("positives", "text[]", True, "'{}'::text[]", ""),
        ("negatives", "text[]", True, "'{}'::text[]", ""),
        ("symptoms", "text[]", True, "'{}'::text[]", ""),
        ("mood", "smallint", False, None, ""), ("energy", "smallint", False, None, ""),
        ("visibility", "text", True, "'private'::text", ""),
        ("created_at", TS, True, "now()", ""),
    ],
    "health_accomplishments": [
        ("id", "bigint", True, None, "a"), ("person_key", "text", True, None, ""),
        ("text", "text", True, None, ""), ("achieved_on", "date", True, None, ""),
        ("created_at", TS, True, "now()", ""),
    ],
    "health_about": [
        ("person_key", "text", True, None, ""), ("text", "text", True, "''::text", ""),
        ("rev", "integer", True, "1", ""), ("updated_by", "text", True, None, ""),
        ("updated_at", TS, True, "now()", ""),
    ],
}
CHECKS = {
    "health_journal": {"health_journal_entry_check", "health_journal_mood_check",
                       "health_journal_energy_check", "health_journal_visibility_check"},
    "health_accomplishments": {"health_accomplishments_text_check"},
    "health_about": {"health_about_text_check", "health_about_rev_check",
                     "health_about_updated_by_check"},
}
INDEXES = {
    "health_journal": {"health_journal_pkey", "health_journal_person_idx"},
    "health_accomplishments": {"health_accomplishments_pkey",
                               "health_accomplishments_person_idx"},
    "health_about": {"health_about_pkey"},
}
INDEX_COLUMNS = {
    "health_journal_person_idx": "USING btree (person_key, entry_on DESC, id DESC)",
    "health_accomplishments_person_idx": "USING btree (person_key, achieved_on DESC, id DESC)",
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
    """The revisions from ``head`` back to the base, per the migration scripts in the tree."""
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
                    "SELECT tablename FROM pg_tables WHERE schemaname = 'public' "
                    "AND tablename = ANY(:names)"), {"names": list(TABLES)})}
                columns, constraints, indexes = {}, {}, {}
                for table in TABLES:
                    columns[table] = [tuple(row) for row in await connection.execute(text("""
                        SELECT a.attname, format_type(a.atttypid, a.atttypmod), a.attnotnull,
                               pg_get_expr(d.adbin, d.adrelid), a.attidentity::text
                        FROM pg_attribute a
                        LEFT JOIN pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum
                        WHERE a.attrelid = to_regclass(:table) AND a.attnum > 0
                          AND NOT a.attisdropped ORDER BY a.attnum
                    """), {"table": table})]
                    constraints[table] = {
                        row[0]: (row[1], row[2]) for row in await connection.execute(text(
                            "SELECT conname, contype::text, confdeltype::text "
                            "FROM pg_constraint WHERE conrelid = to_regclass(:table)"),
                            {"table": table})}
                    indexes[table] = {
                        row[0]: row[1] for row in await connection.execute(text(
                            "SELECT indexname, indexdef FROM pg_indexes "
                            "WHERE schemaname = 'public' AND tablename = :table"),
                            {"table": table})}
            return {"head": head, "tables": tables, "columns": columns,
                    "constraints": constraints, "indexes": indexes}
        finally:
            await engine.dispose()
    return asyncio.run(read())


def check_schema(test: unittest.TestCase, found: dict, head: str) -> None:
    test.assertIn(head, applied_revisions(found["head"]))  # later heads (0078) keep the tables
    test.assertIn(HEAD, applied_revisions(found["head"]))
    test.assertEqual(found["tables"], set(TABLES))
    for table in TABLES:
        with test.subTest(table=table):
            test.assertEqual(found["columns"][table], COLUMNS[table])
            kinds = found["constraints"][table]
            test.assertEqual(kinds.pop(f"{table}_pkey")[0], "p")
            test.assertEqual(kinds.pop(f"{table}_person_key_fkey"), ("f", "c"))
            test.assertEqual({name for name, kind in kinds.items() if kind[0] == "c"},
                             CHECKS[table])
            test.assertEqual({name for name, kind in kinds.items() if kind[0] == "u"}, set())
            test.assertEqual(set(found["indexes"][table]), INDEXES[table])
            for name, columns in INDEX_COLUMNS.items():
                if name in found["indexes"][table]:
                    test.assertIn(columns, found["indexes"][table][name])


def test_the_revision_is_the_head_and_follows_0075() -> None:
    scripts = ScriptDirectory.from_config(Config(str(SERVER / "alembic.ini")))
    revision = scripts.get_revision(HEAD)
    assert revision.revision == HEAD
    assert revision.down_revision == BEFORE
    assert HEAD in applied_revisions(scripts.get_current_head())


@requires_database
class HealthJournalSchemaTests(unittest.TestCase):
    def test_tables_columns_constraints_indexes_and_foreign_keys(self):
        check_schema(self, schema(), HEAD)


class JournalFixture(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.engine = create_async_engine(database_url())
        self.addAsyncCleanup(self.engine.dispose)
        self.person = f"journal-{uuid4().hex[:8]}"
        async with self.engine.begin() as connection:
            await connection.execute(text(
                "INSERT INTO people (key, display_name, kind) "
                "VALUES (:key, 'Journal Fixture', 'adult')"), {"key": self.person})
        self.addAsyncCleanup(self.remove_person)

    async def remove_person(self):
        async with self.engine.begin() as connection:
            await connection.execute(
                text("DELETE FROM people WHERE key = :key"), {"key": self.person})


@requires_database
class HealthJournalDataTests(JournalFixture):
    async def test_rows_take_their_defaults_and_accept_the_bounds(self):
        async with self.engine.begin() as connection:
            journal_id = await connection.scalar(text("""
                INSERT INTO health_journal (person_key, entry_on, entry)
                VALUES (:person, '2026-12-21', 'Good day') RETURNING id
            """), {"person": self.person})
            await connection.execute(text("""
                INSERT INTO health_journal (person_key, entry_on, entry, positives, negatives,
                    symptoms, mood, energy, visibility)
                VALUES (:person, '2025-01-01', :entry, ARRAY['slept'], ARRAY['rain'],
                    ARRAY['headache'], 5, 1, 'partner')
            """), {"person": self.person, "entry": "x" * 4000})
            accomplishment_id = await connection.scalar(text("""
                INSERT INTO health_accomplishments (person_key, text, achieved_on)
                VALUES (:person, 'Walked 10k', '2026-12-20') RETURNING id
            """), {"person": self.person})
            await connection.execute(text("""
                INSERT INTO health_accomplishments (person_key, text, achieved_on)
                VALUES (:person, :text, '2026-12-19')
            """), {"person": self.person, "text": "y" * 300})
            about_key = await connection.scalar(text("""
                INSERT INTO health_about (person_key, text, updated_by)
                VALUES (:person, :text, 'hale') RETURNING person_key
            """), {"person": self.person, "text": "z" * 3000})
        async with self.engine.connect() as connection:
            journal = (await connection.execute(text("""
                SELECT entry, positives, negatives, symptoms, mood, energy, visibility,
                       created_at IS NOT NULL AS stamped FROM health_journal WHERE id = :id
            """), {"id": journal_id})).mappings().one()
            full = (await connection.execute(text("""
                SELECT mood, energy, visibility FROM health_journal
                WHERE person_key = :person AND entry_on = '2025-01-01'
            """), {"person": self.person})).mappings().one()
            accomplishment = (await connection.execute(text("""
                SELECT text, created_at IS NOT NULL AS stamped
                FROM health_accomplishments WHERE id = :id
            """), {"id": accomplishment_id})).mappings().one()
            about = (await connection.execute(text("""
                SELECT text, rev, updated_by, updated_at IS NOT NULL AS stamped
                FROM health_about WHERE person_key = :person
            """), {"person": self.person})).mappings().one()
        self.assertEqual(dict(journal),
                         {"entry": "Good day", "positives": [], "negatives": [], "symptoms": [],
                          "mood": None, "energy": None, "visibility": "private",
                          "stamped": True})
        self.assertEqual(dict(full), {"mood": 5, "energy": 1, "visibility": "partner"})
        self.assertEqual(dict(accomplishment), {"text": "Walked 10k", "stamped": True})
        self.assertEqual(about_key, self.person)
        self.assertEqual(dict(about), {"text": "z" * 3000, "rev": 1, "updated_by": "hale",
                                       "stamped": True})

    async def test_checks_foreign_keys_and_primary_key_reject_invalid_rows(self):
        other = f"nobody-{uuid4().hex[:8]}"
        j = "INSERT INTO health_journal (person_key, entry_on, entry"
        a = "INSERT INTO health_accomplishments (person_key, text, achieved_on)"
        b = "INSERT INTO health_about (person_key, text"
        rejections = [
            ("empty entry", j + ") VALUES (:person, '2026-12-21', '')", {"person": self.person}),
            ("long entry", j + ") VALUES (:person, '2026-12-21', :x)",
             {"person": self.person, "x": "x" * 4001}),
            ("low mood", j + ", mood) VALUES (:person, '2026-12-21', 'e', 0)",
             {"person": self.person}),
            ("high mood", j + ", mood) VALUES (:person, '2026-12-21', 'e', 6)",
             {"person": self.person}),
            ("high energy", j + ", energy) VALUES (:person, '2026-12-21', 'e', 6)",
             {"person": self.person}),
            ("bad visibility", j + ", visibility) VALUES (:person, '2026-12-21', 'e', 'home')",
             {"person": self.person}),
            ("journal unknown person", j + ") VALUES (:other, '2026-12-21', 'e')",
             {"other": other}),
            ("empty accomplishment", a + " VALUES (:person, '', '2026-12-21')",
             {"person": self.person}),
            ("long accomplishment", a + " VALUES (:person, :x, '2026-12-21')",
             {"person": self.person, "x": "y" * 301}),
            ("accomplishment unknown person",
             a + " VALUES (:other, 'win', '2026-12-21')", {"other": other}),
            ("long about", b + ", updated_by) VALUES (:person, :x, 'user')",
             {"person": self.person, "x": "z" * 3001}),
            ("bad about author", b + ", updated_by) VALUES (:person, 'about', 'system')",
             {"person": self.person}),
            ("zero rev", b + ", rev, updated_by) VALUES (:person, 'about', 0, 'user')",
             {"person": self.person}),
            ("about unknown person", b + ", updated_by) VALUES (:other, 'about', 'user')",
             {"other": other}),
        ]
        for name, statement, parameters in rejections:
            with self.subTest(name=name):
                with self.assertRaises(IntegrityError):
                    async with self.engine.begin() as connection:
                        await connection.execute(text(statement), parameters)
        async with self.engine.begin() as connection:
            await connection.execute(text(
                "INSERT INTO health_about (person_key, text, updated_by) "
                "VALUES (:person, 'about', 'user')"), {"person": self.person})
        with self.assertRaises(IntegrityError):
            async with self.engine.begin() as connection:
                await connection.execute(text(
                    "INSERT INTO health_about (person_key, text, updated_by) "
                    "VALUES (:person, 'again', 'hale')"), {"person": self.person})

    async def test_deleting_the_person_cascades_their_journal_rows(self):
        async with self.engine.begin() as connection:
            await connection.execute(text(
                "INSERT INTO health_journal (person_key, entry_on, entry) "
                "VALUES (:person, '2026-12-21', 'Entry')"), {"person": self.person})
            await connection.execute(text(
                "INSERT INTO health_accomplishments (person_key, text, achieved_on) "
                "VALUES (:person, 'Win', '2026-12-21')"), {"person": self.person})
            await connection.execute(text(
                "INSERT INTO health_about (person_key, text, updated_by) "
                "VALUES (:person, 'About', 'user')"), {"person": self.person})
        async with self.engine.begin() as connection:
            await connection.execute(
                text("DELETE FROM people WHERE key = :person"), {"person": self.person})
        async with self.engine.connect() as connection:
            counts = [await connection.scalar(
                text(f"SELECT count(*) FROM {table} WHERE person_key = :person"),
                {"person": self.person}) for table in TABLES]
        self.assertEqual(counts, [0, 0, 0])


@requires_database
class HealthJournalRoundTripTests(unittest.TestCase):
    def test_the_migration_downgrades_and_upgrades_again_idempotently(self):
        started_at = schema()["head"]
        try:
            alembic_call("upgrade", HEAD)
            alembic_call("upgrade", HEAD)  # the revision is a no-op the second time
            check_schema(self, schema(), HEAD)

            alembic_call("downgrade", BEFORE)
            downgraded = schema()
            self.assertEqual(downgraded["head"], BEFORE)
            self.assertEqual(downgraded["tables"], set())
            self.assertTrue(all(columns == [] for columns in downgraded["columns"].values()))
            self.assertTrue(all(indexes == {} for indexes in downgraded["indexes"].values()))

            alembic_call("upgrade", HEAD)
            restored = schema()
            check_schema(self, restored, HEAD)
        finally:
            alembic_call("upgrade", started_at or "head")


if __name__ == "__main__":
    import pytest

    pytest.main([__file__])
