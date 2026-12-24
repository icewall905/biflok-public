"""Take state changes from the Home Assistant integration and keep them.

The integration opens ``/v1/bridge/events`` and sends numbered batches. A batch is acknowledged
only once it is stored, and a batch sent twice is stored once, so the integration can repeat
anything it is unsure about. ``states`` in a batch is what the chosen entities are right now,
sent after a connection: it brings ``house_state`` up to date and never counts as an event.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from hmac import compare_digest
import logging
from typing import Annotated, Literal

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from ..bridge import EntityID
from . import settings as house_settings

LOGGER = logging.getLogger("biflok.house.events")
MAX_BATCH = 100
MAX_ENTITIES = 256
MAX_BYTES = 262_144
MAX_CONNECTIONS = 8
IDLE_SECONDS = 45
# What a database that is restarting raises: asyncpg leaves a refused or slow connection as it is.
UNREACHABLE = (SQLAlchemyError, OSError)
UNSEEN = frozenset({"unavailable", "unknown"})
State = Annotated[str, Field(max_length=255)]
AreaID = Annotated[str | None, Field(default=None, max_length=128)]

router = APIRouter()
_open = 0


class HouseEvent(BaseModel):
    model_config = ConfigDict(extra="ignore")

    entity_id: EntityID
    old: State
    new: State
    at: AwareDatetime
    cause: Literal["user", "automation", "device"]
    area_id: AreaID


class CurrentState(BaseModel):
    model_config = ConfigDict(extra="ignore")

    state: State
    since: AwareDatetime
    area_id: AreaID


class Batch(BaseModel):
    model_config = ConfigDict(extra="ignore")

    type: Literal["events"]
    bridge_id: str = Field(pattern=r"^[a-zA-Z0-9_-]+$", max_length=80)
    session: str = Field(pattern=r"^[a-f0-9]{32}$")
    seq: int = Field(ge=1, le=2**62)
    dropped: int = Field(default=0, ge=0, le=2_000_000_000)
    events: list[HouseEvent] = Field(default_factory=list, max_length=MAX_BATCH)
    states: dict[EntityID, CurrentState] = Field(default_factory=dict, max_length=MAX_ENTITIES)


# ``since`` moves only when the last *known* state changes: a sensor that drops off the network
# and comes back with the same reading has been in that state the whole time. Batches arrive in
# order, so the last one written is the newest whatever the two clocks say.
UPSERT_STATE = text("""
    INSERT INTO house_state (entity_id, state, known_state, since, at, area_id)
    VALUES (:entity, :state, :known, :since, :at, :area)
    ON CONFLICT (entity_id) DO UPDATE SET
        state = EXCLUDED.state,
        known_state = COALESCE(EXCLUDED.known_state, house_state.known_state),
        since = CASE WHEN EXCLUDED.known_state IS NULL
                       OR EXCLUDED.known_state = house_state.known_state
                     THEN house_state.since ELSE EXCLUDED.since END,
        at = EXCLUDED.at, area_id = EXCLUDED.area_id
