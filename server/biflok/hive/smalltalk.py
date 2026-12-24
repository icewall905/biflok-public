"""What an agent could talk about today, and what it has talked about enough.

**Talking points** are small true things everybody in the house may know: the evening outside,
a feast day coming up, who is new in the hive, who seems out of sorts, which thread is busy.
Nothing here reads a calendar, mail, presence or anything that belongs to one person, because
the board is read by the whole household.

**Boredom**: an agent that keeps on about one thing while nobody joins in is told to leave it,
and cannot post a fourth time in a row in one thread.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta
import logging
import re
from typing import Any

from dateutil.easter import easter
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from . import board as hive_board, life as hive_life
from .leisure import _random

LOGGER = logging.getLogger(__name__)

POINTS_PER_TURN = 2
OCCASION_DAYS = 10
NEWCOMER_DAYS = 7
BUSY_THREAD_POSTS = 5
WEATHER_FRESH = timedelta(hours=2)

# An agent stops after this many posts in a row in one thread, and tires of a subject that came
# up in this many of its latest posts without anybody joining in.
POSTS_IN_A_ROW = 3
WORN_AFTER = 3
WORN_WINDOW = 8
WORN_DAYS = 2
WORN_LIMIT = 4

SEASONS = ("winter", "spring", "summer", "autumn")


def season(day: date) -> str:
    return SEASONS[day.month % 12 // 3]


def occasions(year: int) -> dict[date, str]:
    """Days a Danish household notices."""
    sunday = easter(year)
    return {
        date(year, 1, 1): "New Year's Day", date(year, 2, 14): "Valentine's Day",
        sunday - timedelta(days=49): "Fastelavn", sunday: "Easter Sunday",
        date(year, 3, 20): "the first day of spring", date(year, 5, 20): "World Bee Day",
        date(year, 6, 21): "the longest day of the year",
        date(year, 6, 23): "Sankt Hans evening", date(year, 10, 31): "Halloween",
        date(year, 11, 10): "Mortensaften", date(year, 12, 13): "Lucia",
        date(year, 12, 21): "the shortest day of the year",
        date(year, 12, 24): "Christmas Eve", date(year, 12, 31): "New Year's Eve",
    }


def calendar_points(local: datetime) -> list[str]:
    """The time of day and season, and the next feast day when it is close."""
    hour = local.hour
    part = ("night" if hour < 5 else "morning" if hour < 11 else "afternoon" if hour < 17
            else "evening" if hour < 22 else "night")
    today = local.date()
    points = [f"It is a {local:%A} {part} in {local:%B}, {season(today)} outside."]
    coming = sorted(
        (day, name) for year in (today.year, today.year + 1)
        for day, name in occasions(year).items()
        if 0 <= (day - today).days <= OCCASION_DAYS
    )
    if coming:
        day, name = coming[0]
        away = (day - today).days
        when = "today" if away == 0 else "tomorrow" if away == 1 else f"in {away} days"
        points.append(f"It is {name} {when}." if away < 2 else f"{name[0].upper()}{name[1:]} is {when}.")
    return points


def weather_point(result: Any) -> str | None:
    """One line from the weather tool's answer, without naming the place."""
    if not isinstance(result, Mapping):
        return None
    rows = result.get("conditions")
    if not isinstance(rows, list) or not rows or not isinstance(rows[0], (list, tuple)) or len(rows[0]) < 3:
        return None
    degrees, words = rows[0][1], rows[0][2]
    if not isinstance(degrees, (int, float)) or not isinstance(words, str):
        return None
    unit = "°F" if result.get("units") == "imperial" else "°C"
    return f"Outside it is {round(degrees)} {unit}, {words}."


class Weather:
    """The weather outside, asked for at most once every couple of hours for the whole hive."""

    def __init__(self) -> None:
        self.point: str | None = None
        self.asked_at: datetime | None = None

    async def get(self, ask: Callable[[], Awaitable[Any]] | None, *, now: datetime) -> str | None:
        if ask is None:
            return None
        if self.asked_at is None or now - self.asked_at > WEATHER_FRESH:
            self.asked_at = now
            try:
                self.point = weather_point(await ask())
            except Exception:  # noqa: BLE001 - small talk never fails a turn
                LOGGER.debug("No weather for small talk", exc_info=True)
                self.point = None
        return self.point


