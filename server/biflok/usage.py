"""Usage telemetry: who called which model with how many tokens, and endpoint traffic.

Model calls are buffered in memory and written in batches, so a voice turn never waits on
a database write for its own bookkeeping. HTTP requests are counted per hour, method,
route template and status. Both feed the Performance page.
"""

from __future__ import annotations

import asyncio
import logging
from collections import deque
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Iterator
from urllib.parse import urlsplit

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine

LOGGER = logging.getLogger(__name__)

PRICES_KEY = "usage_prices"
FLUSH_SECONDS = 15.0
MAX_BUFFER = 5000


@dataclass(frozen=True)
class Scope:
    kind: str
    agent: str = ""
    detail: str = ""
    run_id: int | None = None


_scope: ContextVar[Scope | None] = ContextVar("biflok_usage_scope", default=None)


@contextmanager
def scope(kind: str, agent: str = "", detail: str = "", run_id: int | None = None,
          *, override: bool = True) -> Iterator[None]:
    """Attribute the model calls made inside this block. ``override=False`` keeps an outer scope."""
    if not override and _scope.get() is not None:
        yield
        return
    token = _scope.set(Scope(kind, agent[:120], detail[:200], run_id))
    try:
        yield
    finally:
        _scope.reset(token)


def push(kind: str, agent: str = "", detail: str = "", run_id: int | None = None):
    """Set a scope and return the token for :func:`pop`, for code with its own try/finally."""
    return _scope.set(Scope(kind, agent[:120], detail[:200], run_id))


def pop(token) -> None:
    _scope.reset(token)


def enter(kind: str, agent: str = "", detail: str = "") -> None:
    """Attribute the rest of this task's calls, unless something already claimed them."""
    if _scope.get() is None:
        _scope.set(Scope(kind, agent[:120], detail[:200]))


_calls: deque[dict[str, Any]] = deque(maxlen=MAX_BUFFER)
# Tokens per automation run, held until the run is saved: [prompt, completion].
_run_tokens: dict[int, list[int]] = {}
_requests: dict[tuple[datetime, str, str, int], list[int]] = {}


def estimate_tokens(value: Any) -> int:
    """About four characters a token: good enough for a stream that reports no usage."""
    if value is None:
        return 0
    if isinstance(value, str):
        size = len(value)
    elif isinstance(value, list):
        return sum(estimate_tokens(item) for item in value)
    elif isinstance(value, dict):
        return sum(estimate_tokens(item) for item in value.values())
    else:
        size = len(str(value))
    return (size + 3) // 4


def record_call(backend: Any, mode: str, *, prompt_tokens: int | None, completion_tokens: int | None,
                estimated: bool, ms: float, ok: bool, error: str | None = None) -> None:
    current = _scope.get() or Scope("system")
    try:
        host = urlsplit(str(backend.url)).hostname or ""
        model = str(backend.model)
    except AttributeError:
        host, model = "", ""
    _calls.append({
        "at": datetime.now(timezone.utc), "agent_kind": current.kind, "agent": current.agent,
        "detail": current.detail, "run_id": current.run_id, "endpoint": host, "model": model[:200],
        "mode": mode, "prompt_tokens": max(0, int(prompt_tokens or 0)),
        "completion_tokens": max(0, int(completion_tokens or 0)), "estimated": estimated,
        "ms": max(0, int(ms)), "ok": ok, "error": (error or None) and error[:120],
    })
    if current.run_id is not None and (current.run_id in _run_tokens or len(_run_tokens) < MAX_BUFFER):
        spent = _run_tokens.setdefault(current.run_id, [0, 0])
        spent[0] += max(0, int(prompt_tokens or 0))
        spent[1] += max(0, int(completion_tokens or 0))


def take_run_tokens(run_id: int | None) -> tuple[int, int]:
    """The prompt and completion tokens one automation run used; asking forgets them."""
    spent = _run_tokens.pop(run_id, None) if run_id is not None else None
    return (spent[0], spent[1]) if spent else (0, 0)


