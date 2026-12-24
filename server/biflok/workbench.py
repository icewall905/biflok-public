"""Authenticated, local operations and fixture evaluation."""

import csv
import io
import os
from collections import Counter
from time import perf_counter
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request
from fastapi.responses import Response
from pydantic import AwareDatetime, BaseModel, Field

from .env_aliases import resolve_setting
from . import admin, notify, overview, telemetry, usage
from . import workbench_data as data
from .memory import NewMemory
from .routing.catalog import RoutingConfig
from .routing.engine import Router, RoutingInput
from .tools.replay import ReplayRequest, replay

router = APIRouter(prefix="/admin/api/workbench")
Search = Annotated[str, Query(max_length=160)]
RecordPath = Annotated[int, Path(ge=1, le=data.MAX_ID)]


def exported(name: str, values: list[dict], columns: list[str]) -> Response:
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=columns, extrasaction="ignore")
    writer.writeheader()
    for row in values:
        writer.writerow({
            key: "'" + value if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")) else value
            for key, value in row.items()
        })
    return Response(output.getvalue(), media_type="text/csv", headers={
        "Content-Disposition": f'attachment; filename="{name}.csv"',
    })


@router.get("/traces")
async def traces(request: Request, user: admin.Admin, filters: Annotated[data.TraceFilters, Query()]):
    return await data.trace_page(request.app.state.db, filters)


@router.get("/traces.csv")
async def trace_csv(request: Request, user: admin.Admin, filters: Annotated[data.TraceFilters, Query()]):
    values = await data.trace_page(request.app.state.db, filters)
    return exported("biflok-traces", values, data.TRACE_FIELDS.split(", ")[:-1])


@router.get("/traces/{trace_id}")
async def trace_detail(trace_id: RecordPath, request: Request, user: admin.Admin):
    found = await data.trace_page(request.app.state.db, data.TraceFilters(limit=1), trace_id)
    if not found:
        raise HTTPException(404, "Trace not found")
    return found[0]


@router.get("/memory-people")
async def memory_people(request: Request, user: admin.Admin):
    return await data.rows(request.app.state.db, """
        SELECT person, count(*) FILTER (WHERE deleted_at IS NULL) AS active,
            count(*) FILTER (WHERE deleted_at IS NOT NULL) AS forgotten
        FROM memories GROUP BY person ORDER BY person LIMIT 100
    """)


@router.get("/memories")
async def memory_page(
    request: Request, user: admin.Admin, person: admin.MemoryPerson, filters: Annotated[data.MemoryFilters, Depends()],
):
    return await data.memory_page(request.app.state.db, person, filters)


class MemoryEdit(NewMemory):
    expected_updated_at: AwareDatetime


class RestoreMemory(BaseModel):
    expected_updated_at: AwareDatetime


@router.put("/memories/{memory_id}")
async def edit_memory(
    memory_id: RecordPath, body: MemoryEdit, request: Request, user: admin.Admin, person: admin.MemoryPerson,
):
    result = await data.change_memory(request.app.state.db, person, memory_id, body.expected_updated_at, body)
    if result is None:
        raise HTTPException(409, "Memory changed or is unavailable. Refresh before editing.")
    return result


@router.post("/memories/{memory_id}/restore")
async def restore_memory(
    memory_id: RecordPath, body: RestoreMemory, request: Request, user: admin.Admin, person: admin.MemoryPerson,
):
    result = await data.change_memory(request.app.state.db, person, memory_id, body.expected_updated_at, None)
    if result is None:
        raise HTTPException(409, "Forgotten memory changed or is unavailable. Refresh before restoring.")
    return result


@router.get("/memories/{memory_id}/events")
async def memory_history(memory_id: RecordPath, request: Request, user: admin.Admin, person: admin.MemoryPerson):
    return await data.rows(request.app.state.db, """
        SELECT id, kind, created_at, detail FROM memory_events WHERE memory_id = :id AND person = :person
        ORDER BY id DESC LIMIT 50
    """, {"id": memory_id, "person": person})


@router.get("/jobs")
async def jobs(
    request: Request, user: admin.Admin, filters: Annotated[data.JobFilters, Depends()], owner: admin.Person | None = None,
):
    return await data.job_page(request.app.state.db, owner or user["username"], filters)


@router.get("/jobs.csv")
async def jobs_csv(
    request: Request, user: admin.Admin, filters: Annotated[data.JobFilters, Depends()], owner: admin.Person | None = None,
):
    values = await data.job_page(request.app.state.db, owner or user["username"], filters)
    return exported("biflok-jobs", values, data.JOB_FIELDS.split(", "))


@router.get("/jobs/delivery")
async def delivery_summary(request: Request, user: admin.Admin, owner: admin.Person | None = None):
    return (await data.rows(request.app.state.db, """
        SELECT count(*) AS delivered,
          round(avg(extract(epoch FROM delivered_at - due_at))::numeric, 2) AS mean_seconds,
          round((percentile_cont(.95) WITHIN GROUP (
            ORDER BY extract(epoch FROM delivered_at - due_at)
          ))::numeric, 2) AS p95_seconds
        FROM jobs WHERE owner = :owner AND status = 'delivered'
    """, {"owner": owner or user["username"]}))[0]


@router.post("/jobs/cancel")
async def bulk_cancel(
    body: data.BulkJobs, request: Request, user: admin.Admin, preview: bool = True,
):
    return await data.cancel_jobs(request.app.state.db, user["username"], body.ids, preview=preview)


@router.get("/bridges")
async def bridge_inventory(request: Request, user: admin.Admin):
    cache = request.app.state.bridge
    return {"connections": cache.active_connections, "bridges": cache.sizes()}