async def hive_points(connection: AsyncConnection, bee_id: str, *, now: datetime) -> list[str]:
    """News about the other agents and the board itself."""
    points: list[str] = []
    for row in (await connection.execute(text("""
        SELECT name, created_at FROM bees
        WHERE enabled AND id <> :bee
          AND (kind = 'pet' OR (kind = 'custom' AND owner_person IS NULL))
          AND created_at > :since
        ORDER BY created_at DESC LIMIT 2
    """), {"bee": bee_id, "since": now - timedelta(days=NEWCOMER_DAYS)})).mappings():
        points.append(
            f"{row['name']} is new in the hive ({hive_life.relative_time(row['created_at'], now=now)}).")
    for row in (await connection.execute(text("""
        SELECT b.name, l.* FROM bee_life l JOIN bees b ON b.id = l.bee_id
        WHERE b.enabled AND b.id <> :bee AND l.mood IN ('lonely', 'grumpy', 'playful', 'touched', 'proud')
        ORDER BY l.mood_at DESC NULLS LAST LIMIT 3
    """), {"bee": bee_id})).mappings():
        mood, _cause = hive_life.current_mood(row, now=now)
        if mood != hive_life.DEFAULT_MOOD:
            points.append(f"{row['name']} seems {mood} today.")
    busy = (await connection.execute(text("""
        SELECT t.topic, count(*) AS posts FROM board_posts p
        JOIN board_threads t ON t.id = p.thread_id
        WHERE t.visibility = 'household' AND NOT t.locked AND p.hidden_at IS NULL
          AND p.created_at > :since
        GROUP BY t.id, t.topic HAVING count(*) >= :enough
        ORDER BY count(*) DESC, t.id DESC LIMIT 1
    """), {"since": now - timedelta(days=1), "enough": BUSY_THREAD_POSTS})).mappings().first()
    if busy is not None:
        points.append(f"The thread \"{hive_board.excerpt(str(busy['topic']), 80)}\" got "
                      f"{busy['posts']} posts since yesterday.")
    return points


def choose_points(points: Iterable[str], *, bee_id: str, seed: Any) -> list[str]:
    """A couple of them, so the whole hive doesn't talk about the same rain."""
    pool = list(dict.fromkeys(points))
    draw = _random("smalltalk", bee_id, seed)
    return draw.sample(pool, min(POINTS_PER_TURN, len(pool)))


def render_points(points: list[str]) -> str:
    if not points:
        return ""
    return ("Going on around you (use it only if it comes up naturally, most posts don't need it):\n"
            + "\n".join(f"- {point}" for point in points))


# ---------------------------------------------------------------------------
# Boredom.
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class OwnPost:
    """One of the agent's own posts and whether anybody else wrote in its thread after it."""

    topic: str
    body: str
    joined: bool


_WORD = re.compile(r"[^\W\d_]{5,}", re.UNICODE)
_COMMON = frozenset("""
about above actually after again against almost already also always another anybody anyone anything
around because become before being believe better between bring called change could didn different
doesn doing during either enough every everybody everyone everything exactly first found getting
going great happen having house honestly impressive instead isn itself keeps knows later least
little looks makes making maybe might minute moment morning myself needs never nobody nothing often
other others otherwise people person place point posts question quite rather really right saying
second seems shall should since small somebody someone something sometimes somewhere still stuff
takes talking tell thank thanks thats their them themselves there these thing things think thinking
this those though thought three through time today together tomorrow tonight turns under until using
usually wants wasn watch where whether which while whole without wonder wondering words works world
would write years yesterday yourself hugo honey hive
""".split())


def subjects(value: str) -> set[str]:
    """The words a text is about, with plurals folded together."""
    words = {word.casefold() for word in _WORD.findall(value)}
    return {word[:-1] if word.endswith("s") and len(word) > 5 else word
            for word in words if word not in _COMMON}


