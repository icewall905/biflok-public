"""Automations repository and schedule glue.

Definitions live in ``automations``; an automation with a schedule trigger keeps one
``schedules`` row linked through ``automations.schedule_id``. Every write is a
``definition_revisions`` revision and optimistic concurrency uses ``base_rev``.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from . import packs, revisions
from .context import CallContext
from .revisions import Conflict, Saved
from .schema import (
    AutomationDef,
    AutomationPatch,
    HiveContext,
    TriggerSpec,
    apply_automation_patch,
)
from ..schedules import NewSchedule, ScheduleChange, ScheduleStore

FIELDS = """
    id, slug, person_key, title, kind, bee_id, instruction, tools, trigger, schedule_id,
    condition, match_hint, delivery, budget, probe, state, status, expires_at, max_runs, runs,
    last_run_at, last_result, legacy_watch_id, created_by_run, consecutive_failures, rev,
    created_at, updated_at
"""

_DEFINITION_FIELDS = tuple(AutomationDef.model_fields)


def _now() -> datetime:
    """The clock new automation schedules start from; tests patch this."""
    return datetime.now(timezone.utc)


class AutomationNotFound(LookupError):
    pass


class AutomationConflict(ValueError):
    """Raised when a repository write lost the revision race outside a Conflict return."""


def definition_from_row(row: Mapping[str, Any] | Any) -> dict[str, Any]:
    data = row.model_dump(mode="python") if hasattr(row, "model_dump") else row
    return {key: data.get(key) for key in _DEFINITION_FIELDS if key in data}


def definition_body(row: Mapping[str, Any]) -> dict[str, Any]:
    """The full definition stored in a revision body."""
    body = definition_from_row(row)
    body["id"] = row.get("id")
    body["slug"] = row.get("slug")
    body["person_key"] = row.get("person_key")
    body["rev"] = row.get("rev", 1)
    if body.get("trigger") is not None and hasattr(body["trigger"], "model_dump"):
        body["trigger"] = body["trigger"].model_dump(mode="json")
    if body.get("delivery") is not None and hasattr(body["delivery"], "model_dump"):
        body["delivery"] = body["delivery"].model_dump(mode="json")
    if body.get("budget") is not None and hasattr(body["budget"], "model_dump"):
        body["budget"] = body["budget"].model_dump(mode="json")
    if body.get("probe") is not None and hasattr(body["probe"], "model_dump"):
        body["probe"] = body["probe"].model_dump(mode="json")
    for key in ("expires_at",):
        if body.get(key) is not None and hasattr(body[key], "isoformat"):
            body[key] = body[key].isoformat()
    return body


async def _validation_context(
    engine: AsyncEngine, person_key: str, *, check_bee: bool = True,
) -> HiveContext:
    async with engine.connect() as connection:
        bees = []
        pack_map: dict[str, dict[str, Any]] = {}
        if check_bee:
            pack_map = await packs.fetch_pack_map(connection)
            bees = (await connection.execute(text(
                "SELECT id, enabled, tool_grants, tool_pack FROM bees"
            ))).mappings().all()
        person = await connection.scalar(text("SELECT 1 FROM people WHERE key = :key AND enabled"), {"key": person_key})
        channels = [row[0] for row in await connection.execute(text(
            "SELECT target FROM person_channels WHERE person_key = :key AND enabled"
        ), {"key": person_key})]
        hive_value = await connection.scalar(text(
            "SELECT value FROM settings WHERE key = 'hive'"
        ))
    max_runs = 96
    hive_max_runs = 500
    if isinstance(hive_value, Mapping):
        if isinstance(hive_value.get("max_runs_per_day"), int) and not isinstance(
            hive_value.get("max_runs_per_day"), bool
        ):
            max_runs = hive_value["max_runs_per_day"]
        if isinstance(hive_value.get("max_hive_runs_per_day"), int) and not isinstance(
            hive_value.get("max_hive_runs_per_day"), bool
        ):
            hive_max_runs = hive_value["max_hive_runs_per_day"]
    bee_lookup = None
    if check_bee:
        bee_lookup = {
            str(bee["id"]): {
                "enabled": bool(bee["enabled"]),
                "tool_grants": list(bee["tool_grants"] or []),
                "tool_pack": bee["tool_pack"],
                "pack": pack_map.get(str(bee["tool_pack"])) if bee["tool_pack"] else None,
            }
            for bee in bees
        }
    return HiveContext(
        bee_lookup=bee_lookup,
        packs=pack_map if check_bee else None,
        person_exists=[person_key] if person else [],
        delivery_channels={person_key: channels},
        person_key=person_key,
        max_runs_per_day=max_runs,
        hive_max_runs_per_day=hive_max_runs,
    )


async def _validate(
    engine: AsyncEngine, value: AutomationDef | Mapping[str, Any], person_key: str,
    *, context: HiveContext | None = None,
) -> AutomationDef:
    if isinstance(value, AutomationDef):
        return value
    context = context if context is not None else await _validation_context(engine, person_key)
    return AutomationDef.model_validate(dict(value), context=context)


async def _sync_schedule(
    engine: AsyncEngine,
    row: Mapping[str, Any],
    definition: AutomationDef,
    context: CallContext,
) -> int | None:
    """Create, update, enable or disable the schedule row that matches ``trigger``."""
    store = ScheduleStore(engine)
    trigger = definition.trigger
    schedule_id = row.get("schedule_id")
    person_key = definition.person_key
    created_by = "voice" if context.via == "voice" else (
        "agent" if context.author_kind != "person" or context.via == "mcp" else "console"
    )
    if trigger.type == "schedule":
        spec = trigger.root
        moment = _now()
        if schedule_id is None:
            schedule = await store.create(NewSchedule(
                person_key=person_key, kind="automation",
                title=definition.title[:200], message=definition.instruction[:1000],
                rrule=spec.rrule, dtstart=moment, timezone=spec.timezone,
                until=spec.until, enabled=definition.status == "active", created_by=created_by,
                source_turn_id=context.turn_id,
            ), strictly_after=moment)
            return schedule.id
        change = ScheduleChange(
            title=definition.title[:200], message=definition.instruction[:1000],
            rrule=spec.rrule, timezone=spec.timezone, until=spec.until,
            enabled=definition.status == "active" and row.get("status") != "paused",
        )
        if definition.status in {"paused", "done", "failed"}:
            change = ScheduleChange(
                title=definition.title[:200], message=definition.instruction[:1000],
                rrule=spec.rrule, timezone=spec.timezone, until=spec.until, enabled=False,
            )
        updated = await store.update(schedule_id, change, person_key=person_key, now=moment)
        if updated is None:
            schedule = await store.create(NewSchedule(
                person_key=person_key, kind="automation",
                title=definition.title[:200], message=definition.instruction[:1000],
                rrule=spec.rrule, dtstart=moment, timezone=spec.timezone,
                until=spec.until, enabled=definition.status == "active", created_by=created_by,
                source_turn_id=context.turn_id,
            ), strictly_after=moment)
            return schedule.id
        # Ensure the schedule kind is the automation kind after older rows or changes.
        async with engine.begin() as connection:
            await connection.execute(text("UPDATE schedules SET kind = 'automation' WHERE id = :id"),
                                     {"id": schedule_id})
        return schedule_id
    if schedule_id is not None:
        await store.set_enabled(schedule_id, False, person_key=person_key)
    return schedule_id


async def _fetch(engine: AsyncEngine, ref: int | str) -> dict[str, Any] | None:
    async with engine.connect() as connection:
        if isinstance(ref, int) or str(ref).isdigit():
            row = (await connection.execute(text(f"SELECT {FIELDS} FROM automations WHERE id = :id"),
                                             {"id": int(ref)})).mappings().first()
        else:
            row = (await connection.execute(text(
                f"SELECT {FIELDS} FROM automations WHERE slug = :slug ORDER BY id LIMIT 1"
            ), {"slug": str(ref)})).mappings().first()
    return dict(row) if row is not None else None


class AutomationStore:
    """Create, read, update, pause, resume and softly delete automations."""

    def __init__(self, engine: AsyncEngine, *, check_bee_grants: bool = True) -> None:
        self.engine = engine
        self.check_bee_grants = check_bee_grants

    async def _context(self, person_key: str) -> HiveContext:
        return await _validation_context(
            self.engine, person_key, check_bee=self.check_bee_grants,
        )

    async def get(self, ref: int | str, *, person_key: str | None = None) -> dict[str, Any] | None:
        row = await _fetch(self.engine, ref)
        if row is None:
            return None
        if person_key is not None and row["person_key"] != person_key:
            return None
        return row

    async def list(
        self, *, person_key: str | None = None, bee: str | None = None,
        status: str | None = None, text_query: str | None = None, limit: int = 100,
    ) -> list[dict[str, Any]]:
        params: dict[str, Any] = {"limit": limit}
        clauses: list[str] = []
        if person_key is not None:
            clauses.append("person_key = :person_key")
            params["person_key"] = person_key
        if bee is not None:
            clauses.append("bee_id = :bee")
            params["bee"] = bee
        if status is not None:
            clauses.append("status = :status")
            params["status"] = status
        if text_query:
            clauses.append("(title ILIKE :text OR instruction ILIKE :text OR slug ILIKE :text)")
            params["text"] = f"%{text_query}%"
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        async with self.engine.connect() as connection:
            rows = await connection.execute(text(
                f"SELECT {FIELDS} FROM automations{where} ORDER BY updated_at DESC, id DESC LIMIT :limit"
            ), params)
            return [dict(row) for row in rows.mappings()]

    async def _loaded(self, ref: int | str, person_key: str | None) -> dict[str, Any]:
        row = await self.get(ref, person_key=person_key)
        if row is None:
            raise AutomationNotFound(f"Automation {ref!r} not found")
        return row

    async def create(
        self,
        definition: AutomationDef | Mapping[str, Any],
        *,
        context: CallContext,
        reason: str | None = None,
        schedule_id: int | None = None,
    ) -> tuple[dict[str, Any], Saved]:
        person_key = definition.person_key if isinstance(definition, AutomationDef) else str(definition["person_key"])
        model = await _validate(self.engine, definition, person_key,
                                context=await self._context(person_key))
        if not context.can_edit_person(model.person_key):
            raise PermissionError("You can only create automations for yourself")
        async with self.engine.begin() as connection:
            row = (await connection.execute(text("""
                INSERT INTO automations (
                    slug, person_key, title, kind, bee_id, instruction, tools, trigger,
                    condition, match_hint, delivery, budget, probe, state, status, expires_at,
                    max_runs, legacy_watch_id, created_by_run, consecutive_failures, rev
                ) VALUES (
                    :slug, :person_key, :title, :kind, :bee_id, :instruction, :tools,
                    CAST(:trigger AS jsonb), :condition, :match_hint, CAST(:delivery AS jsonb),
                    CAST(:budget AS jsonb), CAST(:probe AS jsonb), '{}'::jsonb, :status,
                    :expires_at, :max_runs, NULL, :created_by_run, 0, 1
                ) RETURNING id
            """), {
                "slug": model.slug, "person_key": model.person_key, "title": model.title,
                "kind": model.kind, "bee_id": model.bee_id, "instruction": model.instruction,
                "tools": list(model.tools), "trigger": model.trigger.model_dump_json(),
                "condition": model.condition, "match_hint": model.match_hint,
                "delivery": model.delivery.model_dump_json(),
                "budget": model.budget.model_dump_json() if model.budget is not None else None,
                "probe": model.probe.model_dump_json() if model.probe is not None else None,
                "status": model.status, "expires_at": model.expires_at, "max_runs": model.max_runs,
                "created_by_run": context.run_id,
            })).scalar_one()
        row = await self._loaded(int(row), None)
        if schedule_id is not None:
            async with self.engine.begin() as connection:
                await connection.execute(text(
                    "UPDATE schedules SET kind = 'automation' WHERE id = :schedule_id "
                    "AND person_key = :person_key"
                ), {"schedule_id": schedule_id, "person_key": model.person_key})
            linked_id: int | None = schedule_id
        else:
            linked_id = await _sync_schedule(self.engine, row, model, context)
        async with self.engine.begin() as connection:
            await connection.execute(text(
                "UPDATE automations SET schedule_id = :schedule_id, updated_at = now() WHERE id = :id"
            ), {"schedule_id": linked_id, "id": row["id"]})
        row = await self._loaded(row["id"], None)
        saved = await revisions.save(
            self.engine, "automation", str(row["id"]), definition_body(row), 0,
            context.author, context.via, reason or "Create automation", context.turn_id,
            op="create",
        )
        if isinstance(saved, Conflict):
            raise AutomationConflict(f"Automation {row['id']} already has revision {saved.rev}")
        return row, saved

    async def update(
        self,
        ref: int | str,
        patch: AutomationPatch | Mapping[str, Any],
        *,
        base_rev: int,
        context: CallContext,
        reason: str | None = None,
    ) -> tuple[dict[str, Any], Saved | Conflict]:
        row = await self._loaded(ref, None)
        if not context.can_edit_automation(row["person_key"]):
            raise PermissionError("You can only edit your own automations")
        validation_context = await self._context(row["person_key"])
        current_def = await _validate(
            self.engine, definition_from_row(row), row["person_key"],
            context=validation_context,
        )
        merged = apply_automation_patch(current_def, patch, context=validation_context)
        merged = merged.model_copy(update={"rev": base_rev + 1})
        merged_row = {**row, **definition_from_row(merged), "rev": base_rev + 1}
        saved = await revisions.save(
            self.engine, "automation", str(row["id"]), definition_body(merged_row), base_rev,
            context.author, context.via, reason or "Update automation", context.turn_id, op="update",
        )
        if isinstance(saved, Conflict):
            return row, saved
        schedule_id = await _sync_schedule(self.engine, row, merged, context)
        async with self.engine.begin() as connection:
            updated = (await connection.execute(text(f"""
                UPDATE automations SET
                    slug = :slug, title = :title, kind = :kind, bee_id = :bee_id,
                    instruction = :instruction, tools = :tools, trigger = CAST(:trigger AS jsonb),
                    schedule_id = :schedule_id, condition = :condition, match_hint = :match_hint,
                    delivery = CAST(:delivery AS jsonb), budget = CAST(:budget AS jsonb),
                    probe = CAST(:probe AS jsonb),
                    status = :status, expires_at = :expires_at, max_runs = :max_runs,
                    rev = :rev, updated_at = now()
                WHERE id = :id AND rev = :base_rev
                RETURNING {FIELDS}
            """), {
                "id": row["id"], "base_rev": base_rev, "rev": saved.rev,
                "slug": merged.slug, "title": merged.title, "kind": merged.kind,
                "bee_id": merged.bee_id, "instruction": merged.instruction,
                "tools": list(merged.tools), "trigger": merged.trigger.model_dump_json(),
                "schedule_id": schedule_id, "condition": merged.condition,
                "match_hint": merged.match_hint, "delivery": merged.delivery.model_dump_json(),
                "budget": merged.budget.model_dump_json() if merged.budget is not None else None,
                "probe": merged.probe.model_dump_json() if merged.probe is not None else None,
                "status": merged.status, "expires_at": merged.expires_at,
                "max_runs": merged.max_runs,
            })).mappings().first()
        if updated is None:
            raise AutomationConflict("The automation changed while it was being saved")
        return dict(updated), saved

    async def _status_write(
        self, ref: int | str, *, status: str, op: str, context: CallContext,
        reason: str | None, base_rev: int | None = None,
    ) -> tuple[dict[str, Any], Saved | Conflict]:
        row = await self._loaded(ref, None)
        if not context.can_edit_automation(row["person_key"]):
            raise PermissionError("You can only change your own automations")
        expected = int(row["rev"]) if base_rev is None else base_rev
        model = await _validate(
            self.engine, {**definition_from_row(row), "status": status}, row["person_key"],
            context=await self._context(row["person_key"]),
        )
        new_row = {**row, **definition_from_row(model), "status": status}
        saved = await revisions.save(
            self.engine, "automation", str(row["id"]),
            definition_body({**new_row, "rev": expected + 1}), expected,
            context.author, context.via, reason or f"{op} automation", context.turn_id, op=op,
        )
        if isinstance(saved, Conflict):
            return row, saved
        if row.get("schedule_id") is not None:
            store = ScheduleStore(self.engine)
            trigger_type = (row.get("trigger") or {}).get("type")
            if status == "active" and trigger_type == "schedule":
                await store.set_enabled(row["schedule_id"], True, person_key=row["person_key"])
            else:
                await store.set_enabled(row["schedule_id"], False, person_key=row["person_key"])
        async with self.engine.begin() as connection:
            updated = (await connection.execute(text(f"""
                UPDATE automations SET status = :status, rev = :rev, updated_at = now()
                WHERE id = :id AND rev = :base_rev RETURNING {FIELDS}
            """), {"status": status, "rev": saved.rev, "id": row["id"],
                   "base_rev": expected})).mappings().first()
        if updated is None:
            raise AutomationConflict("The automation changed while it was being saved")
        return dict(updated), saved

    async def pause(self, ref: int | str, *, context: CallContext, reason: str | None = None,
                    base_rev: int | None = None):
        return await self._status_write(ref, status="paused", op="pause", context=context,
                                        reason=reason, base_rev=base_rev)

    async def resume(self, ref: int | str, *, context: CallContext, reason: str | None = None,
                     base_rev: int | None = None):
        return await self._status_write(ref, status="active", op="resume", context=context,
                                        reason=reason, base_rev=base_rev)

    async def delete(self, ref: int | str, *, context: CallContext, reason: str | None = None,
                     base_rev: int | None = None):
        return await self._status_write(ref, status="done", op="delete", context=context,
                                        reason=reason, base_rev=base_rev)

    async def revert(
        self, ref: int | str, to_rev: int, *, context: CallContext,
        reason: str | None = None, base_rev: int | None = None,
    ) -> tuple[dict[str, Any], Saved | Conflict]:
        row = await self._loaded(ref, None)
        if not context.can_edit_automation(row["person_key"]):
            raise PermissionError("You can only revert your own automations")
        current_rev = int(row["rev"]) if base_rev is None else base_rev
        saved = await revisions.revert(
            self.engine, "automation", str(row["id"]), to_rev, context.author, context.via,
            reason or f"Revert to revision {to_rev}", context.turn_id, base_rev=current_rev,
        )
        if isinstance(saved, Conflict):
            return row, saved
        target = await revisions.get_rev(self.engine, "automation", str(row["id"]), to_rev)
        body = target["body"]
        trigger = TriggerSpec.model_validate(body["trigger"])
        definition = AutomationDef.model_validate({
            **definition_from_row(row), **{key: body[key] for key in _DEFINITION_FIELDS if key in body},
            "trigger": trigger,
        }, context=await self._context(row["person_key"]))
        schedule_id = await _sync_schedule(self.engine, row, definition, context)
        async with self.engine.begin() as connection:
            updated = (await connection.execute(text(f"""
                UPDATE automations SET
                    slug = :slug, title = :title, kind = :kind, bee_id = :bee_id,
                    instruction = :instruction, tools = :tools, trigger = CAST(:trigger AS jsonb),
                    schedule_id = :schedule_id, condition = :condition, match_hint = :match_hint,
                    delivery = CAST(:delivery AS jsonb), budget = CAST(:budget AS jsonb),
                    probe = CAST(:probe AS jsonb),
                    status = :status, expires_at = :expires_at, max_runs = :max_runs,
                    rev = :rev, updated_at = now()
                WHERE id = :id AND rev = :base_rev RETURNING {FIELDS}
            """), {
                "id": row["id"], "base_rev": current_rev, "rev": saved.rev,
                "slug": definition.slug, "title": definition.title, "kind": definition.kind,
                "bee_id": definition.bee_id, "instruction": definition.instruction,
                "tools": list(definition.tools), "trigger": definition.trigger.model_dump_json(),
                "schedule_id": schedule_id, "condition": definition.condition,
                "match_hint": definition.match_hint,
                "delivery": definition.delivery.model_dump_json(),
                "budget": definition.budget.model_dump_json() if definition.budget is not None else None,
                "probe": definition.probe.model_dump_json() if definition.probe is not None else None,
                "status": definition.status, "expires_at": definition.expires_at,
                "max_runs": definition.max_runs,
            })).mappings().first()
        if updated is None:
            raise AutomationConflict("The automation changed while it was being reverted")
        return dict(updated), saved
