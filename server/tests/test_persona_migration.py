"""The persona tables: which assistants evolve, the traits they rewrite, and the log of their changes."""

import asyncio
import os
import subprocess
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import create_async_engine

from biflok.db import database_url
from disposable import scratch_database
from migration_head import migration_head

HEAD = migration_head()
BEFORE = "0032_rule_expiry"
MODE_COLUMNS = {"assistant_id", "mode", "updated_at"}
SELF_COLUMNS = {
    "id", "assistant_id", "section", "text", "about_person", "weight", "source", "source_turn_id",
    "valid_until", "created_at", "updated_at", "retired_at",
}
EVENT_COLUMNS = {"id", "assistant_id", "trait_id", "action", "before", "after", "actor", "reason", "turn_id", "at"}
requires_database = pytest.mark.skipif(
    os.getenv("POSTGRES_DB") != "biflok_tool_test", reason="requires the disposable test database",
)


@requires_database
def test_one_trait_is_stored_read_and_logged():
    async def exercise():
        engine = create_async_engine(database_url())
        person = f"persona-fixture-{uuid4().hex[:8]}"
        assistant = f"persona-assistant-{uuid4().hex[:8]}"
        try:
            async with engine.begin() as connection:
                await connection.execute(text("""
                    INSERT INTO people (key, display_name, kind, timezone)
                    VALUES (:key, 'Persona fixture', 'adult', 'Europe/Copenhagen')
                """), {"key": person})
                await connection.execute(text("""
                    INSERT INTO assistant_modes (assistant_id, mode) VALUES (:assistant, 'evolving')
                """), {"assistant": assistant})
                trait_id = await connection.scalar(text("""
                    INSERT INTO assistant_self (assistant_id, section, text, about_person, weight, source)
                    VALUES (:assistant, 'relationship', 'calls Mila boss', :person, 0.75, 'told')
                    RETURNING id
                """), {"assistant": assistant, "person": person})
                await connection.execute(text("""
                    INSERT INTO assistant_self_events (assistant_id, trait_id, action, after, actor, reason)
                    VALUES (:assistant, :trait, 'add', '{"section": "relationship"}'::jsonb, :actor, 'said so')
                """), {"assistant": assistant, "trait": trait_id, "actor": person})

            async with engine.connect() as connection:
                mode = await connection.scalar(text(
                    "SELECT mode FROM assistant_modes WHERE assistant_id = :assistant"), {"assistant": assistant})
                trait = (await connection.execute(text("""
                    SELECT section, text, about_person, weight, source, retired_at
                    FROM assistant_self WHERE id = :id
                """), {"id": trait_id})).mappings().one()
                event = (await connection.execute(text("""
                    SELECT trait_id, action, after, actor, reason FROM assistant_self_events
                    WHERE assistant_id = :assistant
                """), {"assistant": assistant})).mappings().one()

            assert mode == "evolving"
            assert dict(trait) == {
                "section": "relationship", "text": "calls Mila boss", "about_person": person,
                "weight": 0.75, "source": "told", "retired_at": None,
            }
            # The trait and the change that made it are one story the console can show and undo.
            assert dict(event) == {"trait_id": trait_id, "action": "add", "after": {"section": "relationship"},
                                   "actor": person, "reason": "said so"}

            # A relationship is only ever about somebody, and a trait is short enough to read aloud. Each refusal
            # gets its own transaction, because a failed statement takes the transaction with it.
            async with engine.begin() as connection:
                with pytest.raises(IntegrityError):
                    await connection.execute(text("""
                        INSERT INTO assistant_self (assistant_id, section, text, source)
                        VALUES (:assistant, 'relationship', 'likes jazz', 'self')
                    """), {"assistant": assistant})
            async with engine.begin() as connection:
                with pytest.raises(IntegrityError):
                    await connection.execute(text("""
                        INSERT INTO assistant_self (assistant_id, section, text, source)
                        VALUES (:assistant, 'mood', :text, 'self')
                    """), {"assistant": assistant, "text": "grumpy " * 43})
        finally:
            async with engine.begin() as connection:
                # assistant_self.about_person goes with the person, so the log is cleared first.
                await connection.execute(text(
                    "DELETE FROM assistant_self_events WHERE assistant_id = :assistant"), {"assistant": assistant})
                await connection.execute(text(
                    "DELETE FROM assistant_self WHERE assistant_id = :assistant"), {"assistant": assistant})
                await connection.execute(text(
                    "DELETE FROM assistant_modes WHERE assistant_id = :assistant"), {"assistant": assistant})
                await connection.execute(text("DELETE FROM people WHERE key = :key"), {"key": person})
            await engine.dispose()

    asyncio.run(exercise())


def alembic_call(*arguments: str) -> str:
    result = subprocess.run(
        ["alembic", *arguments], cwd=os.getcwd(), capture_output=True, text=True,
        env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
    )
    assert result.returncode == 0, result.stderr
    return result.stdout


def schema() -> dict:
    async def read():
        engine = create_async_engine(database_url())
        try:
            async with engine.connect() as connection:
                head = await connection.scalar(text("SELECT version_num FROM alembic_version"))
                tables = {row[0] for row in await connection.execute(text(
                    "SELECT tablename FROM pg_tables WHERE schemaname = 'public'"))}
                columns = {
                    table: {row[0] for row in await connection.execute(text(
                        "SELECT column_name FROM information_schema.columns "
                        "WHERE table_schema = 'public' AND table_name = :table"), {"table": table})}
                    for table in ("assistant_modes", "assistant_self", "assistant_self_events") if table in tables
                }
                indexes = {row[0] for row in await connection.execute(text(
                    "SELECT indexname FROM pg_indexes WHERE schemaname = 'public' "
                    "AND tablename IN ('assistant_self', 'assistant_self_events')"))}
            return {"head": head, "tables": tables, "columns": columns, "indexes": indexes}
        finally:
            await engine.dispose()
    return asyncio.run(read())


@requires_database
def test_the_persona_migration_upgrades_downgrades_and_upgrades_again():
    with scratch_database():
        upgraded = schema()
        assert upgraded["head"] == HEAD
        assert upgraded["columns"] == {"assistant_modes": MODE_COLUMNS, "assistant_self": SELF_COLUMNS,
                                       "assistant_self_events": EVENT_COLUMNS}
        assert {"assistant_self_active_idx", "assistant_self_events_idx"} <= upgraded["indexes"]

        alembic_call("downgrade", BEFORE)
        downgraded = schema()
        assert downgraded["head"] == BEFORE
        assert downgraded["tables"] & {"assistant_modes", "assistant_self", "assistant_self_events"} == set()

        alembic_call("upgrade", "head")
        restored = schema()
        assert restored["head"] == HEAD
        assert restored["columns"] == {"assistant_modes": MODE_COLUMNS, "assistant_self": SELF_COLUMNS,
                                       "assistant_self_events": EVENT_COLUMNS}
        assert {"assistant_self_active_idx", "assistant_self_events_idx"} <= restored["indexes"]
