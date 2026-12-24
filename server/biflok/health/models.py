"""The shapes the Health bee (Hale) passes around (HB-02).

Models follow ``health-bee-plan/03-data-model.md`` (the nine ``health_*`` tables of
migration ``0073_health``), the console API bodies of ``06-biflok-api-tools.md`` §6.2 and
the routine defaults and config keys of ``05-routines.md``. All are ``extra="forbid"``:
an unknown field is a caller's mistake, not something to drop. Each ``Literal`` mirrors
one CHECK list of the migration exactly — ``tests/test_health_models.py`` parses the
migration text and fails on drift — and field bounds equal the DB CHECKs.

Health data itself stays in HealthHub (03 §3.3). The widened ``person_accounts.kind``/
``jobs.kind`` CHECKs belong to HB-04/HB-05. Two jsonb columns are open bags typed as
plain dicts: principle ``targets`` (03 §3.2 lists known keys with an ellipsis) and
``scoring`` (rubric shape owned by HB-12). Error texts (``last_error``, ``reason``) are
bounded and must never hold secrets or health data.
"""

from __future__ import annotations

from datetime import date, time
from typing import Annotated, Any, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, RootModel, StringConstraints

# --- Closed sets: each Literal mirrors one CHECK of migration 0073 -------------------------

CoachTone = Literal["gentle", "balanced", "direct"]
ReplyLength = Literal["short", "normal", "detailed"]
RoutineName = Literal[
    "morning", "evening", "dinner", "insights", "reminders", "cycle", "track_guard", "weekly",
    "sync_garmin", "sync_pebble", "finalise", "lifehub_insights", "journal_summary",
    "about_reflection", "meal_week",
]
Delivery = Literal["notify", "inbox", "silent"]
RoutineLastStatus = Literal["ok", "skipped", "failed"]
RunStatus = Literal["running", "ok", "skipped", "failed"]
DocumentMime = Literal["text/plain", "text/markdown", "application/pdf"]
DocumentVisibility = Literal["private", "partner", "household"]
DocumentStatus = Literal["pending", "indexed", "failed"]
DocumentSource = Literal["upload", "qdrant_import", "principle"]
PrincipleKind = Literal["builtin", "custom"]
PrincipleCategory = Literal["diet", "training", "sleep", "heart", "gut", "metabolic", "mindset", "other"]
Strictness = Literal["guide", "firm"]
FactKind = Literal[
    "goal", "condition", "allergy", "intolerance", "medication", "supplement", "injury",
    "lab_result", "clinician_advice", "preference", "note",
]
Severity = Literal["low", "medium", "high"]
FactVisibility = Literal["private", "partner"]
FactSource = Literal["user", "hale"]
GoalMetric = Literal[
    "weight_kg", "protein_g_avg", "fiber_g_avg", "steps_avg", "sessions_per_week",
    "sleep_score_avg", "bp_systolic_avg", "custom",
]
GoalStatus = Literal["active", "met", "dropped"]
# Not DB CHECKs: the rule kind inside health_principles.rules jsonb (03 §3.2) and the
# entry kinds of the console route POST /entries/{kind} (06 §6.2).
RuleKind = Literal["do", "avoid", "target", "measure"]
EntryKind = Literal["bp", "body-comp", "symptom", "weight"]

# --- Scalars with the DB's bounds ----------------------------------------------------------

PositiveId = Annotated[int, Field(ge=1)]
PrincipleId = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9-]{1,47}$")]

MAX_ACTIVE_PRINCIPLES = 6  # 03 §3.2: at most 6 active per person (API layer, not the DB)
MAX_PRINCIPLE_RULES = 30  # 03 §3.2: rules hold at most 30 items
MAX_DOCUMENT_BYTES = 5 * 1024 * 1024  # 03 §3.2: upload limit 5 MB
INSIGHT_TABS = (  # 05 §5.5: the eight insight tabs
    "progress", "nutrition", "vitamins", "recovery", "training", "activity", "health", "planning",
)


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


# --- jsonb elements (03 §3.2) ----------------------------------------------------------------


class PrincipleRule(_Model):
    """One rule of a principle's ``rules`` jsonb: ``{id, text, kind, weight}``."""

    id: str = Field(min_length=1, max_length=64)
    text: str = Field(min_length=1, max_length=300)
    kind: RuleKind
    weight: int = Field(ge=1, le=3)


