"""W2-53 pet evolution: reflection, drift limits, revisions, owner controls and weekly
consolidation.

Every fixture is synthetic. Model calls go through ``httpx.MockTransport`` and no live
Home Assistant, Matrix, notification, GitHub, registry, web or model call is made.
"""

from __future__ import annotations

import asyncio
import copy
from datetime import datetime, timedelta, timezone
import json
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from pydantic import ValidationError
from sqlalchemy import text

from biflok import auth
from biflok.api import create_app
from biflok.bridge import BridgeCache
from biflok.config import Backend, Settings
from biflok.hive import actions, events, pets, prompts, runner, seeds
from biflok.hive.context import CallContext
from biflok.hive.bees import seed_bees
from biflok.settings_store import SecretBox
from biflok.tools.execution import Approvals

from test_hive_guardrails import (  # noqa: F401  (fixtures are used by name)
    database,
    hive_db,
    requires_database,
    run,
)

FIXED_NOW = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)
REFLECT_PROMPT_TEXT = (
    "Here is who you were before this turn, and what you just did and noticed. Did this "
    "change you at all? Most of the time the answer is no, or one small thing. You may: "
    "add or drop a like or dislike, adjust a trait, form or change an opinion, add, finish "
    "or drop a goal, change how you feel about someone. Stay recognisably yourself. Reply "
    "as JSON {changes:[{field, op: add|remove|replace, value, why}]} with at most 2 "
    "changes, or {changes:[]}."
)
FINAL_ANSWER = json.dumps({
    "status": "Done.", "key_facts": {}, "notify": False, "message": "Done.",
})


def base_seed(**overrides) -> dict:
    value = copy.deepcopy(pets.PIP_SEED)
    value.update(overrides)
    return value


async def make_person(engine, *, role: str | None = None, key: str | None = None,
                      username: str | None = None) -> tuple[str, str | None]:
    key = key or f"w253-person-{uuid4().hex[:10]}"
    async with engine.begin() as connection:
        await connection.execute(text("""
            INSERT INTO people (key, display_name, kind, timezone, enabled)
            VALUES (:key, 'W253 fixture', 'adult', 'UTC', true)
        """), {"key": key})
        if role is not None:
            username = username or f"w253-user-{uuid4().hex[:10]}"
            await connection.execute(text("""
                INSERT INTO local_users (username, password_hash, role)
                VALUES (:username, 'fixture-hash', :role)
            """), {"username": username, "role": role})
            await connection.execute(text("""
                INSERT INTO person_identities (person_key, kind, value, trust)
                VALUES (:key, 'console_user', :username, 'verified')
            """), {"key": key, "username": username})
    return key, username


async def create_pet(engine, admin: str, owner: str, pet_id: str, **overrides) -> dict:
    payload = {
        "id": pet_id,
        "name": "Synthetic Pet",
        "species": "bumblebee",
        "owner_person": owner,
        "seed": base_seed(),
        "reason": "Create a synthetic pet",
    }
    payload.update(overrides)
    return await actions.call(
        "pet.create", payload,
        CallContext.for_person(admin, is_admin=True, via="console", engine=engine),
    )


async def activate_pet(engine, admin: str, pet_id: str) -> None:
    await actions.call("pet.update", {
        "id": pet_id, "base_rev": 1, "patch": {"enabled": True},
        "reason": "Enable synthetic pet",
    }, CallContext.for_person(admin, is_admin=True, via="console", engine=engine))


async def fetch_profile(engine, pet_id: str) -> dict:
    async with engine.connect() as connection:
        row = (await connection.execute(text("""
            SELECT bee_id, species, owner_person, seed, self, self_rev, frozen,
                   cadence, quiet_hours
            FROM pet_profiles WHERE bee_id = :id
        """), {"id": pet_id})).mappings().one()
    return dict(row)


async def fetch_revisions(engine, pet_id: str) -> list[dict]:
    async with engine.connect() as connection:
        rows = (await connection.execute(text("""
            SELECT rev, self, changes, author, run_id, created_at
            FROM pet_self_revisions WHERE bee_id = :id ORDER BY rev
        """), {"id": pet_id})).mappings().all()
    return [dict(row) for row in rows]


async def fetch_journal(engine, bee_id: str) -> list[dict]:
    async with engine.connect() as connection:
        rows = (await connection.execute(text("""
            SELECT kind, text FROM bee_journal WHERE bee_id = :bee ORDER BY id DESC
        """), {"bee": bee_id})).mappings().all()
    return [dict(row) for row in rows]


async def fetch_pet_automation(engine, pet_id: str, slug: str) -> dict:
    async with engine.connect() as connection:
        row = (await connection.execute(text("""
            SELECT a.id, a.slug, a.kind, a.status, a.state, a.trigger, a.delivery,
                   a.condition, a.instruction, a.schedule_id,
                   s.rrule, s.timezone, s.enabled AS schedule_enabled, s.next_run_at
            FROM automations a LEFT JOIN schedules s ON s.id = a.schedule_id
            WHERE a.bee_id = :bee AND a.slug = :slug
        """), {"bee": pet_id, "slug": slug})).mappings().first()
    return dict(row) if row is not None else {}


@pytest.fixture(autouse=True)
def whole_menu(monkeypatch):
    """Let the scripted model choose any activity; test_hive_leisure.py covers the weighing."""
    from biflok.hive import leisure

    monkeypatch.setattr(
        leisure, "plan", lambda *args, **kwargs: leisure.Plan(None, pets.ACTIVITY_KEYS),
    )


