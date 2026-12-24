"""Console routes for the Hive, under ``/admin/api/hive``.

The routes are thin wrappers over the Hive action registry; the console session stays
an administrator human session (there is no token write path here).
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
import secrets
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.encoders import jsonable_encoder
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from .. import auth
from . import actions, bees as bee_templates, blueprints as hive_blueprints, revisions, runner, state, triggers
from .context import CallContext

router = APIRouter(prefix="/admin/api/hive")
Admin = Annotated[dict, Depends(auth.require_admin)]


def _context(request, user: dict) -> CallContext:
    engine = request.app.state.db
    return CallContext.for_person(
        None, is_admin=user.get("role") == "admin", via="console",
        username=user.get("username"), author_kind="person",
        author_ref=user.get("username"), engine=engine,
        tool_registry=getattr(request.app.state, "configured_tools", None),
    )


async def _console_context(request, user: dict) -> CallContext:
    return await CallContext.for_console_user(
        request.app.state.db, user["username"], via="console",
        tool_registry=getattr(request.app.state, "configured_tools", None),
    )


@router.get("/overview")
async def overview(request: Request, user: Admin):
    context = await _console_context(request, user)
    return await actions.call("hive.overview", {}, context)


@router.get("/bees")
async def bees(request: Request, user: Admin, include_disabled: bool = False):
    context = await _console_context(request, user)
    return await actions.call("hive.bee.list", {"include_disabled": include_disabled}, context)


@router.get("/bees/{bee_id}")
async def bee(request: Request, bee_id: str, user: Admin):
    context = await _console_context(request, user)
    result = await actions.call("hive.bee.get", {"id": bee_id}, context)
    if result is None:
        raise HTTPException(404, "Bee not found")
    return result


@router.get("/bees/{bee_id}/history")
async def bee_history(request: Request, bee_id: str, user: Admin, limit: int | None = Query(default=None, ge=1, le=200)):
    context = await _console_context(request, user)
    result = await actions.call("hive.bee.history", {"id": bee_id, "limit": limit}, context)
    # Additive: the same per-revision diff the automation history carries.
    rows = result.get("revisions") or []
    bodies = {int(item["rev"]): actions._json_body(item.get("body")) for item in rows}
    for item in rows:
        rev = int(item["rev"])
        item["body"] = bodies[rev]
        previous = bodies.get(rev - 1)
        if previous is None and rev > 1:
            found = await revisions.get_rev(request.app.state.db, "bee", bee_id, rev - 1)
            previous = actions._json_body(found.get("body")) if found else None
        if previous is None:
            item["diff"] = None
            continue
        diff = actions._body_diff(previous, bodies[rev])
        diff["previous_rev"] = rev - 1
        item["diff"] = diff
    return result


@router.get("/automations")
async def automations(
    request: Request, user: Admin,
    owner: str | None = None, bee: str | None = None, status: str | None = None,
    text: str | None = None, limit: int = Query(default=100, ge=1, le=500),
):
    context = await _console_context(request, user)
    result = await actions.call("hive.automation.list", {
        "owner": owner, "bee": bee, "status": status, "text": text, "limit": limit,
    }, context)
    await _with_schedule(request, result.get("automations") or [])
    return result


async def _with_schedule(request: Request, rows: list[dict]) -> None:
    """Add `next_run_at` and `last_outcome` for the console list (additive fields)."""
    ids = [int(row["id"]) for row in rows if row.get("id") is not None]
    if not ids:
        return
    try:
        async with request.app.state.db.connect() as connection:
            schedule = {row["id"]: row["next_run_at"] for row in (await connection.execute(text("""
                SELECT a.id, s.next_run_at FROM automations a JOIN schedules s ON s.id = a.schedule_id
                WHERE a.id = ANY(:ids) AND s.enabled
            """), {"ids": ids})).mappings()}
            outcome = {row["automation_id"]: row["outcome"] for row in (await connection.execute(text("""
                SELECT DISTINCT ON (automation_id) automation_id, outcome FROM automation_runs
                WHERE automation_id = ANY(:ids) AND finished_at IS NOT NULL ORDER BY automation_id, id DESC
            """), {"ids": ids})).mappings()}
    except SQLAlchemyError:
        return
    for row in rows:
        row["next_run_at"] = schedule.get(row.get("id"))
        row["last_outcome"] = outcome.get(row.get("id"))


@router.get("/automations/{ref}")
async def automation(request: Request, ref: str, user: Admin):
    context = await _console_context(request, user)
    result = await actions.call("hive.automation.get", {"ref": ref}, context)
    if result is None:
        raise HTTPException(404, "Automation not found")
    await _with_schedule(request, [result])
    return result


@router.get("/automations/{ref}/history")
async def automation_history(request: Request, ref: str, user: Admin,
                             limit: int | None = Query(default=None, ge=1, le=200)):
    context = await _console_context(request, user)
    return await actions.call("hive.automation.history", {"ref": ref, "limit": limit}, context)


@router.get("/runs/{run_id}")
async def run(request: Request, run_id: int, user: Admin):
    context = await _console_context(request, user)
    result = await actions.call("hive.run.get", {"id": run_id}, context)
    if result is None:
        raise HTTPException(404, "Run not found")
    return result


@router.get("/prompts")
async def prompts(request: Request, user: Admin):
    context = await _console_context(request, user)
    return await actions.call("hive.prompt.list", {}, context)


@router.get("/prompts/{key}")
async def prompt(request: Request, key: str, user: Admin):
    context = await _console_context(request, user)
    result = await actions.call("hive.prompt.get", {"key": key}, context)
    if result is None:
        raise HTTPException(404, "Prompt not found")
    return result


@router.get("/tools")
async def tools(request: Request, user: Admin):
    context = await _console_context(request, user)
    return await actions.call("hive.tools.catalog", {}, context)


@router.get("/changes")
async def changes(
    request: Request, user: Admin,
    kind: str | None = None, author_kind: str | None = None,
    ref: str | None = None, limit: int = Query(default=100, ge=1, le=500),
    before: int | None = Query(default=None, ge=1),
):
    """Definition revisions, newest first. Every row keeps its stored fields and also carries
    (additively, UP-65) a title, the target's bee, its current rev, whether Undo applies and a
    diff against the revision before it. `before` pages back by revision id."""
    params: dict = {"limit": limit + 1}
    clauses = []
    if kind:
        clauses.append("d.kind = :kind")
        params["kind"] = kind
    if author_kind:
        clauses.append("d.author_kind = :author_kind")
        params["author_kind"] = author_kind
    if ref:
        clauses.append("d.ref = :ref")
        params["ref"] = ref
    if before:
        clauses.append("d.id < :before")
        params["before"] = before
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    async with request.app.state.db.connect() as connection:
        rows = await connection.execute(text(f"""
            SELECT d.id, d.kind, d.ref, d.rev, d.body, d.op, d.author_kind, d.author_ref, d.via, d.reason,
                   d.turn_id, d.reverted_from, d.created_at,
                   coalesce(a.title, b.name, d.ref) AS title,
                   coalesce(a.bee_id, b.id) AS bee_id,
                   CASE d.kind WHEN 'automation' THEN a.rev WHEN 'bee' THEN b.rev END AS current_rev,
                   p.body AS previous_body
            FROM definition_revisions d
            LEFT JOIN automations a ON d.kind = 'automation' AND a.id::text = d.ref
            LEFT JOIN bees b ON d.kind = 'bee' AND b.id = d.ref
            LEFT JOIN definition_revisions p ON p.kind = d.kind AND p.ref = d.ref AND p.rev = d.rev - 1{where}
            ORDER BY d.id DESC LIMIT :limit
        """), params)
        items = [dict(row) for row in rows.mappings()]
    more = len(items) > limit
    for item in items[:limit]:
        previous = item.pop("previous_body", None)
        item["undoable"] = (
            item["kind"] in ("automation", "bee") and item["rev"] > 1
            and item["current_rev"] is not None and item["current_rev"] == item["rev"]
        )
        if previous is None or item["rev"] <= 1:
            item["diff"] = None
        else:
            diff = actions._body_diff(actions._json_body(previous), actions._json_body(item["body"]))
            diff["previous_rev"] = item["rev"] - 1
            item["diff"] = diff
    return {"changes": items[:limit], "more": more}


# ---------------------------------------------------------------------------
# Console-only routes for the Hive page (UP-62). Admin human session only: Pause all is a G1
# area, so it is a route here and never a Hive action, tool or MCP verb.
# ---------------------------------------------------------------------------

ACTIVITY_LIMIT = 12
UNDO_REASON = "Undone from the Hive page"


async def _automation_counts(engine) -> dict[str, int]:
    async with engine.connect() as connection:
        rows = await connection.execute(text("""
            SELECT bee_id, count(*) AS n FROM automations
            WHERE status IN ('active', 'needs_you') GROUP BY bee_id
        """))
        return {row.bee_id: int(row.n) for row in rows}


async def _activity(engine) -> list[dict]:
    """Finished runs and definition changes, newest first, merged into one feed."""
    async with engine.connect() as connection:
        runs = (await connection.execute(text("""
            SELECT r.id, r.automation_id, a.title, r.bee_id, r.outcome, r.summary, r.changed,
                   r.delivered, coalesce(r.finished_at, r.started_at) AS at
            FROM automation_runs r JOIN automations a ON a.id = r.automation_id
            WHERE r.finished_at IS NOT NULL
            ORDER BY r.finished_at DESC, r.id DESC LIMIT :limit
        """), {"limit": ACTIVITY_LIMIT})).mappings().all()
        changes = (await connection.execute(text("""
            SELECT d.id, d.kind, d.ref, d.rev, d.op, d.author_kind, d.author_ref, d.via, d.reason,
                   d.created_at AS at,
                   coalesce(a.title, b.name, d.ref) AS title,
                   coalesce(a.bee_id, b.id) AS bee_id,
                   CASE d.kind WHEN 'automation' THEN a.rev WHEN 'bee' THEN b.rev END AS current_rev
            FROM definition_revisions d
            LEFT JOIN automations a ON d.kind = 'automation' AND a.id::text = d.ref
            LEFT JOIN bees b ON d.kind = 'bee' AND b.id = d.ref
            ORDER BY d.id DESC LIMIT :limit
        """), {"limit": ACTIVITY_LIMIT})).mappings().all()
    items = [{"type": "run", **dict(row)} for row in runs]
    for row in changes:
        item = {"type": "change", **dict(row)}
        # Undo means "go back one revision", offered only for the latest revision of an
        # automation or bee, so a stale row in the feed can never undo something newer.
        item["undoable"] = (
            row["kind"] in ("automation", "bee") and row["rev"] > 1
            and row["current_rev"] is not None and row["current_rev"] == row["rev"]
        )
        items.append(item)
    items.sort(key=lambda item: item["at"] or datetime.min.replace(tzinfo=timezone.utc), reverse=True)
    return items[:ACTIVITY_LIMIT]


@router.get("/live")
async def live(request: Request, user: Admin):
    """Everything the Hive page shows, in one poll: counts, Pause all, bees with state, activity."""
    context = await _console_context(request, user)
    summary = await actions.call("hive.overview", {}, context)
    listed = await actions.call("hive.bee.list", {"include_disabled": False}, context)
    engine = request.app.state.db
    states = {item["id"]: item for item in await state.bee_states(engine)}
    try:
        counts = await _automation_counts(engine)
        activity = await _activity(engine)
    except SQLAlchemyError:
        counts, activity = {}, []
    bees = []
    for bee in listed.get("bees", []):
        live_state = states.get(bee["id"], {})
        bees.append({
            "id": bee["id"], "name": bee["name"], "role": bee["role"], "mascot": bee.get("mascot"),
            "accent": bee.get("accent"), "description": bee.get("description"),
            "avatar": bee.get("avatar"), "kind": bee.get("kind"), "tagline": bee.get("tagline"),
            "state": live_state.get("state", state.IDLE), "text": live_state.get("text") or "",
            "next_run_at": live_state.get("next_run_at"), "updated_at": live_state.get("updated_at"),
            "automation_id": live_state.get("automation_id"), "run_id": live_state.get("run_id"),
            "automation_title": live_state.get("automation_title"),
            "next_title": live_state.get("next_title"),
            "automations": counts.get(bee["id"], 0),
            "mood": live_state.get("mood"),
        })
    return {
        **summary,
        "bees": bees,
        "activity": activity,
        "now": datetime.now(timezone.utc),
    }


class PauseBody(BaseModel):
    paused: bool


@router.put("/pause")
async def pause_all(request: Request, body: PauseBody, user: Admin):
    """Pause all (G10): stop new runs, let in-flight runs finish. Human admin session only."""
    engine = request.app.state.db
    current = await runner.get_hive_settings(engine)
    await runner.save_hive_settings(engine, user["username"], current.model_copy(update={"paused": body.paused}))
    return {"paused": body.paused}


class UndoBody(BaseModel):
    to_rev: int = Field(ge=1)
    base_rev: int = Field(ge=1)


def _write_result(result: dict) -> dict:
    if result.get("conflict"):
        raise HTTPException(409, jsonable_encoder({
            "message": "Someone changed this since the page loaded. Reload and try again.",
            **{key: value for key, value in result.items() if key != "conflict"},
        }))
    return result


ERROR_STATUS = {"unknown_prompt": 404, "not_found": 404, "forbidden": 403, "conflict": 409, "invalid": 422, "unavailable": 503}


async def _call_write(name: str, arguments: dict, request: Request, user: dict) -> dict:
    context = await _console_context(request, user)
    try:
        return _write_result(await actions.call(name, arguments, context))
    except actions.ActionError as error:
        raise HTTPException(ERROR_STATUS.get(error.code, 400), {"message": str(error), "code": error.code}) from None
    except ValidationError as error:
        problems = [{"field": ".".join(str(part) for part in item["loc"]), "message": item["msg"]}
                    for item in error.errors(include_url=False, include_input=False)]
        raise HTTPException(422, {"message": problems[0]["message"] if problems else "Invalid automation",
                                  "code": "invalid", "problems": problems}) from None


@router.post("/automations/{ref}/revert")
async def automation_revert(request: Request, ref: str, body: UndoBody, user: Admin):
    return await _call_write("hive.automation.revert", {
        "ref": ref, "to_rev": body.to_rev, "base_rev": body.base_rev, "reason": UNDO_REASON,
    }, request, user)


@router.post("/bees/{bee_id}/revert")
async def bee_revert(request: Request, bee_id: str, body: UndoBody, user: Admin):
    return await _call_write("hive.bee.revert", {
        "id": bee_id, "to_rev": body.to_rev, "base_rev": body.base_rev, "reason": UNDO_REASON,
    }, request, user)


# ---------------------------------------------------------------------------
# Automation editing from the console (UP-63). Thin wrappers over the same Hive actions the chat
# tools and MCP use, so validation, guardrails and revisions are identical.
# ---------------------------------------------------------------------------

CONSOLE_REASON = "Edited in the console"


class AutomationWrite(BaseModel):
    definition: dict = Field(default_factory=dict)
    reason: str | None = Field(default=None, max_length=1000)


class AutomationPatchBody(BaseModel):
    base_rev: int = Field(ge=0)
    patch: dict = Field(default_factory=dict)
    reason: str | None = Field(default=None, max_length=1000)


class DryRunBody(BaseModel):
    patch: dict | None = None
    definition: dict | None = None
    base_rev: int | None = Field(default=None, ge=0)


class StatusBody(BaseModel):
    base_rev: int | None = Field(default=None, ge=0)


@router.post("/automations")
async def automation_create(request: Request, body: AutomationWrite, user: Admin):
    return await _call_write("hive.automation.create", {
        "definition": body.definition, "reason": body.reason or CONSOLE_REASON,
    }, request, user)


@router.post("/automations/dry-run")
async def automation_dry_run_new(request: Request, body: DryRunBody, user: Admin):
    return await _call_write("hive.automation.dry_run", {
        "definition": body.definition or {}, "reason": CONSOLE_REASON,
    }, request, user)


@router.patch("/automations/{ref}")
async def automation_update(request: Request, ref: str, body: AutomationPatchBody, user: Admin):
    return await _call_write("hive.automation.update", {
        "ref": ref, "base_rev": body.base_rev, "patch": body.patch, "reason": body.reason or CONSOLE_REASON,
    }, request, user)


@router.post("/automations/{ref}/dry-run")
async def automation_dry_run(request: Request, ref: str, body: DryRunBody, user: Admin):
    return await _call_write("hive.automation.dry_run", {
        "ref": ref, "patch": body.patch, "definition": body.definition, "base_rev": body.base_rev,
        "reason": CONSOLE_REASON,
    }, request, user)


@router.post("/automations/{ref}/run-now")
async def automation_run_now(request: Request, ref: str, user: Admin):
    return await _call_write("hive.automation.run_now", {"ref": ref, "reason": "Run now from the console"},
                             request, user)


@router.post("/automations/{ref}/pause")
async def automation_pause(request: Request, ref: str, body: StatusBody, user: Admin):
    return await _call_write("hive.automation.pause", {"ref": ref, "base_rev": body.base_rev,
                                                       "reason": "Paused in the console"}, request, user)


@router.post("/automations/{ref}/resume")
async def automation_resume(request: Request, ref: str, body: StatusBody, user: Admin):
    return await _call_write("hive.automation.resume", {"ref": ref, "base_rev": body.base_rev,
                                                        "reason": "Resumed in the console"}, request, user)


@router.delete("/automations/{ref}")
async def automation_delete(request: Request, ref: str, user: Admin, base_rev: int | None = Query(default=None, ge=0)):
    return await _call_write("hive.automation.delete", {"ref": ref, "base_rev": base_rev,
                                                        "reason": "Removed in the console"}, request, user)


@router.get("/automations/{ref}/runs")
async def automation_runs(request: Request, ref: str, user: Admin,
                          limit: int = Query(default=50, ge=1, le=200),
                          before: int | None = Query(default=None, ge=1)):
    """Runs of one automation, newest first; `before` pages back by run id."""
    context = await _console_context(request, user)
    found = await actions.call("hive.automation.get", {"ref": ref}, context)
    if found is None:
        raise HTTPException(404, "Automation not found")
    async with request.app.state.db.connect() as connection:
        rows = await connection.execute(text("""
            SELECT id, automation_id, automation_rev, bee_id, bee_rev, trigger_kind, started_at,
                   finished_at, duration_ms, outcome, changed, summary, delivered, tokens_in,
                   tokens_out, tool_calls, error
            FROM automation_runs
            WHERE automation_id = :id AND (CAST(:before AS bigint) IS NULL OR id < :before)
            ORDER BY id DESC LIMIT :limit
        """), {"id": found["id"], "before": before, "limit": limit + 1})
        runs = [dict(row) for row in rows.mappings()]
    return {"runs": runs[:limit], "more": len(runs) > limit}


@router.get("/blueprints")
async def blueprints(request: Request, user: Admin):
    """Starting points for a new automation, from the UP-71 blueprint data. Each keeps every
    stored field and adds `key` (its id) and a null `rrule` when it has no schedule, which is the
    shape the console's picker reads."""
    return {"blueprints": [{**item, "key": item["id"], "rrule": item.get("rrule") or None}
                           for item in hive_blueprints.list_blueprints()]}


