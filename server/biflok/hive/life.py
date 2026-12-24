"""Bee life: the mood, interests, journal and story an agent carries between runs.

Every bee, pet and agent keeps one continuous stream of experience, modelled on how a
mind carries itself from moment to moment:

- **Memory stream** — ``bee_journal``: what it did, decided, considered, noticed, learned
  or felt, each with an importance (1–5), capped at :data:`JOURNAL_LIMIT` rows and trimmed
  in the same transaction as the insert.
- **Narrative self** — ``bee_life.story``: older notes folded into a first-person account
  the bee rewrites itself (:func:`fold_story`), so nothing it lived through just vanishes.
- **Working memory** — ``bee_life.threads``: open intentions and unfinished business it
  carries between runs until it closes them.
- **Recall** — :func:`recall`: the newest notes plus older ones scored by recency,
  importance and relevance to what the bee is doing now.
- **Time sense** — the block opens with the time now and how long since it last acted.

Every run the bee takes part in gets :func:`life_block`, which puts these together.

**Privacy.** A note may belong to one person (``person_key``): the owner of the automation
it came from, whoever started a team run, whoever chatted with the bee. NULL is the whole
household. Every read takes an ``audience``: household notes plus that person's own, never
anyone else's (:data:`EVERYONE` is for the admin console only). Open threads carry the same
``person``; only household notes are folded into the story, which every audience sees.

Every read is defensive so a deployment before the life migration (or a test without a
database) still runs; writes fail loudly for the tool layer to turn into a tool error.
"""

from __future__ import annotations

import json
import logging
import math
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable, Literal

from pydantic import Field, ValidationInfo, field_validator
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine

from ..tools.registry import ToolArguments

LOGGER = logging.getLogger(__name__)


class _Everyone:
    """The audience that sees every note: admin console views, never a model prompt."""

    def __repr__(self) -> str:
        return "EVERYONE"


EVERYONE: Any = _Everyone()

# The journal keeps this many newest notes; older ones live on in the story.
JOURNAL_LIMIT = 200
# The newest notes every run sees in full, below the story.
PROMPT_JOURNAL_LIMIT = 12
# Older notes recalled by salience (recency, importance, relevance) on top of those.
RECALL_LIMIT = 6
RECALL_HALF_LIFE_HOURS = 72.0
THREADS_LIMIT = 8
THREAD_CHARS = 160
IMPORTANCE_DEFAULT: dict[str, int] = {
    "decided": 4, "learned": 3, "considered": 3,
    "did": 2, "noticed": 2, "posted": 2, "felt": 2,
}
# Fold older notes into the story once this many sit outside the prompt window unfolded.
FOLD_THRESHOLD = 25
# At most this many notes go to one fold, oldest first.
FOLD_BATCH = 60
STORY_LIMIT = 2000
INTERESTS_LIMIT = 8
INTEREST_CHARS = 40
# A note the bee writes itself with life.note.
TEXT_LIMIT = 400
# A note the runtime writes for the bee (run results, team turns, chats).
NOTE_LIMIT = 600
MOODS = (
    "content", "curious", "busy", "proud", "puzzled", "sleepy", "cheerful",
    "playful", "touched", "lonely", "grumpy",
)
# A mood wears off after this long; then the bee is its usual self again.
MOOD_HOURS = 6
MOOD_CAUSE_CHARS = 200
DEFAULT_MOOD = "content"
KINDS = ("did", "decided", "considered", "noticed", "posted", "learned", "felt")
# Social runs (board turns, pet activities) write household notes, which every audience
# would see; the voice assistant's conversations and story keep them out. See
# _run_kind_filter and persona_history.
SOCIAL_RUN_KINDS = ("board_turn", "pet_activity")

# Verbatim seeded interests for the nine built-in agents (worker has none).
SEEDED_INTERESTS: dict[str, tuple[str, ...]] = {
    "coordinator": ("how the hive is doing", "tidy automations"),
    "home": ("the weather", "energy use", "a quiet house"),
    "scout": ("new science", "good sources", "odd facts"),
    "sentinel": ("release notes", "uptime"),
    "archivist": ("old notes", "lists", "family history"),
    "planner": ("calendars", "mornings"),
    "kitchen": ("seasonal food", "using leftovers"),
    "media": ("new music", "films"),
    "homelab": ("servers", "backups"),
}