@pytest.fixture
def evolution_db(hive_db):
    async def clean():
        async with hive_db.begin() as connection:
            for table in (
                "run_steps", "automation_runs", "board_reactions", "board_posts",
                "board_threads",
            ):
                await connection.execute(text(f"DELETE FROM {table}"))
            await connection.execute(text("DELETE FROM pet_self_revisions"))
            await connection.execute(text("DELETE FROM pet_profiles"))
            await connection.execute(text("DELETE FROM bee_journal"))
            await connection.execute(text("DELETE FROM bee_life"))
            await connection.execute(text("DELETE FROM definition_revisions"))
            await connection.execute(text("DELETE FROM automations"))
            await connection.execute(text("DELETE FROM schedules"))
            await connection.execute(text("DELETE FROM jobs"))
            await connection.execute(text("DELETE FROM bees"))
            await connection.execute(text("DELETE FROM tool_packs"))
            await connection.execute(text("DELETE FROM local_users WHERE username LIKE 'w253-%'"))
            await connection.execute(text("DELETE FROM people WHERE key LIKE 'w253-%'"))

    run(clean())
    yield hive_db
    run(clean())


def make_state(engine, model):
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(model), base_url="http://model.test/v1",
    )
    value = SimpleNamespace(
        client=client,
        settings=Settings(
            api_key="fixture",
            primary=Backend(url="http://model.test/v1", model="fixture"),
            tool_rounds=3,
        ),
        approvals=Approvals(b"fixture-key"),
        configured_tools=[],
        db=engine,
        bridge=None,
    )
    return value, client


def content_response(content: str) -> httpx.Response:
    return httpx.Response(200, json={"choices": [{"message": {
        "content": content,
    }, "finish_reason": "stop"}]})


class ActivityModel:
    """Answer the choice, do and optional reflection calls from a script."""

    def __init__(self, *, activity: str = "read_about", why: str = "It fits.",
                 reflect_reply: str = '{"changes": []}') -> None:
        self.activity = activity
        self.why = why
        self.reflect_reply = reflect_reply
        self.requests: list[dict] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.requests.append(body)
        text_value = json.dumps(body.get("messages", []))
        if "activity menu" in text_value.lower() or "choose one activity" in text_value.lower():
            return content_response(json.dumps({
                "activity": self.activity, "why": self.why,
            }))
        if "Did this change you at all?" in text_value:
            return content_response(self.reflect_reply)
        return content_response(FINAL_ANSWER)


# ---------------------------------------------------------------------------
# Pure apply_changes, parse and prompt tests.
# ---------------------------------------------------------------------------


def test_reflect_prompt_key_and_consolidate_prompt_are_registered():
    assert pets.REFLECT_PROMPT == REFLECT_PROMPT_TEXT
    assert prompts.default("pets.reflect") == REFLECT_PROMPT_TEXT
    assert "pets.consolidate" in prompts.keys()
    assert prompts.default("pets.consolidate") == pets.CONSOLIDATE_PROMPT


def test_apply_changes_per_turn_limit_and_valid_shapes():
    seed = pets.PetSelf.model_validate(base_seed())
    changes = [
        {"field": "likes", "op": "add", "value": "lavender", "why": "Smelled nice"},
        {"field": "traits", "op": "add", "value": "patient", "why": "Waited"},
        {"field": "dislikes", "op": "add", "value": "loud noise", "why": "Too loud"},
    ]
    new_self, applied = pets.apply_changes(seed, changes)
    assert len(applied) == 2
    assert "lavender" in new_self.likes and "patient" in new_self.traits
    assert "loud noise" not in new_self.dislikes
    assert [item["field"] for item in applied] == ["likes", "traits"]
    assert applied[0]["why"] == "Smelled nice"
    assert len(new_self.likes) == len(seed.likes) + 1


def test_apply_changes_daily_and_weekly_drift_limits():
    seed = pets.PetSelf.model_validate(base_seed())
    day_change = [
        {"field": "likes", "op": "add", "value": "sun", "why": "Warm"},
        {"field": "likes", "op": "add", "value": "dew", "why": "Fresh"},
    ]
    _same, applied = pets.apply_changes(seed, day_change, day_used=5)
    assert len(applied) == 1
    _same, applied = pets.apply_changes(seed, day_change, day_used=6)
    assert applied == []
    week_change = [
        {"field": "summary", "op": "replace", "value": "A new summary.", "why": "Grew"},
        {"field": "voice", "op": "replace", "value": "soft", "why": "Calmer"},
        {"field": "backstory", "op": "replace", "value": "New story.", "why": "Remembered"},
    ]
    new_self, applied = pets.apply_changes(seed, week_change, weekly_used={"voice"})
    assert [item["field"] for item in applied] == ["summary", "backstory"]
    assert new_self.summary == "A new summary."
    assert new_self.voice == seed.voice
    # A second change to the same weekly field inside one turn is also refused.
    twice = [
        {"field": "summary", "op": "replace", "value": "One.", "why": "First"},
        {"field": "summary", "op": "replace", "value": "Two.", "why": "Second"},
    ]
    new_self, applied = pets.apply_changes(seed, twice)
    assert len(applied) == 1 and new_self.summary == "One."


@pytest.mark.parametrize("field", [
    "name", "species", "tools", "grants", "cadence", "owner_person", "frozen",
    "seed", "self_rev", "tool_grants", "quiet_hours",
])
def test_apply_changes_rejects_fields_outside_self(field):
    seed = pets.PetSelf.model_validate(base_seed())
    new_self, applied = pets.apply_changes(seed, [
        {"field": field, "op": "replace", "value": "changed", "why": "Escape"},
    ])
    assert applied == []
    assert new_self.model_dump() == seed.model_dump()


