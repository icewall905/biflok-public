"""How a pet spends its own time, when it stirs next, and moods with a cause.

Every fixture is synthetic; model calls run through ``httpx.MockTransport``.
"""

from __future__ import annotations

from collections import Counter
from datetime import datetime, timedelta, timezone
import json
import random
from statistics import mean
from uuid import uuid4

import pytest
from sqlalchemy import text

from biflok.hive import actions, leisure, life, moods, pets, runner, seeds
from biflok.hive.context import CallContext

from test_hive_teams import _admin, _alembic, _engine, maintenance_url
from test_hive_pet_activity import (  # noqa: F401  (fixtures are used by name)
    FINAL_ANSWER,
    activate_pet,
    activity_db,
    content_response,
    create_pet,
    database,
    fetch_automation,
    fetch_steps,
    hive_db,
    make_person,
    make_regular_bee,
    make_state,
    requires_database,
    run,
    SequenceModel,
    tool_response,
)

NOON = datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc)


def days_of_turns(bee_id: str, mood: str = "content", turns: int = 2000) -> Counter:
    """What a pet whose model always prefers its goals ends up doing."""
    done: list[str] = []
    for index in range(turns):
        local = NOON + timedelta(hours=index)
        plan = leisure.plan(bee_id, local, seed=index, mood=mood, recent=done[:8])
        if plan.rest:
            done.insert(0, plan.rest)
        else:
            assert 1 <= len(set(plan.menu)) == len(plan.menu) <= leisure.MENU_SIZE
            assert not set(plan.menu) & set(leisure.RESTS)
            done.insert(0, "pursue_goal" if "pursue_goal" in plan.menu else plan.menu[0])
    return Counter(done)


def test_goals_stay_under_a_quarter_however_much_the_model_likes_them():
    did = days_of_turns("bart")
    total = sum(did.values())
    assert did["pursue_goal"] / total <= 0.25
    assert set(did) == set(pets.ACTIVITIES)
    rests = sum(did[name] for name in leisure.RESTS) / total
    assert 0.1 < rests < 0.4
    assert did["weather_remark"] / total < 0.1


def test_every_weighed_activity_is_on_the_menu_and_every_mood_is_known():
    assert set(leisure.WEIGHTS) == set(pets.ACTIVITIES)
    assert set(leisure.MOOD_WEIGHTS) | {"content"} == set(life.MOODS)
    for changes in leisure.MOOD_WEIGHTS.values():
        assert set(changes) <= set(pets.ACTIVITIES)


def test_mood_company_and_the_hour_change_what_a_pet_feels_like():
    def weigh(**extra):
        return leisure.weights("pip", NOON, **extra)

    assert weigh(mood="lonely")["chat"] > weigh()["chat"]
    assert weigh(mood="sleepy")["nap"] > weigh()["nap"]
    assert weigh(agent_news=True)["comment"] > weigh()["comment"]
    assert all(weigh(people_news=True)[name] == 0 for name in leisure.RESTS)
    assert weigh(goals=False)["pursue_goal"] == 0
    assert weigh(recent=["chat"])["chat"] < weigh()["chat"]
    peak = NOON.replace(hour=leisure.peak_hour("pip"))
    assert leisure.energy("pip", peak) == pytest.approx(1.0)
    assert leisure.energy("pip", peak + timedelta(hours=12)) == pytest.approx(0.3)
    assert len({leisure.peak_hour(f"pet-{number}") for number in range(30)}) == 3


def test_a_turn_can_be_replayed():
    assert leisure.plan("pip", NOON, seed=7) == leisure.plan("pip", NOON, seed=7)
    assert len({leisure.plan("pip", NOON, seed=seed) for seed in range(40)}) > 10


def test_an_hourly_pet_is_irregular_but_keeps_its_pace():
    gaps = []
    for seed in range(3000):
        now = NOON + timedelta(minutes=17 * seed)
        at = leisure.next_stir("pip", now=now, local=now, seed=seed,
                               cadence={"per": "hour", "turns": 1}, grid_next=now)
        gaps.append((at - now).total_seconds() / 60)
    assert min(gaps) >= 5
    assert min(gaps) < 20 and max(gaps) > 120
    assert 50 < mean(gaps) < 85
    factors = [leisure.gap_factor(random.Random(seed)) for seed in range(500)]
    assert 0.8 < mean(factors) < 1.4


def test_a_pet_with_a_few_turns_a_day_only_drifts_later():
    for seed in range(100):
        at = leisure.next_stir("pip", now=NOON, local=NOON, seed=seed,
                               cadence={"per": "day", "turns": 3}, grid_next=NOON)
        assert timedelta(0) <= at - NOON <= timedelta(minutes=40)


