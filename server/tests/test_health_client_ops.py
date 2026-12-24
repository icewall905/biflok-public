"""One HealthHubClient method per 02 §2.3/§2.4 route, each against the fake (HB-06b).

Every case runs on a fresh ``FakeHealthHub`` — an ``httpx.MockTransport`` app
answering from the contract fixtures in ``fixtures/healthhub/*.json`` (HH-14,
copied by HB-06r) — so the method's answer must equal its fixture, the recorded
call must name the contract's method and path, and every write must carry an
``Idempotency-Key`` while reads carry none. Each method that accepts ``person``
sends it as a query parameter (the 02 §2.2 convention pinned here), no call
record carries an Authorization header or the token, and no answer carries a
private marker key. The read-back tests then exercise the fake's in-memory
state: what a write stored is what the matching read returns. No network, no
real HealthHub (07 §7.7).
"""

from __future__ import annotations

import asyncio
import inspect
import json
from typing import Any

import httpx
import pytest

from biflok.health.client import HealthHubClient, HealthHubError
from fixtures.fake_healthhub import FIXTURES, ROUTES, FakeHealthHub

TOKEN = "healthhub-fixture-token"
BASE = "https://health.example"


def run(coro: Any) -> Any:
    return asyncio.run(coro)


def call(fake: FakeHealthHub, method_name: str, **kwargs: Any) -> Any:
    """One method call on a client bound to the fake, closed afterwards."""

    async def exercise() -> Any:
        async with HealthHubClient(BASE, TOKEN, transport=httpx.MockTransport(fake.handler)) as client:
            return await getattr(client, method_name)(**kwargs)

    return run(exercise())