""")


async def store(engine, batch: Batch, *, now: datetime | None = None) -> int:
    """Keep one batch; returns how many of its events were new."""
    moment = now or datetime.now(timezone.utc)
    added = 0
    async with engine.begin() as connection:
        # One batch at a time, so a resent batch waits for the first copy instead of racing it.
        await connection.execute(text("SELECT pg_advisory_xact_lock(hashtext('house_events'))"))
        first = await connection.scalar(text("""
            INSERT INTO house_batches (bridge_id, session, seq, at) VALUES (:bridge, :session, :seq, :at)
            ON CONFLICT (bridge_id) DO UPDATE SET session = EXCLUDED.session, seq = EXCLUDED.seq, at = EXCLUDED.at
            WHERE house_batches.session <> EXCLUDED.session OR house_batches.seq < EXCLUDED.seq
            RETURNING true
        """), {"bridge": batch.bridge_id, "session": batch.session, "seq": batch.seq, "at": moment})
        if not first:
            return 0
        if batch.dropped:
            await connection.execute(text(
                "INSERT INTO house_gaps (bridge_id, dropped, at) VALUES (:bridge, :dropped, :at)"
            ), {"bridge": batch.bridge_id, "dropped": batch.dropped, "at": moment})
        for index, event in enumerate(batch.events):
            # A Home Assistant clock that runs ahead must not hold back every later state.
            at = min(event.at, moment)
            if event.old == event.new:
                continue
            await connection.execute(text("""
                INSERT INTO house_events
                    (bridge_id, session, seq, idx, entity_id, old_state, new_state, at, cause, area_id)
                VALUES (:bridge, :session, :seq, :idx, :entity, :old, :new, :at, :cause, :area)
            """), {"bridge": batch.bridge_id, "session": batch.session, "seq": batch.seq, "idx": index,
                   "entity": event.entity_id, "old": event.old, "new": event.new, "at": at,
                   "cause": event.cause, "area": event.area_id})
            added += 1
            await connection.execute(UPSERT_STATE, {
                "entity": event.entity_id, "state": event.new, "since": at, "at": at, "area": event.area_id,
                "known": None if event.new in UNSEEN else event.new,
            })
        for entity, current in batch.states.items():
            await connection.execute(UPSERT_STATE, {
                "entity": entity, "state": current.state, "since": min(current.since, moment), "at": moment,
                "area": current.area_id, "known": None if current.state in UNSEEN else current.state,
            })
    return added


async def offered(engine) -> bool:
    """Whether this server takes house events now; ``GET /v1/bridge/events`` tells the integration.

    A database that does not answer raises: "no" makes the integration forget what it holds.
    """
    try:
        return (await house_settings.get(engine)).enabled
    except ValidationError:
        return False


@router.websocket("/v1/bridge/events")
async def receive_events(socket: WebSocket) -> None:
    global _open
    state = socket.app.state
    expected = state.settings.api_key.get_secret_value().encode()
    scheme, _, key = socket.headers.get("authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not compare_digest(key.encode(), expected):
        await socket.close(code=1008)
        return
    try:
        wanted = _open < MAX_CONNECTIONS and await offered(state.db)
    except UNREACHABLE:
        wanted = False  # Closing is safe: the integration asks again before it forgets anything.
    if not wanted:
        await socket.close(code=1013)
        return
    _open += 1
    try:
        await socket.accept()
        while True:
            try:
                async with asyncio.timeout(IDLE_SECONDS):
                    raw = await socket.receive_text()
            except TimeoutError:
                await socket.close(code=1001)
                return
            if len(raw.encode()) > MAX_BYTES:
                await socket.close(code=1009)
                return
            batch = Batch.model_validate_json(raw)
            # Turned off while connected: nothing more is kept, and the integration goes quiet.
            if not await offered(state.db):
                await socket.close(code=1013)
                return
            await store(state.db, batch)
            await socket.send_json({"type": "ack", "seq": batch.seq})
    except WebSocketDisconnect:
        pass
    except (ValidationError, KeyError):
        await socket.close(code=1008)
    except UNREACHABLE:
        LOGGER.warning("House events could not be stored; the integration will send them again")
        await socket.close(code=1011)
    finally:
        _open -= 1


async def prune(engine, *, now: datetime | None = None) -> int:
    """Delete what is older than the saved retention; returns the number of events removed."""
    days = (await house_settings.get(engine)).retention_days
    moment = now or datetime.now(timezone.utc)
    async with engine.begin() as connection:
        values = {"old": moment - timedelta(days=days)}
        gone = await connection.execute(text(
            "DELETE FROM house_events WHERE at < :old"), values)
        await connection.execute(text(
            "DELETE FROM house_gaps WHERE at < :old"), values)
        await connection.execute(text(
            "DELETE FROM house_messages WHERE fired_at < :old"), values)
    return gone.rowcount


async def erase(engine, entity_id: str | None = None) -> int:
    """Forget the whole house history, or one entity's, including what was concluded from it."""
    async with engine.begin() as connection:
        await connection.execute(text("SELECT pg_advisory_xact_lock(hashtext('house_events'))"))
        only = "" if entity_id is None else " WHERE entity_id = :entity"
        values = {} if entity_id is None else {"entity": entity_id}
        gone = await connection.execute(text(f"DELETE FROM house_events{only}"), values)
        await connection.execute(text(f"DELETE FROM house_state{only}"), values)
        await connection.execute(text(f"DELETE FROM house_messages{only}"), values)
        # An answer of "never" is a wish, not history, but it still names the entity.
        await connection.execute(text("DELETE FROM house_patterns" + (
            "" if entity_id is None else
            " WHERE detail->>'entity' = :entity OR detail->>'then_entity' = :entity")), values)
        if entity_id is None:
            await connection.execute(text("DELETE FROM house_gaps"))
            await connection.execute(text("UPDATE house_trigger_state SET armed_at = NULL, due_at = NULL"))
        else:
            await connection.execute(text("""
                UPDATE house_trigger_state t SET armed_at = NULL, due_at = NULL FROM automations a
                WHERE a.id = t.automation_id AND a.trigger->>'entity_id' = :entity
            """), values)
    return gone.rowcount