def count_request(method: str, route: str, status: int, ms: float) -> None:
    hour = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
    key = (hour, method[:10], route[:200], int(status))
    entry = _requests.get(key)
    if entry is None:
        if len(_requests) >= MAX_BUFFER:
            return
        entry = _requests[key] = [0, 0, 0]
    entry[0] += 1
    entry[1] += int(ms)
    entry[2] = max(entry[2], int(ms))


async def flush(engine: AsyncEngine) -> None:
    calls = [_calls.popleft() for _ in range(len(_calls))]
    requests = list(_requests.items())
    _requests.clear()
    if not calls and not requests:
        return
    try:
        async with engine.begin() as connection:
            if calls:
                await connection.execute(text("""
                    INSERT INTO llm_calls (at, agent_kind, agent, detail, run_id, endpoint, model, mode,
                        prompt_tokens, completion_tokens, estimated, ms, ok, error)
                    VALUES (:at, :agent_kind, :agent, :detail, :run_id, :endpoint, :model, :mode,
                        :prompt_tokens, :completion_tokens, :estimated, :ms, :ok, :error)
                """), calls)
            if requests:
                await connection.execute(text("""
                    INSERT INTO api_calls (hour, method, route, status, calls, total_ms, max_ms)
                    VALUES (:hour, :method, :route, :status, :calls, :total_ms, :max_ms)
                    ON CONFLICT (hour, method, route, status) DO UPDATE SET
                        calls = api_calls.calls + EXCLUDED.calls,
                        total_ms = api_calls.total_ms + EXCLUDED.total_ms,
                        max_ms = GREATEST(api_calls.max_ms, EXCLUDED.max_ms)
                """), [{"hour": hour, "method": method, "route": route, "status": status,
                        "calls": calls_, "total_ms": total, "max_ms": peak}
                       for (hour, method, route, status), (calls_, total, peak) in requests])
    except SQLAlchemyError:
        LOGGER.warning("Biflok could not save usage telemetry", exc_info=True)


async def flush_periodically(engine: AsyncEngine) -> None:
    try:
        while True:
            await asyncio.sleep(FLUSH_SECONDS)
            await flush(engine)
    finally:
        await asyncio.shield(flush(engine))


async def prune(connection, days: int) -> None:
    await connection.execute(text("DELETE FROM llm_calls WHERE at < now() - make_interval(days => :days)"),
                             {"days": days})
    await connection.execute(text("DELETE FROM api_calls WHERE hour < now() - make_interval(days => :days)"),
                             {"days": days})


# ---- Prices -------------------------------------------------------------------------------

async def read_prices(engine: AsyncEngine) -> dict[str, dict[str, float]]:
    async with engine.connect() as connection:
        value = await connection.scalar(text("SELECT value FROM settings WHERE key = :key"), {"key": PRICES_KEY})
    models = (value or {}).get("models", {}) if isinstance(value, dict) else {}
    return {str(model): {"input": float(price.get("input", 0)), "output": float(price.get("output", 0))}
            for model, price in models.items() if isinstance(price, dict)}


async def save_prices(engine: AsyncEngine, author: str, prices: dict[str, dict[str, float]]) -> None:
    import json
    async with engine.begin() as connection:
        await connection.execute(text("""
            INSERT INTO settings (key, value, updated_by) VALUES (:key, CAST(:value AS jsonb), :author)
            ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_by = EXCLUDED.updated_by,
                updated_at = now()
        """), {"key": PRICES_KEY, "value": json.dumps({"models": prices}), "author": author})


def cost(prices: dict[str, dict[str, float]], model: str, prompt: int, completion: int) -> float:
    price = prices.get(model)
    if not price:
        return 0.0
    return (prompt * price["input"] + completion * price["output"]) / 1_000_000