@router.post("/automations/{ref}/webhook-secret")
async def automation_webhook_secret(request: Request, ref: str, user: Admin):
    """Make (or rotate) the webhook secret and show it once. It is stored encrypted and never
    returned again."""
    context = await _console_context(request, user)
    found = await actions.call("hive.automation.get", {"ref": ref}, context)
    if found is None:
        raise HTTPException(404, "Automation not found")
    trigger = found.get("trigger") or {}
    if isinstance(trigger, str):
        trigger = json.loads(trigger)
    if trigger.get("type") != "webhook" or not trigger.get("secret_ref"):
        raise HTTPException(422, {"message": "Save the automation with a webhook trigger first.", "code": "invalid"})
    secret = secrets.token_urlsafe(32)
    try:
        await triggers.set_webhook_secret(request.app.state.db, getattr(request.app.state, "secret_box", None),
                                          trigger["secret_ref"], secret, author=user["username"])
    except triggers.SecretStorageUnavailable:
        raise HTTPException(503, {"message": "Secret storage is not configured on this server.",
                                  "code": "unavailable"}) from None
    return {"secret": secret, "secret_ref": trigger["secret_ref"], "path": f"/hooks/automations/{found['id']}"}


# ---------------------------------------------------------------------------
# Bee editing from the console (UP-64). Thin wrappers over the Hive bee actions.
# ---------------------------------------------------------------------------


