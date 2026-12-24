"""DB-11: the Desktop app's session rows, for the console and for a coding agent.

03 §3.7 gives the same table two doors, each behind the boundary the rest of Biflok already
uses for that kind of caller:

    GET /admin/api/desktop/sessions    the console's signed-in administrator
    GET /agent/api/desktop/sessions    the read-only agent API's bearer token

Both list `desktop_sessions` — the row a session writes when it opens and closes (03 §3.1) —
newest first, a bounded page at a time: when it started and ended, the client's version and
platform, the four counters, why it ended, which person it acted as and, while the token still
exists, its name. There is nothing else in the table to give away: no frame, no note text and no
typed text ever reaches it (06 §6.5), and this module adds no column of its own.

Neither guard is re-implemented here. `auth.require_admin` is the console's own dependency, so a
route that forgets it cannot drift from the console's boundary, and `agent_api.agent_token` plus
`agent_api.scoped` are the agent API's, so a limited token reads its own person's sessions and
nothing else, exactly as it reads that person's turns.

Wire the module where `desktop/api.py` leaves room for it — one line, no edit to its routes:

    from . import listing as desktop_listing
    router.include_router(desktop_listing.router)

`desktop/api.py` has no prefix, so the two full paths above are this module's own.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from .. import agent_api, auth

router = APIRouter()

#: A page of sessions: a day's use at most, small enough for one response.
LIMIT_DEFAULT = 50
LIMIT_MAX = 200

#: The console's own administrator guard and the agent API's own token guard, imported.
Admin = Annotated[dict, Depends(auth.require_admin)]
Scoped = Annotated[agent_api.Access, Depends(agent_api.agent_token)]

Limit = Annotated[int, Query(ge=1, le=LIMIT_MAX, description="How many sessions, newest first.")]

#: The listing, exactly the columns 03 §3.7 names; `{where}` is a scope, never a value.
SESSIONS = """
    SELECT s.id, s.started_at, s.ended_at, s.client_version, s.platform,
           s.turns, s.actions, s.observations, s.declined, s.end_reason,
           s.person_key, t.name AS token_name
    FROM desktop_sessions s
    LEFT JOIN api_tokens t ON t.id = s.token_id
    {where}
    ORDER BY s.started_at DESC, s.id DESC
    LIMIT :limit
"""


async def sessions(
    engine: AsyncEngine, *, limit: int, params: dict, condition: str = "",
) -> list[dict]:
    """One page of `desktop_sessions`, newest first, held to ``condition`` when there is one.

    The condition is built by `agent_api.scoped` from the token's own scope, so what a limited
    token may read is decided in one place for every agent route, not here as well.
    """
    where = f" WHERE {condition}" if condition else ""
    async with engine.connect() as connection:
        rows = await connection.execute(text(SESSIONS.format(where=where)),
                                       {**params, "limit": limit})
        return [dict(row) for row in rows.mappings()]


@router.get("/admin/api/desktop/sessions")
async def admin_sessions(request: Request, user: Admin, limit: Limit = LIMIT_DEFAULT) -> dict:
    """Every Desktop session, newest first: the console's debugging table (03 §3.7, §3.8)."""
    rows = await sessions(request.app.state.db, limit=limit, params={})
    return {"sessions": rows, "limit": limit}


@router.get("/agent/api/desktop/sessions")
async def agent_sessions(request: Request, access: Scoped, limit: Limit = LIMIT_DEFAULT) -> dict:
    """The same rows for a coding agent; a limited token sees only its own person's sessions.

    A limited token with no person to read is refused by `agent_api.scoped` rather than shown
    everyone's, the way every other agent route treats it.
    """
    params: dict = {}
    condition = agent_api.scoped(access, "s.person_key", params)
    rows = await sessions(request.app.state.db, limit=limit, params=params, condition=condition)
    return {"access": {"scope": access.scope, "person": access.person},
            "sessions": rows, "limit": limit}


__all__ = [
    "LIMIT_DEFAULT",
    "LIMIT_MAX",
    "SESSIONS",
    "admin_sessions",
    "agent_sessions",
    "router",
    "sessions",
]