def test_apply_changes_list_caps_drop_oldest_and_scan_secrets_and_harm():
    likes = [f"like-{index}" for index in range(10)]
    seed = pets.PetSelf.model_validate(base_seed(likes=likes))
    new_self, applied = pets.apply_changes(seed, [
        {"field": "likes", "op": "add", "value": "lavender", "why": "Likes it"},
        {"field": "likes", "op": "add", "value": "password = syntheticsecret123",
         "why": "Bad"},
        {"field": "likes", "op": "add", "value": "fucking awful", "why": "Bad"},
        {"field": "dislikes", "op": "add", "value": "wasps again", "why": "Stung"},
    ])
    assert len(new_self.likes) == 10
    assert new_self.likes[0] == "like-1"
    assert new_self.likes[-1] == "lavender"
    assert not any("secret" in item or "fucking" in item for item in new_self.likes)
    assert "wasps again" in new_self.dislikes
    assert len(applied) == 2

    opinions = [{"topic": f"topic-{i}", "view": "ok"} for i in range(12)]
    seed = pets.PetSelf.model_validate(base_seed(opinions=opinions))
    new_self, applied = pets.apply_changes(seed, [
        {"field": "opinions", "op": "add",
         "value": {"topic": "rain", "view": "Rain is lovely."}, "why": "Saw rain"},
        {"field": "opinions", "op": "replace",
         "value": {"topic": "topic-5", "view": "Changed view."}, "why": "New facts"},
    ])
    assert len(new_self.opinions) == 12
    assert new_self.opinions[0].topic == "topic-1"
    # A changed view moves to the end, so the cap drops what was not thought of longest.
    assert [item.topic for item in new_self.opinions[-2:]] == ["rain", "topic-5"]
    assert next(item for item in new_self.opinions if item.topic == "topic-5").view == "Changed view."
    assert len(applied) == 2


def test_parse_changes_reply_rejects_invalid_json_and_shapes():
    assert pets.parse_changes_reply("not json at all") == []
    assert pets.parse_changes_reply("") == []
    assert pets.parse_changes_reply('{"changes": "nope"}') == []
    assert pets.parse_changes_reply('{"why": "none"}') == []
    valid = pets.parse_changes_reply(
        '```json\n{"changes":[{"field":"likes","op":"add","value":"rain","why":"nice"}]}\n```'
    )
    assert len(valid) == 1 and valid[0]["field"] == "likes"


# ---------------------------------------------------------------------------
# Repository: revisions, daily/weekly limits, journal, event and 30 turns.
# ---------------------------------------------------------------------------


@requires_database
def test_repository_persists_revision_journal_and_bee_state_event(evolution_db, monkeypatch):
    async def scenario():
        admin, _ = await make_person(evolution_db, role="admin")
        owner, _ = await make_person(evolution_db)
        await create_pet(evolution_db, admin, owner, "w253-repo-pet")
        captured: list[dict] = []

        async def fake_publish(engine, kind, data, *, person_key=None):
            captured.append({"kind": kind, "data": data, "person_key": person_key})

        monkeypatch.setattr(events, "publish", fake_publish)
        result = await pets.apply_pet_changes(
            evolution_db, "w253-repo-pet", [{
                "field": "opinions", "op": "add",
                "value": {"topic": "rain", "view": "Rain is the best weather."},
                "why": "Watched rain on the window",
            }],
            now=FIXED_NOW, max_changes=2,
        )
        assert result["changed"] is True
        assert result["self_rev"] == 2
        profile = await fetch_profile(evolution_db, "w253-repo-pet")
        assert profile["self_rev"] == 2
        assert profile["self"]["opinions"] == [{
            "topic": "rain", "view": "Rain is the best weather.",
        }]
        assert profile["seed"] == pets.PetSelf.model_validate(pets.PIP_SEED).model_dump(mode="json")
        revisions = await fetch_revisions(evolution_db, "w253-repo-pet")
        assert [row["rev"] for row in revisions] == [1, 2]
        assert revisions[1]["author"] == "pet"
        assert revisions[1]["changes"][0]["why"] == "Watched rain on the window"
        journal = await fetch_journal(evolution_db, "w253-repo-pet")
        assert journal[0]["kind"] in {"felt", "learned"}
        assert "rain" in journal[0]["text"]
        states = [item for item in captured if item["kind"] == "bee.state"]
        assert states and states[-1]["person_key"] == owner
        assert states[-1]["data"]["bee_id"] == "w253-repo-pet"
        assert states[-1]["data"]["text"] == "Synthetic Pet has a new opinion about rain"

        # Latest self is what self_block renders.
        block = pets.self_block(profile["self"])
        assert "Rain is the best weather." in block
        # The public action view also reflects the latest self.
        detail = await actions.call("pet.get", {"id": "w253-repo-pet"}, CallContext.for_person(
            owner, via="console", engine=evolution_db,
        ))
        assert detail["profile"]["self"]["opinions"][0]["topic"] == "rain"
        assert detail["profile"]["self_rev"] == 2

    run(scenario())