class PrincipleSource(_Model):
    """One source of a principle's ``sources`` jsonb: ``{title, url?, document_id?}``."""

    title: str = Field(min_length=1, max_length=200)
    url: str | None = Field(default=None, max_length=500)
    document_id: int | None = None


# --- Rows of the nine health_* tables (03 §3.2) ----------------------------------------------


class HealthProfile(_Model):
    """A ``health_profiles`` row: one person's connection and coaching preferences."""

    person_key: str
    enabled: bool = True
    healthhub_account_id: int | None = None
    lifehub_account_id: int | None = None
    healthhub_subject: str | None = None
    partner_person_key: str | None = None
    matrix_room: str | None = Field(default=None, max_length=255)
    coach_tone: CoachTone = "balanced"
    reply_length: ReplyLength = "normal"
    share_with_partner: bool = False
    quiet_start: time | None = None
    quiet_end: time | None = None
    notes: str = Field(default="", max_length=2000)
    version: int = Field(default=1, ge=1)
    created_at: AwareDatetime | None = None
    updated_at: AwareDatetime | None = None


class HealthRoutine(_Model):
    """A ``health_routines`` row. ``config`` is validated against :data:`ROUTINE_CONFIG`
    before it is stored (03 §3.2); ``last_error`` never holds secrets."""

    id: PositiveId
    person_key: str
    routine: RoutineName
    enabled: bool = True
    at_time: time | None = None
    weekday: int | None = Field(default=None, ge=0, le=6)
    config: dict[str, Any] = Field(default_factory=dict)
    delivery: Delivery = "notify"
    last_run_at: AwareDatetime | None = None
    last_ok_at: AwareDatetime | None = None
    last_status: RoutineLastStatus | None = None
    last_error: str | None = Field(default=None, max_length=500)
    failures: int = Field(default=0, ge=0)
    version: int = Field(default=1, ge=1)


class RoutineRun(_Model):
    """A ``health_routine_runs`` row: one attempt, unique per ``(routine_id, slot)``."""

    id: PositiveId
    routine_id: PositiveId
    slot: str
    status: RunStatus
    reason: str | None = Field(default=None, max_length=500)
    trace_id: int | None = None
    message_md: str | None = None
    job_id: int | None = None
    started_at: AwareDatetime | None = None
    finished_at: AwareDatetime | None = None


class HealthDocument(_Model):
    """A ``health_documents`` row; ``person_key`` NULL means the household corpus."""

    id: PositiveId
    person_key: str | None = None
    title: str = Field(min_length=1, max_length=200)
    mime: DocumentMime
    bytes: int = Field(default=0, ge=0)
    text: str = Field(default="", max_length=400_000)
    visibility: DocumentVisibility = "private"
    status: DocumentStatus = "pending"
    error: str | None = None
    chunk_count: int = Field(default=0, ge=0)
    source: DocumentSource = "upload"
    created_at: AwareDatetime | None = None
    updated_at: AwareDatetime | None = None
    deleted_at: AwareDatetime | None = None


class HealthPrinciple(_Model):
    """A ``health_principles`` row: a built-in or custom coaching pack (04 §4.4).
    ``targets`` known keys (03 §3.2): ``protein_g_per_kg``, ``fiber_g_min``,
    ``sodium_mg_max``, ``sat_fat_pct_max``, ``added_sugar_pct_max``, ``eating_window_h``;
    the list is open. ``scoring`` holds the meal-scoring rubric (HB-12 owns its shape)."""

    id: PrincipleId
    kind: PrincipleKind
    owner_person: str | None = None
    title: str = Field(min_length=1, max_length=80)
    summary: str = Field(default="", max_length=400)
    category: PrincipleCategory
    rules: list[PrincipleRule] = Field(default_factory=list, max_length=MAX_PRINCIPLE_RULES)
    targets: dict[str, float] = Field(default_factory=dict)
    scoring: dict[str, Any] | None = None
    sources: list[PrincipleSource] = Field(default_factory=list)
    source_document_id: int | None = None
    seeded_rev: int | None = None
    rev: int = Field(default=1, ge=1)
    created_at: AwareDatetime | None = None
    updated_at: AwareDatetime | None = None
    deleted_at: AwareDatetime | None = None


class PersonPrinciple(_Model):
    """A ``health_person_principles`` row: one active principle in a person's ordered set."""

    person_key: str
    principle_id: str
    position: int = Field(default=0, ge=0)
    strictness: Strictness = "firm"
    note: str = Field(default="", max_length=300)


