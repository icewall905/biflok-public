"""Health models: the Literals mirror migration 0073's CHECKs and the bounds hold (HB-02).

The migration text is parsed for every ``CHECK (<column> IN (...))`` of the nine
``health_*`` CREATE TABLE blocks and compared with the ``Literal`` sets in
``biflok/health/models.py``, so a CHECK edited without its model — or the other way
round — fails here. The rest covers the field bounds the CHECKs express, the rejection
of extra keys, and the routine config models and defaults of 05 §5.1. No database and
no network are needed.
"""

from __future__ import annotations

import re
from datetime import time
from pathlib import Path
from typing import Any, get_args

import pytest
from pydantic import BaseModel, ValidationError

from biflok.health import models

SERVER = Path(__file__).resolve().parents[1]
MIGRATION = SERVER / "migrations" / "versions" / "0073_health.py"


def migration_check_lists() -> dict[tuple[str, str], set[str]]:
    """Every ``CHECK (column IN ('a', 'b'))`` of the health_* CREATE TABLE blocks.

    A guarded CHECK (``CHECK (x IS NULL OR x IN (...))``) must guard its own column.
    """
    source = MIGRATION.read_text(encoding="utf-8")
    found: dict[tuple[str, str], set[str]] = {}
    for table_match in re.finditer(r"CREATE TABLE (health_\w+) \((.*?)\n        \)", source, re.S):
        table, body = table_match.group(1), table_match.group(2)
        for guard, column, values in re.findall(
            r"CHECK \((?:(\w+) IS NULL\s+OR\s+)?(\w+) IN \((.*?)\)\)", body, re.S
        ):
            assert guard in ("", column), f"{table}.{column}: unexpected CHECK guard {guard!r}"
            found[(table, column)] = set(re.findall(r"'([^']*)'", values))
    return found


CHECKS = migration_check_lists()

# Each Literal that mirrors a migration CHECK list, keyed by (table, column).
LITERAL_CHECKS: dict[tuple[str, str], Any] = {
    ("health_profiles", "coach_tone"): models.CoachTone,
    ("health_profiles", "reply_length"): models.ReplyLength,
    ("health_routines", "routine"): models.RoutineName,
    ("health_routines", "delivery"): models.Delivery,
    ("health_routines", "last_status"): models.RoutineLastStatus,
    ("health_routine_runs", "status"): models.RunStatus,
    ("health_documents", "mime"): models.DocumentMime,
    ("health_documents", "visibility"): models.DocumentVisibility,
    ("health_documents", "status"): models.DocumentStatus,
    ("health_documents", "source"): models.DocumentSource,
    ("health_principles", "kind"): models.PrincipleKind,
    ("health_principles", "category"): models.PrincipleCategory,
    ("health_person_principles", "strictness"): models.Strictness,
    ("health_facts", "kind"): models.FactKind,
    ("health_facts", "severity"): models.Severity,
    ("health_facts", "visibility"): models.FactVisibility,
    ("health_facts", "source"): models.FactSource,
    ("health_goals", "metric"): models.GoalMetric,
    ("health_goals", "status"): models.GoalStatus,
}


def test_every_migration_check_list_has_exactly_one_literal() -> None:
    assert set(CHECKS) == set(LITERAL_CHECKS)


@pytest.mark.parametrize(("table", "column"), sorted(LITERAL_CHECKS))
def test_literal_set_equals_migration_check(table: str, column: str) -> None:
    assert set(get_args(LITERAL_CHECKS[(table, column)])) == CHECKS[(table, column)]


def test_rule_kind_matches_the_plan() -> None:
    # 03 §3.2, inside the rules jsonb — not a DB CHECK, so not in CHECKS.
    assert set(get_args(models.RuleKind)) == {"do", "avoid", "target", "measure"}


def test_entry_kinds_match_the_console_route() -> None:
    # 06 §6.2 POST /entries/{kind} — a path segment, not a DB CHECK.
    assert set(get_args(models.EntryKind)) == {"bp", "body-comp", "symptom", "weight"}