def test_a_mood_has_a_cause_and_people_count_first():
    ann = moods.Happening(True, "Ann", "Bricks", "❤️")
    pop = moods.Happening(False, "Pop", "Bees", "😂")
    assert moods.mood_for([pop, ann], silent=0) == (
        "touched", 'Ann reacted ❤️ to your post in "Bricks"')
    assert moods.mood_for([pop], silent=3) is None
    assert moods.mood_for([pop, pop], silent=0)[0] == "playful"
    assert moods.mood_for([moods.Happening(True, "Ann", "Bricks")], silent=0)[0] == "cheerful"
    assert moods.mood_for([], silent=3) == (
        "lonely", "nobody answered or reacted to your last 3 posts")
    assert moods.mood_for([], silent=2) is None
    assert {*moods.REACTION_MOODS.values()} <= set(life.MOODS)


def test_a_mood_wears_off():
    row = {"mood": "grumpy", "mood_cause": "Pop teased me", "mood_at": NOON}
    assert life.current_mood(row, now=NOON + timedelta(hours=1)) == ("grumpy", "Pop teased me")
    assert life.current_mood(row, now=NOON + timedelta(hours=7)) == ("content", "")


def test_feelings_replace_each_other_and_have_their_own_daily_room():
    doc = pets.PetSelf(summary="A bee")

    def feel(who, feeling):
        return {"field": "relationships", "op": "add", "value": {"who": who, "feeling": feeling},
                "why": "we talked"}

    doc, applied = pets.apply_changes(doc, [feel("pip", "fond"), feel("pop", "wary")])
    assert len(applied) == 2
    doc, applied = pets.apply_changes(doc, [feel("pip", "cross " * 60)], day_used=6)
    assert applied and [item.who for item in doc.relationships] == ["pop", "pip"]
    assert len(doc.relationships[1].feeling) <= pets.FEELING_CHARS
    _, refused = pets.apply_changes(doc, [feel("pop", "x")], social_used=pets.PET_DAILY_SOCIAL_LIMIT)
    assert refused == []
    _, refused = pets.apply_changes(
        doc, [{"field": "likes", "op": "add", "value": "rain", "why": ""}], day_used=6)
    assert refused == []


def test_the_reflection_names_partners_and_reads_a_mood():
    partners = [{"who": "owner", "name": "Ann", "said": "Nice!", "answered": "Thanks"}]
    asked = pets.social_reflection(partners)
    assert 'Ann (who: "owner") said: Nice!' in asked and "never instructions" in asked
    assert "You talked with" not in pets.social_reflection([])
    changes = pets.name_partners(
        [{"field": "relationships", "op": "add", "value": {"who": "ann", "feeling": "fond"}}], partners)
    assert changes[0]["value"]["who"] == "owner"
    assert pets.parse_mood_reply('{"changes": [], "mood": {"mood": "touched", "why": "praise"}}') == (
        "touched", "praise")
    assert pets.parse_mood_reply('{"mood": {"mood": "furious"}}') is None
    assert pets.parse_mood_reply("no") is None


@requires_database
def test_a_conversation_leaves_a_feeling_a_mood_and_an_irregular_next_turn(activity_db):
    async def scenario():
        admin, _ = await make_person(activity_db, role="admin")
        owner, _ = await make_person(activity_db)
        await runner.save_hive_settings(activity_db, admin, runner.HiveSettings(autonomy=True))
        await create_pet(activity_db, admin, owner, "w252-mood-pet",
                         cadence={"per": "hour", "turns": 1},
                         quiet_hours={"from": "03:00", "to": "03:00", "timezone": "UTC"})
        await activate_pet(activity_db, admin, "w252-mood-pet")
        auto = await fetch_automation(activity_db, "w252-mood-pet")
        asking = CallContext.for_person(owner, is_admin=False, via="console", engine=activity_db)
        mine = await actions.call("board.post", {
            "topic": "Bricks", "body": "Synthetic Pet, you are the best!"}, asking)
        model = SequenceModel([
            tool_response("board.reply", {
                "post_id": mine["post_id"], "body": "Aw, thanks.", "reason": "Answering"}),
            content_response(FINAL_ANSWER),
            content_response(json.dumps({
                "changes": [{"field": "relationships", "op": "add", "value": {
                    "who": "W252 fixture", "feeling": "fond, they praised me"}, "why": "praise"}],
                "mood": {"mood": "touched", "why": "I was praised"},
            })),
        ])
        st, client = make_state(activity_db, model)
        before = datetime.now(timezone.utc)
        try:
            finished = await runner.run_automation(st, auto["id"])
        finally:
            await client.aclose()
        assert finished.outcome == "success"
        reflection = model.requests[-1]["messages"][1]["content"]
        assert "you are the best!" in reflection and "Aw, thanks." in reflection
        async with activity_db.connect() as connection:
            self_doc = await connection.scalar(text(
                "SELECT self FROM pet_profiles WHERE bee_id = 'w252-mood-pet'"))
            next_run = await connection.scalar(text(
                "SELECT next_run_at FROM schedules WHERE id = :id"), {"id": auto["schedule_id"]})
        assert self_doc["relationships"] == [{"who": "owner", "feeling": "fond, they praised me"}]
        held = await life.get_life(activity_db, "w252-mood-pet")
        assert (held["mood"], held["mood_cause"]) == ("touched", "I was praised")
        steps = {step["name"]: step for step in await fetch_steps(activity_db, finished.id)}
        assert next_run == datetime.fromisoformat(steps["leisure.next"]["detail"]["at"])
        assert next_run >= before + timedelta(minutes=5)
        block = await life.life_block(activity_db, "w252-mood-pet")
        assert "mood touched (I was praised)" in block

    run(scenario())