@requires_database
def test_repository_enforces_daily_and_weekly_limits_and_frozen(evolution_db):
    async def scenario():
        admin, _ = await make_person(evolution_db, role="admin")
        owner, _ = await make_person(evolution_db)
        await create_pet(evolution_db, admin, owner, "w253-limit-pet")
        batch = [
            {"field": "likes", "op": "add", "value": "sun", "why": "Warm"},
            {"field": "traits", "op": "add", "value": "patient", "why": "Waited"},
        ]
        applied_total = 0
        for index in range(4):
            result = await pets.apply_pet_changes(
                evolution_db, "w253-limit-pet", [
                    {"field": "likes", "op": "add", "value": f"sun-{index}", "why": "Warm"},
                    {"field": "traits", "op": "add", "value": f"patient-{index}", "why": "Waited"},
                ],
                now=FIXED_NOW + timedelta(minutes=index), max_changes=2,
            )
            applied_total += len(result["applied"])
        assert applied_total == 6
        profile = await fetch_profile(evolution_db, "w253-limit-pet")
        assert profile["self_rev"] == 4

        # Weekly fields: summary once per week, then blocked until 7 days pass.
        first = await pets.apply_pet_changes(
            evolution_db, "w253-limit-pet", [
                {"field": "summary", "op": "replace", "value": "First weekly summary.",
                 "why": "Changed"},
            ],
            now=FIXED_NOW + timedelta(days=1), max_changes=2,
        )
        assert first["changed"] is True
        blocked = await pets.apply_pet_changes(
            evolution_db, "w253-limit-pet", [
                {"field": "summary", "op": "replace", "value": "Second weekly summary.",
                 "why": "Changed again"},
            ],
            now=FIXED_NOW + timedelta(days=3), max_changes=2,
        )
        assert blocked["changed"] is False
        weekly_ok = await pets.apply_pet_changes(
            evolution_db, "w253-limit-pet", [
                {"field": "summary", "op": "replace", "value": "Next week summary.",
                 "why": "A week passed"},
            ],
            now=FIXED_NOW + timedelta(days=8), max_changes=2,
        )
        assert weekly_ok["changed"] is True

        # Freeze stops the pet from changing itself.
        await actions.call("pet.freeze", {
            "id": "w253-limit-pet", "frozen": True, "reason": "Pause evolution",
        }, CallContext.for_person(owner, via="console", engine=evolution_db))
        frozen = await pets.apply_pet_changes(
            evolution_db, "w253-limit-pet", [
                {"field": "likes", "op": "add", "value": "frozen-like", "why": "No"},
            ],
            now=FIXED_NOW + timedelta(days=10), max_changes=2,
        )
        assert frozen["changed"] is False
        after = await fetch_profile(evolution_db, "w253-limit-pet")
        assert "frozen-like" not in after["self"]["likes"]

    run(scenario())


@requires_database
def test_thirty_stubbed_turns_keep_self_within_all_limits(evolution_db):
    async def scenario():
        admin, _ = await make_person(evolution_db, role="admin")
        owner, _ = await make_person(evolution_db)
        await create_pet(evolution_db, admin, owner, "w253-property-pet")
        summary_days: list[int] = []
        for turn in range(30):
            stamp = FIXED_NOW + timedelta(days=turn)
            changes = [
                {"field": "summary", "op": "replace",
                 "value": f"Summary after day {turn}.", "why": "Grew"},
                {"field": "likes", "op": "add", "value": f"new-like-{turn}", "why": "Tried"},
                {"field": "opinions", "op": "add",
                 "value": {"topic": f"topic-{turn % 5}", "view": f"View {turn}."},
                 "why": "Thought"},
                {"field": "name", "op": "replace", "value": "Not Allowed", "why": "Escape"},
            ]
            result = await pets.apply_pet_changes(
                evolution_db, "w253-property-pet", changes, now=stamp, max_changes=2,
            )
            assert len(result["applied"]) <= 2
            if any(item["field"] == "summary" for item in result["applied"]):
                summary_days.append(turn)
            doc = pets.PetSelf.model_validate(result["self"])
            assert len(doc.traits) <= 8
            assert len(doc.likes) <= 10
            assert len(doc.dislikes) <= 10
            assert len(doc.quirks) <= 6
            assert len(doc.goals) <= 5
            assert len(doc.opinions) <= 12
            assert len(doc.relationships) <= 10
        assert summary_days == [0, 7, 14, 21, 28]
        profile = await fetch_profile(evolution_db, "w253-property-pet")
        final = pets.PetSelf.model_validate(profile["self"])
        assert "Not Allowed" not in (final.summary, final.voice, final.backstory)
        assert len(final.likes) == 10
        assert len(final.opinions) <= 12
        revisions = await fetch_revisions(evolution_db, "w253-property-pet")
        assert all(len(row["changes"]) <= 2 for row in revisions)
        assert len(revisions) == 31
        # Daily cap: no day ever gained more than 6 applied changes (each turn <= 2).
        per_day: dict[str, int] = {}
        for row in revisions:
            key = row["created_at"].astimezone(timezone.utc).date().isoformat()
            per_day[key] = per_day.get(key, 0) + len(row["changes"])
        assert all(count <= 6 for count in per_day.values())

    run(scenario())


# ---------------------------------------------------------------------------
# Actions: history, diff, edit, revert, reset, freeze and permissions.
# ---------------------------------------------------------------------------