class HealthFact(_Model):
    """A ``health_facts`` row: what the person tells Hale. ``source="hale"`` rows need
    ``confirmed_at`` before they enter the prompt (03 §3.2)."""

    id: PositiveId
    person_key: str
    kind: FactKind
    title: str = Field(min_length=1, max_length=120)
    detail: str = Field(default="", max_length=2000)
    value_num: float | None = None
    unit: str | None = Field(default=None, max_length=20)
    observed_on: date | None = None
    valid_until: date | None = None
    severity: Severity | None = None
    visibility: FactVisibility = "private"
    source: FactSource = "user"
    confirmed_at: AwareDatetime | None = None
    version: int = Field(default=1, ge=1)
    created_at: AwareDatetime | None = None
    updated_at: AwareDatetime | None = None
    deleted_at: AwareDatetime | None = None


class HealthGoal(_Model):
    """A ``health_goals`` row (03 §3.2)."""

    id: PositiveId
    person_key: str
    metric: GoalMetric
    title: str = Field(min_length=1, max_length=120)
    start_value: float | None = None
    target_value: float | None = None
    start_on: date
    target_on: date
    status: GoalStatus = "active"
    version: int = Field(default=1, ge=1)
    created_at: AwareDatetime | None = None
    updated_at: AwareDatetime | None = None


class KnowledgeChunk(_Model):
    """A ``health_knowledge_chunks`` row; the vector embedding and generated tsv are
    read and written by the store (HB-13/HB-14), not modelled here."""

    id: PositiveId
    document_id: PositiveId
    ord: int = Field(ge=0)
    text: str = Field(min_length=1, max_length=2000)


# --- Console API bodies (06 §6.2) ------------------------------------------------------------
# Update bodies carry ``version`` (the optimistic lock: 409 with the current row on
# conflict); an unset field keeps its stored value — ``model_fields_set`` tells an
# explicit null apart.


class ProfileUpdate(_Model):
    """PUT /profile: Biflok fields plus the HealthHub profile subset. The API writes the
    Biflok fields to ``health_profiles`` and patches the HealthHub subset (``want_*``
    flags, target numbers) through ``PATCH /profile``; ``coach_tone`` and
    ``reply_length`` go to both — HealthHub is truth, the row caches the last read."""

    version: int = Field(ge=1)
    # Biflok fields (health_profiles columns)
    enabled: bool | None = None
    partner_person_key: str | None = None
    matrix_room: str | None = Field(default=None, max_length=255)
    coach_tone: CoachTone | None = None
    reply_length: ReplyLength | None = None
    share_with_partner: bool | None = None
    quiet_start: time | None = None
    quiet_end: time | None = None
    notes: str | None = Field(default=None, max_length=2000)
    # HealthHub profile subset (PATCH /profile)
    want_morning_brief: bool | None = None
    want_evening_review: bool | None = None
    kcal_target: float | None = None
    protein_floor_g: float | None = None
    goal_weight_kg: float | None = None
    target_rate_kg_wk: float | None = None


class PrincipleCreate(_Model):
    """POST /principles: a custom pack; ``kind`` and ``owner_person`` are set by the API."""

    title: str = Field(min_length=1, max_length=80)
    summary: str = Field(default="", max_length=400)
    category: PrincipleCategory
    rules: list[PrincipleRule] = Field(default_factory=list, max_length=MAX_PRINCIPLE_RULES)
    targets: dict[str, float] = Field(default_factory=dict)
    sources: list[PrincipleSource] = Field(default_factory=list)


class PrincipleUpdate(_Model):
    """PUT /principles/{id}: custom packs only (builtin → 403); ``rev`` is the lock."""

    rev: int = Field(ge=1)
    title: str | None = Field(default=None, min_length=1, max_length=80)
    summary: str | None = Field(default=None, max_length=400)
    category: PrincipleCategory | None = None
    rules: list[PrincipleRule] | None = Field(default=None, max_length=MAX_PRINCIPLE_RULES)
    targets: dict[str, float] | None = None
    sources: list[PrincipleSource] | None = None


class ActivePrincipleInput(_Model):
    """One entry of PUT /principles/active (06 §6.2)."""

    principle_id: str
    position: int = Field(default=0, ge=0)
    strictness: Strictness = "firm"
    note: str = Field(default="", max_length=300)