# name, kwargs, expected method, expected path (02 §2.3/§2.4; the fake decodes %XX)
CASES = [
    ("me", {}, "GET", "/me"),
    ("people", {}, "GET", "/people"),
    ("context", {"day": "2026-12-20", "sections": ["profile", "food"]}, "GET", "/context"),
    ("get_profile", {}, "GET", "/profile"),
    ("set_profile", {"fields": {"coach_tone": "direct"}}, "PATCH", "/profile"),
    ("log_weight", {"day": "2026-12-20", "weight_kg": 80.0, "person": "@b:test"}, "POST", "/weight"),
    ("get_weight_trend", {"days": 14}, "GET", "/weight/trend"),
    ("log_food", {"day": "2026-12-20", "meal": "breakfast", "items": "Oats", "kcal": 320.0},
     "POST", "/food-log"),
    ("amend_food_log", {"entry_id": 1, "fields": {"kcal": 300.0}}, "PATCH", "/food-log/1"),
    ("get_day_log", {"day": "2026-12-20", "person": "@b:test"}, "GET", "/days/2026-12-20/log"),
    ("delete_food_log", {"entry_id": 1}, "DELETE", "/food-log/1"),
    ("search_nutrition", {"q": "grøntsagsdrik", "person": "hugo"}, "GET", "/foods/search"),
    ("resolve_nutrition", {"components": [{"name": "oats", "g": 40}]}, "POST", "/foods/resolve"),
    ("upsert_daily_summary", {"day": "2026-12-20"}, "POST", "/days/2026-12-20/recompute"),
    ("get_daily_summaries", {"date_from": "2026-12-01", "date_to": "2026-12-20"}, "GET", "/days"),
    ("day_plan", {"day": "2026-12-20"}, "GET", "/days/2026-12-20/plan"),
    ("set_meal_plan", {"day": "2026-12-20", "meal": "lunch", "fields": {"name": "Stew"}},
     "PUT", "/meal-plan/2026-12-20/lunch"),
    ("get_meal_plan", {"days": 7}, "GET", "/meal-plan"),
    ("clear_meal_plan", {"day": "2026-12-20", "meal": "lunch"}, "DELETE", "/meal-plan/2026-12-20/lunch"),
    ("set_family_dinner", {"day": "2026-12-20", "name": "Roast chicken", "set_by": "Alex Example"},
     "PUT", "/dinners/2026-12-20"),
    ("get_family_dinners", {"days": 14}, "GET", "/dinners"),
    ("clear_family_dinner", {"day": "2026-12-20"}, "DELETE", "/dinners/2026-12-20"),
    ("recent_dinners", {"days": 21}, "GET", "/dinners/recent"),
    ("dinner_propose", {"day": "2026-12-21", "name": "Roast chicken",
                        "ingredients": [{"name": "Chicken", "g": 800}]}, "POST", "/dinners/proposals"),
    ("dinner_decide", {"proposal_id": 1, "decision": "accept"}, "POST", "/dinners/proposals/1/decision"),
    ("proposals_list", {}, "GET", "/dinners/proposals"),
    ("week_board", {"days": 14}, "GET", "/board"),
    ("plan_week", {"slots": [{"date": "2026-12-21", "meal": "dinner"}]}, "POST", "/plan/week"),
    ("shopping_gap", {"days": 7}, "GET", "/shopping/gap"),
    ("shopping_add", {"item": {"name": "Oats", "grams": 500}}, "POST", "/shopping"),
    ("shopping_list", {}, "GET", "/shopping"),
    ("shopping_check", {"item_id": 1}, "POST", "/shopping/1/check"),
    ("shopping_remove", {"item_id": 1}, "DELETE", "/shopping/1"),
    ("pantry_update", {"note": {"note": "Basmati rice, half a bag"}}, "POST", "/pantry-notes"),
    ("pantry_list", {}, "GET", "/pantry-notes"),
    ("pantry_remove", {"note_id": 1}, "DELETE", "/pantry-notes/1"),
    ("prefs_list", {}, "GET", "/preferences"),
    ("pref_set", {"pref": {"key": "likes", "value": "spicy"}}, "POST", "/preferences"),
    ("pref_forget", {"pref_id": 1}, "DELETE", "/preferences/1"),
    ("repertoire_list", {}, "GET", "/repertoire"),
    ("repertoire_add", {"entry": {"name": "Lens soup"}}, "POST", "/repertoire"),
    ("repertoire_retire", {"entry_id": 1}, "DELETE", "/repertoire/1"),
    ("remember", {"key": "allergy", "value": "peanuts", "category": "health", "importance": 3,
                  "person": "@b:test"}, "POST", "/memories"),
    ("recall", {"q": "allergy"}, "GET", "/memories"),
    ("forget", {"key": "allergy"}, "DELETE", "/memories/allergy"),
    ("log_thought", {"text": "More protein at breakfast."}, "POST", "/thoughts"),
    ("log_experiment", {"fields": {"name": "Protein timing"}}, "POST", "/experiments"),
    ("get_experiments", {"status": "open"}, "GET", "/experiments"),
    ("close_experiment", {"experiment_id": 1, "outcome": "helped"}, "POST", "/experiments/1/close"),
    ("save_report", {"day": "2026-12-20", "kind": "morning", "body_md": "# Brief"}, "POST", "/reports"),
    ("get_recent_reports", {"kind": "morning", "days": 7}, "GET", "/reports"),
    ("log_workout", {"day": "2026-12-20", "activity_type": "run", "duration_min": 30},
     "POST", "/workouts"),
    ("get_workouts", {"date_from": "2026-12-01"}, "GET", "/workouts"),
    ("amend_workout", {"workout_id": 1, "fields": {"duration_min": 35}}, "PATCH", "/workouts/1"),
    ("delete_workout", {"workout_id": 1}, "DELETE", "/workouts/1"),
    ("get_training_load", {}, "GET", "/training/load"),
    ("set_workout_plan", {"fields": {"date": "2026-12-21", "activity_type": "run"}},
     "POST", "/training/plan"),
    ("get_workout_plan", {"days": 14}, "GET", "/training/plan"),
    ("update_workout_plan", {"plan_id": 1, "fields": {"status": "done"}}, "PATCH", "/training/plan/1"),
    ("get_wellness", {"date_from": "2026-12-01"}, "GET", "/wellness"),
    ("save_food", {"fields": {"name": "Overnight oats", "kcal": 320.0}}, "POST", "/saved-foods"),
    ("list_foods", {"filter": "oats"}, "GET", "/saved-foods"),
    ("delete_saved_food", {"name": "Overnight oats"}, "DELETE", "/saved-foods/Overnight oats"),
    ("get_micronutrients", {"date_from": "2026-12-01"}, "GET", "/micronutrients"),
    ("log_period", {"day": "2026-12-20", "flow_intensity": "Medium"}, "POST", "/cycle/log"),
    ("delete_period_log", {"log_id": 1}, "DELETE", "/cycle/log/1"),
    ("get_cycle", {}, "GET", "/cycle"),
    ("get_chat_turns", {"limit": 3}, "GET", "/chat/turns"),
    ("save_chat_turn", {"sent_at": "2026-12-20T18:00:00+01:00", "user_text": "What did I eat?",
                        "reply_text": "Oats."}, "POST", "/chat/turns"),
    ("get_chat_note", {}, "GET", "/chat/note"),
    ("put_chat_note", {"summary": "Training for a spring 10k.", "through_turn_id": 3},
     "PUT", "/chat/note"),
    ("put_insight", {"tab": "progress", "day": "2026-12-20", "body_md": "# Progress"},
     "PUT", "/insights/progress/2026-12-20"),
    ("stash_photo", {"data_b64": "aGVsbG8=", "mime": "image/jpeg"}, "POST", "/photos"),
]