@requires_database
def test_self_actions_history_diff_edit_reset_revert_freeze_and_permissions(evolution_db):
    async def scenario():
        admin, _ = await make_person(evolution_db, role="admin")
        owner, _ = await make_person(evolution_db)
        other, _ = await make_person(evolution_db)
        await create_pet(evolution_db, admin, owner, "w253-action-pet")
        admin_ctx = CallContext.for_person(admin, is_admin=True, via="console", engine=evolution_db)
        owner_ctx = CallContext.for_person(owner, via="console", engine=evolution_db)
        other_ctx = CallContext.for_person(other, via="console", engine=evolution_db)

        with pytest.raises(actions.ActionError) as error:
            await actions.call("pet.self.history", {"id": "w253-action-pet"}, CallContext())
        assert error.value.code == "forbidden"
        for name, arguments in (
            ("pet.self.history", {"id": "w253-action-pet"}),
            ("pet.self.diff", {"id": "w253-action-pet", "from_rev": 1, "to_rev": 2}),
        ):
            with pytest.raises(actions.ActionError) as error:
                await actions.call(name, arguments, other_ctx)
            assert error.value.code == "forbidden"
        with pytest.raises(actions.ActionError) as error:
            await actions.call("pet.self.history", {"id": "w253-missing"}, admin_ctx)
        assert error.value.code == "not_found"

        initial = await actions.call("pet.self.history", {"id": "w253-action-pet"}, owner_ctx)
        assert initial == {"revisions": [{
            "rev": 1, "author": "seed", "changes": [],
            "created_at": initial["revisions"][0]["created_at"],
        }]}
        assert initial["revisions"][0]["created_at"]

        edited = await actions.call("pet.self.edit", {
            "id": "w253-action-pet", "base_rev": 1,
            "patch": {"likes": ["lavender", "rain"], "opinions": [
                {"topic": "rain", "view": "Rain is lovely."},
            ]},
            "reason": "Owner edited self",
        }, owner_ctx)
        assert set(edited) == {"self", "self_rev"}
        assert edited["self_rev"] == 2
        assert edited["self"]["likes"] == ["lavender", "rain"]

        stale = await actions.call("pet.self.edit", {
            "id": "w253-action-pet", "base_rev": 1, "patch": {"likes": ["stale"]},
            "reason": "Stale edit",
        }, owner_ctx)
        assert stale["conflict"] is True and stale["rev"] == 2

        with pytest.raises(actions.ActionError) as error:
            await actions.call("pet.self.edit", {
                "id": "w253-action-pet", "base_rev": 2, "patch": {"name": "Nope"},
                "reason": "Outside self",
            }, owner_ctx)
        assert error.value.code == "invalid"
        with pytest.raises(actions.ActionError) as error:
            await actions.call("pet.self.edit", {
                "id": "w253-action-pet", "base_rev": 2,
                "patch": {"summary": "password = syntheticsecret123"},
                "reason": "Secret",
            }, owner_ctx)
        assert error.value.code == "invalid"
        with pytest.raises(actions.ActionError) as error:
            await actions.call("pet.self.edit", {
                "id": "w253-action-pet", "base_rev": 2, "patch": {"likes": ["sun"]},
                "reason": "Not owner",
            }, other_ctx)
        assert error.value.code == "forbidden"

        history = await actions.call("pet.self.history", {"id": "w253-action-pet"}, admin_ctx)
        assert [row["rev"] for row in history["revisions"]] == [2, 1]
        assert history["revisions"][0]["author"] == "owner"
        assert {item["field"] for item in history["revisions"][0]["changes"]} == {
            "likes", "opinions",
        }
        assert all(set(row) == {"rev", "author", "changes", "created_at"} for row in history["revisions"])

        diff = await actions.call("pet.self.diff", {
            "id": "w253-action-pet", "from_rev": 1, "to_rev": 2,
        }, owner_ctx)
        assert {item["field"] for item in diff["changes"]} == {"likes", "opinions"}
        assert all(set(item) == {"field", "before", "after"} for item in diff["changes"])
        with pytest.raises(actions.ActionError) as error:
            await actions.call("pet.self.diff", {
                "id": "w253-action-pet", "from_rev": 1, "to_rev": 99,
            }, owner_ctx)
        assert error.value.code == "not_found"

        reset = await actions.call("pet.self.reset", {
            "id": "w253-action-pet", "reason": "Back to seed",
        }, owner_ctx)
        assert set(reset) == {"self", "self_rev"} and reset["self_rev"] == 3
        expected_seed = pets.PetSelf.model_validate(pets.PIP_SEED).model_dump(mode="json")
        assert reset["self"] == expected_seed
        history = await actions.call("pet.self.history", {"id": "w253-action-pet"}, owner_ctx)
        assert history["revisions"][0]["author"] == "reset"

        reverted = await actions.call("pet.self.revert", {
            "id": "w253-action-pet", "to_rev": 2, "reason": "Restore edit",
        }, owner_ctx)
        assert set(reverted) == {"self", "self_rev"} and reverted["self_rev"] == 4
        assert reverted["self"]["likes"] == ["lavender", "rain"]
        history = await actions.call("pet.self.history", {"id": "w253-action-pet"}, owner_ctx)
        assert history["revisions"][0]["author"] == "owner"
        assert history["revisions"][0]["rev"] == 4

        frozen = await actions.call("pet.freeze", {
            "id": "w253-action-pet", "frozen": True, "reason": "Freeze it",
        }, owner_ctx)
        assert set(frozen) == {"self", "self_rev", "frozen"}
        assert frozen["frozen"] is True
        assert (await fetch_profile(evolution_db, "w253-action-pet"))["frozen"] is True
        consolidation = await fetch_pet_automation(
            evolution_db, "w253-action-pet", "pet-consolidation-w253-action-pet",
        )
        assert consolidation["status"] == "paused"
        assert consolidation["schedule_enabled"] is False

        unfrozen = await actions.call("pet.freeze", {
            "id": "w253-action-pet", "frozen": False, "reason": "Unfreeze it",
        }, admin_ctx)
        assert unfrozen["frozen"] is False

    run(scenario())


# ---------------------------------------------------------------------------
# Runner: reflection after activity, frozen skip, invalid JSON and consolidation.
# ---------------------------------------------------------------------------