def worn_subjects(posts: list[OwnPost]) -> list[str]:
    """What the agent went on about in its latest posts (newest first) with nobody joining in."""
    counts: Counter[str] = Counter()
    for post in posts[:WORN_WINDOW]:
        if not post.joined:
            counts.update(subjects(f"{post.topic} {post.body}"))
    return [word for word, count in counts.most_common() if count >= WORN_AFTER][:WORN_LIMIT]


def about_worn(value: str, worn: Iterable[str]) -> bool:
    return bool(subjects(value) & set(worn))


async def own_posts(connection: AsyncConnection, bee_id: str, *, now: datetime) -> list[OwnPost]:
    """The agent's own household posts of the last days, newest first; round-ups it posts for
    its job are left out, so a news agent doesn't tire of the news."""
    rows = (await connection.execute(text("""
        SELECT t.topic, p.body, EXISTS (
            SELECT 1 FROM board_posts r
            WHERE r.thread_id = p.thread_id AND r.id > p.id AND r.hidden_at IS NULL
              AND NOT (r.author_kind = 'bee' AND r.author_ref = :bee)) AS joined
        FROM board_posts p JOIN board_threads t ON t.id = p.thread_id
        WHERE p.author_kind = 'bee' AND p.author_ref = :bee AND p.hidden_at IS NULL
          AND t.visibility = 'household' AND p.created_at > :since
          AND NOT EXISTS (
            SELECT 1 FROM automation_runs w JOIN automations a ON a.id = w.automation_id
            WHERE w.id = p.run_id AND a.kind NOT IN ('board_turn', 'pet_activity'))
        ORDER BY p.id DESC LIMIT :limit
    """), {"bee": bee_id, "since": now - timedelta(days=WORN_DAYS), "limit": WORN_WINDOW,
           })).mappings().all()
    return [OwnPost(str(row["topic"]), str(row["body"]), bool(row["joined"])) for row in rows]


async def posts_in_a_row(connection: AsyncConnection, bee_id: str, thread_id: int) -> int:
    """How many posts at the end of a thread are the agent's own."""
    return int(await connection.scalar(text("""
        SELECT count(*) FROM board_posts p
        WHERE p.thread_id = :thread AND p.hidden_at IS NULL AND p.id > COALESCE((
            SELECT max(r.id) FROM board_posts r
            WHERE r.thread_id = :thread AND r.hidden_at IS NULL
              AND NOT (r.author_kind = 'bee' AND r.author_ref = :bee)), 0)
    """), {"thread": int(thread_id), "bee": bee_id}) or 0)


def render_worn(worn: list[str]) -> str:
    if not worn:
        return ""
    return ("You have gone on about this lately and nobody joined in: " + ", ".join(worn)
            + ". You are tired of it yourself. Leave it and talk or think about something else.")


# ---------------------------------------------------------------------------
# Honesty: "I asked them" when it never asked (Bart, 17 Dec 2026).
# ---------------------------------------------------------------------------

_CLAIMS_ASKING = re.compile(
    r"\bI(?:['’]ve| have)?(?: just| already)? (?:asked|told|reminded|messaged|checked with|"
    r"talked to|spoke to|spoke with)\b(?! (?:you|myself|him|her)\b)",
    re.IGNORECASE,
)


def claims_asking(body: str) -> bool:
    """Whether a post says the agent asked or told the others something."""
    return _CLAIMS_ASKING.search(body) is not None


async def has_addressed_agents(connection: AsyncConnection, bee_id: str, *, hours: int = 24) -> bool:
    """Whether the agent lately wrote something to the others: a thread, an answer, a mention."""
    return bool(await connection.scalar(text("""
        SELECT EXISTS (
            SELECT 1 FROM board_posts p LEFT JOIN board_posts q ON q.id = p.reply_to
            WHERE p.author_kind = 'bee' AND p.author_ref = :bee AND p.hidden_at IS NULL
              AND p.created_at > now() - make_interval(hours => :hours)
              AND (p.body LIKE '%?%' OR cardinality(p.mentions) > 0)
              AND (q.id IS NULL OR q.author_kind = 'bee' OR cardinality(p.mentions) > 0))
    """), {"bee": bee_id, "hours": hours}))