class BeeWrite(BaseModel):
    definition: dict = Field(default_factory=dict)
    reason: str | None = Field(default=None, max_length=1000)


class BeePatchBody(BaseModel):
    base_rev: int = Field(ge=1)
    patch: dict = Field(default_factory=dict)
    reason: str | None = Field(default=None, max_length=1000)


@router.post("/bees")
async def bee_create(request: Request, body: BeeWrite, user: Admin):
    return await _call_write("hive.bee.create", {"definition": body.definition, "reason": body.reason or CONSOLE_REASON},
                             request, user)


@router.patch("/bees/{bee_id}")
async def bee_update(request: Request, bee_id: str, body: BeePatchBody, user: Admin):
    return await _call_write("hive.bee.update", {
        "id": bee_id, "base_rev": body.base_rev, "patch": body.patch, "reason": body.reason or CONSOLE_REASON,
    }, request, user)


@router.get("/bee-templates")
async def bee_template_list(user: Admin):
    """The brand bee templates: starting points for a new bee and the reset target for an edited one."""
    return {"templates": [bee_templates.template_body(item["id"]) for item in bee_templates.BEE_TEMPLATES]}


@router.get("/bees/{bee_id}/runs")
async def bee_runs(request: Request, bee_id: str, user: Admin,
                   limit: int = Query(default=50, ge=1, le=200),
                   before: int | None = Query(default=None, ge=1)):
    """Runs this bee did across every automation, newest first; `before` pages back by run id."""
    context = await _console_context(request, user)
    if await actions.call("hive.bee.get", {"id": bee_id}, context) is None:
        raise HTTPException(404, "Bee not found")
    async with request.app.state.db.connect() as connection:
        rows = await connection.execute(text("""
            SELECT r.id, r.automation_id, a.title AS automation_title, r.bee_id, r.trigger_kind, r.started_at,
                   r.finished_at, r.duration_ms, r.outcome, r.changed, r.summary, r.delivered, r.error
            FROM automation_runs r JOIN automations a ON a.id = r.automation_id
            WHERE r.bee_id = :bee AND (CAST(:before AS bigint) IS NULL OR r.id < :before)
            ORDER BY r.id DESC LIMIT :limit
        """), {"bee": bee_id, "before": before, "limit": limit + 1})
        runs = [dict(row) for row in rows.mappings()]
    return {"runs": runs[:limit], "more": len(runs) > limit}


