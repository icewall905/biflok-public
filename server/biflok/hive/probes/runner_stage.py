"""Run the model-free probe stage of an automation and persist its observations."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import json
from typing import Any
from urllib.parse import urlparse

import httpx
from pydantic import ValidationError
from sqlalchemy import text

from . import KINDS
from .base import Change, Observation, ProbeContext, ProbeKind
from .rate import ProbeDeferred, check
from .. import events as hive_events
from ..schema import ProbeSpec

MAX_VALUE_BYTES = 32 * 1024
PROBE_OUTCOMES = frozenset({"unchanged", "changed", "baseline", "failed", "deferred"})
PROBE_FAILED_SUMMARY = "The probe could not check anything."


@dataclass
class ProbeResult:
    """What one probe stage decided, for the runner to record and act on."""

    outcome: str
    kind: str
    display: str = ""
    change: Change | None = None
    reason: str | None = None
    value: dict[str, Any] = field(default_factory=dict)
    previous: dict[str, Any] | None = None
    observed_at: datetime | None = None
    truncated: bool = False

    @property
    def summary(self) -> str:
        if self.change is not None and self.change.summary:
            return self.change.summary
        if self.outcome == "baseline":
            return f"First look: {self.display}"
        if self.outcome == "unchanged":
            return f"No change: {self.display}"
        return self.reason or self.display or self.outcome


def canonical_json(value: Any) -> str:
    """The canonical JSON used for probe values and their hash."""
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str,
    )


def bound_value(value: Mapping[str, Any]) -> tuple[dict[str, Any], bool]:
    """Keep a probe value within 32 KB of JSON, flagging a truncated preview."""
    data = dict(value)
    encoded = canonical_json(data)
    raw = encoded.encode("utf-8")
    if len(raw) <= MAX_VALUE_BYTES:
        return data, False
    limit = MAX_VALUE_BYTES - 256
    preview = raw[:max(0, limit)].decode("utf-8", "ignore")
    return {"truncated": True, "bytes": len(raw), "preview": preview}, True


def value_hash(value: Mapping[str, Any]) -> str:
    return hashlib.sha256(canonical_json(dict(value)).encode("utf-8")).hexdigest()


def _attr(value: Any, name: str, default: Any = None) -> Any:
    if isinstance(value, Mapping):
        return value.get(name, default)
    return getattr(value, name, default)


def _mapping(value: Any) -> dict[str, Any]:
    if isinstance(value, Mapping):
        return dict(value)
    if hasattr(value, "model_dump"):
        return dict(value.model_dump(mode="python"))
    return {}


def _host_for(raw: Mapping[str, Any], automation: Any) -> str:
    for key in ("host", "site", "target"):
        value = raw.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    url = raw.get("url")
    if isinstance(url, str) and url.strip():
        netloc = urlparse(url.strip()).netloc
        if netloc:
            return netloc.lower()
    return str(_attr(automation, "person_key", "") or "default")


async def _load_state(engine, automation_id: int) -> dict[str, Any] | None:
    if engine is None:
        return None
    async with engine.connect() as connection:
        row = (await connection.execute(text("""
            SELECT observed_at, value_hash, value, failures
            FROM probe_state WHERE automation_id = :id
        """), {"id": automation_id})).mappings().first()
    if row is None:
        return None
    value = row["value"]
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            value = {}
    return {
        "observed_at": row["observed_at"],
        "value_hash": row["value_hash"],
        "value": value if isinstance(value, dict) else {},
        "failures": int(row["failures"] or 0),
    }


async def _store_state(
    engine, automation_id: int, observed_at: datetime, value: dict[str, Any],
) -> None:
    if engine is None:
        return
    encoded = json.dumps(value, ensure_ascii=False, default=str)
    async with engine.begin() as connection:
        await connection.execute(text("""
            INSERT INTO probe_state (automation_id, observed_at, value_hash, value, failures)
            VALUES (:id, :observed_at, :hash, CAST(:value AS jsonb), 0)
            ON CONFLICT (automation_id) DO UPDATE SET
                observed_at = EXCLUDED.observed_at,
                value_hash = EXCLUDED.value_hash,
                value = EXCLUDED.value,
                failures = 0
        """), {
            "id": automation_id, "observed_at": observed_at,
            "hash": value_hash(value), "value": encoded,
        })


async def _touch_unchanged(engine, automation_id: int, observed_at: datetime) -> None:
    if engine is None:
        return
    async with engine.begin() as connection:
        await connection.execute(text("""
            UPDATE probe_state SET observed_at = :observed_at, failures = 0
            WHERE automation_id = :id
        """), {"id": automation_id, "observed_at": observed_at})


async def _bump_failures(engine, automation_id: int) -> None:
    if engine is None:
        return
    async with engine.begin() as connection:
        await connection.execute(text("""
            UPDATE probe_state SET failures = failures + 1 WHERE automation_id = :id
        """), {"id": automation_id})


async def _fetch(
    kind: ProbeKind, spec: ProbeSpec, state: Any, ctx: ProbeContext,
) -> Observation:
    client = getattr(state, "client", None)
    owned: httpx.AsyncClient | None = None
    if client is None:
        client = httpx.AsyncClient(timeout=10.0)
        owned = client
    try:
        return await kind.fetch(spec, client, ctx)
    finally:
        if owned is not None:
            await owned.aclose()


async def _run_probe(state, automation) -> ProbeResult:
    """Fetch one observation, compare it with the stored one and persist the result.

    The returned outcome is one of ``baseline``, ``unchanged``, ``changed``, ``failed`` or
    ``deferred``. Storage is updated here for every outcome that has a new observation;
    failed fetches bump the stored failure count when a previous observation exists.
    """
    raw = _mapping(_attr(automation, "probe"))
    raw_kind = str(raw.get("kind") or "")
    try:
        spec = ProbeSpec.model_validate(raw)
    except ValidationError as error:
        return ProbeResult(outcome="failed", kind=raw_kind, reason=f"Invalid probe: {error}")

    kind = KINDS.get(spec.kind)
    if kind is None:
        return ProbeResult(
            outcome="failed", kind=spec.kind,
            reason=f"Unknown probe kind {spec.kind!r}.",
        )
    engine = getattr(state, "db", None)
    automation_id = int(_attr(automation, "id"))
    host = _host_for(raw, automation)
    try:
        check(kind.rate, spec.kind, host)
    except ProbeDeferred as error:
        return ProbeResult(outcome="deferred", kind=spec.kind, reason=error.reason)

    now = datetime.now(timezone.utc)
    ctx = ProbeContext(
        state=state, automation=automation,
        person_key=str(_attr(automation, "person_key") or "") or None,
        engine=engine, settings=getattr(state, "settings", None),
        secret_box=getattr(state, "secret_box", None), now=now,
    )
    try:
        observation = await _fetch(kind, spec, state, ctx)
        if not isinstance(observation, Observation) or not isinstance(observation.value, dict):
            raise ValueError("probe fetch did not return an Observation with a dict value")
        display = " ".join(str(observation.display or "").split())[:500]
        bounded, truncated = bound_value(observation.value)
    except ProbeDeferred as error:
        return ProbeResult(outcome="deferred", kind=spec.kind, reason=error.reason)
    except Exception as error:
        await _bump_failures(engine, automation_id)
        return ProbeResult(
            outcome="failed", kind=spec.kind,
            reason=f"Probe {spec.kind!r} failed: {type(error).__name__}: {error}",
        )

    previous = await _load_state(engine, automation_id)
    if previous is None:
        await _store_state(engine, automation_id, now, bounded)
        return ProbeResult(
            outcome="baseline", kind=spec.kind, display=display, value=bounded,
            observed_at=now, truncated=truncated,
        )

    try:
        change = kind.compare(previous["value"], bounded, spec)
        if change is not None and not isinstance(change, Change):
            raise ValueError("probe compare did not return a Change")
    except ProbeDeferred as error:
        return ProbeResult(outcome="deferred", kind=spec.kind, reason=error.reason)
    except Exception as error:
        await _bump_failures(engine, automation_id)
        return ProbeResult(
            outcome="failed", kind=spec.kind,
            reason=f"Probe {spec.kind!r} compare failed: {type(error).__name__}: {error}",
        )

    hint = str(_attr(automation, "match_hint") or "").strip().casefold()
    if change is not None and hint:
        haystack = " ".join((
            str(change.summary or ""),
            canonical_json(change.after),
        )).casefold()
        if hint not in haystack:
            # A match hint narrows a probe to the change the automation asked about:
            # record the new observation but keep the run quiet until it matches.
            await _store_state(engine, automation_id, now, bounded)
            return ProbeResult(
                outcome="unchanged", kind=spec.kind, display=display, value=bounded,
                previous=previous["value"], observed_at=now, truncated=truncated,
            )

    if change is None:
        await _touch_unchanged(engine, automation_id, now)
        return ProbeResult(
            outcome="unchanged", kind=spec.kind, display=display, value=bounded,
            previous=previous["value"], observed_at=now, truncated=truncated,
        )

    await _store_state(engine, automation_id, now, bounded)
    return ProbeResult(
        outcome="changed", kind=spec.kind, display=display, change=change, value=bounded,
        previous=previous["value"], observed_at=now, truncated=truncated,
    )


def _clip(value: Any, limit: int = 500) -> str:
    text_value = " ".join(str(value or "").split())
    return text_value if len(text_value) <= limit else text_value[: max(0, limit - 1)] + "…"


async def run_probe(state, automation) -> ProbeResult:
    """Run the probe stage and publish ``probe.checked`` after its storage commits."""
    result = await _run_probe(state, automation)
    engine = getattr(state, "db", None)
    raw_id = _attr(automation, "id")
    automation_id = int(raw_id) if raw_id is not None else None
    person_key = str(_attr(automation, "person_key") or "") or None
    await hive_events.publish(engine, "probe.checked", {
        "automation_id": automation_id,
        "kind": result.kind,
        "outcome": result.outcome,
        "summary": _clip(result.summary),
        "display": _clip(result.display, 300),
    }, person_key=person_key)
    return result
