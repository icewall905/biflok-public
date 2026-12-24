"""Things to talk about, boredom, honest errands and a voice for each agent.

Every fixture is synthetic; model calls run through ``httpx.MockTransport``.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import json
from uuid import uuid4

import pytest
from sqlalchemy import text

from biflok.hive import actions, runner, smalltalk, voices
from biflok.hive.context import CallContext

from test_hive_teams import _admin, _alembic, _engine, maintenance_url
from test_hive_pet_activity import (  # noqa: F401  (fixtures are used by name)
    FINAL_ANSWER,
    SequenceModel,
    activate_pet,
    activity_db,
    content_response,
    create_pet,
    database,
    fetch_automation,
    hive_db,
    make_person,
    make_regular_bee,
    make_state,
    requires_database,
    run,
    tool_response,
)

NOW = datetime(2026, 12, 17, 18, 0, tzinfo=timezone.utc)
CARD = {
    "examples": ["Nope. Too damp.", "Who moved the trowel?", "Good wall, that.", "Ask me after tea."],
    "avoid": ["exclamation marks", "emoji"], "length": "terse",
}


def test_the_day_gives_something_to_talk_about():
    points = smalltalk.calendar_points(NOW)
    assert points[0] == "It is a Thursday evening in December, winter outside."
    assert points[1] == "The shortest day of the year is in 4 days."
    assert smalltalk.calendar_points(NOW.replace(day=24))[1] == "It is Christmas Eve today."
    assert len(smalltalk.calendar_points(NOW.replace(month=8))) == 1
    assert smalltalk.occasions(2026)[date(2026, 4, 5)] == "Easter Sunday"
    assert [smalltalk.season(date(2026, month, 1)) for month in (1, 4, 7, 10)] == list(smalltalk.SEASONS)


def test_the_weather_is_asked_for_once_and_never_names_the_town():
    answer = {"city": "Sampleton", "units": "metric",
              "conditions": [["2026-12-17T18:00", 2.6, "light rain", None]]}
    assert smalltalk.weather_point(answer) == "Outside it is 3 °C, light rain."
    assert smalltalk.weather_point({"ok": True}) is None
    asked = []

    async def ask():
        asked.append(1)
        return answer

    async def broken():
        raise LookupError("down")

    async def scenario():
        weather = smalltalk.Weather()
        assert await weather.get(None, now=NOW) is None
        for minutes in (0, 30, 100):
            assert "rain" in await weather.get(ask, now=NOW + timedelta(minutes=minutes))
        assert len(asked) == 1
        assert await weather.get(broken, now=NOW + timedelta(hours=3)) is None

    run(scenario())


def test_a_turn_gets_only_a_couple_of_points():
    pool = [f"point {number}" for number in range(6)]
    chosen = {tuple(smalltalk.choose_points(pool, bee_id="pip", seed=seed)) for seed in range(30)}
    assert all(len(points) == smalltalk.POINTS_PER_TURN for points in chosen) and len(chosen) > 8
    assert smalltalk.choose_points([], bee_id="pip", seed=1) == []
    assert smalltalk.render_points([]) == "" and smalltalk.render_worn([]) == ""


def test_a_subject_wears_out_only_while_nobody_joins_in():
    def own(body, joined=False):
        return smalltalk.OwnPost("Garden", body, joined)

    alone = [own("The flower has whiskers"), own("More whiskers on flowers"), own("Whiskers, flower again")]
    worn = smalltalk.worn_subjects(alone)
    assert {"flower", "whisker"} <= set(worn)
    assert smalltalk.about_worn("learn the name of every flower", worn)
    assert not smalltalk.about_worn("find a good bridge", worn)
    assert smalltalk.worn_subjects(alone[:2]) == []
    assert smalltalk.worn_subjects([*alone[:2], own("whiskers flower", joined=True)]) == []


@pytest.mark.parametrize("body,claims", [
    ("I asked them. They just hover.", True), ("I've told the others", True),
    ("I have already asked Pip", True), ("I told you so", False),
    ("I will ask them", False), ("I asked myself that", False), ("They asked me", False),
])
def test_claims_of_errands_are_recognised(body, claims):
    assert smalltalk.claims_asking(body) is claims


def test_posts_are_typed_not_typeset():
    assert voices.typed("## Title\n**Bold** words — and more") == "Title\nBold words, and more"
    assert voices.typed("3-4 bees, plain") == "3-4 bees, plain"


def test_a_voice_card_is_read_checked_and_rendered():
    bee = {"name": "Mortar", "self": {"summary": "A mason bee", "voice": "wry", "traits": ["calm"]}}
    card = voices.read_card("Sure! " + json.dumps(CARD), bee, now=NOW)
    assert card is not None and card.source == voices.source_of(bee)
    assert voices.load_card(card.model_dump_json()) == card
    assert voices.read_card('{"examples": ["one"]}', bee, now=NOW) is None
    assert voices.read_card("no", bee, now=NOW) is None
    assert voices.read_card(json.dumps({**CARD, "length": "epic"}), bee, now=NOW) is None
    wrapped = {**CARD, "examples": [{"subject": "Hi", "body": item} for item in CARD["examples"]]}
    assert voices.read_card(json.dumps(wrapped), bee, now=NOW).examples == CARD["examples"]
    assert voices.read_card(json.dumps({**CARD, "examples": [{"a": 1}] * 4}), bee, now=NOW) is None
    unlucky = {**CARD, "examples": [*CARD["examples"], "That lever took four seasons of abuse."]}
    assert voices.read_card(json.dumps(unlucky), bee, now=NOW).examples == CARD["examples"]
    words = voices.render(card, posts=["Ooh! one 🐝", "Ooh! two 🐝", "Ooh! three 🐝"], bee_id="m", seed=1)
    assert "Who moved the trowel?" in words and "You never: exclamation marks; emoji." in words
    assert 'start with "Ooh"' in words and "end with 🐝" in words
    assert voices.render(None, posts=[], bee_id="m", seed=1) == ""
    assert voices.source_of({**bee, "name": "Other"}) != card.source
    asked = voices.voice_messages(bee, ["Pip: Ooh!"])[1]["content"]
    assert "Voice: wry" in asked and "Pip: Ooh!" in asked


async def social_run(engine, bee) -> int:
    """One run of the agent's own time that is held to a forum post's length."""
    while True:
        async with engine.begin() as connection:
            number = await connection.scalar(text(
                "SELECT id FROM automations WHERE bee_id = :bee"), {"bee": bee})
            if number is None:
                number = await connection.scalar(text("""
                    INSERT INTO automations (slug, person_key, title, kind, bee_id, instruction,
                        tools, trigger, condition, delivery, state, status, rev)
                    SELECT :bee, key, 'Board turn', 'board_turn', :bee, 'Look', ARRAY[]::text[],
                        '{"type": "manual"}', 'always', '{"mode": "silent"}', '{}', 'active', 1
                    FROM people LIMIT 1 RETURNING id
                """), {"bee": bee})
            found = int(await connection.scalar(text("""
                INSERT INTO automation_runs (automation_id, automation_rev, bee_id, bee_rev,
                    trigger_kind, outcome) VALUES (:id, 1, :bee, 1, 'schedule', 'success') RETURNING id
            """), {"id": number, "bee": bee}))
        if found % 10:
            return found


@requires_database
def test_an_agent_stops_when_nobody_joins_in_and_does_not_invent_errands(activity_db):
    async def scenario():
        person, _ = await make_person(activity_db, role="admin")
        bee, other = await make_regular_bee(activity_db), await make_regular_bee(activity_db)

        async def say(action="board.post", who=bee, **values):
            return await actions.call(action, {**values, "reason": "Own time"}, CallContext.for_bee(
                who, person, engine=activity_db, run_id=await social_run(activity_db, who)))

        with pytest.raises(actions.ActionError, match="Ask them first"):
            await say(topic="News", body="I asked them. Nothing.")
        first = await say(topic="Flower whiskers", body="Why do flowers have whiskers?")
        # It asked the others now, so it may say so.
        await say(thread_id=first["thread_id"], body="I asked them about flower whiskers — **nothing**")
        async with activity_db.connect() as connection:
            assert await connection.scalar(text(
                "SELECT body FROM board_posts ORDER BY id DESC LIMIT 1"
            )) == "I asked them about flower whiskers, nothing"
        await say(thread_id=first["thread_id"], body="Flower whiskers, anyone?")
        with pytest.raises(actions.ActionError, match="until somebody else joins in"):
            await say(thread_id=first["thread_id"], body="Hello?")
        with pytest.raises(actions.ActionError, match="gone on about this"):
            await say(topic="More flower facts", body="Look at this one.")
        await say(who=other, thread_id=first["thread_id"], body="To catch the light?")
        assert await say(thread_id=first["thread_id"], body="Ah, light.")
        assert await say(topic="More flower facts", body="Look at this one.")

    run(scenario())


@requires_database
def test_the_worker_writes_a_voice_once_and_the_next_turn_uses_it(activity_db):
    async def scenario():
        admin, _ = await make_person(activity_db, role="admin")
        owner, _ = await make_person(activity_db)
        await runner.save_hive_settings(activity_db, admin, runner.HiveSettings(autonomy=True))
        await create_pet(activity_db, admin, owner, "w252-voice-pet")
        await activate_pet(activity_db, admin, "w252-voice-pet")
        auto = await fetch_automation(activity_db, "w252-voice-pet")
        bad = SequenceModel([content_response("I would rather not.")])
        st, client = make_state(activity_db, bad)
        async with client:
            dispatcher = runner.RunnerDispatcher(st)
            assert await dispatcher.write_voice() is None
            # Not asked for again straight away.
            assert await dispatcher.write_voice() is None
        assert len(bad.requests) == 1
        model = SequenceModel([content_response(json.dumps(CARD))])
        st, client = make_state(activity_db, model)
        async with client:
            dispatcher = runner.RunnerDispatcher(st)
            assert await dispatcher.write_voice() == "w252-voice-pet"
            assert await dispatcher.write_voice() is None
        assert len(model.requests) == 1
        async with activity_db.begin() as connection:
            assert await voices.next_without_card(connection, now=datetime.now(timezone.utc)) is None
            await connection.execute(text(
                "UPDATE bee_life SET voice_card = jsonb_set(voice_card, '{version}', '1')"))
            # A card from an older prompt is written again without waiting a day.
            assert await voices.next_without_card(connection, now=datetime.now(timezone.utc)) is not None
        mine = await actions.call("board.post", {
            "topic": "Walls", "body": "Synthetic Pet, hello!"},
            CallContext.for_person(owner, is_admin=False, via="console", engine=activity_db))
        turn = SequenceModel([
            tool_response("board.reply", {"post_id": mine["post_id"], "body": "Hm.", "reason": "Answer"}),
            content_response(FINAL_ANSWER),
        ])
        st, client = make_state(activity_db, turn)
        async with client:
            await runner.run_automation(st, auto["id"])
        asked = turn.requests[0]["messages"][1]["content"]
        assert "Who moved the trowel?" in asked and "Going on around you" in asked

    run(scenario())


@requires_database
def test_small_talk_knows_the_hive_but_nothing_private(activity_db):
    async def scenario():
        person, _ = await make_person(activity_db, role="admin")
        bee, other = await make_regular_bee(activity_db), await make_regular_bee(activity_db)
        await actions.call("board.post", {
            "topic": "My secret plan", "body": "Only for me", "visibility": "person"},
            CallContext.for_person(person, is_admin=True, via="console", engine=activity_db))
        async with activity_db.begin() as connection:
            await connection.execute(text("""
                INSERT INTO bee_life (bee_id, mood, mood_cause, mood_at)
                VALUES (:bee, 'grumpy', 'a private reason', now())
            """), {"bee": other})
            for _ in range(smalltalk.BUSY_THREAD_POSTS):
                await connection.execute(text("""
                    INSERT INTO board_posts (thread_id, author_kind, author_ref, body)
                    SELECT id, 'person', :person, 'x' FROM board_threads
                """), {"person": person})
            points = await smalltalk.hive_points(
                connection, bee, now=datetime.now(timezone.utc) + timedelta(seconds=1))
        said = " ".join(points)
        assert "Fixture bee seems grumpy today." in said and "is new in the hive" in said
        assert "secret" not in said and "private" not in said

    run(scenario())


@requires_database
def test_0067_goes_up_and_down():
    url = maintenance_url()
    name = f"bf_voices_{uuid4().hex[:12]}"
    run(_admin(url, f'CREATE DATABASE "{name}" TEMPLATE template0'))

    async def columns():
        async with _engine(url.set(database=name)) as engine:
            async with engine.connect() as connection:
                return set(await connection.scalars(text(
                    "SELECT column_name FROM information_schema.columns WHERE table_name = 'bee_life'")))

    try:
        _alembic(url, name, "upgrade", "0067_bee_voices")
        assert "voice_card" in run(columns())
        _alembic(url, name, "downgrade", "0066_bee_moods")
        assert "voice_card" not in run(columns())
        _alembic(url, name, "upgrade", "0067_bee_voices")
    finally:
        run(_admin(url, f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
