"""The ``syndex`` probe kind: open homelab items or infrastructure health via the person's hub."""

from __future__ import annotations

import asyncio
from hashlib import sha256
import json
from typing import Any

from mcp.types import TextContent
import httpx

from ....tools import syndex
from ....tools.providers.mcp_client import McpServer, session
from ...schema import ProbeSpec
from ..base import Change, Observation, ProbeContext
from ..rate import RateLimit
from .common import truncated

META_KEYS = frozenset({
    "kind", "generated_at", "observed_at", "note", "text", "ok", "status", "summary", "as_of",
})
PROBLEM_WORDS = ("problem", "failed", "failure", "unhealthy", "down", "pending", "error",
                 "restarting", "exited", "missing", "stale")


async def open_hub(ctx: ProbeContext) -> McpServer:
    engine = ctx.engine or getattr(ctx.state, "db", None)
    box = ctx.secret_box or getattr(ctx.state, "secret_box", None)
    if engine is None or not ctx.person_key:
        raise LookupError(syndex.MISSING)
    return await syndex.hub_for_person(engine, box, ctx.person_key)


async def call_hub(server: McpServer, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    if name not in syndex.READ_TOOLS:
        raise LookupError(f"Syndex read tool {name!r} is not allowed.")
    try:
        async with asyncio.timeout(syndex.TIMEOUT), session(server) as connection:
            result = await connection.call_tool(name, arguments)
    except Exception:
        raise LookupError(syndex.FAILED) from None
    texts = [item.text for item in result.content if isinstance(item, TextContent)]
    if result.isError:
        raise LookupError(texts[0][:300] if texts else syndex.FAILED)
    if result.structuredContent is not None:
        return dict(result.structuredContent)
    return syndex.parsed(texts)


def _flatten_text(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return str(value)
    if isinstance(value, list):
        return " ".join(_flatten_text(item) for item in value)
    if isinstance(value, dict):
        return " ".join(_flatten_text(item) for item in value.values())
    return ""


def _matches_filter(spec: ProbeSpec, *parts: Any) -> bool:
    if not spec.filter:
        return True
    wanted = spec.filter.casefold()
    text = " ".join(_flatten_text(part) for part in parts).casefold()
    return wanted in text


def _item_identifier(section: str, item: dict[str, Any], position: int) -> str:
    for key in ("id", "ticket"):
        value = item.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    tickets = item.get("tickets")
    if isinstance(tickets, list):
        for ticket in tickets:
            if isinstance(ticket, str) and ticket.strip():
                return ticket.strip()
    if isinstance(tickets, str) and tickets.strip():
        return tickets.strip()
    seed = [
        section,
        str(item.get("what") or item.get("title") or item.get("summary") or ""),
        str(item.get("host") or ""),
        str(item.get("service") or ""),
        str(item.get("why") or ""),
        str(position),
    ]
    return "SX-" + sha256(json.dumps(seed, sort_keys=True).encode("utf-8")).hexdigest()[:10]


def open_incidents(brief: dict[str, Any], spec: ProbeSpec) -> list[dict[str, Any]]:
    """Extract open brief items (id, state=section, title, ...) with optional filter."""
    items: list[dict[str, Any]] = []
    for section in syndex.SECTIONS:
        section_data = brief.get(section)
        if not isinstance(section_data, dict):
            continue
        section_items = section_data.get("items")
        if not isinstance(section_items, list):
            continue
        for position, item in enumerate(section_items):
            if not isinstance(item, dict):
                continue
            if not _matches_filter(spec, section, item):
                continue
            identifier = _item_identifier(section, item, position)
            while any(existing["id"] == identifier for existing in items):
                identifier = f"{identifier}#{position}"
            entry: dict[str, Any] = {
                "id": identifier,
                "state": section,
                "title": str(
                    item.get("what") or item.get("title") or item.get("summary")
                    or item.get("name") or identifier
                ),
            }
            for key in ("host", "service", "severity", "tickets"):
                value = item.get(key)
                if value not in (None, "", []):
                    entry[key] = value
            items.append(entry)
    return items


def _ints(value: dict[str, Any]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for key, item in value.items():
        if isinstance(item, int) and not isinstance(item, bool):
            counts[str(key)] = item
    return counts


def _feed_entry(identifier: str, value: Any) -> dict[str, Any]:
    entry: dict[str, Any] = {"id": identifier}
    if isinstance(value, dict):
        counts = _ints(value)
        if counts:
            entry["counts"] = counts
        state = value.get("state") or value.get("status")
        problems = value.get("problems")
        if isinstance(problems, list):
            problem_count = len(problems)
        elif isinstance(problems, dict):
            numeric = [item for item in problems.values() if isinstance(item, int)
                       and not isinstance(item, bool)]
            problem_count = sum(numeric) if numeric else len(problems)
        else:
            problem_count = None
            for key, count in counts.items():
                if any(word in key.casefold() for word in PROBLEM_WORDS):
                    problem_count = max(problem_count or 0, count)
        if state is None:
            state = "problem" if problem_count else "ok"
        entry["state"] = str(state)
        if problem_count is not None and "count" not in entry:
            entry["count"] = problem_count
    elif isinstance(value, list):
        entry["state"] = "problem" if value else "ok"
        entry["count"] = len(value)
    elif isinstance(value, int) and not isinstance(value, bool):
        entry["state"] = "problem" if value > 0 else "ok"
        entry["count"] = value
    else:
        entry["state"] = "ok"
    return entry


def _is_problem(entry: dict[str, Any]) -> bool:
    state = str(entry.get("state") or "").casefold()
    if state in {"ok", "healthy", "up", "good", "asleep"}:
        return int(entry.get("count") or 0) > 0
    return True


def health_items(data: dict[str, Any], spec: ProbeSpec) -> list[dict[str, Any]]:
    """Extract problem feed items (id, state, counts) from an ``infra_health`` answer."""
    entries: list[dict[str, Any]] = []
    feeds = data.get("feeds")
    if isinstance(feeds, list):
        for index, feed in enumerate(feeds):
            if isinstance(feed, dict):
                identifier = str(
                    feed.get("id") or feed.get("name") or feed.get("feed")
                    or feed.get("kind") or f"feed-{index}"
                )
                entry = _feed_entry(identifier, feed)
            else:
                entry = _feed_entry(f"feed-{index}", feed)
            if _is_problem(entry) and _matches_filter(spec, entry, feed):
                entries.append(entry)
    elif isinstance(feeds, dict):
        for identifier, feed in feeds.items():
            entry = _feed_entry(str(identifier), feed)
            if _is_problem(entry) and _matches_filter(spec, entry, feed):
                entries.append(entry)
    else:
        summary = data.get("summary")
        if isinstance(summary, dict):
            return health_items(summary, spec)
        found_structured = False
        for key, value in data.items():
            if key.casefold() in META_KEYS:
                continue
            if isinstance(value, (dict, list, int)) and not isinstance(value, bool):
                found_structured = True
                entry = _feed_entry(str(key), value)
                if _is_problem(entry) and _matches_filter(spec, entry, value):
                    entries.append(entry)
        if not found_structured:
            state = str(data.get("status") or data.get("state") or "ok")
            if state.casefold() not in {"ok", "healthy", "up", "good"}:
                entry = {"id": "health", "state": state}
                if _matches_filter(spec, entry, data):
                    entries.append(entry)
    return entries


def _ids_summary(ids: list[str], limit: int = 5) -> str:
    if not ids:
        return "none"
    shown = ", ".join(ids[:limit])
    if len(ids) > limit:
        shown += f", +{len(ids) - limit} more"
    return shown


def _compare_items(
    before: dict[str, Any] | None,
    after: dict[str, Any],
    noun: str,
) -> Change | None:
    if before == after:
        return None
    if before is None:
        return Change(before=None, after=after, summary=f"Initial observation: {noun}")
    before_items = {
        str(item.get("id")): item
        for item in before.get("items", []) if isinstance(item, dict)
    }
    after_items = {
        str(item.get("id")): item
        for item in after.get("items", []) if isinstance(item, dict)
    }
    before_ids = [str(item) for item in before.get("ids", [])]
    after_ids = [str(item) for item in after.get("ids", [])]
    details: list[str] = []
    for identifier in after_ids:
        old_item = before_items.get(identifier)
        new_item = after_items.get(identifier, {})
        if old_item is None:
            continue
        if old_item.get("state") != new_item.get("state"):
            details.append(
                f"{identifier} {old_item.get('state')} → {new_item.get('state')}"
            )
        elif old_item.get("counts") != new_item.get("counts"):
            details.append(f"{identifier} counts changed")
        elif old_item.get("count") != new_item.get("count"):
            details.append(f"{identifier} count {old_item.get('count')} → {new_item.get('count')}")
    summary = (
        f"{len(before_ids)} {noun} ({_ids_summary(before_ids)}) → "
        f"{len(after_ids)} {noun} ({_ids_summary(after_ids)})"
    )
    if details:
        summary += " (" + "; ".join(details[:4]) + ")"
    return Change(before=dict(before), after=after, summary=summary)


class SyndexKind:
    name = "syndex"
    spec = ProbeSpec
    rate = RateLimit(calls=12, per_seconds=3600, scope="host")

    async def fetch(self, spec: ProbeSpec, http: httpx.AsyncClient, ctx: ProbeContext) -> Observation:
        if spec.query is None:
            raise LookupError("A syndex probe requires a query.")
        server = await open_hub(ctx)
        if spec.query == "incidents":
            data = await call_hub(server, "lab_brief", {})
            items = open_incidents(data, spec)
            value = {"ids": [item["id"] for item in items], "items": items}
            count = len(items)
            display = f"{count} open incident" + ("" if count == 1 else "s")
            if items:
                display += f": {truncated(items[0]['id'], 60)}"
        else:
            data = await call_hub(server, "infra_health", {"kind": "summary"})
            items = health_items(data, spec)
            value = {"ids": [item["id"] for item in items], "items": items}
            problems = [item for item in items if item.get("state") not in {"ok", "healthy", "up"}]
            display = (
                f"{len(problems)} health issue" + ("" if len(problems) == 1 else "s")
                if problems else "health ok"
            )
        return Observation(value=value, display=display)

    def compare(
        self, before: dict[str, Any] | None, after: dict[str, Any], spec: ProbeSpec,
    ) -> Change | None:
        noun = "health issues" if spec.query == "health" else "open incidents"
        return _compare_items(before, after, noun)


KIND = SyndexKind()

__all__ = [
    "KIND",
    "SyndexKind",
    "call_hub",
    "health_items",
    "open_hub",
    "open_incidents",
]