@pytest.mark.parametrize("name, kwargs, method, path", CASES, ids=[case[0] for case in CASES])
def test_one_method_per_route(name: str, kwargs: dict[str, Any], method: str, path: str) -> None:
    fake = FakeHealthHub()
    if "person" in inspect.signature(getattr(HealthHubClient, name)).parameters \
            and "person" not in kwargs:
        kwargs = {**kwargs, "person": "@b:test"}
    result = call(fake, name, **kwargs)
    (recorded,) = fake.calls
    assert (recorded["method"], recorded["path"]) == (method, path)
    assert result == fake.fixture(name)
    if method == "GET":
        assert recorded["idempotency_key"] is None
    else:
        assert recorded["idempotency_key"]
    if "person" in kwargs:
        assert recorded["query"].get("person") == kwargs["person"]
    assert "authorization" not in {str(key).lower() for key in recorded}
    assert TOKEN not in str(recorded)
    assert all(not str(key).startswith("_") for key in result)


LIFEHUB_FIXTURES = {
    "lifehub_mood_list", "lifehub_mood_log", "lifehub_water_list", "lifehub_water_add",
    "lifehub_symptom_list", "lifehub_symptom_add", "lifehub_medication_list",
    "lifehub_medication_add", "lifehub_energy_list", "lifehub_energy_add",
    "lifehub_insight_put",
}


def test_every_route_of_the_fake_has_a_loadable_fixture() -> None:
    fake = FakeHealthHub()
    assert len(ROUTES) == len(CASES)
    for _method, _pattern, stem, _collection, _op, _arg in ROUTES:
        assert isinstance(fake.fixture(stem), dict)


def test_the_contract_fixture_set_includes_the_lifehub_extras_without_markers() -> None:
    stems = {path.stem for path in FIXTURES.glob("*.json")}
    assert LIFEHUB_FIXTURES <= stems
    assert len(stems) == 106  # HH-14 contract set: 95 route fixtures + 11 Life Hub
    for stem in sorted(stems):
        raw = json.loads((FIXTURES / f"{stem}.json").read_text(encoding="utf-8"))
        assert all(not str(key).startswith("_") for key in raw), stem


