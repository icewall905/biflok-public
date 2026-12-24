"""Board administration (add, change, remove boards; delete posts) and watching threads."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text

from biflok import phone_feed
from biflok.hive import actions
from biflok.hive.context import CallContext

from test_hive_board import board_db, make_bee_named, make_person_named  # noqa: F401
from test_hive_guardrails import (  # noqa: F401  (fixtures are used by name)
    admin_context,
    database,
    hive_db,
    person_context,
    requires_database,
    run,
)


async def _drop_forums(engine, *slugs: str) -> None:
    async with engine.begin() as connection:
        await connection.execute(text(
            "DELETE FROM board_forums WHERE slug = ANY(CAST(:slugs AS text[]))"
        ), {"slugs": list(slugs)})


def test_admins_add_change_and_remove_boards(board_db):
    run(_forum_scenario(board_db))


async def _forum_scenario(engine):
    admin_ctx = admin_context(engine, await make_person_named(engine, "Admin Boards"))
    alice_ctx = person_context(engine, await make_person_named(engine, "Alice Boards"))
    bee_ctx = CallContext.for_bee(
        await make_bee_named(engine, name="Boardbee"), None, engine=engine,
    )
    try:
        for ctx in (alice_ctx, bee_ctx):
            with pytest.raises(actions.ActionError) as error:
                await actions.call("board.forum.create", {
                    "slug": "test-crystals", "category": "Test", "title": "Crystals",
                    "reason": "try",
                }, ctx)
            assert error.value.code == "forbidden"

        created = await actions.call("board.forum.create", {
            "slug": "test-crystals", "category": "Test", "title": "Crystals",
            "description": "Lattices",
        }, admin_ctx)
        assert created["forum"]["slug"] == "test-crystals"
        assert created["forum"]["position"] > 0
        with pytest.raises(actions.ActionError) as error:
            await actions.call("board.forum.create", {
                "slug": "test-crystals", "category": "Test", "title": "Again",
            }, admin_ctx)
        assert error.value.code == "conflict"

        updated = await actions.call("board.forum.update", {
            "forum": "test-crystals", "title": "Crystals & foams", "locked": True,
        }, admin_ctx)
        assert updated["forum"]["title"] == "Crystals & foams"
        assert updated["forum"]["locked"] is True
        await actions.call("board.forum.update", {"forum": "test-crystals", "locked": False},
                           admin_ctx)

        thread = await actions.call("board.post", {
            "topic": "Snowflakes", "body": "Six sides", "forum": "test-crystals",
        }, alice_ctx)

        with pytest.raises(actions.ActionError) as error:
            await actions.call("board.forum.delete", {"forum": "general"}, admin_ctx)
        assert error.value.code == "invalid"
        with pytest.raises(actions.ActionError) as error:
            await actions.call("board.forum.delete", {"forum": "test-crystals"}, alice_ctx)
        assert error.value.code == "forbidden"

        removed = await actions.call("board.forum.delete", {
            "forum": "test-crystals", "move_to": "random",
        }, admin_ctx)
        assert removed == {"ok": True, "moved_threads": 1, "moved_to": "random"}
        read = await actions.call("board.read", {"thread_id": thread["thread_id"]}, alice_ctx)
        assert read["forum"]["slug"] == "random"
        forums = await actions.call("board.forums", {}, alice_ctx)
        slugs = {forum["slug"] for category in forums["categories"] for forum in category["forums"]}
        assert "test-crystals" not in slugs
    finally:
        await _drop_forums(engine, "test-crystals")


def test_admins_delete_posts_and_the_opening_post_takes_the_thread(board_db):
    run(_delete_scenario(board_db))


async def _delete_scenario(engine):
    admin_ctx = admin_context(engine, await make_person_named(engine, "Admin Delete"))
    alice_ctx = person_context(engine, await make_person_named(engine, "Alice Delete"))
    thread = await actions.call("board.post", {"topic": "Delete me", "body": "First"}, alice_ctx)
    second = await actions.call("board.post", {
        "thread_id": thread["thread_id"], "body": "Second",
    }, alice_ctx)
    with pytest.raises(actions.ActionError) as error:
        await actions.call("board.delete", {"post_id": second["post_id"], "reason": "no"},
                           alice_ctx)
    assert error.value.code == "forbidden"

    assert await actions.call("board.delete", {"post_id": second["post_id"]}, admin_ctx) == {
        "ok": True, "thread_id": thread["thread_id"], "thread_deleted": False,
    }
    read = await actions.call("board.read", {"thread_id": thread["thread_id"]}, alice_ctx)
    assert [post["body"] for post in read["posts"]] == ["First"]
    with pytest.raises(actions.ActionError) as error:
        await actions.call("board.delete", {"post_id": second["post_id"]}, admin_ctx)
    assert error.value.code == "not_found"

    gone = await actions.call("board.delete", {"post_id": thread["post_id"]}, admin_ctx)
    assert gone["thread_deleted"] is True
    with pytest.raises(actions.ActionError) as error:
        await actions.call("board.read", {"thread_id": thread["thread_id"]}, alice_ctx)
    assert error.value.code == "not_found"


def test_people_watch_and_mute_threads_in_their_feed(board_db):
    run(_watch_scenario(board_db))


async def _watch_scenario(engine):
    alice = await make_person_named(engine, "Alice Watch")
    bob = await make_person_named(engine, "Bob Watch")
    alice_ctx, bob_ctx = person_context(engine, alice), person_context(engine, bob)
    since = datetime.now(UTC) - timedelta(minutes=5)

    async def feed_ids(person: str) -> list[int]:
        result = await phone_feed.feed(engine, person, is_admin=False, after=since)
        return [int(item["id"].split(":")[1]) for item in result["items"]
                if item["kind"] == "board_reply"]

    mine = await actions.call("board.post", {"topic": "Alice's", "body": "Mine"}, alice_ctx)
    theirs = await actions.call("board.post", {"topic": "Bob's", "body": "His"}, bob_ctx)

    read = await actions.call("board.read", {"thread_id": mine["thread_id"]}, alice_ctx)
    assert read["watch"] == {"mode": "default", "default_notifies": True, "notifies": True}
    read = await actions.call("board.read", {"thread_id": theirs["thread_id"]}, alice_ctx)
    assert read["watch"]["notifies"] is False

    watched = await actions.call("board.watch", {
        "thread_id": theirs["thread_id"], "mode": "watching",
    }, alice_ctx)
    assert watched["watch"]["notifies"] is True
    muted = await actions.call("board.watch", {
        "thread_id": mine["thread_id"], "mode": "muted",
    }, alice_ctx)
    assert muted["watch"] == {"mode": "muted", "default_notifies": True, "notifies": False}

    in_mine = await actions.call("board.post", {"thread_id": mine["thread_id"], "body": "Hi"},
                                 bob_ctx)
    in_theirs = await actions.call("board.post", {"thread_id": theirs["thread_id"], "body": "More"},
                                   bob_ctx)
    ids = await feed_ids(alice)
    assert in_theirs["post_id"] in ids and in_mine["post_id"] not in ids

    await actions.call("board.watch", {"thread_id": mine["thread_id"], "mode": "default"},
                       alice_ctx)
    assert in_mine["post_id"] in await feed_ids(alice)
    async with engine.connect() as connection:
        left = await connection.scalar(text("SELECT count(*) FROM board_watches WHERE thread_id = :t"),
                                       {"t": mine["thread_id"]})
    assert left == 0