LIFE_BLOCK_SUFFIX = (
    "This is your own history: you are the same agent who lived it. Carry on from it, "
    "keep to what you decided before unless you have a reason to change your mind, and "
    "don't repeat a note word for word."
)
LIFE_INSTRUCTION_SUFFIX = (
    "\n\nYou may call life.note to record what you did, decided, considered or felt."
)
LIFE_TOOL_HINT = (
    "If you make a decision, weigh options or learn something worth remembering, record it "
    "with life.note (at most twice, with an importance 1-5) so your next run knows. Use "
    "open_thread for something you mean to follow up on and close_thread when it is done."
)
STORY_PROMPT = (
    "You keep a running story of your own life as a household agent, in the first person. "
    "Below is your story so far and your older journal notes, oldest first. Rewrite the "
    "story so it also covers these notes: keep the decisions you made and why, what you "
    "considered and rejected, what you learned, who you worked with, how you have changed "
    "and anything left unfinished. Weigh notes by their importance; drop routine "
    "repetition. Keep it under 1500 characters. Reply with the "
    "story text only."
)


class LifeNoteArguments(ToolArguments):
    """Strict arguments for the run-scoped ``life.note`` tool."""

    kind: Literal["did", "decided", "considered", "noticed", "posted", "learned", "felt"]
    text: str = Field(min_length=1, max_length=TEXT_LIMIT)
    mood: Literal[
        "content", "curious", "busy", "proud", "puzzled", "sleepy", "cheerful",
        "playful", "touched", "lonely", "grumpy",
    ] | None = None
    add_interest: str | None = Field(default=None, min_length=1, max_length=INTEREST_CHARS)
    drop_interest: str | None = Field(default=None, min_length=1, max_length=INTEREST_CHARS)
    importance: int | None = Field(default=None, ge=1, le=5)
    open_thread: str | None = Field(default=None, min_length=1, max_length=THREAD_CHARS)
    close_thread: str | None = Field(default=None, min_length=1, max_length=THREAD_CHARS)

    @field_validator(
        "text", "add_interest", "drop_interest", "open_thread", "close_thread", mode="before",
    )
    @classmethod
    def _fit(cls, value: Any, info: ValidationInfo) -> Any:
        """Cut a long note to size: refusing it lost the memory (43 of 120 pet runs, Dec 2026)."""
        if not isinstance(value, str):
            return value
        limit = {"text": TEXT_LIMIT, "open_thread": THREAD_CHARS, "close_thread": THREAD_CHARS}
        value = value.strip()
        size = limit.get(str(info.field_name), INTEREST_CHARS)
        return clip(value, size) if len(value) > size else value


def relative_time(moment: datetime | None, *, now: datetime | None = None) -> str:
    """A short relative time such as ``just now``, ``5m ago`` or ``3d ago``."""
    if moment is None:
        return "just now"
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    seconds = max(0, int((current - moment).total_seconds()))
    if seconds < 60:
        return "just now"
    minutes = seconds // 60
    if minutes < 60:
        return f"{minutes}m ago"
    hours = minutes // 60
    if hours < 24:
        return f"{hours}h ago"
    return f"{hours // 24}d ago"


def _default_life(bee_id: str) -> dict[str, Any]:
    return {
        "mood": DEFAULT_MOOD,
        "interests": list(SEEDED_INTERESTS.get(bee_id, ())),
        "journal": [],
        "threads": [],
        "story": "",
        "story_through": 0,
        "story_updated_at": None,
    }


def _visible(person: Any, audience: Any) -> bool:
    return audience is EVERYONE or person is None or (audience is not None and person == audience)


def current_mood(row: Any, *, now: datetime | None = None) -> tuple[str, str]:
    """The mood a ``bee_life`` row still holds and its cause; an old one has worn off."""
    mood = str(row["mood"] or DEFAULT_MOOD)
    since = row.get("mood_at")
    if isinstance(since, datetime):
        moment = now or datetime.now(timezone.utc)
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        if since.tzinfo is None:
            since = since.replace(tzinfo=timezone.utc)
        if moment - since > timedelta(hours=MOOD_HOURS):
            return DEFAULT_MOOD, ""
    return mood, str(row.get("mood_cause") or "")