# ---- Report -------------------------------------------------------------------------------

TOKENS = """
    count(*) AS calls, count(*) FILTER (WHERE NOT ok) AS failures,
    COALESCE(sum(prompt_tokens), 0)::bigint AS prompt_tokens,
    COALESCE(sum(completion_tokens), 0)::bigint AS completion_tokens,
    count(*) FILTER (WHERE estimated) AS estimated,
    round(avg(ms)::numeric, 0) AS mean_ms
"""


async def report(engine: AsyncEngine, days: int) -> dict[str, Any]:
    window = {"days": days}
    since = "at >= now() - make_interval(days => :days)"
    prices = await read_prices(engine)
    async with engine.connect() as connection:
        async def rows(sql: str) -> list[dict[str, Any]]:
            return [dict(row) for row in (await connection.execute(text(sql), window)).mappings()]

        by_model = await rows(f"""
            SELECT endpoint, model, {TOKENS} FROM llm_calls WHERE {since}
            GROUP BY endpoint, model ORDER BY calls DESC
        """)
        priced = await rows(f"""
            SELECT agent_kind, agent, model, date_trunc('day', at AT TIME ZONE 'UTC')::date::text AS day,
                   sum(prompt_tokens)::bigint AS p, sum(completion_tokens)::bigint AS c
            FROM llm_calls WHERE {since} GROUP BY 1, 2, 3, 4
        """)
        by_agent = await rows(f"""
            SELECT agent_kind, agent, {TOKENS}, max(at) AS last_at,
                   count(DISTINCT run_id) AS runs
            FROM llm_calls WHERE {since}
            GROUP BY agent_kind, agent ORDER BY sum(prompt_tokens) + sum(completion_tokens) DESC
        """)
        failures = await rows(f"""
            SELECT COALESCE(error, 'unknown') AS error, endpoint, model, mode, agent_kind, agent,
                   count(*) AS calls, round(avg(ms)::numeric, 0) AS mean_ms, max(at) AS last_at
            FROM llm_calls WHERE {since} AND NOT ok
            GROUP BY 1, 2, 3, 4, 5, 6 ORDER BY last_at DESC LIMIT 50
        """)
        by_day = await rows(f"""
            SELECT date_trunc('day', at AT TIME ZONE 'UTC')::date::text AS day, {TOKENS}
            FROM llm_calls WHERE {since} GROUP BY 1 ORDER BY 1
        """)
        bees = await rows("""
            SELECT b.id, b.name, b.role, b.enabled,
                   count(r.id) AS runs,
                   count(r.id) FILTER (WHERE r.outcome IN ('failed', 'budget_exceeded')) AS failures,
                   COALESCE(sum(r.tool_calls), 0)::bigint AS tool_calls,
                   round(avg(r.duration_ms)::numeric, 0) AS mean_ms,
                   max(r.started_at) AS last_run_at,
                   (SELECT outcome FROM automation_runs x WHERE x.bee_id = b.id
                     ORDER BY x.started_at DESC LIMIT 1) AS last_outcome,
                   COALESCE((SELECT sum(l.prompt_tokens + l.completion_tokens) FROM llm_calls l
                     JOIN automation_runs y ON y.id = l.run_id
                     WHERE y.bee_id = b.id AND l.at >= now() - make_interval(days => :days)), 0)::bigint AS tokens
            FROM bees b
            LEFT JOIN automation_runs r ON r.bee_id = b.id
                AND r.started_at >= now() - make_interval(days => :days)
            GROUP BY b.id ORDER BY runs DESC, b.name
        """)
        teams = await rows("""
            SELECT t.name, count(r.id) AS runs,
                   count(r.id) FILTER (WHERE r.status = 'done') AS done,
                   count(r.id) FILTER (WHERE r.status IN ('failed', 'partial')) AS failures,
                   max(r.created_at) AS last_run_at
            FROM teams t LEFT JOIN team_runs r ON r.team_id = t.id
                AND r.created_at >= now() - make_interval(days => :days)
            GROUP BY t.id ORDER BY runs DESC, t.name
        """)
        endpoints = await rows("""
            SELECT method, route, sum(calls)::bigint AS calls,
                   sum(calls) FILTER (WHERE status >= 400 AND status < 500)::bigint AS client_errors,
                   sum(calls) FILTER (WHERE status >= 500)::bigint AS server_errors,
                   round((sum(total_ms)::numeric / NULLIF(sum(calls), 0)), 0) AS mean_ms,
                   max(max_ms) AS max_ms
            FROM api_calls WHERE hour >= now() - make_interval(days => :days)
            GROUP BY method, route ORDER BY calls DESC LIMIT 40
        """)
        api_days = await rows("""
            SELECT date_trunc('day', hour AT TIME ZONE 'UTC')::date::text AS day,
                   sum(calls)::bigint AS calls,
                   COALESCE(sum(calls) FILTER (WHERE status >= 500), 0)::bigint AS server_errors
            FROM api_calls WHERE hour >= now() - make_interval(days => :days) GROUP BY 1 ORDER BY 1
        """)
        tools = await rows("""
            SELECT tool_id, count(*) AS calls,
                   count(*) FILTER (WHERE status = 'uncertain') AS uncertain,
                   count(*) FILTER (WHERE status = 'running') AS running
            FROM tool_actions WHERE created_at >= now() - make_interval(days => :days)
            GROUP BY tool_id ORDER BY calls DESC LIMIT 25
        """)

    agent_cost: dict[tuple[str, str], float] = {}
    day_cost: dict[str, float] = {}
    for row in priced:
        spent = cost(prices, row["model"], row["p"] or 0, row["c"] or 0)
        key = (row["agent_kind"], row["agent"])
        agent_cost[key] = agent_cost.get(key, 0.0) + spent
        day_cost[row["day"]] = day_cost.get(row["day"], 0.0) + spent
    for row in by_agent:
        row["cost"] = round(agent_cost.get((row["agent_kind"], row["agent"]), 0.0), 4)
    for row in by_day:
        row["cost"] = round(day_cost.get(row["day"], 0.0), 4)
    for row in by_model:
        row["cost"] = round(cost(prices, row["model"], row["prompt_tokens"], row["completion_tokens"]), 4)
    api_by_day = {row["day"]: row for row in api_days}
    for row in by_day:
        row["api_calls"] = api_by_day.get(row["day"], {}).get("calls", 0)
    for day, row in api_by_day.items():
        if not any(entry["day"] == day for entry in by_day):
            by_day.append({"day": day, "calls": 0, "failures": 0, "prompt_tokens": 0, "completion_tokens": 0,
                           "estimated": 0, "mean_ms": None, "cost": 0.0, "api_calls": row["calls"]})
    by_day.sort(key=lambda row: row["day"])

    summary = {
        "calls": sum(row["calls"] for row in by_model),
        "failures": sum(row["failures"] for row in by_model),
        "prompt_tokens": sum(row["prompt_tokens"] for row in by_model),
        "completion_tokens": sum(row["completion_tokens"] for row in by_model),
        "estimated": sum(row["estimated"] for row in by_model),
        "cost": round(sum(row["cost"] for row in by_model), 4),
        "api_calls": sum(row["calls"] for row in api_days),
        "api_server_errors": sum(row["server_errors"] for row in api_days),
        "active_bees": sum(1 for row in bees if row["runs"]),
        "bees": len(bees),
        "bee_runs": sum(row["runs"] for row in bees),
        "team_runs": sum(row["runs"] for row in teams),
    }
    return {"summary": summary, "days": by_day, "agents": by_agent, "models": by_model, "bees": bees,
            "teams": teams, "failures": failures, "endpoints": endpoints, "tools": tools, "prices": prices}