@router.get("/bridges/{bridge_id}")
async def bridge_entities(
    bridge_id: str, request: Request, user: admin.Admin,
    domain: Search = "", area: Search = "", search: Search = "",
):
    cache = request.app.state.bridge
    snapshot = cache.snapshots.get(bridge_id)
    if snapshot is None:
        raise HTTPException(404, "Bridge is disconnected")
    states = snapshot[1]
    return {
        "domains": sorted({key.split(".", 1)[0] for key in states}),
        "areas": sorted({value.area_id for value in states.values() if value.area_id}),
        "entities": [
            {"id": key, **state.model_dump()} for key, state in sorted(states.items())
            if (not domain or key.startswith(domain + ".")) and (not area or state.area_id == area)
            and (not search or search.casefold() in key.casefold() or search.casefold() in state.state.casefold())
        ],
    }


@router.get("/usage")
async def usage_report(request: Request, user: admin.Admin, days: Annotated[int, Query(ge=1, le=90)] = 7):
    return await usage.report(request.app.state.db, days)


class Price(BaseModel):
    input: Annotated[float, Field(ge=0, le=1000)] = 0
    output: Annotated[float, Field(ge=0, le=1000)] = 0


class Prices(BaseModel):
    models: Annotated[dict[Annotated[str, Field(min_length=1, max_length=200)], Price], Field(max_length=50)]


@router.put("/usage/prices")
async def save_usage_prices(request: Request, user: admin.Admin, prices: Prices):
    await usage.save_prices(request.app.state.db, user["username"],
                            {model: price.model_dump() for model, price in prices.models.items()})
    return {"prices": await usage.read_prices(request.app.state.db)}


@router.get("/analytics")
async def analytics(request: Request, user: admin.Admin, days: Annotated[int, Query(ge=1, le=90)] = 7):
    return await data.analytics(request.app.state.db, days)


@router.get("/status")
async def diagnostics(request: Request, user: admin.Admin):
    state = request.app.state
    schema = await data.rows(state.db, "SELECT version_num FROM alembic_version ORDER BY version_num")
    return {
        "release": resolve_setting(os.environ, "RELEASE", "local"),
        "schema": [entry["version_num"] for entry in schema],
        "trace_retention_days": state.settings.trace_retention_days,
        "routing_revision": (await admin.get_routing_revision(request, None))["id"],
        "tool_loop_enabled": state.settings.tools_enabled,
        "configured_tool_count": len(state.configured_tools),
        "tool_registration_errors": len(state.tool_errors),
        # Which model routing asks, and how it has done for a day: a dedicated routing model
        # (BIFLOK_ROUTING_URL) or the primary, which then queues behind conversations.
        "routing_model": {
            "backend": "routing" if state.settings.routing is not None else "primary",
            "model": state.settings.routing_backend().model,
            **await telemetry.routing_model_latency(state.db),
        },
        "channels": await notify.public_channels(state.db),
    }


class RouteCase(BaseModel):
    turn: RoutingInput
    expert: Annotated[str, Field(max_length=64)] | None
    lane: Literal["silent", "tier0", "tier1", "tier2"] | None = None


class RouteBatch(BaseModel):
    cases: Annotated[list[RouteCase], Field(min_length=1, max_length=30)]
    draft: RoutingConfig | None = None


@router.post("/evaluate/routes")
async def evaluate_routes(body: RouteBatch, request: Request, user: admin.Admin):
    current = request.app.state.router.catalog
    saved = await admin.get_routing_revision(request, None)
    baseline = Router(current.with_config(RoutingConfig.model_validate(saved["definition"])))
    candidate = Router(current.with_config(body.draft)) if body.draft is not None else baseline
    results = []
    for index, case in enumerate(body.cases, 1):
        started = perf_counter()
        original = await baseline.route(case.turn)
        proposed = original if candidate is baseline else await candidate.route(case.turn)
        passed = proposed.expert == case.expert and (case.lane is None or case.lane == proposed.lane)
        baseline_passed = original.expert == case.expert and (case.lane is None or case.lane == original.lane)
        results.append({
            "case": index, "expert": proposed.expert, "lane": proposed.lane, "passed": passed,
            "baseline_passed": baseline_passed, "latency_ms": round((perf_counter() - started) * 1000, 3),
        })
    return {
        "revision": saved["id"], "cases": results, "passed": sum(row["passed"] for row in results),
        "regressions": sum(row["baseline_passed"] and not row["passed"] for row in results),
    }


class PolicyBatch(BaseModel):
    cases: Annotated[list[ReplayRequest], Field(min_length=1, max_length=30)]


@router.post("/evaluate/policy")
async def evaluate_policy(body: PolicyBatch, user: admin.Admin):
    results = []
    outcomes: Counter[str] = Counter()
    for index, case in enumerate(body.cases, 1):
        result = await replay(case)
        states = [decision.status for decision in result.decisions]
        outcomes.update(states)
        results.append({"case": index, "tool": result.proposed_tool, "outcomes": states, "writes": result.provider_writes})
    return {"cases": results, "outcomes": outcomes, "writes": sum(item["writes"] for item in results)}


@router.get("/overview")
async def overview_page(
    request: Request, user: admin.Admin, fresh: Annotated[bool, Query()] = False,
):
    """The deployment's half of the Home page: every probe, the day's counts and the household.

    The blocks are read concurrently and each is guarded, so a source that is down empties
    its card rather than failing the page. ``?fresh=1`` measures the probes again instead
    of trusting the half minute they are cached for.
    """
    return await overview.operations(request, fresh=fresh)