async def set_mood(
    engine: AsyncEngine | None, bee_id: str, mood: str, cause: str, *, now: datetime | None = None,
) -> bool:
    """Put a bee in a mood for a reason, without a journal note; False when it already is."""
    if mood not in MOODS:
        raise ValueError(f"Unknown mood {mood!r}.")
    if engine is None:
        return False
    stamp = now or datetime.now(timezone.utc)
    why = clip(cause, MOOD_CAUSE_CHARS)
    async with engine.begin() as connection:
        changed = await connection.scalar(text("""
            INSERT INTO bee_life (bee_id, interests, mood, mood_cause, mood_at)
            VALUES (:bee, CAST(:interests AS text[]), :mood, :cause, :stamp)
            ON CONFLICT (bee_id) DO UPDATE
                SET mood = EXCLUDED.mood, mood_cause = EXCLUDED.mood_cause,
                    mood_at = EXCLUDED.mood_at
                WHERE bee_life.mood <> EXCLUDED.mood OR bee_life.mood_cause <> EXCLUDED.mood_cause
            RETURNING bee_id
        """), {
            "bee": bee_id, "interests": list(SEEDED_INTERESTS.get(bee_id, ())),
            "mood": mood, "cause": why, "stamp": stamp,
        })
    return changed is not None


def _run_kind_filter(kinds: tuple[str, ...]) -> str:
    """SQL fragment keeping notes written by runs of these automation kinds out of a read.

    A note carries the run that wrote it (``run_id``), and the run's automation says
    whether it was social. Notes without a run (chats, hand-written notes) always pass.
    """
    if not kinds:
        return ""
    return (
        " AND (run_id IS NULL OR NOT EXISTS ("
        "SELECT 1 FROM automation_runs r JOIN automations a ON a.id = r.automation_id "
        "WHERE r.id = bee_journal.run_id AND a.kind = ANY(CAST(:exclude_kinds AS text[])))) "
    )


async def get_life(
    engine: AsyncEngine | None, bee_id: str, *, journal_limit: int = JOURNAL_LIMIT,
    audience: Any = EVERYONE, now: datetime | None = None,
    exclude_run_kinds: tuple[str, ...] = (),
) -> dict[str, Any]:
    """One bee's mood, interests, threads and newest-first journal as ``audience`` sees them.

    ``audience`` is a person key (household notes plus theirs), None (household notes only)
    or :data:`EVERYONE`. ``exclude_run_kinds`` additionally hides notes written by runs of
    those automation kinds. Safe without tables or a database.
    """
    life = _default_life(bee_id)
    if engine is None:
        return life
    try:
        async with engine.connect() as connection:
            row = (await connection.execute(text("""
                SELECT * FROM bee_life WHERE bee_id = :bee
            """), {"bee": bee_id})).mappings().first()
            scoped = audience is not EVERYONE and await _has_person_column(connection)
            journal = (await connection.execute(text(
                "SELECT * FROM bee_journal WHERE bee_id = :bee "
                + ("AND (person_key IS NULL OR person_key = CAST(:audience AS text)) " if scoped else "")
                + _run_kind_filter(exclude_run_kinds)
                + "ORDER BY id DESC LIMIT :limit"
            ), {
                "bee": bee_id, "limit": int(journal_limit),
                **({"audience": audience} if scoped else {}),
                **({"exclude_kinds": list(exclude_run_kinds)} if exclude_run_kinds else {}),
            })).mappings().all()
    except (SQLAlchemyError, OSError, AttributeError, TypeError):
        return life
    if row is not None:
        life["mood"], life["mood_cause"] = current_mood(row, now=now)
        life["interests"] = [str(item) for item in (row["interests"] or [])][:INTERESTS_LIMIT]
        # The story columns arrive with 0063; read them only when they exist.
        life["story"] = str(row.get("story") or "")
        life["story_through"] = int(row.get("story_through") or 0)
        life["story_updated_at"] = row.get("story_updated_at")
        life["threads"] = [
            item for item in _threads(row.get("threads"))
            if _visible(item.get("person"), audience)
        ]
    life["journal"] = [
        {
            "id": int(item["id"]),
            "kind": item["kind"],
            "text": item["text"],
            "run_id": item["run_id"],
            "created_at": item["created_at"],
            "importance": int(item.get("importance") or IMPORTANCE_DEFAULT.get(item["kind"], 2)),
            "person_key": item.get("person_key"),
        }
        for item in journal
    ]
    return life