class ActivePrinciplesUpdate(RootModel[list[ActivePrincipleInput]]):
    """PUT /principles/active body: the ordered active set, at most 6 (03 §3.2)."""

    root: list[ActivePrincipleInput] = Field(max_length=MAX_ACTIVE_PRINCIPLES)


class PrincipleDraftRequest(_Model):
    """POST /principles/draft-from-document (06 §6.2); the draft is not saved."""

    document_id: PositiveId


class FactCreate(_Model):
    """POST /facts: the person's own fact; ``source="user"``, confirmed on insert."""

    kind: FactKind
    title: str = Field(min_length=1, max_length=120)
    detail: str = Field(default="", max_length=2000)
    value_num: float | None = None
    unit: str | None = Field(default=None, max_length=20)
    observed_on: date | None = None
    valid_until: date | None = None
    severity: Severity | None = None
    visibility: FactVisibility = "private"


class FactUpdate(_Model):
    """PUT /facts/{id}: every field optional, ``version`` required."""

    version: int = Field(ge=1)
    title: str | None = Field(default=None, min_length=1, max_length=120)
    detail: str | None = Field(default=None, max_length=2000)
    value_num: float | None = None
    unit: str | None = Field(default=None, max_length=20)
    observed_on: date | None = None
    valid_until: date | None = None
    severity: Severity | None = None
    visibility: FactVisibility | None = None


class GoalCreate(_Model):
    """POST /goals (06 §6.2)."""

    metric: GoalMetric
    title: str = Field(min_length=1, max_length=120)
    start_value: float | None = None
    target_value: float | None = None
    start_on: date
    target_on: date


class GoalUpdate(_Model):
    """PUT /goals/{id}: every field optional, ``version`` required."""

    version: int = Field(ge=1)
    title: str | None = Field(default=None, min_length=1, max_length=120)
    start_value: float | None = None
    target_value: float | None = None
    start_on: date | None = None
    target_on: date | None = None
    status: GoalStatus | None = None


class DocumentUpload(_Model):
    """POST /documents metadata (06 §6.2); the file rides along as multipart. The API
    checks it against :data:`MAX_DOCUMENT_BYTES` and :data:`DocumentMime`; the worker
    indexes ``pending`` rows asynchronously."""

    title: str = Field(min_length=1, max_length=200)
    visibility: DocumentVisibility = "private"


class BpEntry(_Model):
    """POST /entries/bp → HealthHub POST /ingest/manual/bp (02 §2.5)."""

    measured_at: AwareDatetime
    systolic: int
    diastolic: int
    pulse: int | None = None


class BodyCompEntry(_Model):
    """POST /entries/body-comp → HealthHub POST /ingest/manual/body-comp (02 §2.5)."""

    date: date
    body_fat_pct: float | None = None
    muscle_mass_kg: float | None = None


class SymptomEntry(_Model):
    """POST /entries/symptom → HealthHub POST /ingest/manual/symptom (02 §2.5)."""

    date: date
    symptom: str = Field(min_length=1, max_length=200)
    severity: int = Field(ge=1, le=5)
    notes: str = Field(default="", max_length=2000)


class WeightEntry(_Model):
    """POST /entries/weight → HealthHub POST /weight (02 §2.4: 25–300 kg; future dates
    are refused HealthHub-side)."""

    date: date
    weight_kg: float = Field(ge=25, le=300)
    source: str = Field(default="agent", max_length=20)


class RoutineUpdate(_Model):
    """PUT /routines/{routine} (06 §6.2): every field optional, ``version`` required.
    ``config`` is validated against :data:`ROUTINE_CONFIG` before it is stored."""

    version: int = Field(ge=1)
    enabled: bool | None = None
    at_time: time | None = None
    weekday: int | None = Field(default=None, ge=0, le=6)
    config: dict[str, Any] | None = None
    delivery: Delivery | None = None


class RoutineRunRequest(_Model):
    """POST /routines/{routine}/run (06 §6.2, 05 §5.11): ``dry_run`` delivers to the
    console only and writes nothing to HealthHub."""

    dry_run: bool = False


# --- Routine config models and defaults (05) --------------------------------------------------


class EmptyConfig(_Model):
    """A routine with no config keys in 05: any key is a caller's mistake."""


