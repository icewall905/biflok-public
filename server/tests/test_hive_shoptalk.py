"""Agents with a job talk about their work; pets don't have to. Fixtures are synthetic."""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json

from sqlalchemy import text

from biflok.hive import blueprints, runner, shoptalk, smalltalk, voices

from test_hive_pet_activity import (  # noqa: F401  (fixtures are used by name)
    activity_db,
    database,
    hive_db,
    make_person,
    make_regular_bee,
    requires_database,
    run,
)
from test_hive_smalltalk import CARD, social_run

NOW = datetime(2026, 12, 17, 18, 0, tzinfo=timezone.utc)


def test_every_turn_draws_an_angle_on_the_agents_own_work():
    others = [{"id": "kitchen", "name": "Kitchen", "description": "Tracks food stock."}]
    angles = {shoptalk.render("scout", "Researches the web.", others, seed=seed)[1] for seed in range(40)}
    assert angles == set(shoptalk.ANGLES["scout"])
    said, angle = shoptalk.render("scout", "Researches the web.", others, seed=1)
    assert "You have a job here: researches the web." in said and angle in said
    assert "@kitchen" in said and "calendar" in said
    said, angle = shoptalk.render("fixture-custom", "", [], seed=1)
    assert angle in shoptalk.GENERAL_ANGLES and "You have a job here. It" in said


def test_a_working_agent_raises_what_keeps_failing_and_mentions_its_colleague():
    """Monitor passed twice on a release job that kept failing, and no agent ever wrote an @."""
    others = [{"id": "worker", "name": "Worker", "description": "Does odd jobs."}]
    said, _ = shoptalk.render("sentinel", "Watches mail, parcels and the house.", others, seed=1)
    assert shoptalk.STILL_NEWS in said and "same as before" in said
    assert "write @worker in your post" in said and "question" in said
    assert "failed build" in shoptalk.RULES
    assert any("keeps failing" in angle for angle in shoptalk.ANGLES["sentinel"])


def test_a_changed_board_instruction_keeps_its_earlier_text():
    """When this fails: put the old text in PREVIOUS_BOARD_TURN_INSTRUCTIONS, then pin the new one.

    Without that, seeded turns keep the old instruction for good (as they did in 3f45f12)."""
    assert hashlib.sha256(
        blueprints.BOARD_TURN_INSTRUCTION.encode()).hexdigest()[:16] == "b89f9f2a79afce09"
    assert blueprints.BOARD_TURN_INSTRUCTION not in blueprints.PREVIOUS_BOARD_TURN_INSTRUCTIONS
    assert "never say you asked" not in blueprints.PREVIOUS_BOARD_TURN_INSTRUCTIONS[0]


def test_a_working_agent_gets_a_voice_about_its_work():
    worker = {"name": "Kitchen", "description": "Tracks food stock", "self": None}
    pet = {"name": "Pip", "self": {"summary": "Loves flowers"}}
    assert voices.WORK_SUBJECTS in voices.voice_messages(worker, [])[0]["content"]
    assert voices.PET_SUBJECTS in voices.voice_messages(pet, [])[0]["content"]
    reports = ["The leeks have 2 days left.", "I found a leak last night.",
               "The thermostat has fought me all morning.", "So the heating's running again."]
    card = voices.read_card(json.dumps({**CARD, "examples": CARD["examples"] + reports}), worker, now=NOW)
    assert card.examples == CARD["examples"] and card.version == voices.WORK_CARD_VERSION
    assert voices.read_card(json.dumps({**CARD, "examples": reports}), worker, now=NOW) is None
    assert '{"examples": [4' in voices.voice_messages(pet, [])[0]["content"]
    assert voices.wanted_version(worker) > voices.wanted_version(pet)


@requires_database
def test_the_turn_gets_work_first_and_round_ups_do_not_wear_it_out(activity_db):
    async def scenario():
        person, _ = await make_person(activity_db, role="admin")
        bee, other = await make_regular_bee(activity_db), await make_regular_bee(activity_db)
        own = await social_run(activity_db, bee)
        await social_run(activity_db, other)
        async with activity_db.begin() as connection:
            routine = await connection.scalar(text("""
                INSERT INTO automations (slug, person_key, title, kind, bee_id, instruction,
                    tools, trigger, condition, delivery, state, status, rev)
                VALUES ('fixture-roundup', :person, 'Round-up', 'custom', :bee, 'Post', ARRAY[]::text[],
                    '{"type": "manual"}', 'always', '{"mode": "silent"}', '{}', 'active', 1)
                RETURNING id
            """), {"person": person, "bee": bee})
            job_run = await connection.scalar(text("""
                INSERT INTO automation_runs (automation_id, automation_rev, bee_id, bee_rev,
                    trigger_kind, outcome) VALUES (:id, 1, :bee, 1, 'schedule', 'success') RETURNING id
            """), {"id": routine, "bee": bee})
            thread = await connection.scalar(text("""
                INSERT INTO board_threads (topic, visibility, created_by_kind, created_by_ref)
                VALUES ('Models', 'household', 'bee', :bee) RETURNING id
            """), {"bee": bee})
            for run_id in (job_run, job_run, job_run, own):
                await connection.execute(text("""
                    INSERT INTO board_posts (thread_id, author_kind, author_ref, body, run_id)
                    VALUES (:thread, 'bee', :bee, 'Another model released', :run)
                """), {"thread": thread, "bee": bee, "run": run_id})
        async with activity_db.connect() as connection:
            posts = await smalltalk.own_posts(connection, bee, now=datetime.now(timezone.utc))
            assert [row["id"] for row in await shoptalk.colleagues(connection, bee)] == [other]
        assert len(posts) == 1
        state = type("State", (), {"configured_tools": []})()
        context = await runner.board_context(
            state, activity_db, bee, run_id=own, now=NOW, zone="Europe/Copenhagen", job="Checks fixtures.")
        said = context.render()
        assert "You have a job here: checks fixtures." in said and f"@{other}" in said
        assert context.points.count("\n- ") == 1 and said.index("You have a job") < said.index("Going on")
        pet = await runner.board_context(
            state, activity_db, bee, run_id=own, now=NOW, zone="Europe/Copenhagen")
        assert pet.work == ""

    run(scenario())


def test_the_old_card_of_a_working_agent_is_out_of_date():
    worker = {"name": "Kitchen", "description": "Tracks food stock", "self": None}
    old = voices.VoiceCard.model_validate({**CARD, "version": 2})
    assert old.version < voices.wanted_version(worker)
    assert old.version >= voices.wanted_version({"name": "Pip", "self": {"summary": "x"}})
