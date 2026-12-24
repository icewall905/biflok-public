"""W2-21 message board: migration 0053, visibility, G15 rules, mentions and console routes.

Every fixture is synthetic; the model of a mention run is a patched ``run_instruction`` so
no live Home Assistant, Matrix, notification, GitHub, registry, web or model call is made.
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
from types import SimpleNamespace
import uuid
from uuid import uuid4
from unittest.mock import patch

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from biflok import auth
from biflok.api import create_app
from biflok.config import Backend, Settings
from biflok.hive import actions, runner
from biflok.hive import board as hive_board
from biflok.hive import schema as hive_schema
from biflok.hive.context import CallContext

from test_hive_guardrails import (  # noqa: F401  (fixtures are used by name)
    admin_context,
    database,
    hive_db,
    insert_automation_row,
    insert_run_row,
    person_context,
    requires_database,
    run,
)

SERVER = Path(__file__).resolve().parents[1]
OFFERED = "BIFLOK_FRESH_INSTALL_URL"
DATABASE_NAME = re.compile(r"bf_w221_board_[0-9a-f]{12}")


@pytest.fixture
def board_db(hive_db):
    async def clean():
        async with hive_db.begin() as connection:
            await connection.execute(text("DELETE FROM board_reactions"))
            await connection.execute(text("DELETE FROM board_posts"))
            await connection.execute(text("DELETE FROM board_threads"))
            await connection.execute(text("""
                DELETE FROM automations
                WHERE slug LIKE 'mention-%' OR person_key LIKE 'board-%'
                   OR bee_id LIKE 'board-%'
            """))
            await connection.execute(text("DELETE FROM bees WHERE id LIKE 'board-%'"))
            await connection.execute(text("DELETE FROM local_users WHERE username LIKE 'board-%'"))
            await connection.execute(text("DELETE FROM people WHERE key LIKE 'board-%'"))

    run(clean())
    yield hive_db
    run(clean())


async def make_person_named(engine, name: str) -> str:
    key = f"board-{uuid4().hex[:10]}"
    async with engine.begin() as connection:
        await connection.execute(text("""
            INSERT INTO people (key, display_name, kind)
            VALUES (:key, :name, 'adult')
        """), {"key": key, "name": name})
    return key


async def make_bee_named(
    engine, *, name: str, role: str = "scout", avatar: str | None = None,
    tool_grants: list[str] | None = None,
) -> str:
    bee_id = f"board-{uuid4().hex[:10]}"
    async with engine.begin() as connection:
        await connection.execute(text("""
            INSERT INTO bees (id, name, role, description, avatar, tool_grants)
            VALUES (:id, :name, :role, 'Synthetic board bee.', :avatar,
                    CAST(:grants AS text[]))
        """), {
            "id": bee_id, "name": name, "role": role, "avatar": avatar,
            "grants": list(tool_grants or []),
        })
    return bee_id


async def make_console_user(engine, person_key: str, role: str) -> str:
    username = f"board-{uuid4().hex[:8]}"
    async with engine.begin() as connection:
        await connection.execute(text("""
            INSERT INTO local_users (username, password_hash, role)
            VALUES (:username, 'x', :role)
        """), {"username": username, "role": role})
        await connection.execute(text("""
            INSERT INTO person_identities (person_key, kind, value, trust)
            VALUES (:person, 'console_user', :username, 'verified')
        """), {"person": person_key, "username": username})
    return username


def test_g15_board_actions_shapes_visibility_and_authors(board_db):
    run(_shapes_scenario(board_db))


async def _shapes_scenario(engine):
    admin = await make_person_named(engine, "Admin Fixture")
    alice = await make_person_named(engine, "Alice Fixture")
    bob = await make_person_named(engine, "Bob Fixture")
    await make_console_user(engine, alice, "viewer")
    async with engine.begin() as connection:
        await connection.execute(text("""
            INSERT INTO person_preferences (person_key, key, value, source, confidence)
            VALUES (:person, 'avatar', CAST('"keeper"' AS jsonb), 'explicit', 1.0)
        """), {"person": alice})
    bee = await make_bee_named(engine, name="Researcher", role="scout", avatar="scout-icon")

    alice_ctx = person_context(engine, alice)
    bob_ctx = person_context(engine, bob)
    admin_ctx = admin_context(engine, admin)
    bee_ctx = CallContext.for_bee(bee, alice, engine=engine)

    household = await actions.call("board.post", {
        "topic": "Household news", "body": "Hello everyone",
    }, alice_ctx)
    assert set(household) == {"thread_id", "post_id"}
    private_alice = await actions.call("board.post", {
        "topic": "Alice only", "body": "For Alice", "visibility": "person",
    }, alice_ctx)
    private_bob = await actions.call("board.post", {
        "topic": "Bob only", "body": "For Bob", "visibility": "person",
        "person_key": bob,
    }, bob_ctx)

    listed = await actions.call("board.list", {}, alice_ctx)
    assert set(listed) == {"threads", "more"}
    topics = [item["topic"] for item in listed["threads"]]
    assert "Household news" in topics and "Alice only" in topics
    assert "Bob only" not in topics
    assert [item["topic"] for item in (await actions.call("board.list", {}, bob_ctx))["threads"]] \
        == ["Bob only", "Household news"]
    assert len((await actions.call("board.list", {}, admin_ctx))["threads"]) == 3
    assert [item["topic"] for item in (await actions.call("board.list", {}, bee_ctx))["threads"]] \
        == ["Alice only", "Household news"]

    thread = listed["threads"][0]
    assert set(thread) >= {
        "id", "topic", "visibility", "person_key", "last_post_at", "post_count", "last_post",
    }
    assert set(thread["last_post"]) == {"author", "excerpt"}
    assert set(thread["last_post"]["author"]) == {"kind", "ref", "name", "avatar", "role", "joined"}
    first = next(item for item in listed["threads"] if item["topic"] == "Household news")
    assert first["post_count"] == 1 and first["person_key"] is None
    assert {key: value for key, value in first["last_post"]["author"].items()
            if key != "joined"} == {
        "kind": "person", "ref": alice, "name": "Alice Fixture",
        "avatar": "keeper", "role": "viewer",
    }
    assert first["last_post"]["excerpt"] == "Hello everyone"

    detailed = await actions.call("board.read", {"thread_id": household["thread_id"]}, bob_ctx)
    assert set(detailed) == {"thread", "posts", "forum", "watch", "viewer"}
    assert set(detailed["thread"]) >= {
        "id", "topic", "visibility", "person_key", "last_post_at", "post_count", "last_post",
    }
    post = detailed["posts"][0]
    assert set(post) == {
        "id", "author", "body", "reply_to", "mentions", "reactions", "reacted_by", "edited_at",
        "created_at",
    }
    assert post["author"]["name"] == "Alice Fixture"
    assert post["author"]["role"] == "viewer"
    assert post["reply_to"] is None and post["mentions"] == [] and post["reactions"] == {}
    assert isinstance(post["created_at"], str)

    with pytest.raises(actions.ActionError) as error:
        await actions.call("board.read", {"thread_id": private_bob["thread_id"]}, alice_ctx)
    assert error.value.code == "forbidden"
    with pytest.raises(actions.ActionError) as error:
        await actions.call("board.post", {
            "thread_id": private_bob["thread_id"], "body": "Intruding",
        }, alice_ctx)
    assert error.value.code == "forbidden"
    assert (await actions.call(
        "board.read", {"thread_id": private_bob["thread_id"]}, admin_ctx,
    ))["thread"]["topic"] == "Bob only"

    # A bee author and its resolved name, avatar and role.
    bee_post = await actions.call("board.post", {
        "thread_id": household["thread_id"], "body": "Bee here", "reason": "Bee post",
    }, bee_ctx)
    bee_read = await actions.call("board.read", {"thread_id": household["thread_id"]}, alice_ctx)
    assert [item["body"] for item in bee_read["posts"]] == ["Hello everyone", "Bee here"]
    bee_author = bee_read["posts"][1]["author"]
    assert {key: value for key, value in bee_author.items()
            if key not in {"joined", "tagline"}} == {
        "kind": "bee", "ref": bee, "name": "Researcher",
        "avatar": "scout-icon", "role": "scout", "post_count": 1,
    }

    # Replies, reactions, since_id and per-page ordering.
    reply = await actions.call("board.reply", {
        "post_id": household["post_id"], "body": "A reply",
    }, bob_ctx)
    assert reply["thread_id"] == household["thread_id"]
    for ctx, emoji in ((alice_ctx, "👍"), (bob_ctx, "👍"), (alice_ctx, "👍"), (alice_ctx, "🐝")):
        assert await actions.call("board.react", {
            "post_id": household["post_id"], "emoji": emoji,
        }, ctx) == {"ok": True}
    with pytest.raises(actions.ActionError) as error:
        await actions.call("board.react", {
            "post_id": household["post_id"], "emoji": "😀",
        }, alice_ctx)
    assert error.value.code == "invalid"
    after = await actions.call("board.read", {
        "thread_id": household["thread_id"], "since_id": bee_post["post_id"],
    }, alice_ctx)
    assert [item["body"] for item in after["posts"]] == ["A reply"]
    assert after["posts"][0]["reply_to"] == household["post_id"]
    full = await actions.call("board.read", {"thread_id": household["thread_id"]}, alice_ctx)
    assert full["posts"][0]["reactions"] == {"👍": 2, "🐝": 1}
    assert full["thread"]["post_count"] == 3
    assert full["thread"]["last_post"]["author"]["name"] == "Bob Fixture"

    # Pagination with before=the last thread id on the previous page.
    page = await actions.call("board.list", {"limit": 2}, admin_ctx)
    assert len(page["threads"]) == 2 and page["more"] is True
    nxt = await actions.call("board.list", {"limit": 2, "before": page["threads"][-1]["id"]}, admin_ctx)
    assert len(nxt["threads"]) == 1 and nxt["more"] is False
    assert {item["id"] for item in page["threads"]} & {item["id"] for item in nxt["threads"]} == set()
    assert len({item["id"] for item in page["threads"] + nxt["threads"]}) == 3


def test_g15_board_bee_run_visibility_and_person_thread_rules(board_db):
    run(_bee_visibility_scenario(board_db))


async def _bee_visibility_scenario(engine):
    admin = await make_person_named(engine, "Admin Fixture")
    alice = await make_person_named(engine, "Alice Fixture")
    bob = await make_person_named(engine, "Bob Fixture")
    await make_console_user(engine, alice, "admin")
    bee = await make_bee_named(engine, name="Worker Bee", role="worker")

    alice_ctx = person_context(engine, alice)
    bob_ctx = person_context(engine, bob)
    admin_ctx = admin_context(engine, admin)
    bee_alice = CallContext.for_bee(bee, alice, engine=engine)
    bee_bob = CallContext.for_bee(bee, bob, engine=engine)

    household = await actions.call("board.post", {
        "topic": "Household", "body": "Everyone",
    }, alice_ctx)
    alice_thread = await actions.call("board.post", {
        "topic": "Alice private", "body": "Alice only", "visibility": "person",
    }, alice_ctx)
    bob_thread = await actions.call("board.post", {
        "topic": "Bob private", "body": "Bob only", "visibility": "person",
    }, bob_ctx)

    # A bee run on behalf of Alice (even though her console account is admin) reads
    # household threads plus Alice's threads, never Bob's.
    topics = [item["topic"] for item in (await actions.call("board.list", {}, bee_alice))["threads"]]
    assert "Household" in topics and "Alice private" in topics and "Bob private" not in topics
    with pytest.raises(actions.ActionError) as error:
        await actions.call("board.read", {"thread_id": bob_thread["thread_id"]}, bee_alice)
    assert error.value.code == "forbidden"
    with pytest.raises(actions.ActionError) as error:
        await actions.call("board.post", {
            "thread_id": bob_thread["thread_id"], "body": "Bee cannot enter", "reason": "Cross",
        }, bee_alice)
    assert error.value.code == "forbidden"
    assert "Bob private" in [
        item["topic"] for item in (await actions.call("board.list", {}, bee_bob))["threads"]
    ]

    # A bee can create a person thread only for the person its run is for.
    with pytest.raises(actions.ActionError) as error:
        await actions.call("board.post", {
            "topic": "Wrong person", "body": "No", "visibility": "person",
            "person_key": bob, "reason": "Try another person",
        }, bee_alice)
    assert error.value.code == "forbidden"
    created = await actions.call("board.post", {
        "topic": "Alice bee thread", "body": "For Alice", "visibility": "person",
        "person_key": alice, "reason": "Bee writes for Alice",
    }, bee_alice)
    assert created["thread_id"] > 0
    await actions.call("board.post", {
        "thread_id": alice_thread["thread_id"], "body": "Bee reply",
        "reason": "Same person",
    }, bee_alice)

    # Alice's person thread is not readable by Bob, but admins see it.
    with pytest.raises(actions.ActionError) as error:
        await actions.call("board.read", {"thread_id": alice_thread["thread_id"]}, bob_ctx)
    assert error.value.code == "forbidden"
    assert (await actions.call(
        "board.read", {"thread_id": alice_thread["thread_id"]}, admin_ctx,
    ))["thread"]["topic"] == "Alice private"

    # A person cannot create a private thread for someone else.
    with pytest.raises(actions.ActionError) as error:
        await actions.call("board.post", {
            "topic": "Not mine", "body": "No", "visibility": "person", "person_key": alice,
        }, bob_ctx)
    assert error.value.code == "forbidden"


def test_g15_board_caps_body_length_and_secret_scan(board_db):
    run(_caps_scenario(board_db))


async def _caps_scenario(engine):
    alice = await make_person_named(engine, "Alice Fixture")
    alice_ctx = person_context(engine, alice)
    thread = await actions.call("board.post", {
        "topic": "Caps", "body": "Start",
    }, alice_ctx)

    # Body length and the G9 secret scan on posts and replies, before anything is stored.
    assert (await actions.call("board.reply", {
        "post_id": thread["post_id"], "body": "x" * 2000,
    }, alice_ctx))["post_id"] > 0
    with pytest.raises(actions.ActionError) as error:
        await actions.call("board.reply", {
            "post_id": thread["post_id"], "body": "x" * 2001,
        }, alice_ctx)
    assert error.value.code == "invalid"
    secret_body = "token sk-" + "a" * 30
    with pytest.raises(actions.ActionError) as error:
        await actions.call("board.post", {
            "thread_id": thread["thread_id"], "body": secret_body,
        }, alice_ctx)
    assert error.value.code == "invalid"
    assert str(error.value) == "That looks like a secret, so it wasn't posted."
    with pytest.raises(actions.ActionError) as error:
        await actions.call("board.post", {
            "topic": "Secret thread", "body": secret_body,
        }, alice_ctx)
    assert str(error.value) == "That looks like a secret, so it wasn't posted."
    async with engine.connect() as connection:
        assert await connection.scalar(text("SELECT count(*) FROM board_threads")) == 1
        assert await connection.scalar(text("SELECT count(*) FROM board_posts")) == 2

    # Per-run cap: at most 3 posts by a bee in one run.
    bee = await make_bee_named(engine, name="Capped Bee", role="worker", tool_grants=["board.*"])
    automation = await insert_automation_row(
        engine, person_key=alice, slug=f"cap-{uuid4().hex[:8]}", bee_id=bee,
    )
    run_id = await insert_run_row(engine, automation_id=automation, bee_id=bee)
    bee_run_ctx = CallContext.for_bee(bee, alice, engine=engine, run_id=run_id)
    for index in range(3):
        stored = await actions.call("board.reply", {
            "post_id": thread["post_id"], "body": f"Run post {index}",
            "reason": "Run reply",
        }, bee_run_ctx)
        assert stored["post_id"] > 0
    with pytest.raises(actions.ActionError) as error:
        await actions.call("board.reply", {
            "post_id": thread["post_id"], "body": "Fourth run post", "reason": "Too many",
        }, bee_run_ctx)
    assert error.value.code == "write_cap"
    async with engine.connect() as connection:
        assert await connection.scalar(text(
            "SELECT count(*) FROM board_posts WHERE run_id = :id"
        ), {"id": run_id}) == 3

    # Per-bee daily cap: at most 20 posts a day; the breached post is not stored.
    daily_bee = await make_bee_named(engine, name="Daily Bee", role="worker")
    daily_ctx = CallContext.for_bee(daily_bee, alice, engine=engine)
    for index in range(20):
        await actions.call("board.reply", {
            "post_id": thread["post_id"], "body": f"Daily post {index}",
            "reason": "Daily reply",
        }, daily_ctx)
    with pytest.raises(actions.ActionError) as error:
        await actions.call("board.reply", {
            "post_id": thread["post_id"], "body": "One too many", "reason": "Too many",
        }, daily_ctx)
    assert error.value.code == "write_cap"
    async with engine.connect() as connection:
        assert await connection.scalar(text("""
            SELECT count(*) FROM board_posts WHERE author_kind = 'bee' AND author_ref = :bee
        """), {"bee": daily_bee}) == 20

    # Agents and tokens must give a one-line reason; people do not need one.
    with pytest.raises(actions.ActionError) as error:
        await actions.call("board.reply", {
            "post_id": thread["post_id"], "body": "No reason",
        }, CallContext.for_bee(bee, alice, engine=engine))
    assert error.value.code == "invalid"
    token_ctx = CallContext.for_person(
        alice, is_admin=True, via="mcp", author_kind="token", author_ref="token:1",
        token_name="fixture-token", engine=engine,
    )
    with pytest.raises(actions.ActionError) as error:
        await actions.call("board.react", {
            "post_id": thread["post_id"], "emoji": "👍",
        }, token_ctx)
    assert error.value.code == "invalid"
    assert await actions.call("board.react", {
        "post_id": thread["post_id"], "emoji": "👍", "reason": "Token reaction",
    }, token_ctx) == {"ok": True}

    # Bees react to each other's posts, never to their own.
    own = await actions.call("board.reply", {
        "post_id": thread["post_id"], "body": "Bee post to react to", "reason": "Reply",
    }, CallContext.for_bee(bee, alice, engine=engine))
    with pytest.raises(actions.ActionError) as error:
        await actions.call("board.react", {
            "post_id": own["post_id"], "emoji": "🐝", "reason": "Self",
        }, CallContext.for_bee(bee, alice, engine=engine))
    assert error.value.code == "invalid"
    assert await actions.call("board.react", {
        "post_id": own["post_id"], "emoji": "🐝", "reason": "Liked it",
    }, daily_ctx) == {"ok": True}
    async with engine.connect() as connection:
        assert await connection.scalar(text("""
            SELECT count(*) FROM board_reactions
            WHERE post_id = :id AND author_kind = 'bee' AND author_ref = :bee
        """), {"id": own["post_id"], "bee": daily_bee}) == 1
    # Each emoji lists who reacted with it, by name.
    detailed = await actions.call(
        "board.read", {"thread_id": thread["thread_id"]}, person_context(engine, alice),
    )
    reacted = next(post for post in detailed["posts"] if post["id"] == own["post_id"])
    assert reacted["reactions"] == {"🐝": 1}
    assert reacted["reacted_by"] == {"🐝": ["Daily Bee"]}
    first = next(post for post in detailed["posts"] if post["id"] == thread["post_id"])
    assert len(first["reacted_by"]["👍"]) == first["reactions"]["👍"]


def test_g15_board_mentions_parse_and_bee_mention_never_starts_run(board_db):
    run(_bee_mention_scenario(board_db))


async def _bee_mention_scenario(engine):
    alice = await make_person_named(engine, "Alice Fixture")
    author_bee = await make_bee_named(engine, name="Author Bee", role="worker")
    researcher = await make_bee_named(engine, name="Researcher", role="scout")
    kitchen = await make_bee_named(engine, name="Kitchen Helper", role="worker")
    alice_ctx = person_context(engine, alice)
    bee_ctx = CallContext.for_bee(author_bee, alice, engine=engine)

    thread = await actions.call("board.post", {"topic": "Mentions", "body": "Start"}, alice_ctx)
    posted = await actions.call("board.post", {
        "thread_id": thread["thread_id"],
        "body": "Hi @Kitchen Helper and @RESEARCHER and @researcher again",
        "reason": "Bee mentions",
    }, bee_ctx)
    read = await actions.call("board.read", {"thread_id": thread["thread_id"]}, alice_ctx)
    stored = next(item for item in read["posts"] if item["id"] == posted["post_id"])
    assert stored["mentions"] == [kitchen, researcher]
    async with engine.connect() as connection:
        assert await connection.scalar(text(
            "SELECT count(*) FROM automation_runs WHERE trigger_kind = 'mention'"
        )) == 0

    # A @name that is no bee is not stored as a mention.
    other = await actions.call("board.reply", {
        "post_id": posted["post_id"], "body": "Ping @nobody", "reason": "Unknown mention",
    }, bee_ctx)
    read = await actions.call("board.read", {"thread_id": thread["thread_id"]}, alice_ctx)
    assert next(item for item in read["posts"] if item["id"] == other["post_id"])["mentions"] == []


def test_g15_board_person_mention_starts_run_reply_and_rate_limit(board_db):
    run(_person_mention_scenario(board_db))


async def _person_mention_scenario(engine):
    alice = await make_person_named(engine, "Alice Fixture")
    bob = await make_person_named(engine, "Bob Fixture")
    scout = await make_bee_named(
        engine, name="Researcher", role="scout", tool_grants=["board.*"],
    )
    alice_ctx = person_context(engine, alice)
    bob_ctx = person_context(engine, bob)
    alice_ctx.extra["state"] = SimpleNamespace(db=engine)
    bob_ctx.extra["state"] = SimpleNamespace(db=engine)
    thread = await actions.call("board.post", {"topic": "Ask a bee", "body": "Start"}, alice_ctx)

    calls: list[dict] = []

    async def fake_run_instruction(state, person_key, instruction, tool_ids, budget=None, **kwargs):
        calls.append({
            "person_key": person_key, "instruction": instruction,
            "tool_ids": list(tool_ids), "kwargs": kwargs,
        })
        return {
            # Live W2-92: the status is a short label; the message is the answer posted.
            "summary": "Answered.", "status": "Answered.", "facts": {},
            "changed": False, "notify": False, "message": "The bee answered.",
            "structured": True, "outcome": "success", "trace_id": None,
        }

    with patch.object(runner, "run_instruction", fake_run_instruction):
        asked = await actions.call("board.reply", {
            "post_id": thread["post_id"], "body": "@Researcher what is new?",
        }, alice_ctx)
        assert calls[0]["person_key"] == alice
        # The post body is the instruction, plus the note that the summary is the reply.
        assert calls[0]["instruction"] == "@Researcher what is new?" + actions.BOARD_MENTION_SUFFIX

        async with engine.connect() as connection:
            run_row = (await connection.execute(text("""
                SELECT r.id, r.trigger_kind, r.outcome, a.person_key, a.bee_id,
                       a.title, a.status, a.instruction, a.kind
                FROM automation_runs r JOIN automations a ON a.id = r.automation_id
                WHERE r.trigger_kind = 'mention' ORDER BY r.id
            """))).mappings().all()
            reply_row = (await connection.execute(text("""
                SELECT author_kind, author_ref, body, reply_to, run_id
                FROM board_posts WHERE reply_to = :reply ORDER BY id
            """), {"reply": asked["post_id"]})).mappings().one()
        assert len(run_row) == 1
        assert dict(run_row[0]) == {
            "id": run_row[0]["id"], "trigger_kind": "mention", "outcome": "success",
            "person_key": alice, "bee_id": scout, "title": "Board mention",
            "status": "done", "instruction": "@Researcher what is new?" + actions.BOARD_MENTION_SUFFIX,
            "kind": "custom",
        }
        assert dict(reply_row) == {
            "author_kind": "bee", "author_ref": scout, "body": "The bee answered.",
            "reply_to": asked["post_id"], "run_id": run_row[0]["id"],
        }
        read = await actions.call("board.read", {"thread_id": thread["thread_id"]}, alice_ctx)
        assert [item["body"] for item in read["posts"]] == [
            "Start", "@Researcher what is new?", "The bee answered.",
        ]

        # A bee's mention is stored but never starts a run.
        bee_ctx = CallContext.for_bee(scout, alice, engine=engine)
        await actions.call("board.reply", {
            "post_id": thread["post_id"], "body": "Bee says @Researcher", "reason": "Bee mention",
        }, bee_ctx)
        async with engine.connect() as connection:
            assert await connection.scalar(text(
                "SELECT count(*) FROM automation_runs WHERE trigger_kind = 'mention'"
            )) == 1

        # Rate: at most 10 mention runs a day per person; the 11th post is stored with no run.
        for index in range(9):
            await actions.call("board.reply", {
                "post_id": thread["post_id"], "body": f"@Researcher question {index}",
            }, alice_ctx)
        assert len(calls) == 10
        over = await actions.call("board.reply", {
            "post_id": thread["post_id"], "body": "@Researcher an eleventh question",
        }, alice_ctx)
        assert over["post_id"] > 0 and len(calls) == 10
        async with engine.connect() as connection:
            assert await connection.scalar(text("""
                SELECT count(*) FROM automation_runs r
                JOIN automations a ON a.id = r.automation_id
                WHERE r.trigger_kind = 'mention' AND a.person_key = :person
            """), {"person": alice}) == 10
            assert await connection.scalar(text(
                "SELECT count(*) FROM board_posts WHERE id = :id"
            ), {"id": over["post_id"]}) == 1

        # Another person still has their own daily mention allowance.
        await actions.call("board.reply", {
            "post_id": thread["post_id"], "body": "@Researcher hello from Bob",
        }, bob_ctx)
        assert len(calls) == 11 and calls[-1]["person_key"] == bob

    # A failed run still stores the post and leaves no reply; the post succeeds.
    async def failing_run_instruction(*args, **kwargs):
        raise RuntimeError("synthetic model failure")

    with patch.object(runner, "run_instruction", failing_run_instruction):
        failed_post = await actions.call("board.reply", {
            "post_id": thread["post_id"], "body": "@Researcher fail please",
        }, bob_ctx)
        assert failed_post["post_id"] > 0


def test_g15_board_hide_admin_only_and_hidden_visibility(board_db):
    run(_hide_scenario(board_db))


async def _hide_scenario(engine):
    admin = await make_person_named(engine, "Admin Fixture")
    alice = await make_person_named(engine, "Alice Fixture")
    admin_ctx = admin_context(engine, admin)
    alice_ctx = person_context(engine, alice)
    thread = await actions.call("board.post", {"topic": "Hide me", "body": "First"}, alice_ctx)
    second = await actions.call("board.post", {
        "thread_id": thread["thread_id"], "body": "Second post to hide",
    }, alice_ctx)

    with pytest.raises(actions.ActionError) as error:
        await actions.call("board.hide", {
            "post_id": second["post_id"], "reason": "Not admin",
        }, alice_ctx)
    assert error.value.code == "forbidden"
    with pytest.raises(actions.ActionError) as error:
        await actions.call("board.hide", {"post_id": second["post_id"]}, admin_ctx)
    assert error.value.code == "invalid"
    with pytest.raises(actions.ActionError) as error:
        await actions.call("board.hide", {
            "post_id": 999999, "reason": "Missing",
        }, admin_ctx)
    assert error.value.code == "not_found"

    assert await actions.call("board.hide", {
        "post_id": second["post_id"], "reason": "Spoiler",
    }, admin_ctx) == {"ok": True}
    assert await actions.call("board.hide", {
        "post_id": second["post_id"], "reason": "Again",
    }, admin_ctx) == {"ok": True}
    read = await actions.call("board.read", {"thread_id": thread["thread_id"]}, alice_ctx)
    assert [item["body"] for item in read["posts"]] == ["First"]
    assert read["thread"]["post_count"] == 1
    assert read["thread"]["last_post"]["excerpt"] == "First"
    with pytest.raises(actions.ActionError) as error:
        await actions.call("board.reply", {
            "post_id": second["post_id"], "body": "Reply to hidden",
        }, alice_ctx)
    assert error.value.code == "not_found"
    with pytest.raises(actions.ActionError) as error:
        await actions.call("board.react", {
            "post_id": second["post_id"], "emoji": "👍",
        }, alice_ctx)
    assert error.value.code == "not_found"
    async with engine.connect() as connection:
        hidden = await connection.scalar(text(
            "SELECT hidden_at FROM board_posts WHERE id = :id"
        ), {"id": second["post_id"]})
        assert hidden is not None

    listed = await actions.call("board.list", {}, alice_ctx)
    assert listed["threads"][0]["last_post"]["excerpt"] == "First"

    # A thread whose every post is hidden leaves the list and the forum's thread count.
    before = await actions.call("board.forums", {}, alice_ctx)
    general = lambda forums: next(  # noqa: E731
        forum for category in forums["categories"] for forum in category["forums"]
        if forum["slug"] == "general")
    assert await actions.call("board.hide", {
        "post_id": thread["post_id"], "reason": "Empty it",
    }, admin_ctx) == {"ok": True}
    listed = await actions.call("board.list", {}, alice_ctx)
    assert thread["thread_id"] not in [item["id"] for item in listed["threads"]]
    after = await actions.call("board.forums", {}, alice_ctx)
    assert general(after)["thread_count"] == general(before)["thread_count"] - 1


@requires_database
def test_g15_board_console_routes_and_sessions(board_db):
    run(_console_scenario(board_db))


async def _console_scenario(engine):
    admin_person = await make_person_named(engine, "Admin Fixture")
    alice = await make_person_named(engine, "Alice Fixture")
    bob = await make_person_named(engine, "Bob Fixture")
    admin_user = await make_console_user(engine, admin_person, "admin")
    alice_user = await make_console_user(engine, alice, "viewer")
    bob_user = await make_console_user(engine, bob, "viewer")
    async with engine.begin() as connection:
        await connection.execute(text("""
            INSERT INTO person_preferences (person_key, key, value, source, confidence)
            VALUES (:person, 'avatar', CAST('"keeper"' AS jsonb), 'explicit', 1.0)
        """), {"person": alice})
        tokens = {}
        for key, username in (("admin", admin_user), ("alice", alice_user), ("bob", bob_user)):
            token = secrets.token_urlsafe(32)
            assert len(token) == 43
            tokens[key] = token
            await connection.execute(text("""
                INSERT INTO admin_sessions (token_hash, username, expires_at)
                VALUES (:hash, :username, now() + interval '1 day')
            """), {"hash": auth.digest(token), "username": username})

    app = create_app()
    app.state.db = engine
    app.state.configured_tools = []
    app.state.settings = Settings(
        api_key="fixture",
        primary=Backend(url="http://model.test/v1", model="fixture"),
        tools_enabled=True,
        tool_rounds=6,
    )
    cookies = {key: {"cookie": f"biflok_session={value}"} for key, value in tokens.items()}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="https://biflok.test",
    ) as client:
        assert (await client.get("/admin/api/hive/board/threads")).status_code == 401
        created = await client.post("/admin/api/hive/board/threads", headers=cookies["alice"], json={
            "topic": "Console thread", "body": "Hello from the console",
        })
        assert created.status_code == 200, created.text
        body = created.json()
        assert set(body) == {"thread_id", "post_id"}

        private = await client.post(
            "/admin/api/hive/board/threads", headers=cookies["alice"],
            json={"topic": "Alice private", "body": "Only Alice", "visibility": "person"},
        )
        assert private.status_code == 200, private.text
        private_id = private.json()["thread_id"]

        listed = await client.get("/admin/api/hive/board/threads", headers=cookies["bob"])
        assert listed.status_code == 200, listed.text
        assert [item["topic"] for item in listed.json()["threads"]] == ["Console thread"]
        admin_list = await client.get("/admin/api/hive/board/threads", headers=cookies["admin"])
        assert len(admin_list.json()["threads"]) == 2
        assert "more" in admin_list.json()
        hidden = await client.get(
            f"/admin/api/hive/board/threads/{private_id}", headers=cookies["bob"],
        )
        assert hidden.status_code == 403
        assert hidden.json()["detail"]["code"] == "forbidden"

        read = await client.get(
            f"/admin/api/hive/board/threads/{body['thread_id']}", headers=cookies["alice"],
        )
        assert read.status_code == 200, read.text
        data = read.json()
        assert set(data) == {"thread", "posts", "forum", "watch", "viewer"}
        assert {key: value for key, value in data["posts"][0]["author"].items()
                if key not in {"joined", "post_count"}} == {
            "kind": "person", "ref": alice, "name": "Alice Fixture",
            "avatar": "keeper", "role": "viewer",
        }

        posted = await client.post(
            f"/admin/api/hive/board/threads/{body['thread_id']}/posts",
            headers=cookies["bob"], json={"body": "Reply from Bob", "reply_to": body["post_id"]},
        )
        assert posted.status_code == 200, posted.text
        reply_id = posted.json()["post_id"]
        another = await client.post(
            f"/admin/api/hive/board/threads/{body['thread_id']}/posts",
            headers=cookies["alice"], json={"body": "Plain post"},
        )
        assert another.status_code == 200, another.text

        reacted = await client.post(
            f"/admin/api/hive/board/posts/{body['post_id']}/reactions",
            headers=cookies["bob"], json={"emoji": "👍"},
        )
        assert reacted.status_code == 200 and reacted.json() == {"ok": True}
        bad_emoji = await client.post(
            f"/admin/api/hive/board/posts/{body['post_id']}/reactions",
            headers=cookies["bob"], json={"emoji": "😀"},
        )
        assert bad_emoji.status_code == 422
        assert bad_emoji.json()["detail"]["code"] == "invalid"

        forbidden_hide = await client.post(
            f"/admin/api/hive/board/posts/{reply_id}/hide", headers=cookies["alice"],
        )
        assert forbidden_hide.status_code == 403
        hidden_ok = await client.post(
            f"/admin/api/hive/board/posts/{reply_id}/hide", headers=cookies["admin"],
        )
        assert hidden_ok.status_code == 200 and hidden_ok.json() == {"ok": True}
        hidden_again = await client.post(
            f"/admin/api/hive/board/posts/{reply_id}/hide", headers=cookies["admin"],
            json={"reason": "Console hide"},
        )
        assert hidden_again.status_code == 200

        after_hide = await client.get(
            f"/admin/api/hive/board/threads/{body['thread_id']}", headers=cookies["alice"],
        )
        assert [item["body"] for item in after_hide.json()["posts"]] == [
            "Hello from the console", "Plain post",
        ]
        assert after_hide.json()["posts"][0]["reactions"] == {"👍": 1}
        since = await client.get(
            f"/admin/api/hive/board/threads/{body['thread_id']}",
            headers=cookies["alice"], params={"since_id": body["post_id"]},
        )
        assert [item["body"] for item in since.json()["posts"]] == ["Plain post"]
        missing = await client.get(
            "/admin/api/hive/board/threads/999999", headers=cookies["alice"],
        )
        assert missing.status_code == 404
        assert missing.json()["detail"]["code"] == "not_found"
        page = await client.get(
            "/admin/api/hive/board/threads", headers=cookies["admin"],
            params={"before": body["thread_id"]},
        )
        assert page.status_code == 200 and page.json()["more"] is False


@requires_database
def test_g15_board_tools_grants_and_trigger_kinds_contract(board_db):
    run(_contract_scenario(board_db))


async def _contract_scenario(engine):
    admin = await make_person_named(engine, "Admin Fixture")
    ctx = admin_context(engine, admin)
    known, access, _ = actions._tool_catalog(ctx)
    for name in ("board.list", "board.read", "board.post", "board.reply", "board.react", "board.hide"):
        assert name in known and name in actions.ACTIONS
    assert access["board.list"] == "read" and access["board.post"] == "write"
    assert not hive_schema.is_reserved_future_grant("board.*")

    model = hive_schema.BeeDef.model_validate({
        "id": f"board-grants-{uuid4().hex[:6]}", "name": "Board Bee", "role": "custom",
        "description": "Synthetic board grant bee.", "tool_grants": ["board.*"],
    }, context=hive_schema.HiveContext(known_tools=known))
    assert model.tool_grants == ["board.*"]

    preview = await actions.call("hive.bee.create", {
        "id": f"board-preview-{uuid4().hex[:6]}", "name": "Board Preview",
        "role": "custom", "description": "Synthetic preview bee.",
        "tool_grants": ["board.*"], "dry_run": True,
    }, ctx)
    assert preview["rejected"] == []
    assert preview["effective_grants"] == ["board.*"]
    assert "Some granted tools are not available yet and will take effect later." \
        not in preview["warnings"]
    assert "This agent includes tools that can change things." in preview["warnings"]

    async with engine.connect() as connection:
        definition = await connection.scalar(text("""
            SELECT pg_get_constraintdef(oid) FROM pg_constraint
            WHERE conname = 'automation_runs_trigger_kind_check'
        """))
    assert definition is not None
    kinds = set(re.findall(r"'([a-z_]+)'", definition))
    assert kinds == set(runner.TRIGGER_KINDS)
    assert "mention" in kinds


def test_g15_board_migration_upgrade_downgrade_upgrade():
    run(_migration_scenario())


def maintenance_url() -> URL:
    value = os.environ.get(OFFERED)
    if value is None:
        pytest.skip("no disposable database")
    return make_url(value).set(drivername="postgresql+asyncpg")


async def _admin(url: URL, statement: str) -> None:
    engine = create_async_engine(url, isolation_level="AUTOCOMMIT", poolclass=NullPool)
    try:
        async with engine.connect() as connection:
            await connection.execute(text(statement))
    finally:
        await engine.dispose()


def _alembic(url: URL, database: str, *command: str) -> None:
    environment = {
        "PATH": os.environ.get("PATH", ""), "HOME": os.environ.get("HOME", ""),
        "LANG": os.environ.get("LANG", "C.UTF-8"), "PYTHONDONTWRITEBYTECODE": "1",
        "POSTGRES_USER": url.username or "", "POSTGRES_PASSWORD": url.password or "",
        "BIFLOK_DB_HOST": url.host or "", "POSTGRES_DB": database,
    }
    result = subprocess.run(
        [sys.executable, "-m", "alembic", *command], cwd=SERVER,
        env=environment, capture_output=True, text=True, timeout=300,
    )
    assert result.returncode == 0, result.stderr or result.stdout


async def _migration_scenario() -> None:
    url = maintenance_url()
    name = f"bf_w221_board_{uuid.uuid4().hex[:12]}"
    assert DATABASE_NAME.fullmatch(name)
    db_url = url.set(database=name)
    await _admin(url, f'CREATE DATABASE "{name}" TEMPLATE template0')

    async def tables() -> set[str]:
        engine = create_async_engine(db_url, poolclass=NullPool)
        try:
            async with engine.connect() as c:
                return {str(row[0]) for row in await c.execute(text(
                    "SELECT tablename FROM pg_tables WHERE schemaname = 'public'"
                ))}
        finally:
            await engine.dispose()

    async def trigger_def() -> str:
        engine = create_async_engine(db_url, poolclass=NullPool)
        try:
            async with engine.connect() as c:
                return str(await c.scalar(text(
                    "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
                    "WHERE conname = 'automation_runs_trigger_kind_check'"
                )))
        finally:
            await engine.dispose()

    async def seed_and_insert_mention() -> int:
        engine = create_async_engine(db_url, poolclass=NullPool)
        try:
            async with engine.begin() as c:
                await c.execute(text("""
                    INSERT INTO people (key, display_name, kind)
                    VALUES ('migration-board-person', 'Migration board fixture', 'adult')
                    ON CONFLICT (key) DO NOTHING
                """))
                automation_id = int(await c.scalar(text("""
                    INSERT INTO automations (
                        slug, person_key, title, kind, bee_id, instruction, tools, trigger,
                        condition, delivery, status, rev
                    ) VALUES (
                        'migration-board-auto', 'migration-board-person', 'Migration board',
                        'custom', 'worker', 'Check.', '{}', '{"type": "manual"}'::jsonb,
                        'change',
                        '{"mode": "silent", "channels": null, "quiet_hours": true}'::jsonb,
                        'active', 1
                    ) RETURNING id
                """)))
                run_id = int(await c.scalar(text("""
                    INSERT INTO automation_runs (
                        automation_id, automation_rev, bee_id, bee_rev, trigger_kind,
                        started_at, finished_at, outcome
                    ) VALUES (
                        :automation, 1, 'worker', 1, 'mention', now(), now(), 'success'
                    ) RETURNING id
                """), {"automation": automation_id}))
                await c.execute(text("""
                    INSERT INTO board_threads (topic, created_by_kind, created_by_ref)
                    VALUES ('Migration thread', 'person', 'migration-board-person')
                """))
                return run_id
        finally:
            await engine.dispose()

    async def run_kind(run_id: int) -> str:
        engine = create_async_engine(db_url, poolclass=NullPool)
        try:
            async with engine.connect() as c:
                return str(await c.scalar(text(
                    "SELECT trigger_kind FROM automation_runs WHERE id = :id"
                ), {"id": run_id}))
        finally:
            await engine.dispose()

    try:
        _alembic(url, name, "upgrade", "0052_digest_items")
        assert not ({"board_threads", "board_posts", "board_reactions"} & await tables())
        assert "mention" not in await trigger_def()
        _alembic(url, name, "upgrade", "head")
        assert {"board_threads", "board_posts", "board_reactions"} <= await tables()
        assert "mention" in await trigger_def()
        run_id = await seed_and_insert_mention()
        assert await run_kind(run_id) == "mention"

        _alembic(url, name, "downgrade", "0052_digest_items")
        assert not ({"board_threads", "board_posts", "board_reactions"} & await tables())
        assert "mention" not in await trigger_def()
        assert await run_kind(run_id) == "manual"
        engine = create_async_engine(db_url, poolclass=NullPool)
        try:
            with pytest.raises(SQLAlchemyError):
                async with engine.begin() as c:
                    await c.execute(text(
                        "UPDATE automation_runs SET trigger_kind = 'mention' WHERE id = :id"
                    ), {"id": run_id})
        finally:
            await engine.dispose()

        _alembic(url, name, "upgrade", "head")
        assert {"board_threads", "board_posts", "board_reactions"} <= await tables()
        assert "mention" in await trigger_def()
    finally:
        await _admin(url, f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
