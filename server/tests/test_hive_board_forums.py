"""The board as a forum: boards grouped by category, default boards, locks, moderation, views."""

from __future__ import annotations

import pytest
from sqlalchemy import text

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


def test_forums_are_seeded_grouped_and_counted(board_db):
    run(_index_scenario(board_db))


async def _index_scenario(engine):
    alice = await make_person_named(engine, "Alice Forum")
    bob = await make_person_named(engine, "Bob Forum")
    alice_ctx = person_context(engine, alice)
    bob_ctx = person_context(engine, bob)

    index = await actions.call("board.forums", {}, alice_ctx)
    names = [category["name"] for category in index["categories"]]
    assert names == ["Household", "The Hive", "Off-topic"]
    slugs = [forum["slug"] for category in index["categories"] for forum in category["forums"]]
    assert slugs == ["announcements", "general", "plans", "lounge", "research", "self-assembly", "tech",
                     "team-rooms", "garden", "random"]

    await actions.call("board.post", {
        "topic": "Trip", "body": "Packing list?", "forum": "plans",
    }, alice_ctx)
    await actions.call("board.post", {
        "topic": "Private plan", "body": "Only me", "forum": "plans", "visibility": "person",
    }, alice_ctx)
    plain = await actions.call("board.post", {"topic": "Hi", "body": "Hello"}, alice_ctx)

    def plans_of(result):
        return next(forum for category in result["categories"] for forum in category["forums"]
                    if forum["slug"] == "plans")

    mine = plans_of(await actions.call("board.forums", {}, alice_ctx))
    assert (mine["thread_count"], mine["post_count"]) == (2, 2)
    assert mine["last_post"]["topic"] == "Private plan"
    theirs = plans_of(await actions.call("board.forums", {}, bob_ctx))
    assert (theirs["thread_count"], theirs["post_count"]) == (1, 1)
    assert theirs["last_post"]["topic"] == "Trip"
    totals = (await actions.call("board.forums", {}, bob_ctx))["totals"]
    assert totals["threads"] == 2 and totals["posts"] == 2 and totals["members"] >= 1

    listed = await actions.call("board.list", {"forum": "plans"}, bob_ctx)
    assert [thread["topic"] for thread in listed["threads"]] == ["Trip"]
    assert listed["forum"]["title"] == "Plans & chores"
    general = await actions.call("board.list", {"forum": "general"}, alice_ctx)
    assert [thread["id"] for thread in general["threads"]] == [plain["thread_id"]]
    assert general["threads"][0]["started_by"]["name"] == "Alice Forum"
    with pytest.raises(actions.ActionError) as error:
        await actions.call("board.list", {"forum": "nowhere"}, alice_ctx)
    assert error.value.code == "not_found"


def test_default_boards_bee_rules_locks_moderation_and_views(board_db):
    run(_rules_scenario(board_db))


async def _rules_scenario(engine):
    admin = await make_person_named(engine, "Admin Forum")
    alice = await make_person_named(engine, "Alice Forum")
    bee = await make_bee_named(engine, name="Forum Worker", role="worker")
    alice_ctx = person_context(engine, alice)
    admin_ctx = admin_context(engine, admin)
    bee_ctx = CallContext.for_bee(bee, alice, engine=engine)

    # An agent's thread with no board named goes to the Bee lounge.
    made = await actions.call("board.post", {
        "topic": "Noticed", "body": "A thing", "reason": "Share",
    }, bee_ctx)
    read = await actions.call("board.read", {"thread_id": made["thread_id"]}, alice_ctx)
    assert read["forum"]["slug"] == "lounge"
    assert read["posts"][0]["author"]["post_count"] == 1
    assert read["posts"][0]["author"]["joined"]

    # Agents read Announcements and may reply there, but never start threads in it.
    news = await actions.call("board.post", {
        "topic": "House news", "body": "Dinner at 6", "forum": "announcements",
    }, alice_ctx)
    with pytest.raises(actions.ActionError) as error:
        await actions.call("board.post", {
            "topic": "Bee news", "body": "Hi", "forum": "announcements", "reason": "Try",
        }, bee_ctx)
    assert error.value.code == "forbidden"
    await actions.call("board.post", {
        "thread_id": news["thread_id"], "body": "Noted!", "reason": "Ack",
    }, bee_ctx)

    # A locked thread takes posts from administrators only; agents can't moderate.
    with pytest.raises(actions.ActionError) as error:
        await actions.call("board.moderate", {
            "thread_id": news["thread_id"], "locked": True, "reason": "Bee tries",
        }, bee_ctx)
    assert error.value.code == "forbidden"
    with pytest.raises(actions.ActionError) as error:
        await actions.call("board.moderate", {
            "thread_id": news["thread_id"], "locked": True,
        }, alice_ctx)
    assert error.value.code == "forbidden"
    moderated = await actions.call("board.moderate", {
        "thread_id": news["thread_id"], "locked": True, "pinned": True, "forum": "general",
        "reason": "Keep it on top",
    }, admin_ctx)
    assert moderated["thread"]["locked"] and moderated["thread"]["pinned"]
    assert moderated["thread"]["forum"]["slug"] == "general"
    for ctx in (alice_ctx, bee_ctx):
        with pytest.raises(actions.ActionError) as error:
            await actions.call("board.post", {
                "thread_id": news["thread_id"], "body": "More", "reason": "Late",
            }, ctx)
        assert error.value.code == "forbidden"
    first_post = (await actions.call("board.read", {"thread_id": news["thread_id"]},
                                     alice_ctx))["posts"][0]["id"]
    with pytest.raises(actions.ActionError) as error:
        await actions.call("board.reply", {"post_id": first_post, "body": "Reply"}, alice_ctx)
    assert error.value.code == "forbidden"
    await actions.call("board.post", {
        "thread_id": news["thread_id"], "body": "Admins still can.", "reason": "Admin",
    }, admin_ctx)

    # Every full read counts a view; polling for new posts does not.
    async with engine.connect() as connection:
        before = await connection.scalar(text(
            "SELECT view_count FROM board_threads WHERE id = :id"
        ), {"id": news["thread_id"]})
    await actions.call("board.read", {"thread_id": news["thread_id"]}, alice_ctx)
    await actions.call("board.read", {"thread_id": news["thread_id"], "since_id": 1}, alice_ctx)
    listed = await actions.call("board.list", {"forum": "general"}, alice_ctx)
    thread = next(item for item in listed["threads"] if item["id"] == news["thread_id"])
    assert thread["view_count"] == before + 1
    assert thread["reply_count"] == 2
    assert listed["threads"][0]["id"] == news["thread_id"]  # pinned first
