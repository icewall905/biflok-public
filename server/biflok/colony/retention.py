"""Owner-scoped retention and export for colony missions (SOL-14).

Two operations, both over a connection the caller owns. :func:`prune_expired_missions` deletes
one bounded batch of missions whose own stored expiry has passed, from the trace maintenance
cycle the server already runs: the mission takes its colony children with it through the
tables' cascades, and nothing else moves. :func:`export_missions` builds the one projection a
person is given of their own missions: identifiers, state and when things happened, plus the
kind of the public evidence an observation cites.

Neither function opens an engine, starts a session or commits, so a prune is part of the
transaction that calls it and an export reads one snapshot. The export is a closed list of
fields rather than a row: goals, result summaries, action arguments, scope, request hashes,
leases, endpoint labels and raw evidence never leave the household, and a finding's reference —
which may quote a private query or name an internal row — is dropped, while a provenance kind
that is not public becomes ``null`` instead of a label a reader could learn from.
"""

from __future__ import annotations

import json
from typing import Any, Final
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from .schema import MISSION_TERMINAL

# One maintenance pass deletes at most this many missions, so a backlog drains over the passes
# that follow instead of holding one long lock on the household's missions.
BATCH: Final[int] = 500
# The two evidence sources SOL-14 lets a household see named; any other kind is not exported.
PUBLIC_PROVENANCE: Final[frozenset[str]] = frozenset({"public_search", "public_fetch"})
# The projection, in order: what a mission is and when it moved, plus what it planned and saw.
MISSION_FIELDS: Final[tuple[str, ...]] = (
    "id", "mode", "status", "created_at", "updated_at", "finished_at", "deadline_at", "expires_at",
)
ASSIGNMENT_FIELDS: Final[tuple[str, ...]] = (
    "id", "role", "capability", "status", "created_at", "updated_at", "finished_at",
)
FINDING_FIELDS: Final[tuple[str, ...]] = ("id", "assignment_id", "created_at")

# Expired and finished, earliest expiry first. `expires_at <= now()` is the database's clock
# rather than the caller's, so a server whose clock runs ahead cannot widen the window, and
# `FOR UPDATE SKIP LOCKED` keeps a concurrent pass off the rows this one is taking. The delete
# sees the batch it locked: the rows are the same ones, by primary key.
_PRUNE: Final[str] = """
    WITH expired AS (
        SELECT id FROM colony_missions
        WHERE expires_at <= now() AND status = ANY(CAST(:terminal AS text[]))
        ORDER BY expires_at, id
        LIMIT :batch
        FOR UPDATE SKIP LOCKED
    ), removed AS (
        DELETE FROM colony_missions WHERE id IN (SELECT id FROM expired)
        RETURNING id
    )
    SELECT count(*) FROM removed
"""

# One household's missions in the order they were admitted; the owner filter is in SQL before
# a row is read, so another household's mission is not in this answer even given its id.
_MISSIONS: Final[str] = """
    SELECT id, mode, status, created_at, updated_at, finished_at, deadline_at, expires_at
    FROM colony_missions WHERE owner_key = :owner_key
    ORDER BY created_at, id
"""

# The plan and the observations are read through the mission they belong to, so the owner and
# the mission are both part of the filter. `mission_id` comes back for grouping only and is not
# part of either projection.
_ASSIGNMENTS: Final[str] = """
    SELECT a.mission_id, a.id, a.role, a.capability, a.status, a.created_at, a.updated_at,
        a.finished_at
    FROM colony_assignments a
        JOIN colony_missions m ON m.id = a.mission_id
    WHERE m.owner_key = :owner_key
    ORDER BY a.created_at, a.id
"""

_FINDINGS: Final[str] = """
    SELECT f.mission_id, f.id, f.assignment_id, f.created_at, f.provenance
    FROM colony_findings f
        JOIN colony_missions m ON m.id = f.mission_id
    WHERE m.owner_key = :owner_key
    ORDER BY f.created_at, f.id
"""


