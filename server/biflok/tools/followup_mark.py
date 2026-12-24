"""Mark the turn before this one for follow-up: "That didn't work, mark it for follow-up."

The turn is found from where this one came from (the conversation, the speaker device, the
satellite or the person), never from an ID the model gives, and only within a short window,
so a request can only mark what was just said in the same place.
"""

from __future__ import annotations

import re
from time import perf_counter
from typing import Annotated

from pydantic import Field, StringConstraints
from sqlalchemy import text

from .. import followups
from .registry import Tool, ToolArguments, ToolOutput

WINDOW_MINUTES = 15
# "Mark that for follow-up", "flag the last one for follow up", "please mark that for followup".
REQUEST = re.compile(
    r"^(?:(?:ok(?:ay)?|hey|please|can you|could you|would you)[ ,]+)*"
    r"(?:mark|flag|tag|save|note)\s+(?:that|this|it|the (?:last|previous) (?:one|turn|answer|reply|request))"
    r"(?:\s+(?:one|turn|answer|reply))?\s+(?:for|as (?:needing|a)?)\s*(?:a\s+)?follow[\s-]?up"
    r"(?:[,:;.!]?\s*(?:because\s+)?(?P<comment>.+?))?[\s.!?]*$",
    re.IGNORECASE,
)
Comment = Annotated[str, StringConstraints(strip_whitespace=True, max_length=1000)]


class MarkArguments(ToolArguments):
    """What went wrong with the previous turn, in the speaker's words."""

    comment: Comment | None = Field(default=None, description="Why it needs a look, as the speaker said it")


def requested(text: str) -> tuple[bool, str | None]:
    """Whether the text only asks to mark the previous turn, and the reason it gave."""
    match = REQUEST.fullmatch(" ".join(text.split()))
    if match is None:
        return False, None
    comment = (match["comment"] or "").strip(" ,.")
    return True, None if comment.casefold() in {"", "please", "thanks", "thank you"} else comment


def scope(turn) -> dict[str, str | None]:
    principal = getattr(turn, "_principal", None)
    return {
        "conversation": getattr(turn, "conversation_id", None),
        "satellite": getattr(turn, "satellite_id", None),
        "device": getattr(turn, "device_id", None),
        "person": getattr(principal, "person_key", None),
    }


async def previous_turn(engine, turn) -> int | None:
    """The most recent saved turn from the same place as ``turn``, or None."""
    where = scope(turn)
    if not any(where.values()):
        return None
    async with engine.connect() as connection:
        return await connection.scalar(text("""
            SELECT id FROM turns
            WHERE created_at >= now() - make_interval(mins => :window)
                AND turn_id <> :current
                AND (
                    (CAST(:conversation AS text) IS NOT NULL
                        AND messages->'context'->>'conversation_id' = :conversation)
                    OR (CAST(:satellite AS text) IS NOT NULL
                        AND messages->'context'->>'satellite_id' = :satellite)
                    OR (CAST(:device AS text) IS NOT NULL AND messages->'context'->>'device_id' = :device)
                    OR (CAST(:person AS text) IS NOT NULL
                        AND messages->'context'->'principal'->>'person_key' = :person)
                )
            ORDER BY id DESC LIMIT 1
        """), {**where, "window": WINDOW_MINUTES, "current": turn.turn_id})


async def mark_previous(engine, turn, comment: str | None, actor: str) -> dict:
    """Mark the previous turn; the result says which turn, or why none was marked."""
    turn_id = await previous_turn(engine, turn)
    if turn_id is None:
        return {"outcome": "no_previous_turn"}
    saved = await followups.mark(engine, turn_id, (comment or "Marked by voice")[:1000], actor)
    if saved is None:
        return {"outcome": "no_previous_turn"}
    return {"outcome": "marked", "turn": turn_id, "comment": saved["comment"]}


def reply(result: dict) -> str:
    if result.get("outcome") == "marked":
        return "Marked that for follow-up."
    return "I couldn't find a recent turn here to mark."


def actor_for(turn) -> str:
    """Who the mark is recorded as: the person, else the satellite, else the assistant."""
    principal = getattr(turn, "_principal", None)
    return getattr(principal, "person_key", None) or (
        f"household:{turn.satellite_id}" if getattr(turn, "satellite_id", None) else "assistant")


async def direct(state, turn, trace) -> str | None:
    """Answer "mark that for follow-up" without a model, or None for any other request."""
    asked, comment = requested(turn.text)
    if not asked or getattr(state, "db", None) is None:
        return None
    started = perf_counter()
    result = await mark_previous(state.db, turn, comment, actor_for(turn))
    trace.record("followup.mark", started, result["outcome"])
    if result["outcome"] == "marked":
        trace.diagnostic("followup.mark", turn=result["turn"])
    return reply(result)


def followup_tools(state, turn) -> list[Tool]:
    if getattr(state, "db", None) is None:
        return []
    actor = actor_for(turn)

    async def mark(arguments: MarkArguments) -> ToolOutput:
        result = await mark_previous(state.db, turn, arguments.comment, actor)
        return ToolOutput(result, verified=result["outcome"] == "marked")

    return [Tool(
        "followup.mark",
        "Mark the turn just before this one for follow-up, so the owner looks at it later. Use it when "
        "the speaker says the last answer or action went wrong and asks to mark, flag or note it.",
        MarkArguments, mark, "write", target_source="context", house_control=True,
        keywords=("follow up", "follow-up", "followup", "flag that", "mark that", "mark it"),
    )]