class MorningConfig(_Model):
    """05 §5.2: the last weigh-in seen, so a new one fires the brief exactly once."""

    last_weighin_at: AwareDatetime | None = None


class CycleConfig(_Model):
    """05 §5.6: ``auto_log`` defaults to true only to preserve n8n parity."""

    auto_log: bool = True


class RemindersConfig(_Model):
    """05 §5.7: the claim grace, in minutes."""

    grace_min: int = Field(default=2, ge=0)


class SyncPebbleConfig(_Model):
    """05 §5.8: the Pebble Health API base URL; empty means BIFLOK_PEBBLE_URL."""

    base_url: str = Field(default="", max_length=255)


class FinaliseConfig(_Model):
    """05 §5.8: how many days the daily finalise rolls up."""

    days: int = Field(default=3, ge=1)


class TrackGuardConfig(_Model):
    """05 §5.9: finding id → last date it fired, for the 3-day cool-down."""

    last_fired: dict[str, date] = Field(default_factory=dict)


ROUTINE_CONFIG: dict[str, type[BaseModel]] = {
    "morning": MorningConfig,
    "evening": EmptyConfig,
    "dinner": EmptyConfig,
    "insights": EmptyConfig,
    "reminders": RemindersConfig,
    "cycle": CycleConfig,
    "track_guard": TrackGuardConfig,
    "weekly": EmptyConfig,
    "sync_garmin": EmptyConfig,
    "sync_pebble": SyncPebbleConfig,
    "finalise": FinaliseConfig,
    "lifehub_insights": EmptyConfig,
    "journal_summary": EmptyConfig,
    "about_reflection": EmptyConfig,
    "meal_week": EmptyConfig,
}


def parse_routine_config(routine: str, config: dict[str, Any]) -> BaseModel:
    """Validate a ``health_routines.config`` jsonb against its routine's model (03 §3.2)."""
    model = ROUTINE_CONFIG.get(routine)
    if model is None:
        raise ValueError("unknown routine")
    return model.model_validate(config)


class RoutineDefault(_Model):
    """One routine's default row for ``store.ensure_profile`` (HB-03)."""

    enabled: bool
    at_time: time | None = None
    weekday: int | None = Field(default=None, ge=0, le=6)
    delivery: Delivery = "notify"


# 05 §5.1. Defaults that depend on HealthHub (want_morning_brief, want_evening_review,
# cycle tracking active, Life Hub data, journal entries) are resolved by
# store.ensure_profile; ``enabled`` is the default once the condition holds. ``delivery``
# follows the table's Output column: a DM means ``notify``, no DM means ``silent``;
# ``inbox`` is reserved for alerts such as the paused-routine message.
ROUTINE_DEFAULTS: dict[str, RoutineDefault] = {
    "morning": RoutineDefault(enabled=True, at_time=time(9, 0)),  # 09:00 fallback; weigh-in poll 05:00–11:00
    "evening": RoutineDefault(enabled=True, at_time=time(20, 30)),  # retry 21:45 when the 20:30 slot failed
    "dinner": RoutineDefault(enabled=True, delivery="silent"),  # after evening; its line rides the evening DM
    "insights": RoutineDefault(enabled=True, at_time=time(0, 30), delivery="silent"),
    "reminders": RoutineDefault(enabled=True),  # every 2 min
    "cycle": RoutineDefault(enabled=True, at_time=time(7, 12), delivery="silent"),  # also 19:12; for the cycle tracker's owner
    "track_guard": RoutineDefault(enabled=True, at_time=time(13, 0)),
    "weekly": RoutineDefault(enabled=True, at_time=time(18, 0), weekday=6),
    "sync_garmin": RoutineDefault(enabled=True, delivery="silent"),  # every 5 min
    "sync_pebble": RoutineDefault(enabled=False, delivery="silent"),  # every 5 min; the owner turns it on
    "finalise": RoutineDefault(enabled=True, at_time=time(23, 55), delivery="silent"),
    "lifehub_insights": RoutineDefault(enabled=True, at_time=time(7, 0), delivery="silent"),  # also 19:00
    "journal_summary": RoutineDefault(enabled=True, at_time=time(19, 0), weekday=6),
    "about_reflection": RoutineDefault(enabled=True, at_time=time(10, 0), delivery="silent"),  # 1st of the month
    "meal_week": RoutineDefault(enabled=False, at_time=time(16, 0), weekday=6, delivery="silent"),
}
