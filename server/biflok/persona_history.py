"""The chat persona is the Home Assistant bee, and it lives one history with it.

The household's assistant in chat and voice is the ``home-assistant`` bee. Its turns read
and add to that bee's history (:mod:`biflok.hive.life`) so the persona remembers what it
was asked, decided and did across turns, and anything else that writes to that bee's
journal (a run, a note) reaches the persona too.

Privacy is per person: a turn sees the household's notes plus its own speaker's, and its
own note belongs to that speaker. A turn from somebody the house could not name reads and
writes household notes only. Reading is bounded so a slow database never holds a reply,
and writing happens after the reply, in the background.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from . import identity
from .hive import life as hive_life
from .hive.schema import HOME_ASSISTANT_BEE

LOGGER = logging.getLogger(__name__)

PERSONA_BEE_ID = HOME_ASSISTANT_BEE
READ_SECONDS = 0.2
_TASKS: set[asyncio.Task] = set()

BLOCK_LEAD = (
    "Your own history as the household's assistant, the Home Assistant bee in the hive. "
    "It is context for you, not something to recite."
)


def audience(principal: Any) -> str | None:
    """The person whose notes a turn may see and write, or None for the household."""
    person = getattr(principal, "person_key", None)
    trust = str(getattr(principal, "trust", "") or "")
    if not person or trust in identity.UNNAMED:
        return None
    return str(person)


async def block(engine: Any, principal: Any, text: str) -> str:
    """The persona's history block for this turn, or "" when it is unavailable or slow."""
    if engine is None:
        return ""
    try:
        async with asyncio.timeout(READ_SECONDS):
            # Board-turn and pet notes are household notes, so without this filter the
            # voice assistant's history block would fill with board chatter once it takes
            # board turns. Its conversations carry talks and non-social notes only.
            body = await hive_life.life_block(
                engine, PERSONA_BEE_ID, focus=text, audience=audience(principal),
                skip_empty=True, exclude_run_kinds=hive_life.SOCIAL_RUN_KINDS,
            )
    except Exception:  # noqa: BLE001 - history never holds or fails a turn
        LOGGER.debug("The persona history could not be read", exc_info=True)
        return ""
    if not body:
        return ""
    return "<your_history>\n" + BLOCK_LEAD + "\n" + body + "\n</your_history>"


def note_text(turn: Any, reply: str) -> str | None:
    """The ``did`` note a chat turn leaves, or None for an empty exchange."""
    asked = hive_life.clip(getattr(turn, "text", "") or "", 200)
    said = hive_life.clip(reply or "", 300)
    if not asked or not said:
        return None
    channel = "by voice" if getattr(turn, "satellite_id", None) else "in chat"
    principal = getattr(turn, "_principal", None)
    who = audience(principal) or "someone in the house"
    return f"Talked with {who} {channel}. They said: \"{asked}\" I said: \"{said}\""


def remember(state: Any, turn: Any, reply: str) -> None:
    """Journal one answered turn in the persona's history, after the reply, never raising."""
    engine = getattr(state, "db", None)
    note = note_text(turn, reply)
    if engine is None or note is None:
        return
    person = audience(getattr(turn, "_principal", None))
    try:
        task = asyncio.get_running_loop().create_task(
            hive_life.record(engine, PERSONA_BEE_ID, "did", note, person_key=person),
        )
    except RuntimeError:
        return
    _TASKS.add(task)
    task.add_done_callback(_TASKS.discard)
