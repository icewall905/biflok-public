"""A correction that points at a memory is answered from the store, never by the model."""

import asyncio
import os
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from biflok import personal_memory
from biflok.conversation import Turn
from biflok.db import database_url
from biflok.identity import Principal


def test_a_correction_names_the_memory_it_points_at():
    """Turn 335 said "That is incorrect. Please delete that memory." and heard "Done"."""
    match = personal_memory.delete_command("That is incorrect. Please delete that memory.")
    assert match is not None
    assert (match[1] or "that") == "that"


def test_the_words_after_about_name_the_memory():
    match = personal_memory.delete_command("Please remove the memory about the car")
    assert match is not None
    assert match[1] == "the car"


def test_a_negated_correction_is_not_a_deletion():
    for text in ("Don't forget that memory", "I told you not to delete that memory",
                 "no, never delete that memory"):
        assert personal_memory.delete_command(text) is None, text


def test_recall_and_acknowledgements_are_not_deletions():
    for text in ("what do you remember about me", "forget about it", "delete that event"):
        assert personal_memory.delete_command(text) is None, text


@pytest.mark.skipif(os.getenv("POSTGRES_DB") != "biflok_tool_test", reason="requires disposable PostgreSQL")
def test_a_correction_with_no_memory_of_their_own_is_refused_in_words():
    """The Mia fact was a household memory, so nothing of the speaker's could match.

    Before, the turn had no memory tool and the model answered "Done — deleted it."
    """
    async def exercise():
        person = f"memory-correction-{os.urandom(4).hex()}"
        engine = create_async_engine(database_url())
        trace = SimpleNamespace(record=Mock(), diagnostic=Mock())
        try:
            async with engine.begin() as connection:
                await connection.execute(text(
                    "INSERT INTO people (key, display_name, kind) VALUES (:key, 'Fixture', 'adult')"
                ), {"key": person})
            turn = Turn(text="That is incorrect. Please delete that memory.")
            turn._principal = Principal(person, "verified", "ha_user", kind="adult")
            answer = await personal_memory.reply(turn, SimpleNamespace(db=engine), trace)
            assert answer == personal_memory.SHARED_MEMORY
            async with engine.connect() as connection:
                assert await connection.scalar(text(
                    "SELECT count(*) FROM memory_events WHERE person = :person AND kind = 'forget'"
                ), {"person": person}) == 0
        finally:
            async with engine.begin() as connection:
                await connection.execute(text("DELETE FROM memory_events WHERE person = :person"),
                                         {"person": person})
                await connection.execute(text("DELETE FROM memories WHERE person = :person"),
                                         {"person": person})
                await connection.execute(text("DELETE FROM people WHERE key = :person"),
                                         {"person": person})
            await engine.dispose()
    asyncio.run(exercise())


@pytest.mark.skipif(os.getenv("POSTGRES_DB") != "biflok_tool_test", reason="requires disposable PostgreSQL")
def test_a_correction_removes_the_memory_it_points_at():
    async def exercise():
        person = f"memory-correction-{os.urandom(4).hex()}"
        engine = create_async_engine(database_url())
        trace = SimpleNamespace(record=Mock(), diagnostic=Mock())
        try:
            async with engine.begin() as connection:
                await connection.execute(text(
                    "INSERT INTO people (key, display_name, kind) VALUES (:key, 'Fixture', 'adult')"
                ), {"key": person})
                await connection.execute(text("""
                    INSERT INTO memories (person, category, content, source_turn_id)
                    VALUES (:person, 'fact', 'The spare key is under the blue pot.', gen_random_uuid())
                """), {"person": person})
            turn = Turn(text="That is wrong, delete that memory.")
            turn._principal = Principal(person, "verified", "ha_user", kind="adult")
            answer = await personal_memory.reply(turn, SimpleNamespace(db=engine), trace)
            assert answer == personal_memory.FORGOT
            async with engine.connect() as connection:
                assert await connection.scalar(text("""
                    SELECT status FROM memories WHERE person = :person AND deleted_at IS NOT NULL
                """), {"person": person}) == "forgotten"
        finally:
            async with engine.begin() as connection:
                await connection.execute(text("DELETE FROM memory_events WHERE person = :person"),
                                         {"person": person})
                await connection.execute(text("DELETE FROM memories WHERE person = :person"),
                                         {"person": person})
                await connection.execute(text("DELETE FROM people WHERE key = :person"),
                                         {"person": person})
            await engine.dispose()
    asyncio.run(exercise())


def test_a_correction_after_a_no_is_still_a_deletion():
    from biflok.personal_memory import delete_command
    assert delete_command("No, that's wrong, delete that memory") is not None
    assert delete_command("Don't delete that memory") is None
    assert delete_command("Please don't remove the memory about Mia") is None


def test_notes_and_lists_are_not_memories():
    from biflok.personal_memory import delete_command
    for text in ("delete my note", "remove the note about milk from my shopping list", "delete that note"):
        assert delete_command(text) is None, text