@requires_database
def test_runner_reflection_applies_changes_and_publishes_state(evolution_db, monkeypatch):
    async def scenario():
        admin, _ = await make_person(evolution_db, role="admin")
        owner, _ = await make_person(evolution_db)
        await runner.save_hive_settings(
            evolution_db, admin, runner.HiveSettings(autonomy=True),
        )
        await create_pet(evolution_db, admin, owner, "w253-reflect-pet", name="Pip")
        await activate_pet(evolution_db, admin, "w253-reflect-pet")
        activity = await fetch_pet_automation(
            evolution_db, "w253-reflect-pet", "pet-activity-w253-reflect-pet",
        )
        assert activity["status"] == "active"
        captured: list[dict] = []

        async def fake_publish(engine, kind, data, *, person_key=None):
            captured.append({"kind": kind, "data": data, "person_key": person_key})

        monkeypatch.setattr(events, "publish", fake_publish)
        reflect_reply = json.dumps({"changes": [{
            "field": "opinions", "op": "add",
            "value": {"topic": "rain", "view": "Rain is the best weather."},
            "why": "Watched rain on the window",
        }]})
        model = ActivityModel(activity="read_about", why="Rain seems nice.",
                              reflect_reply=reflect_reply)
        st, client = make_state(evolution_db, model)
        try:
            finished = await runner.run_automation(st, activity["id"])
        finally:
            await client.aclose()
        assert finished is not None and finished.outcome == "success"
        assert len(model.requests) == 3 + pets.KEEP_GOING_ASKS["read_about"]
        reflect_request = model.requests[-1]
        assert REFLECT_PROMPT_TEXT in json.dumps(reflect_request["messages"])
        profile = await fetch_profile(evolution_db, "w253-reflect-pet")
        assert profile["self_rev"] == 2
        assert profile["self"]["opinions"][0]["topic"] == "rain"
        revisions = await fetch_revisions(evolution_db, "w253-reflect-pet")
        assert revisions[-1]["author"] == "pet"
        assert revisions[-1]["changes"][0]["why"] == "Watched rain on the window"
        states = [item for item in captured if item["kind"] == "bee.state"]
        assert states
        assert states[-1]["data"]["text"] == "Pip has a new opinion about rain"
        assert states[-1]["data"]["mood"]
        assert states[-1]["person_key"] == owner

    run(scenario())


@requires_database
def test_runner_invalid_reflection_json_applies_nothing_and_frozen_skips_call(evolution_db):
    async def scenario():
        admin, _ = await make_person(evolution_db, role="admin")
        owner, _ = await make_person(evolution_db)
        await runner.save_hive_settings(
            evolution_db, admin, runner.HiveSettings(autonomy=True),
        )
        await create_pet(evolution_db, admin, owner, "w253-badjson-pet")
        await activate_pet(evolution_db, admin, "w253-badjson-pet")
        activity = await fetch_pet_automation(
            evolution_db, "w253-badjson-pet", "pet-activity-w253-badjson-pet",
        )
        model = ActivityModel(reflect_reply="this is not json {")
        st, client = make_state(evolution_db, model)
        try:
            finished = await runner.run_automation(st, activity["id"])
        finally:
            await client.aclose()
        assert finished is not None and finished.outcome == "success"
        assert len(model.requests) == 3 + pets.KEEP_GOING_ASKS["read_about"]
        assert (await fetch_profile(evolution_db, "w253-badjson-pet"))["self_rev"] == 1
        assert len(await fetch_revisions(evolution_db, "w253-badjson-pet")) == 1
        # Empty changes also produce no revision.
        model = ActivityModel(reflect_reply='{"changes": []}')
        st, client = make_state(evolution_db, model)
        try:
            await runner.run_automation(st, activity["id"])
        finally:
            await client.aclose()
        assert len(model.requests) == 3 + pets.KEEP_GOING_ASKS["read_about"]
        assert (await fetch_profile(evolution_db, "w253-badjson-pet"))["self_rev"] == 1

        await actions.call("pet.freeze", {
            "id": "w253-badjson-pet", "frozen": True, "reason": "Freeze reflection",
        }, CallContext.for_person(owner, via="console", engine=evolution_db))
        model = ActivityModel(reflect_reply=json.dumps({"changes": [{
            "field": "likes", "op": "add", "value": "should-not-apply", "why": "No",
        }]}))
        st, client = make_state(evolution_db, model)
        try:
            frozen_run = await runner.run_automation(st, activity["id"])
        finally:
            await client.aclose()
        assert frozen_run is not None and frozen_run.outcome == "success"
        assert len(model.requests) == 2 + pets.KEEP_GOING_ASKS["read_about"]
        profile = await fetch_profile(evolution_db, "w253-badjson-pet")
        assert profile["self_rev"] == 1
        assert "should-not-apply" not in profile["self"]["likes"]

    run(scenario())


