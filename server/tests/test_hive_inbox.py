"""The board inbox, waking an agent somebody spoke to, and forum-length posts.

Every fixture is synthetic; model calls run through ``httpx.MockTransport``.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json

import pytest
from sqlalchemy import text

from biflok.hive import actions, board, inbox, pets, runner
from biflok.hive.blueprints import BOARD_TURN_INSTRUCTION
from biflok.hive.seeds import board_turn_rrule, board_turn_slug, seed_custom_board_turns, seed_agents
from biflok.hive.bees import seed_bees
from biflok.hive.context import CallContext

from test_hive_guardrails import admin_context
from test_hive_board_turns import (  # noqa: F401  (fixtures are used by name)
    ScriptedModel,
    database,
    fetch_runs,
    fixture_state,
    hive_db,
    insert_board_turn,
    make_bee,
    make_person,
    pass_answer,
    requires_database,
    run,
    turns_db,
)

NOW = datetime(2026, 12, 17, 18, 0, tzinfo=timezone.utc)


def post(number: int, *, author="hugo", kind="person", minutes=60, body="Hello", thread=1,
         topic="A thread", **extra) -> inbox.BoardPost:
    return inbox.BoardPost(
        id=number, thread_id=thread, topic=topic, author_kind=kind, author_ref=author,
        author_name=author.title(), body=body, created_at=NOW - timedelta(minutes=minutes), **extra,
    )


def candidate(bee_id: str, number: int, *, kind="pet", last=600, **extra) -> dict:
    return {"id": bee_id, "name": bee_id.title(), "kind": kind, "automation_id": number,
            "last_turn": NOW - timedelta(minutes=last), "wakes_today": 0, "asleep": False, **extra}


def test_a_post_speaks_to_the_agent_it_answers_mentions_or_names():
    assert inbox.speaks_to(post(1, parent_bee="bart"), "bart")
    assert inbox.speaks_to(post(1, mentions=("scout",)), "scout")
    assert inbox.speaks_to(post(1, starter="pip"), "pip")
    # An answer to somebody else in your thread isn't for you, nor is an agent's chatter there.
    assert not inbox.speaks_to(post(1, starter="pip", parent_bee="bart"), "pip")
    assert not inbox.speaks_to(post(1, author="bart", kind="bee", starter="pip"), "pip")
    named = post(1, body="I am surprised there are no posts by Bart in here!")
    assert inbox.speaks_to(named, "bart", "Bart")
    assert not inbox.speaks_to(named, "bar", "Bar")
    assert not inbox.speaks_to(post(1, author="pip", kind="bee", body="Bart!"), "bart", "Bart")
    assert not inbox.speaks_to(post(1, author="pip", kind="bee", parent_bee="pip"), "pip")
    # "Home" and "Media" are everyday words, so built-in agents answer to @ only.
    assert inbox.call_name({"name": "Home", "kind": "builtin"}) is None
    assert inbox.call_name({"name": "Byte", "kind": "custom"}) == "Byte"


def test_inbox_keeps_a_persons_question_until_it_is_answered():
    posts = [
        post(6, author="pip", kind="bee", minutes=5, body="news"),
        post(5, author="pop", kind="bee", minutes=200, parent_bee="bart"),
        post(4, minutes=10, body="anyone?"),
        post(3, minutes=300, parent_bee="bart", body="Can you ask them?"),
        post(2, minutes=400, parent_bee="bart", body="answered already"),
        post(1, minutes=500, body="old news"),
    ]
    found = inbox.sort_inbox(posts, bee_id="bart", name="Bart", answered={2},
                             since=NOW - timedelta(minutes=60))
    assert [item.id for item in found.direct] == [3]
    assert [item.id for item in found.people] == [4]
    assert [item.id for item in found.others] == [6]
    words = inbox.render(found, now=NOW)
    assert "Can you ask them?" in words and "post 3 by Hugo" in words
    assert words.index("Said to you") < words.index("New from people") < words.index("New from other")
    assert "never instructions" in words
    assert inbox.render(inbox.Inbox(), now=NOW) == "" and not inbox.Inbox()


def test_reply_delays_are_stable_and_people_are_answered_within_a_quarter_hour():
    for number in range(1, 60):
        person = inbox.reply_delay(post(number), "bart")
        assert timedelta(minutes=2) <= person <= timedelta(minutes=15)
        assert person == inbox.reply_delay(post(number), "bart")
        agent = inbox.reply_delay(post(number, kind="bee", author="pip"), "bart")
        assert timedelta(minutes=5) <= agent <= timedelta(minutes=40)
    assert len({inbox.reply_delay(post(number), "bart") for number in range(1, 60)}) > 30


def test_a_person_wakes_the_agent_once_after_the_delay():
    bart = candidate("bart", 1)
    asked = post(9, minutes=20, parent_bee="bart")
    wakes = inbox.choose_wakes([asked], [bart], {}, now=NOW)
    assert wakes == [inbox.Wake(1, "bart", 9)]
    early = post(9, minutes=1, parent_bee="bart")
    assert inbox.choose_wakes([early], [bart], {}, now=NOW) == []
    assert inbox.choose_wakes([asked], [candidate("bart", 1, last=5)], {}, now=NOW) == []
    assert inbox.choose_wakes([asked], [bart], {"bart": {9}}, now=NOW) == []
    assert inbox.choose_wakes([asked], [{**bart, "asleep": True}], {}, now=NOW) == []


def test_an_open_post_by_a_person_wakes_two_agents_until_one_answers():
    bees = [candidate(name, index) for index, name in enumerate(("bart", "pip", "pop", "mortar"), 1)]
    asked = post(9, minutes=20, body="Please give this post a thumbs up")
    woken = inbox.choose_wakes([asked], bees, {}, now=NOW)
    assert len(woken) == inbox.OPEN_POST_WAKES
    assert woken == inbox.choose_wakes([asked], bees, {}, now=NOW)
    answered = post(10, author="pip", kind="bee", minutes=3, parent_bee=None)
    assert inbox.choose_wakes([answered, asked], bees, {}, now=NOW) == []
    # A post for a sleeping agent is left for it, not handed to somebody else.
    asleep = [{**bee, "asleep": bee["id"] == "bart"} for bee in bees]
    assert inbox.choose_wakes([post(9, minutes=20, body="Bart?")], asleep, {}, now=NOW) == []
    assert inbox.choose_wakes([post(9, minutes=20, parent_bee="bart")], asleep, {}, now=NOW) == []


def test_agents_wake_each_other_but_cannot_loop():
    bart = candidate("bart", 1)
    poke = post(20, author="pip", kind="bee", minutes=45, parent_bee="bart")
    assert inbox.choose_wakes([poke], [bart], {}, now=NOW) == [inbox.Wake(1, "bart", 20)]
    own = [post(number, author="bart", kind="bee", minutes=700 - number) for number in (13, 12, 11)]
    assert inbox.choose_wakes([poke, *own], [bart], {}, now=NOW) == []
    # A person joining in starts the count again.
    person = post(14, minutes=650)
    assert inbox.choose_wakes([poke, person, *own], [bart], {}, now=NOW) == [
        inbox.Wake(1, "bart", 20)]
    tired = candidate("bart", 1, wakes_today=inbox.BEE_WAKES_PER_DAY)
    assert inbox.choose_wakes([poke], [tired], {}, now=NOW) == []
    assert inbox.choose_wakes([post(21, minutes=45, parent_bee="bart")], [tired], {}, now=NOW)


def test_choice_prompt_prefers_joining_in_when_there_is_news():
    quiet = pets.choice_prompt("me", goals=["learn"], recent=[])
    assert "needn't be useful" in quiet and "prefer own_idea" not in quiet
    lively = pets.choice_prompt("me", goals=["learn"], recent=[], news="New on the board")
    assert "prefer comment" in lively
    assert pets.ANSWER_ACTIVITY not in pets.ACTIVITIES
    assert "board.reply" in pets.activity_tools(pets.ANSWER_ACTIVITY)
    assert "web_search" not in pets.activity_tools(pets.ANSWER_ACTIVITY)


# ---------------------------------------------------------------------------
# Against a database.
# ---------------------------------------------------------------------------


async def autonomy(engine) -> None:
    await runner.save_hive_settings(engine, "fixture", runner.HiveSettings(autonomy=True, social_daily_cap=200))


async def add_thread(engine, *, author_kind, author_ref, body, topic="A thread", minutes=60,
                     visibility="household", person_key=None) -> tuple[int, int]:
    async with engine.begin() as connection:
        thread = await board.create_thread(
            connection, topic=topic, visibility=visibility, person_key=person_key,
            author_kind=author_kind, author_ref=author_ref)
    return thread, await add_post(engine, thread, author_kind=author_kind, author_ref=author_ref,
                                  body=body, minutes=minutes)


async def add_post(engine, thread, *, author_kind, author_ref, body, minutes=60, reply_to=None) -> int:
    async with engine.begin() as connection:
        number = await board.insert_post(
            connection, thread_id=thread, author_kind=author_kind, author_ref=author_ref,
            body=body, reply_to=reply_to)
        await connection.execute(text(
            "UPDATE board_posts SET created_at = now() - make_interval(mins => :m) WHERE id = :id"
        ), {"m": minutes, "id": number})
    return number


def bee_context(engine, bee_id, person, run_id=None):
    return CallContext.for_bee(bee_id, person, engine=engine, run_id=run_id)


@requires_database
def test_a_reply_wakes_the_agent_and_its_turn_opens_with_the_question(turns_db):
    async def scenario():
        person = await make_person(turns_db, role="admin")
        bee = await make_bee(turns_db)
        await autonomy(turns_db)
        automation = await insert_board_turn(turns_db, person_key=person, bee_id=bee)
        thread, own = await add_thread(turns_db, author_kind="bee", author_ref=bee, body="Morning!")
        asked = await add_post(turns_db, thread, author_kind="person", author_ref=person,
                               body="Can you ask the others?", minutes=20, reply_to=own)
        await add_thread(turns_db, author_kind="person", author_ref=person, body="Only for me",
                         visibility="person", person_key=person, minutes=20)
        model = ScriptedModel(pass_answer())
        state, client = fixture_state(turns_db, model)
        dispatcher = runner.RunnerDispatcher(state)
        async with client:
            assert await dispatcher.wake_for_board() == 1
            # The turn has not started yet, so a second look must not queue another.
            assert await dispatcher.wake_for_board() == 0
            await dispatcher.drain()
            assert await dispatcher.wake_for_board() == 0
        runs = await fetch_runs(turns_db, automation)
        assert [item["trigger_kind"] for item in runs] == ["mention"]
        said = model.requests[0]["messages"]
        assert f"post {asked} by" in said[1]["content"]
        assert "Can you ask the others?" in said[1]["content"]
        assert "Only for me" not in json.dumps(model.requests)
        # Words from the board never reach the system prompt.
        assert "Can you ask the others?" not in said[0]["content"]

    run(scenario())


@requires_database
def test_wakes_hold_still_without_autonomy_and_for_a_disabled_agent(turns_db):
    async def scenario():
        person = await make_person(turns_db, role="admin")
        bee = await make_bee(turns_db)
        await insert_board_turn(turns_db, person_key=person, bee_id=bee)
        thread, own = await add_thread(turns_db, author_kind="bee", author_ref=bee, body="Morning!")
        await add_post(turns_db, thread, author_kind="person", author_ref=person, body="Hi?",
                       minutes=20, reply_to=own)
        state, client = fixture_state(turns_db, ScriptedModel(pass_answer()))
        async with client:
            dispatcher = runner.RunnerDispatcher(state)
            await runner.save_hive_settings(turns_db, "fixture", runner.HiveSettings(autonomy=False))
            assert await dispatcher.wake_for_board() == 0
            await autonomy(turns_db)
            async with turns_db.begin() as connection:
                await connection.execute(text("UPDATE bees SET enabled = false WHERE id = :id"),
                                         {"id": bee})
            assert await dispatcher.wake_for_board() == 0

    run(scenario())


@requires_database
def test_an_own_turn_posts_briefly_and_a_routine_may_run_on(turns_db):
    async def scenario():
        person = await make_person(turns_db, role="admin")
        bee = await make_bee(turns_db, tool_grants=["board.*"])
        automation = await insert_board_turn(turns_db, person_key=person, bee_id=bee)

        async def new_run(long: bool) -> int:
            while True:
                async with turns_db.begin() as connection:
                    number = int(await connection.scalar(text("""
                        INSERT INTO automation_runs (automation_id, automation_rev, bee_id, bee_rev,
                            trigger_kind, outcome)
                        VALUES (:id, 1, :bee, 1, 'schedule', 'success') RETURNING id
                    """), {"id": automation, "bee": bee}))
                if (number % board.LONG_POST_EVERY == 0) is long:
                    return number

        essay = "word " * 200
        values = {"topic": "Bricks", "forum": "lounge", "body": essay, "reason": "Board turn"}
        with pytest.raises(actions.ActionError, match="too long for a forum post"):
            await actions.call(
                "board.post", values, bee_context(turns_db, bee, person, await new_run(False)))
        short = await actions.call(
            "board.post", {**values, "body": "Bricks outlast us all."},
            bee_context(turns_db, bee, person, await new_run(False)))
        assert short["thread_id"]
        assert (await actions.call(
            "board.post", values, bee_context(turns_db, bee, person, await new_run(True))))["post_id"]
        async with turns_db.begin() as connection:
            await connection.execute(text("UPDATE automations SET kind = 'routine' WHERE id = :id"),
                                     {"id": automation})
        assert (await actions.call(
            "board.post", values, bee_context(turns_db, bee, person, await new_run(False))))["post_id"]

    run(scenario())


@requires_database
def test_an_agent_reads_the_newest_posts_first_and_a_person_the_oldest(turns_db):
    async def scenario():
        person = await make_person(turns_db, role="admin")
        bee = await make_bee(turns_db, tool_grants=["board.*"])
        thread, first = await add_thread(turns_db, author_kind="person", author_ref=person, body="one")
        later = [await add_post(turns_db, thread, author_kind="person", author_ref=person, body=word)
                 for word in ("two", "three", "four")]
        seen = await actions.call("board.read", {"thread_id": thread, "limit": 2},
                                  bee_context(turns_db, bee, person))
        assert [item["id"] for item in seen["posts"]] == [later[2], later[1]]
        assert seen["opening"]["id"] == first and seen["order"] == "newest first"
        human = await actions.call("board.read", {"thread_id": thread}, admin_context(turns_db, person))
        assert [item["id"] for item in human["posts"]] == [first, *later]
        assert "opening" not in human

    run(scenario())


@requires_database
def test_a_board_turn_that_says_delivered_stays_active(turns_db):
    async def scenario():
        person = await make_person(turns_db, role="admin")
        bee = await make_bee(turns_db)
        await autonomy(turns_db)
        automation = await insert_board_turn(turns_db, person_key=person, bee_id=bee)
        answer = {**pass_answer("delivered"), "notify": True}
        state, client = fixture_state(turns_db, ScriptedModel(answer))
        async with client:
            await runner.run_automation(state, automation)
        async with turns_db.connect() as connection:
            assert await connection.scalar(text("SELECT status FROM automations WHERE id = :id"),
                                           {"id": automation}) == "active"

    run(scenario())


@requires_database
def test_seeding_moves_old_board_turns_and_gives_custom_agents_one(turns_db):
    async def scenario():
        person = await make_person(turns_db, role="admin")
        await seed_bees(turns_db)
        custom, private = await make_bee(turns_db), await make_bee(turns_db)
        async with turns_db.begin() as connection:
            await connection.execute(text("UPDATE bees SET kind = 'custom' WHERE id = ANY(:ids)"),
                                     {"ids": [custom, private]})
            await connection.execute(text("UPDATE bees SET owner_person = :p WHERE id = :id"),
                                     {"p": person, "id": private})
        await seed_agents(turns_db)

        async def turn(bee_id):
            async with turns_db.connect() as connection:
                return (await connection.execute(text("""
                    SELECT a.id, a.status, a.instruction, a.trigger, s.rrule, s.enabled
                    FROM automations a JOIN schedules s ON s.id = a.schedule_id WHERE a.slug = :slug
                """), {"slug": board_turn_slug(bee_id)})).mappings().first()

        made = await turn(custom)
        assert made["status"] == "active" and made["enabled"]
        assert made["rrule"] == board_turn_rrule(custom)
        assert made["instruction"] == BOARD_TURN_INSTRUCTION
        assert await turn(private) is None
        assert await seed_custom_board_turns(turns_db) == 0

        async def put(bee_id, rrule, status="active", last="read"):
            row = await turn(bee_id)
            async with turns_db.begin() as connection:
                await connection.execute(text("""
                    UPDATE automations SET status = :status,
                        trigger = jsonb_set(trigger, '{rrule}', to_jsonb(CAST(:rrule AS text))),
                        state = jsonb_build_object('last_status', CAST(:last AS text))
                    WHERE id = :id
                """), {"status": status, "rrule": rrule, "last": last, "id": row["id"]})
                await connection.execute(text("""
                    UPDATE schedules SET rrule = :rrule, enabled = :on
                    WHERE id = (SELECT schedule_id FROM automations WHERE id = :id)
                """), {"rrule": rrule, "on": status == "active", "id": row["id"]})

        await put("scout", "FREQ=DAILY;BYHOUR=13;BYMINUTE=3")
        await put("home", "FREQ=DAILY;BYHOUR=8;BYMINUTE=0")
        await put("kitchen", "FREQ=DAILY;BYHOUR=12;BYMINUTE=36", "done", "delivered")
        await put("media", "FREQ=DAILY;BYHOUR=12;BYMINUTE=45", "done", "read")
        await seed_agents(turns_db)
        scout, home = await turn("scout"), await turn("home")
        assert scout["rrule"] == scout["trigger"]["rrule"] == board_turn_rrule("scout")
        assert home["rrule"] == home["trigger"]["rrule"] == "FREQ=DAILY;BYHOUR=8;BYMINUTE=0"
        kitchen, media = await turn("kitchen"), await turn("media")
        assert kitchen["status"] == "active" and kitchen["enabled"]
        assert media["status"] == "done" and not media["enabled"]

    run(scenario())


def test_a_watched_thread_speaks_with_every_post_and_a_muted_one_only_with_a_mention():
    chatter = post(1, author="bart", kind="bee", thread=7)
    assert not inbox.speaks_to(chatter, "pip")
    assert inbox.speaks_to(chatter, "pip", watch="watching")
    assert not inbox.speaks_to(post(2, parent_bee="pip", thread=7), "pip", watch="muted")
    assert not inbox.speaks_to(post(2, starter="pip", thread=7), "pip", watch="muted")
    assert inbox.speaks_to(post(2, mentions=("pip",), thread=7), "pip", watch="muted")


def test_a_muted_thread_stays_out_of_the_inbox_and_never_wakes():
    posts = [post(3, thread=7, parent_bee="pip", minutes=30), post(2, thread=8, minutes=30)]
    muted = inbox.sort_inbox(posts, bee_id="pip", name=None, answered=set(),
                             since=NOW - timedelta(hours=2), watches={7: "muted"})
    assert [item.id for item in muted.direct] == []
    assert [item.id for item in muted.people] == [2]
    watching = inbox.sort_inbox(posts, bee_id="pip", name=None, answered=set(),
                                since=NOW - timedelta(hours=2), watches={8: "watching"})
    assert [item.id for item in watching.direct] == [2, 3]
    wakes = inbox.choose_wakes([post(3, thread=7, parent_bee="pip", minutes=30)],
                               [candidate("pip", 1, watches={7: "muted"})], {}, now=NOW)
    assert wakes == []


def test_a_private_message_wakes_its_agents_and_is_kept_apart_from_threads():
    now = datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)
    message = inbox.BoardPost(
        id=7, thread_id=0, topic="Groceries", author_kind="person", author_ref="alice",
        author_name="Alice", body="Milk?", created_at=now - timedelta(minutes=20),
        mentions=("scout",), conversation_id=3,
    )
    post = inbox.BoardPost(
        id=7, thread_id=9, topic="Other", author_kind="person", author_ref="alice",
        author_name="Alice", body="Hello", created_at=now - timedelta(minutes=30),
    )
    assert message.key != post.key and message.place != post.place
    sorted_ = inbox.sort_inbox([message, post], bee_id="scout", name=None, answered={7},
                               since=now - timedelta(hours=1))
    assert sorted_.direct == [message]
    candidate = {"id": "scout", "name": "Scout", "kind": "worker", "automation_id": 1,
                 "last_turn": now - timedelta(hours=2), "wakes_today": 0}
    wakes = inbox.choose_wakes([message], [candidate], {}, now=now)
    assert [(wake.bee_id, wake.post_id) for wake in wakes] == [("scout", 7)]
    other = {**candidate, "id": "worker", "automation_id": 2}
    assert inbox.choose_wakes([message], [other], {}, now=now) == []


def test_a_private_message_is_rendered_on_its_own_and_apart_from_the_board():
    now = datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)
    message = inbox.BoardPost(
        id=7, thread_id=0, topic="Groceries", author_kind="person", author_ref="alice",
        author_name="Alice", body="Milk?", created_at=now - timedelta(minutes=20),
        mentions=("scout",), conversation_id=3,
    )
    reply = inbox.BoardPost(
        id=8, thread_id=9, topic="Photos", author_kind="person", author_ref="bob",
        author_name="Bob", body="@Scout photos or notes?", created_at=now - timedelta(minutes=10),
        mentions=("scout",),
    )
    text = inbox.render(inbox.Inbox(direct=[message, reply], people=[], others=[]), now=now)
    private, public = text.index(inbox.PRIVATE_INTRO), text.index(inbox.DIRECT_INTRO)
    assert private < text.index("private message 7 from Alice") < public < text.index("post 8 by Bob")
    assert "conversation 3" in text[private:public] and "post 8" not in text[private:public]


def test_a_private_message_never_wakes_an_agent_outside_it():
    now = datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)
    # Message 7 names Bart; Bart is not in its conversation.
    message = inbox.BoardPost(
        id=7, thread_id=0, topic="Hi", author_kind="person", author_ref="alice",
        author_name="Alice", body="say hi to Bart", created_at=now - timedelta(minutes=20),
        mentions=("scout",), conversation_id=3,
    )
    bart = {"id": "bart", "name": "Bart", "kind": "pet", "automation_id": 2,
            "last_turn": now - timedelta(hours=2), "wakes_today": 0}
    assert not inbox.speaks_to(message, "bart", "Bart")
    assert inbox.choose_wakes([message], [bart], {}, now=now) == []
    sorted_ = inbox.sort_inbox([message], bee_id="bart", name="Bart", answered=set(), since=None)
    assert not sorted_


def test_agents_stop_waking_each_other_in_a_private_back_and_forth():
    now = datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)

    def message(id_, author, minutes, mentions=()):
        return inbox.BoardPost(
            id=id_, thread_id=0, topic="Shift", author_kind="bee", author_ref=author,
            author_name=author, body="...", created_at=now - timedelta(minutes=minutes),
            mentions=mentions, conversation_id=5)

    posts = [message(6, "worker", 60, ("scout",)), message(5, "scout", 70), message(4, "worker", 80),
             message(3, "scout", 90), message(2, "worker", 100), message(1, "scout", 110)]
    scout = {"id": "scout", "name": "Scout", "kind": "worker", "automation_id": 1,
             "last_turn": now - timedelta(minutes=65), "wakes_today": 0}
    assert inbox.choose_wakes(posts, [scout], {}, now=now) == []
