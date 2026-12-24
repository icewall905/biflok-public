"""Keep a person's standing tasks, backed by Hive automations of kind ``watch``.

A watch is one instruction a person wants carried out on its own ("check Hugging
Face for a Qwen4 27B release"), the tools it may use, when its answer counts as
news, and the small state its last run left behind. The legacy ``watches`` and
``watch_runs`` tables stay frozen read-only; every read and write here goes to
``automations`` / ``automation_runs`` (and the shared revision history).
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timedelta, timezone
import json
from typing import Annotated, Any, Literal
from uuid import uuid4

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from .hive.automations import AutomationConflict, AutomationStore
from .hive.context import CallContext
from .hive.revisions import Conflict
from .hive.schema import AutomationDef, TriggerSpec
from .schedules import ScheduleStore

WatchCondition = Literal["change", "match", "always"]
WatchStatus = Literal["active", "paused", "done", "failed"]
RunOutcome = Literal["success", "failed", "budget_exceeded", "skipped"]
CONDITIONS: tuple[WatchCondition, ...] = ("change", "match", "always")
STATUSES: tuple[WatchStatus, ...] = ("active", "paused", "done", "failed")
OUTCOMES: tuple[RunOutcome, ...] = ("success", "failed", "budget_exceeded", "skipped")
MAX_TOOLS = 12
MAX_ACTIVE_WATCHES = 20
FIELDS = (
    "id, person_key, title, instruction, schedule_id, trigger, tools, condition, match_hint, "
    "state, last_run_at, last_result, status, expires_at, max_runs, runs, created_at, updated_at, rev"
)
RUN_FIELDS = "id, watch_id, started_at, duration_ms, outcome, summary, changed, trace_turn_id"
Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
Instruction = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]
ToolId = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
MatchHint = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
Result = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]

# An automation the Hive page deleted keeps its row and runs, but its latest revision
# says delete; watch surfaces treat it as gone while the legacy API keeps its 404.
_VISIBLE = """
    NOT EXISTS (
        SELECT 1 FROM definition_revisions dr
        WHERE dr.kind = 'automation' AND dr.ref = automations.id::text
          AND dr.op = 'delete'
          AND dr.rev = (
              SELECT max(dr2.rev) FROM definition_revisions dr2
              WHERE dr2.kind = 'automation' AND dr2.ref = automations.id::text
          )
    )