VALID_PAYLOADS: list[tuple[type[BaseModel], dict[str, Any]]] = [
    (models.HealthProfile, {"person_key": "@a:test"}),
    (models.HealthRoutine, {"id": 1, "person_key": "@a:test", "routine": "morning"}),
    (models.RoutineRun, {"id": 1, "routine_id": 1, "slot": "2026-12-20", "status": "ok"}),
    (models.HealthDocument, {"id": 1, "title": "t", "mime": "text/plain"}),
    (models.HealthPrinciple, {"id": "mediterranean", "kind": "builtin", "title": "t", "category": "diet"}),
    (models.PersonPrinciple, {"person_key": "@a:test", "principle_id": "mediterranean"}),
    (models.HealthFact, {"id": 1, "person_key": "@a:test", "kind": "goal", "title": "t"}),
    (models.HealthGoal, {"id": 1, "person_key": "@a:test", "metric": "weight_kg", "title": "t",
                         "start_on": "2026-01-01", "target_on": "2026-06-01"}),
    (models.KnowledgeChunk, {"id": 1, "document_id": 1, "ord": 0, "text": "t"}),
    (models.PrincipleRule, {"id": "r1", "text": "t", "kind": "do", "weight": 1}),
    (models.PrincipleSource, {"title": "t"}),
    (models.ProfileUpdate, {"version": 1}),
    (models.PrincipleCreate, {"title": "t", "category": "diet"}),
    (models.PrincipleUpdate, {"rev": 1}),
    (models.ActivePrincipleInput, {"principle_id": "mediterranean"}),
    (models.PrincipleDraftRequest, {"document_id": 1}),
    (models.FactCreate, {"kind": "goal", "title": "t"}),
    (models.FactUpdate, {"version": 1}),
    (models.GoalCreate, {"metric": "weight_kg", "title": "t",
                         "start_on": "2026-01-01", "target_on": "2026-06-01"}),
    (models.GoalUpdate, {"version": 1}),
    (models.DocumentUpload, {"title": "t"}),
    (models.BpEntry, {"measured_at": "2026-12-20T08:00:00Z", "systolic": 120, "diastolic": 80}),
    (models.BodyCompEntry, {"date": "2026-12-20"}),
    (models.SymptomEntry, {"date": "2026-12-20", "symptom": "s", "severity": 3}),
    (models.WeightEntry, {"date": "2026-12-20", "weight_kg": 80}),
    (models.RoutineUpdate, {"version": 1}),
    (models.RoutineRunRequest, {}),
    (models.MorningConfig, {}),
    (models.CycleConfig, {}),
    (models.RemindersConfig, {}),
    (models.SyncPebbleConfig, {}),
    (models.FinaliseConfig, {}),
    (models.TrackGuardConfig, {}),
    (models.EmptyConfig, {}),
]


@pytest.mark.parametrize(("model", "payload"), VALID_PAYLOADS)
def test_extra_keys_are_rejected(model: type[BaseModel], payload: dict[str, Any]) -> None:
    model.model_validate(payload)  # the payload itself is valid
    with pytest.raises(ValidationError):
        model.model_validate({**payload, "unknown_field": 1})


BOUND_CASES: list[tuple[type[BaseModel], dict[str, Any]]] = [
    (models.HealthProfile, {"person_key": "@a:test", "notes": "x" * 2001}),
    (models.HealthProfile, {"person_key": "@a:test", "matrix_room": "x" * 256}),
    (models.HealthRoutine, {"id": 1, "person_key": "@a:test", "routine": "morning", "weekday": 7}),
    (models.HealthRoutine, {"id": 1, "person_key": "@a:test", "routine": "morning", "failures": -1}),
    (models.HealthRoutine, {"id": 1, "person_key": "@a:test", "routine": "morning", "last_error": "x" * 501}),
    (models.RoutineRun, {"id": 1, "routine_id": 1, "slot": "s", "status": "ok", "reason": "x" * 501}),
    (models.HealthDocument, {"id": 1, "title": "x" * 201, "mime": "text/plain"}),
    (models.HealthDocument, {"id": 1, "title": "t", "mime": "text/plain", "text": "x" * 400_001}),
    (models.HealthDocument, {"id": 1, "title": "t", "mime": "text/plain", "bytes": -1}),
    (models.HealthDocument, {"id": 1, "title": "t", "mime": "text/plain", "chunk_count": -1}),
    (models.HealthPrinciple, {"id": "Mediterranean", "kind": "builtin", "title": "t", "category": "diet"}),
    (models.HealthPrinciple, {"id": "a", "kind": "builtin", "title": "t", "category": "diet"}),
    (models.HealthPrinciple, {"id": "ok-id", "kind": "builtin", "title": "x" * 81, "category": "diet"}),
    (models.HealthPrinciple, {"id": "ok-id", "kind": "builtin", "title": "t", "category": "diet",
                              "summary": "x" * 401}),
    (models.HealthPrinciple, {"id": "ok-id", "kind": "builtin", "title": "t", "category": "diet",
                              "rules": [{"id": "r", "text": "t", "kind": "do", "weight": 1}] * 31}),
    (models.HealthPrinciple, {"id": "ok-id", "kind": "builtin", "title": "t", "category": "diet",
                              "rules": [{"id": "r", "text": "x" * 301, "kind": "do", "weight": 1}]}),
    (models.HealthPrinciple, {"id": "ok-id", "kind": "builtin", "title": "t", "category": "diet",
                              "rules": [{"id": "r", "text": "t", "kind": "do", "weight": 4}]}),
    (models.PersonPrinciple, {"person_key": "@a:test", "principle_id": "mediterranean", "position": -1}),
    (models.PersonPrinciple, {"person_key": "@a:test", "principle_id": "mediterranean", "note": "x" * 301}),
    (models.HealthFact, {"id": 1, "person_key": "@a:test", "kind": "goal", "title": "x" * 121}),
    (models.HealthFact, {"id": 1, "person_key": "@a:test", "kind": "goal", "title": "t",
                         "detail": "x" * 2001}),
    (models.HealthFact, {"id": 1, "person_key": "@a:test", "kind": "goal", "title": "t", "unit": "x" * 21}),
    (models.HealthGoal, {"id": 1, "person_key": "@a:test", "metric": "weight_kg", "title": "x" * 121,
                         "start_on": "2026-01-01", "target_on": "2026-06-01"}),
    (models.KnowledgeChunk, {"id": 1, "document_id": 1, "ord": -1, "text": "t"}),
    (models.KnowledgeChunk, {"id": 1, "document_id": 1, "ord": 0, "text": "x" * 2001}),
    (models.KnowledgeChunk, {"id": 1, "document_id": 1, "ord": 0, "text": ""}),
    (models.WeightEntry, {"date": "2026-12-20", "weight_kg": 24}),
    (models.WeightEntry, {"date": "2026-12-20", "weight_kg": 301}),
    (models.SymptomEntry, {"date": "2026-12-20", "symptom": "s", "severity": 6}),
    (models.SymptomEntry, {"date": "2026-12-20", "symptom": "s", "severity": 0}),
]


