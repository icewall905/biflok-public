"""A few lines that tell the assistant where it stands with the person in front of it.

How long since they last spoke and about what, how long this conversation has run, what the
assistant sent them on its own lately, and one thing worth following up on. The block is
read from the transcript and the open loops of the person's own thread, so it exists only
for a person the house knows or a voice that inherited that person's thread a moment ago.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import text

from . import memory_v2_settings, open_loops
from .memory_v2_settings import MemoryV2Settings
from .recall_cues import ZONE

PERSONAL = frozenset({"verified", "recognized"})
OUTBOUND_HOURS = 12
OUTBOUND_LIMIT = 2
SESSION_ROWS = 60
TOPIC_CHARS = 80
SENT_CHARS = 80
CHANNELS = {"matrix": "Matrix", "console": "Console", "voice": "voice", "api": "app",
            "outbound": "message"}


def personal(principal) -> str | None:
    """The person whose thread this is, or nobody when the turn has no thread of its own."""
    person = getattr(principal, "person_key", None)
    if not person:
        return None
    if principal.trust in PERSONAL or getattr(principal, "sticky", False):
        return person
    return None


def _local(moment: datetime) -> datetime:
    return (moment if moment.tzinfo else moment.replace(tzinfo=UTC)).astimezone(ZONE)


def _ago(seconds: float) -> str:
    """A gap the way a person says it: minutes, hours, then days."""
    minutes = int(seconds // 60)
    if minutes < 2:
        return "just now"
    if minutes < 60:
        return f"{minutes} min ago"
    hours = minutes // 60
    if hours < 48:
        return f"{hours} h ago"
    return f"{hours // 24} days ago"


def _channel(value: str | None, area: str | None = None) -> str:
    label = CHANNELS.get((value or "").lower(), value or "app")
    return f"{label}, {area}" if label == "voice" and area else label


def _short(value: str | None, limit: int) -> str:
    flat = " ".join(str(value or "").split())
    return flat if len(flat) <= limit else flat[: limit - 1].rstrip() + "…"


def session_start(times: list[datetime], now: datetime, gap: timedelta) -> datetime:
    """When the conversation in front of this turn began: the first turn after a long pause."""
    start = now
    for moment in times:  # newest first
        if start - moment > gap:
            break
        start = moment
    return start


async def block(session, principal, assistant_id: str, now: datetime,
                settings: MemoryV2Settings) -> tuple[str, list[int]]:
    """The presence block and the open loop it raises, or nothing for a turn with no thread.

    Returns the text and the ids of the loops it put in front of the person, so the caller
    marks them surfaced only once the block is really part of the prompt.
    """
    person = personal(principal)
    if person is None:
        return "", []
    thread = f"p:{person}:{assistant_id}"
    gap = timedelta(minutes=settings.session_gap_min)
    async with memory_v2_settings.connection(session) as connection:
        rows = (await connection.execute(text("""
            SELECT created_at FROM conversation_turns
            WHERE thread_key = :thread AND kind = 'exchange'
            ORDER BY created_at DESC LIMIT :limit
        """), {"thread": thread, "limit": SESSION_ROWS})).scalars().all()
        start = session_start(list(rows), now, gap)
        this_session = sum(1 for moment in rows if moment >= start)
        last = (await connection.execute(text("""
            SELECT t.created_at, t.channel, t.area_id, t.user_text, e.title
            FROM conversation_turns t LEFT JOIN episodes e ON e.id = t.episode_id
            WHERE t.thread_key = :thread AND t.kind = 'exchange' AND t.created_at < :start
            ORDER BY t.created_at DESC LIMIT 1
        """), {"thread": thread, "start": start})).mappings().first()
        sent = (await connection.execute(text("""
            SELECT created_at, outbound_kind, reply_text, channel FROM conversation_turns
            WHERE thread_key = :thread AND kind = 'outbound' AND created_at >= :since
                AND outbound_kind IS DISTINCT FROM 'background_failure'
            ORDER BY created_at DESC LIMIT :limit
        """), {"thread": thread, "since": now - timedelta(hours=OUTBOUND_HOURS),
               "limit": OUTBOUND_LIMIT})).mappings().all()
    loops = await open_loops.due(session, person, assistant_id, now)
    lines = [f"now: {_local(now):%a %Y-%m-%d %H:%M}"]
    if last is not None:
        topic = last["title"] or _short(last["user_text"], TOPIC_CHARS)
        line = f"last_spoke: {_ago((now - last['created_at']).total_seconds())} " \
               f"({_channel(last['channel'], last['area_id'])})"
        lines.append(line + (f" — topic: {topic}" if topic else ""))
    else:
        lines.append("last_spoke: never before this conversation")
    lines.append(f"this_session: {this_session + 1} turn{'s' if this_session else ''}")
    for row in reversed(sent):
        lines.append(
            f"you_sent_recently: {_local(row['created_at']):%H:%M} {row['outbound_kind'] or 'message'} "
            f"\"{_short(row['reply_text'], SENT_CHARS)}\" ({_channel(row['channel'])})"
        )
    raised: list[int] = []
    for loop in loops:
        lines.append(f"open_loop_due: {_short(loop['text'], 160)} (from {_local(loop['created_at']):%a})")
        raised.append(loop["id"])
    return "<presence>\n" + "\n".join(lines) + "\n</presence>", raised