def _object(value: Any) -> dict[str, Any]:
    """A `jsonb` value as the object it holds.

    `jsonb` has no fixed row shape, so a driver may hand the column back either as the object
    it is or as its text; this reads both forms as the object.
    """
    if isinstance(value, (str, bytes, bytearray)):
        value = json.loads(value)
    return value if isinstance(value, dict) else {}


def _provenance(value: Any) -> dict[str, str] | None:
    """The one label a household may read, or nothing for a kind that is not public.

    A finding's `reference` is never part of the projection: it may quote the query that found
    the result or name an internal row. A kind from any other source is likewise withheld, and
    the field is `null` rather than a shortened or guessed label.
    """
    kind = _object(value).get("kind")
    return {"kind": kind} if isinstance(kind, str) and kind in PUBLIC_PROVENANCE else None


def _project(row: Any, fields: tuple[str, ...]) -> dict[str, Any]:
    """The named fields of one row, and no others."""
    return {field: row[field] for field in fields}


async def prune_expired_missions(connection: AsyncConnection) -> int:
    """Delete one batch of expired, finished missions and return how many went.

    Expiry is the mission's own stored clock, set at creation (SOL-10), not the trace retention
    window and not a timestamp from the caller. Only `MISSION_TERMINAL` states are eligible, so a
    mission that is still queued or running is left alone: an overdue active mission is the
    lifecycle's to finish (SOL-17 terminalizes it), and this pass must not erase work somebody
    may still be reading. The batch is the earliest `(expires_at, id)` and holds at most
    `BATCH` missions, so repeated passes drain a backlog in one order.

    The tables' cascades remove the mission's own assignments, dependencies, attempts, findings,
    events, proposals and budget. Traces, jobs, watch runs, the action ledger and every other
    household row keep their existing lifecycles and are not touched here.
    """
    removed = await connection.scalar(text(_PRUNE), {
        "terminal": sorted(MISSION_TERMINAL),
        "batch": BATCH,
    })
    return int(removed or 0)


async def export_missions(connection: AsyncConnection, *, owner_key: str) -> list[dict]:
    """One person's missions as the closed projection SOL-14 approves.

    Every query is filtered by owner in SQL, and the children are read through the mission they
    belong to. Missions come back in admission order `(created_at, id)`; assignments and findings
    follow their own `(created_at, id)`, so the same household twice exports the same document.

    A mission carries its id, mode, status and timestamps plus its `assignments` and `findings`.
    An assignment carries its id, role, capability, status and timestamps. A finding carries its
    id, assignment and creation time, and a `provenance` that is `{kind}` for a public search or
    fetch and `null` for every other kind. Goal text, result summaries, action arguments, scope,
    request hashes, lease data, endpoint labels and raw evidence are not part of the projection,
    and a finding's reference is omitted.
    """
    missions = list((await connection.execute(text(_MISSIONS), {"owner_key": owner_key})).mappings())
    assignments = list(
        (await connection.execute(text(_ASSIGNMENTS), {"owner_key": owner_key})).mappings())
    findings = list((await connection.execute(text(_FINDINGS), {"owner_key": owner_key})).mappings())

    plans: dict[UUID, list[dict]] = {}
    for row in assignments:
        plans.setdefault(row["mission_id"], []).append(_project(row, ASSIGNMENT_FIELDS))

    observations: dict[UUID, list[dict]] = {}
    for row in findings:
        finding = _project(row, FINDING_FIELDS)
        finding["provenance"] = _provenance(row["provenance"])
        observations.setdefault(row["mission_id"], []).append(finding)

    exported: list[dict] = []
    for mission in missions:
        item = _project(mission, MISSION_FIELDS)
        item["assignments"] = plans.get(mission["id"], [])
        item["findings"] = observations.get(mission["id"], [])
        exported.append(item)
    return exported