# ---------------------------------------------------------------------------
# Prompt editing from Settings → Prompts (UP-65).
# ---------------------------------------------------------------------------


class PromptBody(BaseModel):
    body: str
    base_rev: int = Field(ge=0)
    reason: str | None = Field(default=None, max_length=1000)


class PromptReset(BaseModel):
    base_rev: int = Field(ge=0)


@router.put("/prompts/{key}")
async def prompt_set(request: Request, key: str, body: PromptBody, user: Admin):
    return await _call_write("hive.prompt.set", {"key": key, "body": body.body, "base_rev": body.base_rev,
                                                 "reason": body.reason or CONSOLE_REASON}, request, user)


@router.post("/prompts/{key}/reset")
async def prompt_reset(request: Request, key: str, body: PromptReset, user: Admin):
    return await _call_write("hive.prompt.reset", {"key": key, "base_rev": body.base_rev,
                                                   "reason": "Reset to default in the console"}, request, user)

router.include_router(__import__("biflok.hive.api_wave2", fromlist=["router"]).router)
router.include_router(__import__("biflok.hive.bee_console", fromlist=["router"]).router)
router.include_router(__import__("biflok.hive.news", fromlist=["router"]).router)
router.include_router(__import__("biflok.hive.media_desk", fromlist=["router"]).router)