"""


class Watch(BaseModel):
    """One standing task, as the console and the worker read it."""

    model_config = ConfigDict(extra="forbid")

    id: int
    person_key: str
    title: str
    instruction: str
    schedule_id: int | None = None
    trigger: dict[str, Any] = Field(default_factory=dict)
    tools: list[str] = Field(default_factory=list)
    condition: WatchCondition = "change"
    match_hint: str | None = None
    state: dict = Field(default_factory=dict)
    last_run_at: datetime | None = None
    last_result: str | None = None
    status: WatchStatus = "active"
    expires_at: datetime | None = None
    max_runs: int | None = None
    runs: int = 0
    created_at: datetime
    updated_at: datetime


class NewWatch(BaseModel):
    """What it takes to add a watch; the owner is always named by the caller."""

    model_config = ConfigDict(extra="forbid")

    person_key: str
    title: Title
    instruction: Instruction
    schedule_id: int | None = None
    tools: list[ToolId] = Field(default_factory=list, max_length=MAX_TOOLS)
    condition: WatchCondition = "change"
    match_hint: MatchHint | None = None
    state: dict = Field(default_factory=dict)
    expires_at: AwareDatetime | None = None
    max_runs: Annotated[int, Field(ge=1)] | None = None


class WatchChange(BaseModel):
    """What a person may change; fields left unset keep their stored value."""

    model_config = ConfigDict(extra="forbid")

    title: Title | None = None
    instruction: Instruction | None = None
    schedule_id: int | None = None
    tools: list[ToolId] | None = Field(default=None, max_length=MAX_TOOLS)
    condition: WatchCondition | None = None
    match_hint: MatchHint | None = None
    state: dict | None = None
    expires_at: AwareDatetime | None = None
    max_runs: Annotated[int, Field(ge=1)] | None = None
    # Schedule changes travel through the automation's trigger.
    rrule: str | None = None
    timezone: str | None = None
    until: AwareDatetime | None = None


class WatchRun(BaseModel):
    """One run of a watch, kept whether it found anything or not."""

    model_config = ConfigDict(extra="forbid")

    id: int
    watch_id: int
    started_at: datetime
    duration_ms: float | None = None
    outcome: RunOutcome
    summary: str | None = None
    changed: bool = False
    trace_turn_id: int | None = None


def watch_owner(person_key: str | None) -> str | None:
    """Say which person a request acts for; ``household`` is not a person."""
    return person_key if person_key and person_key != "household" else None


def _encoded(values: dict) -> dict:
    """Hand the jsonb column JSON text, and never a NULL to a column that forbids one."""
    shaped = {field: value for field, value in values.items()
              if not (field in {"state", "tools"} and value is None)}
    return {**shaped, "state": json.dumps(shaped["state"])} if "state" in shaped else shaped


def _mapping(value: Any, default: dict | None = None) -> dict:
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except ValueError:
            return dict(default or {})
        return parsed if isinstance(parsed, dict) else dict(default or {})
    if isinstance(value, dict):
        return value
    return dict(default or {})


def _watch_of(row: dict[str, Any]) -> Watch:
    status = row.get("status") or "active"
    if status == "needs_you":
        status = "failed"
    return Watch.model_validate({
        "id": row["id"],
        "person_key": row["person_key"],
        "title": row["title"],
        "instruction": row["instruction"],
        "schedule_id": row.get("schedule_id"),
        "trigger": _mapping(row.get("trigger"), {}),
        "tools": list(row.get("tools") or []),
        "condition": row.get("condition") or "change",
        "match_hint": row.get("match_hint"),
        "state": _mapping(row.get("state"), {}),
        "last_run_at": row.get("last_run_at"),
        "last_result": row.get("last_result"),
        "status": status,
        "expires_at": row.get("expires_at"),
        "max_runs": row.get("max_runs"),
        "runs": int(row.get("runs") or 0),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    })


def _bee_for(instruction: str, tools: Sequence[str]) -> str:
    """Pick the bee the watch backfill would give this instruction."""
    from .watch_templates import (
        NEW_MAIL, PACKAGE_TRACKING, PRICE_DROP, SEARCH_FOR_NEW, WEB_PAGE_CHANGE, pick,
    )

    template = pick(instruction)
    key = template.key if template is not None else None
    if key in (WEB_PAGE_CHANGE, PRICE_DROP):
        return "scout"
    if key == SEARCH_FOR_NEW and any(tool in ("web_search", "web.fetch") for tool in tools):
        return "scout"
    if key in (PACKAGE_TRACKING, NEW_MAIL):
        return "sentinel"
    return "worker"


def _trigger_from_schedule(schedule) -> dict[str, Any]:
    if schedule is not None and schedule.rrule is not None:
        return {
            "type": "schedule",
            "rrule": schedule.rrule,
            "timezone": schedule.timezone,
            "until": schedule.until,
        }
    return {"type": "manual"}


class WatchStore:
    """Read and write watches in the automations repository; a person only sees their own."""

    def __init__(self, engine: AsyncEngine) -> None:
        self.engine = engine
        self.automations = AutomationStore(engine, check_bee_grants=False)

    @staticmethod
    def _context(person_key: str) -> CallContext:
        return CallContext.for_person(
            person_key, via="console", author_kind="person", author_ref=person_key,
        )

    async def _row(
        self, watch_id: int, *, person_key: str | None = None,
        connection: AsyncConnection | None = None, visible: bool = True,
    ) -> dict[str, Any] | None:
        statement = text(f"""
            SELECT {FIELDS} FROM automations
            WHERE kind = 'watch'
              AND (id = :id OR legacy_watch_id = :id)
              AND (CAST(:person_key AS text) IS NULL OR person_key = :person_key)
              {('AND ' + _VISIBLE) if visible else ''}
            ORDER BY (id = :id) DESC, id
            LIMIT 1
        """)
        params = {"id": int(watch_id), "person_key": person_key}
        if connection is not None:
            row = (await connection.execute(statement, params)).mappings().first()
        else:
            async with self.engine.connect() as own:
                row = (await own.execute(statement, params)).mappings().first()
        if row is None:
            return None
        data = dict(row)
        data["trigger"] = _mapping(data.get("trigger"), {})
        data["state"] = _mapping(data.get("state"), {})
        return data

    async def create(self, data: NewWatch) -> Watch:
        """Add one watch for one person; the caller names the owner, never the model."""
        if watch_owner(data.person_key) is None:
            raise ValueError("A watch belongs to a person")
        async with self.engine.begin() as connection:
            await self._check_active_limit(connection, data.person_key)
        schedule = None
        if data.schedule_id is not None:
            schedule = await ScheduleStore(self.engine).get(
                data.schedule_id, person_key=data.person_key,
            )
            if schedule is None:
                raise ValueError("This watch names a schedule that does not exist")
        trigger = _trigger_from_schedule(schedule)
        definition = AutomationDef.model_validate({
            "slug": f"watch-{uuid4().hex[:12]}",
            "person_key": data.person_key,
            "title": data.title,
            "kind": "watch",
            "bee_id": _bee_for(data.instruction, data.tools),
            "instruction": data.instruction,
            "tools": list(data.tools),
            "trigger": TriggerSpec.model_validate(trigger),
            "condition": data.condition,
            "match_hint": data.match_hint,
            "status": "active",
            "expires_at": data.expires_at,
            "max_runs": data.max_runs,
        })
        row, _ = await self.automations.create(
            definition, context=self._context(data.person_key), reason="Create watch",
            schedule_id=data.schedule_id,
        )
        if data.state:
            async with self.engine.begin() as connection:
                row = dict((await connection.execute(text(f"""
                    UPDATE automations SET state = CAST(:state AS jsonb), updated_at = now()
                    WHERE id = :id RETURNING {FIELDS}
                """), {"state": json.dumps(data.state), "id": row["id"]})).mappings().one())
        return _watch_of(row)

    async def get(self, watch_id: int, *, person_key: str | None = None) -> Watch | None:
        row = await self._row(watch_id, person_key=person_key)
        return _watch_of(row) if row is not None else None

    async def list(
        self, person_key: str, *, statuses: Sequence[WatchStatus] | None = None, limit: int = 50,
    ) -> list[Watch]:
        """A person's watches, newest first, narrowed to some statuses when asked."""
        async with self.engine.connect() as connection:
            rows = await connection.execute(text(f"""
                SELECT {FIELDS} FROM automations
                WHERE kind = 'watch' AND person_key = :person_key
                    AND (CAST(:statuses AS text[]) IS NULL OR status = ANY(CAST(:statuses AS text[])))
                    AND {_VISIBLE}
                ORDER BY id DESC LIMIT :limit
            """), {"person_key": person_key,
                   "statuses": list(statuses) if statuses is not None else None,
                   "limit": limit})
            return [_watch_of(dict(row)) for row in rows.mappings()]

    async def by_schedule(self, schedule_id: int) -> list[Watch]:
        """The watches a schedule is in charge of, which is usually one."""
        async with self.engine.connect() as connection:
            rows = await connection.execute(text(f"""
                SELECT {FIELDS} FROM automations
                WHERE kind = 'watch' AND schedule_id = :schedule_id AND {_VISIBLE}
                ORDER BY id
            """), {"schedule_id": schedule_id})
            return [_watch_of(dict(row)) for row in rows.mappings()]

    async def update(
        self, watch_id: int, change: WatchChange, *, person_key: str | None = None,
    ) -> Watch | None:
        values = change.model_dump(exclude_unset=True)
        row = await self._row(watch_id, person_key=person_key)
        if row is None:
            return None
        if not values:
            return _watch_of(row)
        state = values.pop("state", None) if "state" in values else None
        has_state = "state" in change.model_fields_set
        new_schedule_id = values.pop("schedule_id", None) if "schedule_id" in values else None
        patch: dict[str, Any] = {}
        for field in ("title", "instruction", "tools", "condition", "match_hint",
                      "expires_at", "max_runs"):
            if field in values:
                patch[field] = values[field]
        if any(field in values for field in ("rrule", "timezone", "until")):
            current = _mapping(row.get("trigger"), {})
            rrule = values["rrule"] if "rrule" in values else current.get("rrule")
            timezone_name = (values["timezone"] if values.get("timezone") is not None
                             else current.get("timezone") or "UTC")
            until = values["until"] if "until" in values else current.get("until")
            if rrule is None:
                patch["trigger"] = {"type": "manual"}
            else:
                patch["trigger"] = {
                    "type": "schedule", "rrule": rrule,
                    "timezone": timezone_name, "until": until,
                }
        context = self._context(row["person_key"])
        updated, saved = await self.automations.update(
            int(row["id"]), patch, base_rev=int(row["rev"]), context=context,
            reason="Update watch",
        )
        if isinstance(saved, Conflict):
            raise AutomationConflict(f"Watch {row['id']} changed while saving")
        updated_row = dict(updated)
        if has_state or new_schedule_id is not None:
            assignments = []
            params: dict[str, Any] = {"id": row["id"]}
            if has_state:
                assignments.append("state = CAST(:state AS jsonb)")
                params["state"] = json.dumps(state or {})
            if new_schedule_id is not None:
                assignments.append("schedule_id = :schedule_id")
                params["schedule_id"] = new_schedule_id
            async with self.engine.begin() as connection:
                updated_row = dict((await connection.execute(text(f"""
                    UPDATE automations SET {', '.join(assignments)}, updated_at = now()
                    WHERE id = :id RETURNING {FIELDS}
                """), params)).mappings().one())
        return _watch_of(updated_row)

    async def delete(self, watch_id: int, *, person_key: str | None = None) -> bool:
        row = await self._row(watch_id, person_key=person_key)
        if row is None:
            return False
        await self.automations.delete(
            int(row["id"]), context=self._context(row["person_key"]), reason="Delete watch",
        )
        return True

    async def set_status(
        self, watch_id: int, status: WatchStatus, *, person_key: str | None = None,
    ) -> Watch | None:
        row = await self._row(watch_id, person_key=person_key)
        if row is None:
            return None
        if status == "active":
            async with self.engine.begin() as connection:
                await self._check_active_limit(connection, row["person_key"], watch_id=row["id"])
        context = self._context(row["person_key"])
        if status == "active":
            updated, saved = await self.automations.resume(
                int(row["id"]), context=context, reason="Resume watch",
            )
        elif status == "paused":
            updated, saved = await self.automations.pause(
                int(row["id"]), context=context, reason="Pause watch",
            )
        else:
            updated, saved = await self.automations.update(
                int(row["id"]), {"status": status}, base_rev=int(row["rev"]), context=context,
                reason="Finish watch" if status == "done" else "Fail watch",
            )
        if isinstance(saved, Conflict):
            raise AutomationConflict(f"Watch {row['id']} changed while saving")
        return _watch_of(dict(updated))

    @staticmethod
    async def _check_active_limit(connection, person_key: str, *, watch_id: int = 0) -> None:
        params = {"person_key": person_key, "watch_id": watch_id}
        await connection.execute(text("SELECT key FROM people WHERE key = :person_key FOR UPDATE"), params)
        active = await connection.scalar(text(f"""
            SELECT count(*) FROM automations
            WHERE kind = 'watch' AND person_key = :person_key
                AND status = 'active' AND id <> :watch_id AND {_VISIBLE}
        """), params)
        if active >= MAX_ACTIVE_WATCHES:
            raise ValueError(f"This profile already has {MAX_ACTIVE_WATCHES} active watches.")

    async def pause(self, watch_id: int, *, person_key: str | None = None) -> Watch | None:
        """Hold a watch without forgetting what it was asked to do."""
        return await self.set_status(watch_id, "paused", person_key=person_key)

    async def complete(
        self, watch_id: int, *, summary: str | None = None, person_key: str | None = None,
    ) -> Watch | None:
        """Stop a watch that reached its goal, keeping the answer that reached it."""
        watch = await self.set_status(watch_id, "done", person_key=person_key)
        if watch is None or summary is None:
            return watch
        async with self.engine.begin() as connection:
            row = (await connection.execute(text(f"""
                UPDATE automations SET last_result = :summary, updated_at = now()
                WHERE id = :id RETURNING {FIELDS}
            """), {"summary": summary, "id": watch.id})).mappings().first()
        return _watch_of(dict(row)) if row is not None else watch

    async def record_run(
        self, watch_id: int, *, outcome: RunOutcome, summary: str | None = None,
        changed: bool = False, duration_ms: float | None = None, trace_turn_id: int | None = None,
        started_at: datetime | None = None, last_result: str | None = None, state: dict | None = None,
        person_key: str | None = None, occurrence: datetime | None = None,
        connection: AsyncConnection | None = None,
    ) -> WatchRun | None:
        """Keep one automation run and count it on its watch; None if not this person's."""
        if connection is None:
            async with self.engine.begin() as transaction:
                return await self.record_run(
                    watch_id, outcome=outcome, summary=summary, changed=changed,
                    duration_ms=duration_ms, trace_turn_id=trace_turn_id, started_at=started_at,
                    last_result=last_result, state=state, person_key=person_key,
                    occurrence=occurrence, connection=transaction,
                )
        locked = (await connection.execute(text(f"""
            SELECT id, person_key, rev, bee_id FROM automations
            WHERE kind = 'watch' AND (id = :id OR legacy_watch_id = :id)
                AND (CAST(:person_key AS text) IS NULL OR person_key = :person_key)
                AND (CAST(:occurrence AS timestamptz) IS NULL OR status = 'active')
                AND {_VISIBLE}
            ORDER BY (id = :id) DESC, id
            LIMIT 1
            FOR UPDATE
        """), {"id": int(watch_id), "person_key": person_key,
               "occurrence": occurrence})).mappings().first()
        if locked is None:
            return None
        automation_id = int(locked["id"])
        started = started_at or datetime.now(timezone.utc)
        finished = (started + timedelta(milliseconds=duration_ms)
                    if duration_ms is not None else None)
        row = (await connection.execute(text("""
            INSERT INTO automation_runs (
                automation_id, automation_rev, bee_id, bee_rev, trigger_kind, started_at,
                finished_at, duration_ms, outcome, changed, summary, delivered, tokens_in,
                tokens_out, tool_calls, error, trace_turn_id
            ) VALUES (
                :automation_id, :automation_rev, :bee_id, 1, 'schedule', :started_at,
                :finished_at, CAST(:duration_ms AS double precision), :outcome, :changed,
                :summary, false, 0, 0, 0, NULL, :trace_turn_id
            )
            RETURNING id, started_at, duration_ms, outcome, summary, changed, trace_turn_id
        """), {"automation_id": automation_id, "automation_rev": int(locked["rev"] or 1),
               "bee_id": locked["bee_id"], "started_at": started, "finished_at": finished,
               "duration_ms": duration_ms, "outcome": outcome, "changed": changed,
               "summary": summary, "trace_turn_id": trace_turn_id})).mappings().one()
        await connection.execute(text("""
            UPDATE automations SET runs = runs + 1, updated_at = now(),
                last_run_at = :started_at,
                last_result = COALESCE(CAST(:last_result AS text), last_result),
                state = COALESCE(CAST(:state AS jsonb), state)
            WHERE id = :id
        """), {"id": automation_id, "started_at": started,
               "last_result": last_result if last_result is not None else summary,
               "state": None if state is None else json.dumps(state)})
        return WatchRun(
            id=int(row["id"]), watch_id=automation_id, started_at=row["started_at"],
            duration_ms=row["duration_ms"], outcome=row["outcome"],
            summary=row["summary"], changed=bool(row["changed"]),
            trace_turn_id=row["trace_turn_id"],
        )

    async def history(
        self, watch_id: int, *, person_key: str | None = None, limit: int = 50,
    ) -> list[WatchRun]:
        """The runs of one watch, newest first."""
        async with self.engine.connect() as connection:
            rows = await connection.execute(text("""
                SELECT r.id, r.automation_id, r.started_at, r.duration_ms, r.outcome,
                       r.summary, r.changed, r.trace_turn_id
                FROM automation_runs r JOIN automations a ON a.id = r.automation_id
                WHERE a.kind = 'watch' AND (a.id = :watch_id OR a.legacy_watch_id = :watch_id)
                    AND (CAST(:person_key AS text) IS NULL OR a.person_key = :person_key)
                ORDER BY r.id DESC LIMIT :limit
            """), {"watch_id": int(watch_id), "person_key": person_key, "limit": limit})
            return [
                WatchRun(
                    id=int(row["id"]), watch_id=int(row["automation_id"]),
                    started_at=row["started_at"], duration_ms=row["duration_ms"],
                    outcome=row["outcome"], summary=row["summary"],
                    changed=bool(row["changed"]), trace_turn_id=row["trace_turn_id"],
                )
                for row in rows.mappings()
            ]