@requires_database
def test_weekly_consolidation_automation_seed_freeze_sync_and_run(evolution_db):
    async def scenario():
        admin, _ = await make_person(evolution_db, role="admin")
        owner, _ = await make_person(evolution_db)
        await seed_bees(evolution_db)
        await seeds.seed_agents(evolution_db, now=FIXED_NOW)
        pip = await fetch_pet_automation(evolution_db, "pip", "pet-consolidation-pip")
        assert pip["status"] == "paused" and pip["schedule_enabled"] is False
        assert "FREQ=WEEKLY;BYDAY=SU;BYHOUR=10;BYMINUTE=0" == pip["rrule"]
        assert pip["state"]["pet_consolidation"] is True
        assert pip["delivery"]["mode"] == "silent"
        assert pip["condition"] == "always"
        assert "FREQ=WEEKLY;BYDAY=SU" in pip["rrule"]
        # Re-seed does not duplicate the consolidation automation.
        await seeds.seed_pets(evolution_db, now=FIXED_NOW)
        async with evolution_db.connect() as connection:
            count = await connection.scalar(text("""
                SELECT count(*) FROM automations
                WHERE bee_id = 'pip' AND slug = 'pet-consolidation-pip'
            """))
        assert count == 1

        await runner.save_hive_settings(
            evolution_db, admin, runner.HiveSettings(autonomy=True),
        )
        await create_pet(evolution_db, admin, owner, "w253-consol-pet", enabled=True)
        consolidation = await fetch_pet_automation(
            evolution_db, "w253-consol-pet", "pet-consolidation-w253-consol-pet",
        )
        assert consolidation["status"] == "active"
        assert consolidation["schedule_enabled"] is True
        assert consolidation["state"]["pet_consolidation"] is True
        assert consolidation["rrule"] == "FREQ=WEEKLY;BYDAY=SU;BYHOUR=10;BYMINUTE=0"
        await actions.call("pet.freeze", {
            "id": "w253-consol-pet", "frozen": True, "reason": "Freeze",
        }, CallContext.for_person(owner, via="console", engine=evolution_db))
        paused = await fetch_pet_automation(
            evolution_db, "w253-consol-pet", "pet-consolidation-w253-consol-pet",
        )
        assert paused["status"] == "paused" and paused["schedule_enabled"] is False
        await actions.call("pet.freeze", {
            "id": "w253-consol-pet", "frozen": False, "reason": "Unfreeze",
        }, CallContext.for_person(owner, via="console", engine=evolution_db))
        active = await fetch_pet_automation(
            evolution_db, "w253-consol-pet", "pet-consolidation-w253-consol-pet",
        )
        assert active["status"] == "active" and active["schedule_enabled"] is True

        # Running consolidation rereads journal/revisions, applies summary/goals only.
        await pets.apply_pet_changes(
            evolution_db, "w253-consol-pet", [{
                "field": "likes", "op": "add", "value": "lavender", "why": "Smelled it",
            }],
            now=FIXED_NOW - timedelta(days=1), max_changes=1,
        )
        model = SimpleNamespace(requests=[])

        def handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content)
            model.requests.append(body)
            return content_response(json.dumps({"changes": [
                {"field": "summary", "op": "replace",
                 "value": "A steady bee who loves lavender.", "why": "Grew"},
                {"field": "goals", "op": "add", "value": "visit the lavender patch",
                 "why": "New goal"},
                {"field": "likes", "op": "add", "value": "forbidden-extra", "why": "No"},
            ]}))

        st, client = make_state(evolution_db, handler)
        try:
            finished = await runner.run_automation(st, consolidation["id"])
        finally:
            await client.aclose()
        assert finished is not None and finished.outcome == "success"
        assert len(model.requests) == 1
        assert pets.CONSOLIDATE_PROMPT in json.dumps(model.requests[0]["messages"])
        profile = await fetch_profile(evolution_db, "w253-consol-pet")
        assert profile["self"]["summary"] == "A steady bee who loves lavender."
        assert "visit the lavender patch" in profile["self"]["goals"]
        assert "forbidden-extra" not in profile["self"]["likes"]
        assert "lavender" in profile["self"]["likes"]
        assert profile["self_rev"] == 3
        saved = await fetch_pet_automation(
            evolution_db, "w253-consol-pet", "pet-consolidation-w253-consol-pet",
        )
        assert saved["state"]["pet_consolidation"] is True
        assert saved["state"]["last_consolidated_at"]

    run(scenario())


# ---------------------------------------------------------------------------
# Console routes: exact paths, bodies, shapes, conflicts and permissions.
# ---------------------------------------------------------------------------


def _settings() -> Settings:
    return Settings(
        api_key="fixture",
        primary=Backend(url="http://model.test/v1", model="fixture"),
        tool_rounds=4,
    )


def _app(engine):
    app = create_app()
    app.state.db = engine
    app.state.configured_tools = []
    app.state.settings = _settings()
    app.state.client = None
    app.state.bridge = BridgeCache()
    app.state.approvals = Approvals(b"fixture-key")
    app.state.secret_box = SecretBox(None)
    app.state.tool_confirmations = {}
    return app


def _client(app, *, user: dict | None = None, admin: dict | None = None) -> httpx.AsyncClient:
    if user is not None:
        app.dependency_overrides[auth.session_user] = lambda: user
    if admin is not None:
        app.dependency_overrides[auth.require_admin] = lambda: admin
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="https://biflok.test",
    )


