"""Keep a voice's thread when recognition drops on the same satellite.

Voice identification fails in the middle of a conversation: a person says something, and
the next turn from the same speaker arrives a moment later with no identity at all. A turn
like that keeps the thread of the person this satellite heard a moment ago, as a probable
match, so one missed name does not cut the exchange in half. It is a guess, so the turn
keeps the person's short-term thread and nothing private: a probable trust has no memories
and no schedule (``Principal.allows``), and no personal tool is offered for it.

A read that fails leaves the identity the turn resolved, because a prompt never fails over
a guess.
"""

from contextlib import nullcontext
from dataclasses import replace
import logging

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, AsyncSession

from .identity import Principal
from .memory_v2_settings import MemoryV2Settings

logger = logging.getLogger("biflok.sticky")

Session = AsyncEngine | AsyncConnection | AsyncSession
# The trusts that name no person and may therefore inherit the one heard here.
UNIDENTIFIED = frozenset({"household", "unknown"})


async def apply(session: Session, principal: Principal, turn, settings: MemoryV2Settings) -> Principal:
    """The identity this turn speaks as, keeping the thread of the voice heard here.

    Only a satellite turn with no person of its own inherits, and only from an exchange a
    voice the household heard by name spoke within ``sticky_seconds``: a message the
    assistant itself announced there is not a voice heard. Everything else comes back as
    it went in.
    """
    if not turn.satellite_id or principal.trust not in UNIDENTIFIED:
        return principal
    try:
        opened = session.connect() if isinstance(session, AsyncEngine) else nullcontext(session)
        async with opened as connection:
            person = await connection.scalar(text("""
                SELECT person_key FROM conversation_turns
                WHERE satellite_id = :satellite AND person_key IS NOT NULL
                    AND trust IN ('recognized', 'verified') AND kind = 'exchange'
                    AND created_at > now() - make_interval(secs => :seconds)
                ORDER BY created_at DESC
                LIMIT 1
            """), {"satellite": turn.satellite_id, "seconds": settings.sticky_seconds})
    except Exception:  # noqa: BLE001 - a guess that cannot be read is the identity the turn had
        logger.warning("Could not read who this satellite heard a moment ago", exc_info=True)
        return principal
    if person is None:
        return principal
    return replace(
        principal, person_key=person, trust="probable", sticky=True, shared=True,
        reasons=principal.reasons + (f"heard on this satellite within {settings.sticky_seconds} s",),
    )
