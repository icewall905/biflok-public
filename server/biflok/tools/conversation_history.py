"""Two tools that let the assistant look through its own conversations with the speaker.

Both read only the speaker's own thread: the person is taken from the turn's identity,
never from the model. They are offered to a person the house knows, when memory v2 is on.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Annotated

from pydantic import Field, StringConstraints
from sqlalchemy import text

from .. import memory_v2_settings, recall, recall_cues
from ..recall_cues import Cues, Window
from .registry import Tool, ToolArguments, ToolOutput

TOOL_IDS = frozenset({"conversation.search", "conversation.recent"})
Query = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]


class SearchArguments(ToolArguments):
    """What to look for in past conversations, and optionally when."""

    query: Query = Field(description="Words or a topic from the past conversation")
    since: datetime | None = Field(default=None, description="Only conversations after this time (ISO 8601)")
    until: datetime | None = Field(default=None, description="Only conversations before this time (ISO 8601)")
    limit: int = Field(default=6, ge=1, le=8)


class RecentArguments(ToolArguments):
    """How many days back to list."""

    days: int = Field(default=1, ge=1, le=30)


def _aware(moment: datetime | None) -> datetime | None:
    if moment is None:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=recall_cues.ZONE)


def conversation_tools(state, turn) -> list[Tool]:
    principal = getattr(turn, "_principal", None)
    settings = memory_v2_settings.peek()
    if settings is None or not settings.enabled or principal is None or not principal.person_key \
            or principal.kind not in {"adult", "child"} or principal.trust not in {"verified", "recognized"}:
        return []
    roles = frozenset({"adult", "child"})
    person = principal.person_key
    assistant = getattr(turn, "persona", None) or getattr(turn, "assistant_id", None)

    async def search(arguments: SearchArguments) -> ToolOutput:
        now = datetime.now(UTC)
        found = recall_cues.analyze(arguments.query, now)
        since, until = _aware(arguments.since), _aware(arguments.until)
        window = found.temporal
        if since or until:
            window = Window(since or datetime(2000, 1, 1, tzinfo=UTC), until or now)
        cues = Cues(True, window, found.keywords)
        wide = replace(settings, recall_max_items=arguments.limit, recall_budget_chars=4000)
        items = await recall.gather(state.db, principal, arguments.query, None, cues, wide)
        items = [item for item in items if item.kind != "memory"]
        if not items:
            return ToolOutput({"outcome": "none", "message": "Nothing in our past conversations matches that."},
                              verified=True)
        return ToolOutput({"outcome": "found", "lines": [recall._line(item, now) for item in items]},
                          verified=True)

    async def recent(arguments: RecentArguments) -> ToolOutput:
        since = datetime.now(UTC) - timedelta(days=arguments.days)
        async with state.db.connect() as connection:
            episodes = (await connection.execute(text("""
                SELECT title, started_at, ended_at, channels FROM episodes
                WHERE person_key = :person AND COALESCE(recallable, true) AND status = 'ready'
                    AND COALESCE(ended_at, started_at) >= :since
                    AND (CAST(:assistant AS text) IS NULL OR assistant_id = :assistant)
                ORDER BY started_at
            """), {"person": person, "since": since, "assistant": assistant})).mappings().all()
            open_turns = await connection.scalar(text("""
                SELECT count(*) FROM conversation_turns
                WHERE person_key = :person AND kind = 'exchange' AND recallable
                    AND episode_id IS NULL AND created_at >= :since
            """), {"person": person, "since": since})
        listed = [{
            "title": row["title"],
            "when": f"{row['started_at'].astimezone(recall_cues.ZONE):%a %Y-%m-%d %H:%M}",
            "channels": list(row["channels"] or []),
        } for row in episodes]
        return ToolOutput({"conversations": listed, "not_yet_summarized_turns": int(open_turns or 0)},
                          verified=True)

    return [
        Tool("conversation.search", "Search your own past conversations with the speaker, by topic and "
             "optionally by time. Use it when they refer to something you discussed that is not in "
             "<recalled>.", SearchArguments, search, "read", roles, target_source="context",
             keywords=("we talked", "we discussed", "you said", "you told", "last time", "remember when",
                       "the other day", "yesterday", "last week", "what was that", "vi snakkede", "du sagde")),
        Tool("conversation.recent", "List what you and the speaker talked about over the last days.",
             RecentArguments, recent, "read", roles, target_source="context",
             keywords=("what did we talk about", "what have we talked about", "our conversations",
                       "hvad snakkede vi om")),
    ]