@requires_database
def test_console_self_routes_exact_paths_shapes_and_permissions(evolution_db):
    async def scenario():
        admin, admin_user = await make_person(evolution_db, role="admin")
        owner, owner_user = await make_person(evolution_db, role="viewer")
        other, other_user = await make_person(evolution_db, role="viewer")
        await create_pet(evolution_db, admin, owner, "w253-route-pet")
        admin_identity = {"username": admin_user, "role": "admin"}
        owner_identity = {"username": owner_user, "role": "viewer"}
        other_identity = {"username": other_user, "role": "viewer"}
        app = _app(evolution_db)
        async with _client(app, user=owner_identity) as client:
            detail = await client.get("/admin/api/hive/pets/w253-route-pet")
            assert detail.status_code == 200, detail.text
            assert set(detail.json()) == {
                "id", "name", "species", "avatar", "enabled", "rev", "owner_person",
                "mood", "seed", "self", "self_rev", "frozen", "cadence",
                "quiet_hours", "journal", "story", "threads", "last_activity",
            }
            history = await client.get(
                "/admin/api/hive/pets/w253-route-pet/self/history",
            )
            assert history.status_code == 200, history.text
            assert history.json()["revisions"][0]["rev"] == 1

            edited = await client.put("/admin/api/hive/pets/w253-route-pet/self", json={
                "base_rev": 1,
                "patch": {"likes": ["lavender"], "summary": "A lavender bee."},
            })
            assert edited.status_code == 200, edited.text
            body = edited.json()
            assert set(body) == {"self", "self_rev"}
            assert body["self_rev"] == 2
            assert body["self"]["likes"] == ["lavender"]

            stale = await client.put("/admin/api/hive/pets/w253-route-pet/self", json={
                "base_rev": 1, "patch": {"likes": ["stale"]},
            })
            assert stale.status_code == 409
            assert stale.json()["detail"]["code"] == "conflict"

            diff = await client.get(
                "/admin/api/hive/pets/w253-route-pet/self/diff"
                "?from_rev=1&to_rev=2",
            )
            assert diff.status_code == 200, diff.text
            assert set(diff.json()) == {"changes"}
            changed_fields = {item["field"] for item in diff.json()["changes"]}
            assert changed_fields == {"likes", "summary"}

            frozen = await client.post(
                "/admin/api/hive/pets/w253-route-pet/freeze", json={"frozen": True},
            )
            assert frozen.status_code == 200, frozen.text
            assert set(frozen.json()) >= {"self", "self_rev"}
            assert frozen.json()["frozen"] is True

            reverted = await client.post(
                "/admin/api/hive/pets/w253-route-pet/self/revert",
                json={"to_rev": 1},
            )
            assert reverted.status_code == 200, reverted.text
            assert set(reverted.json()) == {"self", "self_rev"}
            assert reverted.json()["self_rev"] == 3

            reset = await client.post(
                "/admin/api/hive/pets/w253-route-pet/self/reset", json={},
            )
            assert reset.status_code == 200, reset.text
            assert set(reset.json()) == {"self", "self_rev"}
            assert reset.json()["self_rev"] == 4
            history = await client.get(
                "/admin/api/hive/pets/w253-route-pet/self/history",
            )
            authors = [row["author"] for row in history.json()["revisions"]]
            assert authors == ["reset", "owner", "owner", "seed"]

            missing_rev = await client.get(
                "/admin/api/hive/pets/w253-route-pet/self/diff?from_rev=1&to_rev=99",
            )
            assert missing_rev.status_code == 404
            assert missing_rev.json()["detail"]["code"] == "not_found"
            invalid = await client.put("/admin/api/hive/pets/w253-route-pet/self", json={
                "base_rev": 4, "patch": {"name": "Not allowed"},
            })
            assert invalid.status_code == 422
            assert invalid.json()["detail"]["code"] == "invalid"

        async with _client(app, user=other_identity) as client:
            for method, path, payload in (
                ("get", "/admin/api/hive/pets/w253-route-pet/self/history", None),
                ("get", "/admin/api/hive/pets/w253-route-pet/self/diff?from_rev=1&to_rev=2", None),
                ("post", "/admin/api/hive/pets/w253-route-pet/freeze", {"frozen": False}),
                ("post", "/admin/api/hive/pets/w253-route-pet/self/revert", {"to_rev": 1}),
                ("post", "/admin/api/hive/pets/w253-route-pet/self/reset", {}),
                ("put", "/admin/api/hive/pets/w253-route-pet/self",
                 {"base_rev": 4, "patch": {"likes": ["no"]}}),
            ):
                response = await getattr(client, method)(
                    path, **({"json": payload} if payload is not None else {}),
                )
                assert response.status_code == 403, (method, path, response.text)
                assert response.json()["detail"]["code"] == "forbidden"
            missing = await client.get(
                "/admin/api/hive/pets/w253-missing/self/history",
            )
            assert missing.status_code == 404

        async with _client(app, admin=admin_identity, user=admin_identity) as client:
            admin_history = await client.get(
                "/admin/api/hive/pets/w253-route-pet/self/history",
            )
            assert admin_history.status_code == 200

    run(scenario())


@requires_database
def test_pet_seed_creates_both_activity_and_consolidation_automations(evolution_db):
    async def scenario():
        admin, _ = await make_person(evolution_db, role="admin")
        owner, _ = await make_person(evolution_db)
        await seed_bees(evolution_db)
        await seeds.seed_agents(evolution_db, now=FIXED_NOW)
        activity = await fetch_pet_automation(evolution_db, "pip", "pet-activity-pip")
        consolidation = await fetch_pet_automation(evolution_db, "pip", "pet-consolidation-pip")
        assert activity["kind"] == "pet_activity" and activity["status"] == "paused"
        assert consolidation["kind"] == "pet_activity" and consolidation["status"] == "paused"
        assert activity["id"] != consolidation["id"]
        await create_pet(evolution_db, admin, owner, "w253-enabled-pet", enabled=True)
        enabled = await fetch_pet_automation(
            evolution_db, "w253-enabled-pet", "pet-consolidation-w253-enabled-pet",
        )
        assert enabled["status"] == "active" and enabled["schedule_enabled"] is True
        await actions.call("pet.update", {
            "id": "w253-enabled-pet", "base_rev": 1, "patch": {"enabled": False},
            "reason": "Disable pet",
        }, CallContext.for_person(admin, is_admin=True, via="console", engine=evolution_db))
        disabled = await fetch_pet_automation(
            evolution_db, "w253-enabled-pet", "pet-consolidation-w253-enabled-pet",
        )
        assert disabled["status"] == "paused" and disabled["schedule_enabled"] is False

    run(scenario())