def test_a_logged_weight_shows_in_the_trend_and_upserts_per_day() -> None:
    fake = FakeHealthHub()
    call(fake, "log_weight", day="2026-12-20", weight_kg=80.0)
    call(fake, "log_weight", day="2026-12-21", weight_kg=79.6)
    assert [row["weight_kg"] for row in call(fake, "get_weight_trend")["trend"]] == [80.0, 79.6]
    call(fake, "log_weight", day="2026-12-21", weight_kg=79.4)
    assert [row["weight_kg"] for row in call(fake, "get_weight_trend")["trend"]] == [80.0, 79.4]


def test_logged_food_shows_in_the_day_log_with_totals_summed_from_the_entries() -> None:
    fake = FakeHealthHub()
    call(fake, "log_food", day="2026-12-20", meal="breakfast", items="Oats", kcal=320.0, protein_g=12.0)
    call(fake, "log_food", day="2026-12-20", meal="lunch", items="Soup", kcal=400.0, protein_g=20.0)
    call(fake, "log_food", day="2026-12-21", meal="breakfast", items="Eggs", kcal=200.0)
    log = call(fake, "get_day_log", day="2026-12-20")
    assert [entry["meal"] for entry in log["entries"]] == ["breakfast", "lunch"]
    assert log["totals"]["kcal"] == 720.0
    assert log["totals"]["protein_g"] == 32.0
    first, second = fake.rows("food_log")[0]["id"], fake.rows("food_log")[1]["id"]
    call(fake, "amend_food_log", entry_id=first, fields={"kcal": 300.0})
    call(fake, "delete_food_log", entry_id=second)
    entries = call(fake, "get_day_log", day="2026-12-20")["entries"]
    assert [entry["kcal"] for entry in entries] == [300.0]
    assert entries[0]["entry_id"] == first


def test_memories_round_trip_upsert_and_forget() -> None:
    fake = FakeHealthHub()
    call(fake, "remember", key="allergy", value="peanuts", category="health", importance=3)
    call(fake, "remember", key="allergy", value="tree nuts", category="health", importance=3)
    assert [row["value"] for row in call(fake, "recall")["memories"]] == ["tree nuts"]
    call(fake, "forget", key="allergy")
    assert fake.rows("memories") == []


def test_shopping_add_list_check_remove() -> None:
    fake = FakeHealthHub()
    call(fake, "shopping_add", item={"name": "Oats", "grams": 500})
    call(fake, "shopping_add", item={"name": "Milk"})
    assert [item["name"] for item in call(fake, "shopping_list")["items"]] == ["Oats", "Milk"]
    call(fake, "shopping_check", item_id=1)
    assert call(fake, "shopping_list")["items"][0]["checked"] is True
    call(fake, "shopping_remove", item_id=1)
    assert [item["name"] for item in call(fake, "shopping_list")["items"]] == ["Milk"]


def test_chat_turns_accumulate_and_the_note_rejects_an_older_through_turn() -> None:
    fake = FakeHealthHub()
    for hour, text in ((18, "One"), (19, "Two"), (20, "Three")):
        call(fake, "save_chat_turn", sent_at=f"2026-12-20T{hour}:00:00+01:00",
             user_text=text, reply_text="Answer")
    turns = call(fake, "get_chat_turns", limit=2)["turns"]
    assert [turn["user_text"] for turn in turns] == ["Two", "Three"]
    call(fake, "put_chat_note", summary="New note", through_turn_id=3)
    note = call(fake, "get_chat_note")["note"]
    assert note["summary"] == "New note" and note["through_turn_id"] == 3
    stale = call(fake, "put_chat_note", summary="Old note", through_turn_id=1)
    assert stale["stale"] is True and stale["summary"] == "New note"
    assert stale["through_turn_id"] == 3
    assert call(fake, "get_chat_note")["note"]["summary"] == "New note"


