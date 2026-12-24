"""Answer a spoken snooze, done or repeat for a reminder a speaker just announced.

The worker that speaks a reminder and the API that hears the reply are separate
processes, so the API cannot read a delivery out of ``RecentTurns``. The jobs table
is the durable record instead: ``notify.record`` writes
``jobs.notify_channel = 'speaker_area:<target>'`` and ``jobs.notified_at`` when a
speaker announces a reminder, and this module reads it back.

Scheduling is not device control, so an acknowledgement goes straight to
``JobQueue`` rather than through the tool executor and keeps working when
``BIFLOK_TOOLS_ENABLED`` is false.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import re
from typing import Literal
import unicodedata
from uuid import NAMESPACE_URL, UUID, uuid5

from sqlalchemy.ext.asyncio import AsyncEngine

from .jobs import JobQueue, NewJob, ORIGIN_AREA, ORIGIN_SATELLITE, SpokenJob, playback_origin

DEFAULT_MINUTES = 10
MINIMUM_MINUTES = 1
MAXIMUM_MINUTES = 1440
MINUTES_PER_HOUR = 60
PUNCTUATION = re.compile(r"[^\w\s]+")
# Spelled without apostrophes: normalise() drops them so "I'm done" reads "im done".
SNOOZE = re.compile(r"^snooze(?: it)?(?: (?:for )?(\d{1,4}) ?(minutes?|mins?|hours?|hrs?))?$")
AGAIN = re.compile(r"^remind me again(?: (?:in|for) (\d{1,4})(?: ?(minutes?|mins?|hours?|hrs?))?)?$")
DONE = frozenset({
    "done", "im done", "ive done it", "i have done it", "finished", "mark it done", "mark done",
    "all done", "its done", "it is done", "thats done", "that is done",
})


@dataclass(frozen=True)
class Phrase:
    """One acknowledgement Biflok can answer without the model."""

    kind: Literal["snooze", "again", "done"]
    minutes: int | None = None


@dataclass(frozen=True)
class Answer:
    """The reply to speak, and the outcome to record on the turn's span."""

    reply: str | None
    outcome: str


def normalise(text: str) -> str:
    """Read a spoken phrase as lowercase words with no punctuation."""
    plain = unicodedata.normalize("NFKC", text).replace("\u2019", "'").casefold().replace("'", "")
    return " ".join(PUNCTUATION.sub(" ", plain).split())


def delay(count: str | None, unit: str | None) -> int:
    """Turn a spoken number and unit into whole minutes within the supported range."""
    if count is None:
        return DEFAULT_MINUTES
    minutes = int(count) * (MINUTES_PER_HOUR if unit and unit.startswith("h") else 1)
    return max(MINIMUM_MINUTES, min(MAXIMUM_MINUTES, minutes))


def parse(text: str) -> Phrase | None:
    """Recognise "snooze", "done" or "remind me again", with an optional delay."""
    command = normalise(text)
    if match := SNOOZE.fullmatch(command):
        return Phrase("snooze", delay(*match.groups()))
    if command in DONE:
        return Phrase("done")
    if match := AGAIN.fullmatch(command):
        return Phrase("again", delay(*match.groups()))
    return None


def delay_words(minutes: int) -> str:
    """Say a delay in whole hours or whole minutes, as the reply names it."""
    if minutes >= MINUTES_PER_HOUR and minutes % MINUTES_PER_HOUR == 0:
        hours = minutes // MINUTES_PER_HOUR
        return f"{hours} hour" + ("" if hours == 1 else "s")
    return f"{minutes} minute" + ("" if minutes == 1 else "s")


def choose(recent: Sequence[SpokenJob], area_id: str | None,
           satellite_id: str | None = None) -> SpokenJob | None:
    """Prefer the reminder announced where the person is standing, else the newest."""
    if not recent:
        return None
    for location in (satellite_id, area_id):
        if not location:
            continue
        target = location.casefold()
        for job in recent:
            if job.target.casefold() == target:
                return job
    return recent[0]


def snooze_key(job_id: int, minutes: int, due_at: datetime) -> UUID:
    """Name one snooze, so an identical repeat inside the same minute is one job."""
    return uuid5(NAMESPACE_URL, f"spoken:{job_id}:{minutes}:{due_at.isoformat(timespec='minutes')}")


async def acknowledge(
    engine: AsyncEngine, turn, phrase: Phrase, person: str, *, now: datetime | None = None,
) -> Answer:
    """Act on a person's newest speaker-delivered reminder, and never on anyone else's."""
    queue = JobQueue(engine)
    job = choose(await queue.spoken_reminders(person), turn.area_id, getattr(turn, "satellite_id", None))
    if job is None:
        # "done" stays harmless: the turn falls through to the model unanswered.
        return Answer(None if phrase.kind == "done" else "There's nothing recent to snooze.",
                      "nothing_recent")
    if phrase.kind == "done":
        if not await queue.acknowledge_reminder(person, job.id):
            return Answer(None, "nothing_recent")
        return Answer("I've marked that reminder as done.", "done")

    minutes = phrase.minutes or DEFAULT_MINUTES
    due_at = ((now or datetime.now(timezone.utc)) + timedelta(minutes=minutes)).replace(
        second=0, microsecond=0,
    )
    _, created = await queue.create(person, NewJob(
        kind="reminder", message=job.message, due_at=due_at,
        idempotency_key=snooze_key(job.id, minutes, due_at),
        origin_satellite=playback_origin(job.target, ORIGIN_SATELLITE),
        # "all" is the house-wide delivery label, not an area to announce in.
        origin_area=(None if job.target == "all"
                     else playback_origin(job.target, ORIGIN_AREA)),
    ))
    words = delay_words(minutes)
    reply = f"Snoozed for {words}." if phrase.kind == "snooze" else f"I'll remind you again in {words}."
    return Answer(reply, "snoozed" if created else "already_snoozed")