async def get_journal(
    engine: AsyncEngine | None, bee_id: str, *, limit: int = JOURNAL_LIMIT,
    audience: Any = None,
) -> list[dict[str, Any]]:
    """The newest-first journal rows ``audience`` may see (household only by default)."""
    return (await get_life(engine, bee_id, journal_limit=limit, audience=audience))["journal"]


def _threads(value: Any) -> list[dict[str, Any]]:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            value = []
    threads: list[dict[str, Any]] = []
    for item in value or []:
        if isinstance(item, dict) and str(item.get("text") or "").strip():
            threads.append({
                "text": str(item["text"]), "since": item.get("since"),
                "person": item.get("person"),
            })
    return threads[-THREADS_LIMIT:]


def _thread_key(value: str) -> str:
    return " ".join(value.lower().split())


def _updated_threads(
    current: list[dict[str, Any]], opened: str | None, closed: str | None, stamp: datetime,
    person: str | None = None,
) -> tuple[list[dict[str, Any]], str | None]:
    """Close the first visible thread matching ``closed``, open one for ``person``."""
    threads = list(current)
    closed_text: str | None = None
    if closed:
        key = _thread_key(closed)
        mine = [t for t in threads if _visible(t.get("person"), person)]
        match = next((t for t in mine if _thread_key(t["text"]) == key), None)
        if match is None:
            match = next(
                (t for t in mine
                 if _thread_key(t["text"]).startswith(key) or key in _thread_key(t["text"])),
                None,
            )
        if match is not None:
            threads.remove(match)
            closed_text = match["text"]
    if opened and all(_thread_key(t["text"]) != _thread_key(opened) for t in threads):
        threads.append({"text": opened, "since": stamp.isoformat(), "person": person})
    return threads[-THREADS_LIMIT:], closed_text


def _updated_interests(
    current: list[str], add: str | None, drop: str | None,
) -> list[str]:
    interests = list(current)[:INTERESTS_LIMIT]
    if drop:
        interests = [item for item in interests if item != drop]
    if add and add not in interests:
        if len(interests) >= INTERESTS_LIMIT:
            interests = interests[-(INTERESTS_LIMIT - 1):]
        interests.append(add)
    return interests[:INTERESTS_LIMIT]


