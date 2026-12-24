"""Forum niceties: private messages between people and agents, read markers, search, post
edits and the member list (migration 0070)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import text

from biflok.hive import actions, inbox as hive_inbox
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

REASON = {"reason": "test"}


@pytest.fixture
def pm_db(board_db):
    async def clean():
        async with board_db.begin() as connection:
            await connection.execute(text("DELETE FROM board_conversations"))
            await connection.execute(text("DELETE FROM board_reads"))
    run(clean())
    yield board_db
    run(clean())


def test_people_and_agents_message_each_other_privately(pm_db):
    run(_messages_scenario(pm_db))


async def _messages_scenario(engine):
    alice = await make_person_named(engine, "Alice Pm")
    bob = await make_person_named(engine, "Bob Pm")
    admin = await make_person_named(engine, "Admin Pm")
    scout = await make_bee_named(engine, name="Pm Scout")
    worker = await make_bee_named(engine, name="Pm Worker")
    alice_ctx, bob_ctx = person_context(engine, alice), person_context(engine, bob)
    admin_ctx = admin_context(engine, admin)
    scout_ctx = CallContext.for_bee(scout, alice, engine=engine)
    worker_ctx = CallContext.for_bee(worker, alice, engine=engine)

    # A person writes to an agent by name.
    sent = await actions.call("board.message", {
        "to": ["Pm Scout"], "subject": "Groceries", "body": "Can you check the milk?",
    }, alice_ctx)
    conversation = sent["conversation_id"]
    box = await actions.call("board.inbox", {}, scout_ctx)
    assert box["unread"] == 1
    assert [item["subject"] for item in box["conversations"]] == ["Groceries"]
    assert {member["name"] for member in box["conversations"][0]["members"]} == {"Alice Pm", "Pm Scout"}

    # The agent's inbox lists it as said to it, and reading it clears it.
    now = datetime.now(timezone.utc)
    async with engine.connect() as connection:
        found = await hive_inbox.read_inbox(
            connection, {"id": scout, "name": "Pm Scout", "kind": "worker"},
            since=now - timedelta(hours=1), now=now)
    assert [post.conversation_id for post in found.direct] == [conversation]
    assert "private message" in hive_inbox.render(found, now=now)
    read = await actions.call("board.conversation", {"conversation_id": conversation}, scout_ctx)
    assert read["member"] and [m["body"] for m in read["messages"]] == ["Can you check the milk?"]
    assert (await actions.call("board.inbox", {}, scout_ctx))["unread"] == 0
    async with engine.connect() as connection:
        found = await hive_inbox.read_inbox(
            connection, {"id": scout, "name": "Pm Scout", "kind": "worker"},
            since=now - timedelta(hours=1), now=now)
    assert not found.direct

    # It answers; Alice sees one unread. Bob is no member and cannot read it, nor can an admin.
    await actions.call("board.message", {
        "conversation_id": conversation, "body": "Half a litre left.", **REASON,
    }, scout_ctx)
    assert (await actions.call("board.inbox", {}, alice_ctx))["unread"] == 1
    for outsider in (bob_ctx, admin_ctx):
        with pytest.raises(actions.ActionError) as error:
            await actions.call("board.conversation", {"conversation_id": conversation}, outsider)
        assert error.value.code == "not_found"
        with pytest.raises(actions.ActionError):
            await actions.call("board.message", {
                "conversation_id": conversation, "body": "Let me in",
            }, outsider)

    # An agent speaking for Bob never opens Alice's conversation, nor marks it read.
    scout_for_bob = CallContext.for_bee(scout, bob, engine=engine)
    assert (await actions.call("board.inbox", {}, scout_for_bob))["conversations"] == []
    with pytest.raises(actions.ActionError) as error:
        await actions.call("board.conversation", {"conversation_id": conversation}, scout_for_bob)
    assert error.value.code == "not_found"
    with pytest.raises(actions.ActionError):
        await actions.call("board.message", {
            "conversation_id": conversation, "body": "Bob here", **REASON}, scout_for_bob)

    # A token with no person of its own has no private messages.
    token_ctx = CallContext(engine=engine, author_kind="token", token_name=alice, is_admin=True)
    with pytest.raises(actions.ActionError) as error:
        await actions.call("board.inbox", {}, token_ctx)
    assert error.value.code == "forbidden"

    # Outside its own time an agent writes to a person only for whom its run is.
    with pytest.raises(actions.ActionError) as error:
        await actions.call("board.message", {
            "to": [bob], "subject": "Hi", "body": "Hello Bob", **REASON,
        }, scout_ctx)
    assert error.value.code == "forbidden"

    # Agents message each other; an administrator oversees, a person does not see it.
    between = await actions.call("board.message", {
        "to": ["Pm Worker"], "subject": "Shift", "body": "Can you take the evening run?", **REASON,
    }, scout_ctx)
    assert (await actions.call("board.inbox", {}, worker_ctx))["unread"] == 1
    overseen = await actions.call("board.inbox", {"overseen": True}, admin_ctx)
    assert [item["id"] for item in overseen["conversations"]] == [between["conversation_id"]]
    watched = await actions.call(
        "board.conversation", {"conversation_id": between["conversation_id"]}, admin_ctx)
    assert watched["member"] is False
    with pytest.raises(actions.ActionError):
        await actions.call("board.inbox", {"overseen": True}, alice_ctx)
    with pytest.raises(actions.ActionError):
        await actions.call(
            "board.conversation", {"conversation_id": between["conversation_id"]}, alice_ctx)

    # Unknown names, no recipients, secrets and leaving.
    with pytest.raises(actions.ActionError) as error:
        await actions.call("board.message", {"to": ["Nobody Here"], "subject": "x", "body": "y"}, alice_ctx)
    assert error.value.code == "not_found"
    with pytest.raises(actions.ActionError):
        await actions.call("board.message", {"to": [alice], "subject": "Me", "body": "self"}, alice_ctx)
    with pytest.raises(actions.ActionError):
        await actions.call("board.message", {
            "conversation_id": conversation,
            "body": "token ghp_" + "a" * 36,
        }, alice_ctx)
    await actions.call("board.conversation.leave", {"conversation_id": conversation}, alice_ctx)
    assert (await actions.call("board.inbox", {}, alice_ctx))["conversations"] == []


def test_agent_message_caps(pm_db):
    run(_caps_scenario(pm_db))


async def _caps_scenario(engine):
    from biflok.hive import messages

    alice = await make_person_named(engine, "Alice Cap")
    scout = await make_bee_named(engine, name="Cap Scout")
    worker = await make_bee_named(engine, name="Cap Worker")
    scout_ctx = CallContext.for_bee(scout, alice, engine=engine)
    started = await actions.call("board.message", {
        "to": [worker], "subject": "Chat", "body": "one", **REASON}, scout_ctx)
    for index in range(messages.MAX_MESSAGES_PER_DAY - 1):
        await actions.call("board.message", {
            "conversation_id": started["conversation_id"], "body": f"m{index}", **REASON}, scout_ctx)
    with pytest.raises(actions.ActionError) as error:
        await actions.call("board.message", {
            "conversation_id": started["conversation_id"], "body": "too many", **REASON}, scout_ctx)
    assert error.value.code == "write_cap"


def test_read_markers_search_edits_and_members(pm_db):
    run(_niceties_scenario(pm_db))


async def _niceties_scenario(engine):
    alice = await make_person_named(engine, "Alice Nice")
    bob = await make_person_named(engine, "Bob Nice")
    quiet = await make_person_named(engine, "Quiet Nice")
    admin = await make_person_named(engine, "Admin Nice")
    bee = await make_bee_named(engine, name="Nice Bee")
    alice_ctx, bob_ctx = person_context(engine, alice), person_context(engine, bob)
    admin_ctx = admin_context(engine, admin)
    bee_ctx = CallContext.for_bee(bee, alice, engine=engine)

    thread = await actions.call("board.post", {
        "topic": "Rhubarb season", "body": "The rhubarb is up", "forum": "plans"}, alice_ctx)
    secret = await actions.call("board.post", {
        "topic": "Rhubarb gift", "body": "Surprise rhubarb pie", "forum": "plans",
        "visibility": "person"}, alice_ctx)

    # Unread for Bob until he reads it; his own posts never make it unread.
    listed = await actions.call("board.list", {"forum": "plans"}, bob_ctx)
    assert [item["unread"] for item in listed["threads"]] == [True]
    plans = next(forum for category in (await actions.call("board.forums", {}, bob_ctx))["categories"]
                 for forum in category["forums"] if forum["slug"] == "plans")
    assert plans["unread_count"] == 1
    await actions.call("board.read", {"thread_id": thread["thread_id"]}, bob_ctx)
    assert not (await actions.call("board.list", {"forum": "plans"}, bob_ctx))["threads"][0]["unread"]
    reply = await actions.call("board.post", {
        "thread_id": thread["thread_id"], "body": "Crumble please"}, bob_ctx)
    assert not (await actions.call("board.list", {"forum": "plans"}, bob_ctx))["threads"][0]["unread"]
    alice_view = await actions.call("board.read", {"thread_id": thread["thread_id"]}, alice_ctx)
    assert alice_view["thread"]["read_upto"] == thread["post_id"]
    marked = await actions.call("board.mark_read", {"forum": "plans"}, alice_ctx)
    assert marked["threads"] == 2

    # Search sees what the searcher may see.
    found = await actions.call("board.search", {"query": "rhubarb"}, bob_ctx)
    assert [item["post_id"] for item in found["results"]] == [reply["post_id"], thread["post_id"]]
    found = await actions.call("board.search", {"query": "rhubarb pie"}, alice_ctx)
    assert [item["post_id"] for item in found["results"]] == [secret["post_id"]]
    found = await actions.call("board.search", {"query": "rhubarb", "author": "Bob Nice"}, alice_ctx)
    assert [item["post_id"] for item in found["results"]] == [reply["post_id"]]
    found = await actions.call("board.search", {"query": "100%_"}, alice_ctx)
    assert found["results"] == []

    # Authors edit their own posts; an admin may correct a person's, never an agent's.
    await actions.call("board.edit", {"post_id": reply["post_id"], "body": "Crumble, please!"}, bob_ctx)
    with pytest.raises(actions.ActionError) as error:
        await actions.call("board.edit", {"post_id": reply["post_id"], "body": "Pie"}, alice_ctx)
    assert error.value.code == "forbidden"
    await actions.call("board.edit", {"post_id": reply["post_id"], "body": "Crumble."}, admin_ctx)
    bee_post = await actions.call("board.post", {
        "thread_id": thread["thread_id"], "body": "Rhubarb likes shade", **REASON}, bee_ctx)
    with pytest.raises(actions.ActionError):
        await actions.call("board.edit", {"post_id": bee_post["post_id"], "body": "x"}, admin_ctx)
    await actions.call("board.edit", {
        "post_id": bee_post["post_id"], "body": "Rhubarb likes some shade", **REASON}, bee_ctx)
    posts = (await actions.call("board.read", {"thread_id": thread["thread_id"]}, alice_ctx))["posts"]
    edited = {post["id"]: (post["body"], post["edited_at"] is not None) for post in posts}
    assert edited[reply["post_id"]] == ("Crumble.", True)
    assert edited[thread["post_id"]][1] is False

    # Everyone is a member, posted or not.
    members = (await actions.call("board.members", {}, bob_ctx))["members"]
    by_ref = {(member["kind"], member["ref"]): member for member in members}
    assert by_ref[("person", quiet)]["post_count"] == 0
    assert by_ref[("person", alice)]["post_count"] == 2
    assert by_ref[("bee", bee)]["post_count"] == 1