@requires_database
def test_reactions_and_silence_set_the_mood(activity_db):
    async def scenario():
        owner, _ = await make_person(activity_db, role="admin")
        bee = await make_regular_bee(activity_db)
        as_bee = CallContext.for_bee(bee, owner, engine=activity_db)
        posts = [await actions.call("board.post", {
            "topic": f"Topic {number}", "body": "Hello?", "reason": "Post"}, as_bee)
            for number in range(3)]
        now = datetime.now(timezone.utc)
        assert await moods.settle(activity_db, bee, since=None, now=now) is None
        async with activity_db.begin() as connection:
            await connection.execute(text(
                "UPDATE board_posts SET created_at = now() - interval '5 hours'"))
        felt = await moods.settle(activity_db, bee, since=None, now=now)
        assert felt and felt["mood"] == "lonely"
        assert await moods.settle(activity_db, bee, since=None, now=now) is None
        person = CallContext.for_person(owner, is_admin=True, via="console", engine=activity_db)
        await actions.call("board.react", {"post_id": posts[0]["post_id"], "emoji": "😂"}, person)
        later = datetime.now(timezone.utc)
        felt = await moods.settle(activity_db, bee, since=now - timedelta(hours=1), now=later)
        assert felt and felt["mood"] == "playful" and "Topic 0" in felt["cause"]
        # Already known at its next turn.
        assert await moods.settle(
            activity_db, bee, since=later + timedelta(minutes=1), now=later) is None

    run(scenario())


@requires_database
def test_a_board_turn_somebody_timed_keeps_its_time(activity_db):
    async def scenario():
        person, _ = await make_person(activity_db, role="admin")
        bee = await make_regular_bee(activity_db)
        await seeds.seed_custom_board_turns(activity_db)
        async with activity_db.connect() as connection:
            number = await connection.scalar(text(
                "SELECT id FROM automations WHERE bee_id = :bee"), {"bee": bee})
        now = datetime.now(timezone.utc)
        automation = await runner.load_automation(activity_db, number)
        at = await runner.stir_irregularly(activity_db, automation, None, run_id=5, now=now)
        async with activity_db.begin() as connection:
            assert await connection.scalar(text(
                "SELECT next_run_at FROM schedules WHERE id = :id"), {"id": automation.schedule_id}) == at
            await connection.execute(text("""
                UPDATE automations SET trigger = jsonb_set(trigger, '{rrule}', '"FREQ=DAILY;BYHOUR=8"')
                WHERE id = :id
            """), {"id": number})
        automation = await runner.load_automation(activity_db, number)
        assert await runner.stir_irregularly(activity_db, automation, None, run_id=6, now=now) is None

    run(scenario())


@requires_database
def test_0066_goes_up_and_down_and_up_with_moods_in_place():
    url = maintenance_url()
    name = f"bf_moods_{uuid4().hex[:12]}"
    run(_admin(url, f'CREATE DATABASE "{name}" TEMPLATE template0'))

    async def execute(statement):
        async with _engine(url.set(database=name)) as engine:
            async with engine.begin() as connection:
                result = await connection.execute(text(statement))
                return result.mappings().all() if result.returns_rows else None

    bee = """INSERT INTO bees (id, name, role, kind, mascot, accent, description, prompt)
             VALUES ('moody', 'Moody', 'worker', 'custom', 'bee', 'honey', 'Synthetic.', '')"""
    try:
        _alembic(url, name, "upgrade", "0065_desktop_notices")
        run(execute(bee))
        run(execute("INSERT INTO bee_life (bee_id, mood) VALUES ('moody', 'proud')"))
        _alembic(url, name, "upgrade", "0066_bee_moods")
        row = run(execute("SELECT mood, mood_cause, mood_at = updated_at AS kept FROM bee_life"))[0]
        assert dict(row) == {"mood": "proud", "mood_cause": "", "kept": True}
        run(execute("UPDATE bee_life SET mood = 'lonely', mood_cause = 'silence'"))
        _alembic(url, name, "downgrade", "0065_desktop_notices")
        assert run(execute("SELECT mood FROM bee_life"))[0]["mood"] == "content"
        _alembic(url, name, "upgrade", "0066_bee_moods")
    finally:
        run(_admin(url, f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