async def add_note(
    engine: AsyncEngine | None,
    bee_id: str,
    kind: str,
    note_text: str,
    *,
    run_id: int | None = None,
    mood: str | None = None,
    add_interest: str | None = None,
    drop_interest: str | None = None,
    importance: int | None = None,
    open_thread: str | None = None,
    close_thread: str | None = None,
    person_key: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Insert one journal note, trim the journal to its cap and update mood/interests.

    The insert, trim and life-row update happen in one transaction under a per-bee
    advisory lock so concurrent runs cannot push the journal past the cap.
    """
    if engine is None:
        raise ValueError("A database is required to record a bee's note.")
    value = note_text.strip() if isinstance(note_text, str) else ""
    if kind not in KINDS:
        raise ValueError(f"Unknown journal kind {kind!r}.")
    if not value or len(value) > NOTE_LIMIT:
        raise ValueError(f"A journal note must be 1..{NOTE_LIMIT} characters.")
    if mood is not None and mood not in MOODS:
        raise ValueError(f"Unknown mood {mood!r}.")
    for label, interest in (("add_interest", add_interest), ("drop_interest", drop_interest)):
        if interest is None:
            continue
        if not isinstance(interest, str) or not interest.strip() or len(interest.strip()) > INTEREST_CHARS:
            raise ValueError(f"{label} must be 1..{INTEREST_CHARS} characters.")
    if importance is None:
        importance = IMPORTANCE_DEFAULT.get(kind, 2)
    if not isinstance(importance, int) or not 1 <= importance <= 5:
        raise ValueError("importance must be 1..5.")
    for label, thread in (("open_thread", open_thread), ("close_thread", close_thread)):
        if thread is None:
            continue
        if not isinstance(thread, str) or not thread.strip() or len(thread.strip()) > THREAD_CHARS:
            raise ValueError(f"{label} must be 1..{THREAD_CHARS} characters.")
    open_value = " ".join(open_thread.split()) if isinstance(open_thread, str) else None
    close_value = close_thread.strip() if isinstance(close_thread, str) else None
    add_value = add_interest.strip() if isinstance(add_interest, str) else None
    drop_value = drop_interest.strip() if isinstance(drop_interest, str) else None
    stamp = now or datetime.now(timezone.utc)
    async with engine.begin() as connection:
        await connection.execute(
            text("SELECT pg_advisory_xact_lock(hashtext(:key))"),
            {"key": f"hive:life:{bee_id}"},
        )
        await connection.execute(text("""
            INSERT INTO bee_life (bee_id, interests, mood)
            VALUES (:bee, CAST(:interests AS text[]), :mood)
            ON CONFLICT (bee_id) DO NOTHING
        """), {
            "bee": bee_id,
            "interests": list(SEEDED_INTERESTS.get(bee_id, ())),
            "mood": DEFAULT_MOOD,
        })
        row = (await connection.execute(text("""
            SELECT * FROM bee_life WHERE bee_id = :bee FOR UPDATE
        """), {"bee": bee_id})).mappings().one()
        has_threads = "threads" in row
        threads, closed_text = _updated_threads(
            _threads(row.get("threads")), open_value, close_value, stamp, person_key,
        )
        held_mood, held_cause = current_mood(row, now=stamp)
        current_interests = [str(item) for item in (row["interests"] or [])]
        new_mood = mood or held_mood
        new_interests = _updated_interests(current_interests, add_value, drop_value)
        person_column = await _has_person_column(connection)
        if person_key is not None and not person_column:
            raise ValueError("This database cannot scope a note to a person yet.")
        journal_id = int(await connection.scalar(text(
            "INSERT INTO bee_journal (bee_id, kind, text, run_id, created_at, importance"
            + (", person_key" if person_column else "")
            + ") VALUES (:bee, :kind, :text, :run_id, :created_at, :importance"
            + (", :person" if person_column else "")
            + ") RETURNING id"
        ), {
            "bee": bee_id, "kind": kind, "text": value, "run_id": run_id,
            "created_at": stamp, "importance": importance,
            **({"person": person_key} if person_column else {}),
        }))
        await connection.execute(text("""
            DELETE FROM bee_journal
            WHERE bee_id = :bee AND id NOT IN (
                SELECT id FROM bee_journal
                WHERE bee_id = :bee ORDER BY id DESC LIMIT :limit
            )
        """), {"bee": bee_id, "limit": JOURNAL_LIMIT})
        await connection.execute(text("""
            UPDATE bee_life
            SET mood = :mood, interests = CAST(:interests AS text[]), updated_at = :stamp
            WHERE bee_id = :bee
        """), {
            "mood": new_mood, "interests": new_interests, "stamp": stamp,
            "bee": bee_id,
        })
        if "mood_at" in row and (mood or new_mood != row["mood"]):
            await connection.execute(text("""
                UPDATE bee_life SET mood_cause = :cause, mood_at = :stamp WHERE bee_id = :bee
            """), {
                "cause": clip(value, MOOD_CAUSE_CHARS) if mood else held_cause,
                "stamp": stamp, "bee": bee_id,
            })
        if has_threads and (open_value or close_value):
            await connection.execute(text("""
                UPDATE bee_life SET threads = CAST(:threads AS jsonb) WHERE bee_id = :bee
            """), {"threads": json.dumps(threads), "bee": bee_id})
    return {
        "ok": True,
        "journal_id": journal_id,
        "mood": new_mood,
        "interests": new_interests,
        "threads": [item["text"] for item in threads],
        "closed_thread": closed_text,
    }


async def _has_person_column(connection: Any) -> bool:
    """Whether ``bee_journal.person_key`` exists (0064); cached once it does."""
    global _PERSON_COLUMN
    if _PERSON_COLUMN:
        return True
    found = bool(await connection.scalar(text("""
        SELECT EXISTS (
            SELECT 1 FROM information_schema.columns
            WHERE table_schema = current_schema() AND table_name = 'bee_journal'
              AND column_name = 'person_key'
        )
    """)))
    _PERSON_COLUMN = found
    return found


_PERSON_COLUMN = False


_WORD = re.compile(r"[\w']{3,}", re.UNICODE)
_STOP = frozenset({
    "the", "and", "for", "with", "that", "this", "you", "your", "are", "was", "were",
    "from", "have", "has", "not", "but", "they", "them", "what", "when", "will", "into",
    "about", "only", "one", "all", "any", "out", "ran", "run", "its", "it's", "our",
    "og", "det", "den", "der", "som", "til", "med", "har", "ikke", "jeg", "for",
})


def _words(value: str) -> set[str]:
    return {w for w in (m.lower() for m in _WORD.findall(value or "")) if w not in _STOP}


def salience(
    item: dict[str, Any], focus_words: set[str], *, now: datetime,
) -> float:
    """Recency (exponential decay) + importance + relevance to the current focus, each 0..1."""
    moment = item.get("created_at")
    hours = 0.0
    if isinstance(moment, datetime):
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        hours = max(0.0, (now - moment).total_seconds() / 3600)
    recency = math.pow(0.5, hours / RECALL_HALF_LIFE_HOURS)
    importance = (int(item.get("importance") or 2) - 1) / 4
    relevance = 0.0
    if focus_words:
        words = _words(str(item.get("text") or ""))
        if words:
            relevance = len(words & focus_words) / math.sqrt(len(words) * len(focus_words))
    return recency + importance + 2 * min(1.0, relevance)


async def recall(
    engine: AsyncEngine | None,
    bee_id: str,
    *,
    focus: str | None = None,
    now: datetime | None = None,
    audience: Any = None,
    exclude_run_kinds: tuple[str, ...] = (),
) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
    """The bee's life, its newest notes and older notes recalled by salience, for ``audience``."""
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    life = await get_life(
        engine, bee_id, journal_limit=JOURNAL_LIMIT, audience=audience, now=current,
        exclude_run_kinds=exclude_run_kinds,
    )
    journal = life["journal"]
    recent = journal[:PROMPT_JOURNAL_LIMIT]
    older = journal[PROMPT_JOURNAL_LIMIT:]
    focus_words = _words(focus or "")
    scored = sorted(
        older, key=lambda item: salience(item, focus_words, now=current), reverse=True,
    )[:RECALL_LIMIT]
    # Present recalled memories oldest first, like remembering a sequence.
    recalled = sorted(scored, key=lambda item: item["id"])
    return life, recent, recalled


async def life_block(
    engine: AsyncEngine | None, bee_id: str, *, now: datetime | None = None,
    tool_hint: bool = False, focus: str | None = None, audience: Any = None,
    skip_empty: bool = False, exclude_run_kinds: tuple[str, ...] = (),
) -> str:
    """The system-prompt block that carries a bee's stream of experience into a run.

    In order: the time now and since it last acted, mood and interests, the story so
    far, what is on its mind (open threads), its newest notes, and older memories
    recalled for ``focus`` (what this run is about). ``audience`` is the person the run or
    chat is for: household notes plus theirs, never another person's (None: household only).
    ``exclude_run_kinds`` hides notes written by runs of those automation kinds.
    """
    if audience is EVERYONE:
        raise ValueError("A prompt is always written for one audience, never for everyone.")
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    life, recent, recalled = await recall(
        engine, bee_id, focus=focus, now=current, audience=audience,
        exclude_run_kinds=exclude_run_kinds,
    )
    if skip_empty and not (recent or life.get("story") or life.get("threads")):
        return ""
    interests = ", ".join(life["interests"]) if life["interests"] else "nothing yet"
    last = recent[0].get("created_at") if recent else None
    lines = [
        f"It is {current.strftime('%A %d %B %Y, %H:%M')} UTC. "
        + (f"You last acted {relative_time(last, now=current)}." if last
           else "This is the start of your history."),
        f"About you: mood {life['mood']}"
        + (f" ({life['mood_cause']})" if life.get("mood_cause") else "")
        + f". You care about: {interests}.",
    ]
    story = str(life.get("story") or "").strip()
    if story:
        lines.append("Your story so far, in your own words:")
        lines.append(story)
    threads = life.get("threads") or []
    if threads:
        lines.append("On your mind (open threads you are carrying):")
        for item in threads:
            since = item.get("since")
            moment = None
            if isinstance(since, str):
                try:
                    moment = datetime.fromisoformat(since)
                except ValueError:
                    moment = None
            lines.append(f"- {item['text']} (since {relative_time(moment, now=current)})")
    lines.append("Your last notes, newest first:")
    if recent:
        for item in recent:
            stamp = relative_time(item.get("created_at"), now=current)
            lines.append(f"- {item['kind']}: {item['text']} ({stamp})")
    else:
        lines.append("(no notes yet)")
    if recalled:
        lines.append("Older memories that may matter now:")
        for item in recalled:
            stamp = relative_time(item.get("created_at"), now=current)
            lines.append(f"- {item['kind']}: {item['text']} ({stamp})")
    lines.append(LIFE_BLOCK_SUFFIX)
    if tool_hint:
        lines.append(LIFE_TOOL_HINT)
    return "\n".join(lines)


def clip(value: Any, limit: int) -> str:
    """One line of at most ``limit`` characters, ending in an ellipsis when cut."""
    text_value = " ".join(str(value or "").split())
    if len(text_value) <= limit:
        return text_value
    return text_value[: max(0, limit - 1)].rstrip() + "…"


async def record(
    engine: AsyncEngine | None,
    bee_id: str | None,
    kind: str,
    note_text: str,
    *,
    run_id: int | None = None,
    importance: int | None = None,
    person_key: str | None = None,
) -> int | None:
    """Journal one runtime-written note for a bee; never raises.

    The runner calls this after every run, team turn and pet chat so the bee's history
    is complete even when it never calls ``life.note`` itself. A missing database,
    table or bee is logged and ignored: a run never fails over its journal.
    """
    if engine is None or not bee_id:
        return None
    value = clip(note_text, NOTE_LIMIT)
    if not value:
        return None
    try:
        result = await add_note(
            engine, bee_id, kind, value, run_id=run_id, importance=importance,
            person_key=person_key,
        )
    except Exception:  # noqa: BLE001 - the journal is best-effort for the runtime
        LOGGER.debug("Could not journal a %s note for bee %s", kind, bee_id, exc_info=True)
        return None
    return int(result["journal_id"])


async def unfolded_notes(
    engine: AsyncEngine | None, bee_id: str, *, limit: int = FOLD_BATCH,
    exclude_run_kinds: tuple[str, ...] = (),
) -> tuple[str, int, list[dict[str, Any]]]:
    """The story, its fold mark and the oldest notes older than the prompt window."""
    if engine is None:
        return "", 0, []
    try:
        async with engine.connect() as connection:
            row = (await connection.execute(text("""
                SELECT story, story_through FROM bee_life WHERE bee_id = :bee
            """), {"bee": bee_id})).mappings().first()
            story = str((row or {}).get("story") or "")
            through = int((row or {}).get("story_through") or 0)
            # Only household notes become the story: every audience reads it.
            household = (
                "AND person_key IS NULL " if await _has_person_column(connection) else ""
            )
            run_filter = _run_kind_filter(exclude_run_kinds)
            rows = (await connection.execute(text(f"""
                SELECT id, kind, text, created_at FROM bee_journal
                WHERE bee_id = :bee AND id > :through {household}{run_filter}AND id NOT IN (
                    SELECT id FROM bee_journal WHERE bee_id = :bee
                    ORDER BY id DESC LIMIT :window
                )
                ORDER BY id ASC LIMIT :limit
            """), {
                "bee": bee_id, "through": through,
                "window": PROMPT_JOURNAL_LIMIT, "limit": int(limit),
                **({"exclude_kinds": list(exclude_run_kinds)} if exclude_run_kinds else {}),
            })).mappings().all()
    except (SQLAlchemyError, OSError, AttributeError, TypeError):
        return "", 0, []
    return story, through, [dict(item) for item in rows]


async def fold_story(
    engine: AsyncEngine | None,
    bee_id: str,
    write: Callable[[str, str], Awaitable[str]],
    *,
    threshold: int = FOLD_THRESHOLD,
    now: datetime | None = None,
    exclude_run_kinds: tuple[str, ...] = (),
) -> bool:
    """Fold notes older than the prompt window into the bee's story.

    ``write(prompt, content)`` is the model call; it returns the rewritten story. Nothing
    happens until ``threshold`` notes wait outside the prompt window, so a fold costs one
    model call every couple of dozen notes. ``exclude_run_kinds`` keeps notes written by
    runs of those automation kinds out of the fold. Returns True when the story was rewritten.
    """
    story, through, notes = await unfolded_notes(
        engine, bee_id, exclude_run_kinds=exclude_run_kinds,
    )
    if engine is None or len(notes) < threshold:
        return False
    lines = [
        f"- {item['kind']} ({_stamp(item.get('created_at'))}): {item['text']}"
        for item in notes
    ]
    content = (
        "Your story so far:\n" + (story.strip() or "(nothing yet)")
        + "\n\nOlder journal notes to fold in, oldest first:\n" + "\n".join(lines)
    )
    try:
        rewritten = await write(STORY_PROMPT, content)
    except Exception:  # noqa: BLE001 - a failed fold leaves the journal as it is
        LOGGER.debug("Could not fold the story of bee %s", bee_id, exc_info=True)
        return False
    value = str(rewritten or "").strip()
    if not value:
        return False
    if len(value) > STORY_LIMIT:
        value = value[: STORY_LIMIT - 1].rstrip() + "…"
    newest = max(int(item["id"]) for item in notes)
    stamp = now or datetime.now(timezone.utc)
    async with engine.begin() as connection:
        await connection.execute(
            text("SELECT pg_advisory_xact_lock(hashtext(:key))"),
            {"key": f"hive:life:{bee_id}"},
        )
        await connection.execute(text("""
            INSERT INTO bee_life (bee_id, interests, mood)
            VALUES (:bee, CAST(:interests AS text[]), :mood)
            ON CONFLICT (bee_id) DO NOTHING
        """), {
            "bee": bee_id,
            "interests": list(SEEDED_INTERESTS.get(bee_id, ())),
            "mood": DEFAULT_MOOD,
        })
        # A concurrent fold that already moved past these notes wins.
        result = await connection.execute(text("""
            UPDATE bee_life
            SET story = :story, story_through = :through, story_updated_at = :stamp
            WHERE bee_id = :bee AND story_through = :previous
        """), {
            "story": value, "through": newest, "stamp": stamp,
            "bee": bee_id, "previous": through,
        })
    return bool(result.rowcount)


def _stamp(moment: Any) -> str:
    if isinstance(moment, datetime):
        return moment.strftime("%Y-%m-%d %H:%M")
    return "earlier"


async def record_board_posts(
    engine: AsyncEngine | None, bee_id: str, run_id: int | None,
) -> list[int]:
    """Write a ``did`` note for each distinct board thread a social run posted in.

    Returns the new journal ids; a missing board table or database is ignored so the
    run itself never fails over its journal.
    """
    if engine is None or run_id is None:
        return []
    try:
        async with engine.connect() as connection:
            rows = (await connection.execute(text("""
                SELECT DISTINCT ON (p.thread_id) t.topic
                FROM board_posts p
                JOIN board_threads t ON t.id = p.thread_id
                WHERE p.run_id = :run AND p.author_kind = 'bee' AND p.author_ref = :bee
                ORDER BY p.thread_id, p.id
            """), {"run": int(run_id), "bee": bee_id})).all()
    except (SQLAlchemyError, OSError, AttributeError, TypeError):
        return []
    ids: list[int] = []
    for (topic,) in rows:
        entry = f"Posted in '{topic}'"
        if len(entry) > TEXT_LIMIT:
            entry = entry[: TEXT_LIMIT - 1] + "…"
        try:
            result = await add_note(
                engine, bee_id, "did", entry, run_id=run_id,
            )
        except (SQLAlchemyError, ValueError):
            continue
        ids.append(int(result["journal_id"]))
    return ids