@pytest.mark.parametrize(("model", "payload"), BOUND_CASES)
def test_check_bounds_are_enforced(model: type[BaseModel], payload: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        model.model_validate(payload)


# Spot checks that pydantic enforces the Literals (the set equality above proves the rest).
LITERAL_CASES: list[tuple[type[BaseModel], dict[str, Any]]] = [
    (models.HealthProfile, {"person_key": "@a:test", "coach_tone": "firm"}),
    (models.HealthRoutine, {"id": 1, "person_key": "@a:test", "routine": "hourly"}),
    (models.RoutineRun, {"id": 1, "routine_id": 1, "slot": "s", "status": "done"}),
    (models.HealthDocument, {"id": 1, "title": "t", "mime": "text/html"}),
    (models.HealthPrinciple, {"id": "ok-id", "kind": "builtin", "title": "t", "category": "fitness"}),
    (models.PersonPrinciple, {"person_key": "@a:test", "principle_id": "mediterranean",
                              "strictness": "strict"}),
    (models.HealthFact, {"id": 1, "person_key": "@a:test", "kind": "diagnosis", "title": "t"}),
    (models.HealthFact, {"id": 1, "person_key": "@a:test", "kind": "goal", "title": "t",
                         "visibility": "household"}),
    (models.HealthGoal, {"id": 1, "person_key": "@a:test", "metric": "weight", "title": "t",
                         "start_on": "2026-01-01", "target_on": "2026-06-01"}),
    (models.HealthGoal, {"id": 1, "person_key": "@a:test", "metric": "weight_kg", "title": "t",
                         "start_on": "2026-01-01", "target_on": "2026-06-01", "status": "done"}),
]


@pytest.mark.parametrize(("model", "payload"), LITERAL_CASES)
def test_literal_values_are_enforced(model: type[BaseModel], payload: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        model.model_validate(payload)


def test_routine_config_covers_every_routine() -> None:
    assert set(models.ROUTINE_CONFIG) == set(get_args(models.RoutineName))


def test_routine_defaults_cover_every_routine() -> None:
    assert set(models.ROUTINE_DEFAULTS) == set(get_args(models.RoutineName))


def test_routine_config_defaults() -> None:
    assert models.MorningConfig().last_weighin_at is None
    assert models.CycleConfig().auto_log is True
    assert models.RemindersConfig().grace_min == 2
    assert models.SyncPebbleConfig().base_url == ""
    assert models.FinaliseConfig().days == 3
    assert models.TrackGuardConfig().last_fired == {}


def test_parse_routine_config() -> None:
    assert models.parse_routine_config("cycle", {"auto_log": False}).auto_log is False
    with pytest.raises(ValidationError):
        models.parse_routine_config("cycle", {"bogus": 1})
    with pytest.raises(ValueError):
        models.parse_routine_config("not-a-routine", {})


def test_routine_defaults_shape() -> None:
    weekly = models.ROUTINE_DEFAULTS["weekly"]
    assert weekly.weekday == 6 and weekly.at_time == time(18, 0)
    assert models.ROUTINE_DEFAULTS["sync_pebble"].enabled is False
    assert models.ROUTINE_DEFAULTS["meal_week"].enabled is False
    assert models.ROUTINE_DEFAULTS["morning"].delivery == "notify"


def test_active_principles_cap() -> None:
    items = [{"principle_id": f"p{i}"} for i in range(models.MAX_ACTIVE_PRINCIPLES)]
    assert len(models.ActivePrinciplesUpdate.model_validate(items).root) == 6
    with pytest.raises(ValidationError):
        models.ActivePrinciplesUpdate.model_validate(items + [{"principle_id": "p6"}])