def test_a_dinner_proposal_is_listed_then_decided() -> None:
    fake = FakeHealthHub()
    call(fake, "dinner_propose", day="2026-12-21", name="Roast chicken",
         ingredients=[{"name": "Chicken", "g": 800}])
    assert [row["name"] for row in call(fake, "proposals_list")["proposals"]] == ["Roast chicken"]
    call(fake, "dinner_decide", proposal_id=1, decision="accept", reason="Looks good")
    assert call(fake, "proposals_list")["proposals"][0]["status"] == "accepted"


def test_workouts_round_trip_through_amend_and_delete() -> None:
    fake = FakeHealthHub()
    call(fake, "log_workout", day="2026-12-20", activity_type="run", duration_min=30)
    call(fake, "amend_workout", workout_id=1, fields={"duration_min": 45})
    assert call(fake, "get_workouts")["workouts"][0]["duration_min"] == 45
    call(fake, "delete_workout", workout_id=1)
    assert fake.rows("workouts") == []


def test_the_profile_has_the_contract_shape_and_a_patch_merges_and_clears() -> None:
    fake = FakeHealthHub()
    profile = call(fake, "get_profile")
    assert len(profile) == 32
    assert {"person", "matrix_user_id", "onboarded", "onboarded_at",
            "calendar_entities", "show_day_macros", "show_left_to_plan",
            "show_movement"} <= set(profile)
    assert profile["display_name"] == "Alice Test"
    assert profile["kcal_target"] == 1900
    assert profile["coach_tone"] is None
    call(fake, "set_profile", fields={"coach_tone": "direct", "kcal_target": 2100})
    assert fake.calls[-1]["body"] == {"coach_tone": "direct", "kcal_target": 2100}
    profile = call(fake, "get_profile")
    assert profile["coach_tone"] == "direct"
    assert profile["kcal_target"] == 2100
    assert profile["display_name"] == "Alice Test"
    assert len(profile) == 32
    # HH-08d PATCH accepts an explicit null to clear a field; the client must
    # keep the key instead of dropping it like a None default.
    call(fake, "set_profile", fields={"coach_tone": None})
    assert fake.calls[-1]["body"] == {"coach_tone": None}
    profile = call(fake, "get_profile")
    assert profile["coach_tone"] is None
    assert profile["kcal_target"] == 2100
    assert len(profile) == 32


def test_path_segments_are_validated_and_free_text_is_percent_encoded() -> None:
    fake = FakeHealthHub()
    call(fake, "delete_saved_food", name="Overnight oats/co")
    assert "/saved-foods/Overnight%20oats%2Fco" in fake.calls[-1]["url"]
    refused: list[tuple[str, dict[str, Any]]] = [
        ("get_day_log", {"day": "20-12-2026"}),
        ("get_day_log", {"day": "2026-02-30"}),
        ("delete_food_log", {"entry_id": 0}),
        ("delete_food_log", {"entry_id": True}),
        ("set_meal_plan", {"day": "2026-12-20", "meal": "dinner"}),  # 02 §2.4: dinner → dinners
        ("put_insight", {"tab": "bogus", "day": "2026-12-20", "body_md": "x"}),
        ("forget", {"key": ""}),
    ]
    for name, kwargs in refused:
        with pytest.raises(ValueError):
            call(fake, name, **kwargs)
    assert len(fake.calls) == 1  # the refused calls never reached the fake


def test_an_unknown_route_answers_404_and_raises_not_found() -> None:
    fake = FakeHealthHub()

    async def exercise() -> None:
        async with HealthHubClient(BASE, TOKEN, transport=httpx.MockTransport(fake.handler)) as client:
            await client.request("GET", "/nope")

    with pytest.raises(HealthHubError) as caught:
        run(exercise())
    assert caught.value.kind == "not_found"
    assert caught.value.status == 404
    assert TOKEN not in str(caught.value)
