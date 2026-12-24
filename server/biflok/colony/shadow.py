"""One metadata-only mission record per research request, written as a shadow observation.

`observe_research` is the colony's only entry from an existing product surface: an
authenticated console research request has already been queued and verified by
`me_api.submit_research`, which then asks for this record. Nothing here reads the question,
opens a provider, dispatches an assignment or speaks HTTP. The row says that a research
request happened and nothing about what it asked, so it grants no tool scope and can never be
executed: the mode is `shadow`, the scope is empty, every content and link column is null, and
the mission is finished the moment it is written.

Idempotency is the repository's: the request key is the event ID the handler already minted,
so the same event ID can only ever make one mission. The hash is fixed canonical metadata
rather than the question, and an exact retry returns the stored mission and writes nothing.

One transaction, the caller's clock, and no second write: the database time is read first, the
mission and its single budget row are created through `create_mission`, and a newly inserted
mission is marked `succeeded` with `finished_at`/`updated_at` set to that same database time.
No events, findings, attempts, plans, provider requests, tools, jobs or notifications are
written, and the transaction releases its connection before the caller's response returns.
The caller bounds this write; nothing here starts a task, a queue or a retry.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from hashlib import sha256
from typing import Final
from uuid import NAMESPACE_URL, UUID, uuid5

from sqlalchemy import text, update
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from .. import persisted_keys

from .budget import (
    DEFAULT_DEADLINE_SECONDS,
    DEFAULT_MAX_MODEL_CALLS,
    DEFAULT_MAX_OUTPUT_TOKENS,
    DEFAULT_MAX_TOOL_CALLS,
)
from .repository import create_mission
from .schema import (
    BudgetLimits,
    MissionCreate,
    MissionScope,
    colony_missions,
    compact_json,
)

__all__ = ["MAX_RETENTION_DAYS", "OBSERVATION", "REQUEST_HASH", "observe_research"]

# The namespace prefix of a shadow mission's request key: the handler's stable event ID is the
# only input, so two research requests never share a mission and a retry always finds its own.
KEY_PREFIX: Final = persisted_keys.COLONY_SHADOW
# The canonical metadata a shadow mission's request hash covers. It names the observation and
# nothing the household asked, so the hash cannot be used to read a question back out.
OBSERVATION: Final = {"observation": "web_research"}
REQUEST_HASH: Final[bytes] = sha256(compact_json(OBSERVATION)).digest()
# A mission record may outlive its request, but not past the trace retention the deployment
# already keeps, and never longer than a month.
MAX_RETENTION_DAYS: Final = 30
# The one budget a shadow mission reserves against: the defaults `colony/budget.py` states,
# held for a record that spends none of them.
LIMITS: Final = BudgetLimits(
    max_model_calls=DEFAULT_MAX_MODEL_CALLS,
    max_tool_calls=DEFAULT_MAX_TOOL_CALLS,
    max_output_tokens=DEFAULT_MAX_OUTPUT_TOKENS,
)


def _request_key(event_id: str) -> UUID:
    """The request key of one research event, as SOL-13 names it."""
    return uuid5(NAMESPACE_URL, f"{KEY_PREFIX}{event_id}")


def _finished(mission_id: UUID, owner_key: str, at: datetime):
    """The one column change a shadow record makes: it is over the moment it exists.

    Scoped by the owner as well as the id, so the statement can only ever finish the mission
    this observation just created. Status, `finished_at` and `updated_at` move together, which
    is what the record's own lifecycle rule requires of a terminal mission.
    """
    return (
        update(colony_missions)
        .where(colony_missions.c.id == mission_id, colony_missions.c.owner_key == owner_key)
        .values(status="succeeded", finished_at=at, updated_at=at)
    )


async def _create(
    connection: AsyncConnection, *, owner_key: str, event_id: str, now: datetime, retention_days: int,
) -> tuple[UUID, bool]:
    """Create the shadow mission of one event in the caller's transaction, or find it again.

    Returns the mission id and whether this call inserted it. The database time is the only
    clock used, so the deadline and the expiry are the same instants the row is written with.
    """
    mission = MissionCreate(
        initiator_trust="verified",
        scope=MissionScope(),
        persona_id="biflok",
        origin_channel="web",
        mode="shadow",
        deadline_at=now + timedelta(seconds=DEFAULT_DEADLINE_SECONDS),
        expires_at=now + timedelta(days=min(retention_days, MAX_RETENTION_DAYS)),
    )
    record, created = await create_mission(
        connection,
        owner_key=owner_key,
        request_key=_request_key(event_id),
        request_hash=REQUEST_HASH,
        mission=mission,
        limits=LIMITS,
    )
    return record.id, created


async def observe_research(
    engine: AsyncEngine, *, owner_key: str, event_id: str, retention_days: int,
) -> None:
    """Record that one research request happened, or find the record it already made.

    The engine's transaction is opened here and closed before this returns. A newly inserted
    mission is finished in that same transaction; an exact retry changes nothing at all. A
    request key this owner already used with different metadata raises
    :class:`~biflok.colony.repository.MissionRequestConflict`, a `ValueError`, without
    touching the stored mission. The caller decides how long this may take and what a refusal
    or a timeout means for its own response.
    """
    async with engine.begin() as connection:
        now = await connection.scalar(text("SELECT now()"))
        mission_id, created = await _create(
            connection, owner_key=owner_key, event_id=event_id, now=now,
            retention_days=retention_days,
        )
        if created:
            await connection.execute(_finished(mission_id, owner_key, now))
