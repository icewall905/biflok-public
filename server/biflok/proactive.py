"""Publish opted-in personal summaries through the durable jobs inbox."""

import asyncio
from datetime import datetime, time, timedelta, timezone
import hashlib
import logging
import os
from uuid import NAMESPACE_URL, uuid5
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from . import caldav, conversation_settings, identity, persisted_keys
from .hive import prompts as hive_prompts
from .settings_store import SecretStorageUnavailable
from .tools.news import HeadlinesArguments, headlines
from .tools.weather import WeatherArguments, weather_tool

logger = logging.getLogger(__name__)
# Morning lines stay code defaults until a household admin overrides them.
MORNING_LINE = "Good morning. You have {count} reminders due today."
MORNING_SECTIONS_LINE = "Good morning. {parts}."
LEGACY_MORNING_BRIEF_ENV = "BIFLOK_PROACTIVE_LEGACY_MORNING_BRIEF"


def legacy_morning_brief_enabled(override: bool | None = None) -> bool:
    """Whether the old proactive.py morning brief path still sends directly.

    The new Morning brief automation is the default. The environment flag (or an
    explicit test override) keeps the old loop path available for one release.
    """
    if override is not None:
        return bool(override)
    value = os.environ.get(LEGACY_MORNING_BRIEF_ENV, "").strip().casefold()
    return value == "true"


def section_names(value) -> list[str] | None:
    """The person's brief section names, lowercased, or None when unset."""
    if not isinstance(value, list):
        return None
    return [item.lower() for item in value if isinstance(item, str)]


def local_due(stamp: datetime, timezone_name: str, time_text: str) -> tuple[datetime, datetime]:
    """The person's local moment and that day's preferred brief due instant."""
    local = stamp.astimezone(ZoneInfo(timezone_name))
    due = datetime.combine(local.date(), time.fromisoformat(time_text), local.tzinfo)
    return local, due


async def brief_sections(connection, person: str, local: datetime) -> dict[str, str]:
    start = datetime.combine(local.date(), time.min, local.tzinfo)
    end = datetime.combine(local.date() + timedelta(days=1), time.min, local.tzinfo)
    rows = (await connection.execute(text("""
        SELECT 'reminders' AS section, s.message AS detail FROM (
            SELECT message, next_run_at AS due FROM schedules
            WHERE person_key = :person AND enabled AND kind IN ('reminder', 'routine')
                AND next_run_at >= :start AND next_run_at < :end
            UNION
            SELECT message, due_at AS due FROM jobs
            WHERE person_key = :person AND kind = 'reminder' AND status <> 'cancelled'
                AND due_at >= :start AND due_at < :end
        ) s
        UNION ALL
        SELECT 'packages', COALESCE(label, carrier || ' ' || number)
        FROM packages WHERE person_key = :person AND status NOT IN ('delivered', 'archived')
            AND eta >= :start AND eta < :end
        UNION ALL
        SELECT 'watches', last_result FROM automations
        WHERE kind = 'watch' AND person_key = :person
            AND last_run_at >= :start - interval '1 day' AND last_result IS NOT NULL
    """), {"person": person, "start": start, "end": end})).mappings()
    result: dict[str, list[str]] = {}
    for row in rows:
        result.setdefault(row["section"], []).append(row["detail"])
    labels = {"reminders": "Reminders", "packages": "Packages expected today", "watches": "Watch updates"}
    return {section: f"{labels[section]} — " + ", ".join(detail[:100] for detail in details[:3])
            for section, details in result.items()}


async def external_section(state, person: str, section: str) -> str | None:
    if state is None:
        return None
    person_profile = lambda: identity.person_settings(state, person)
    try:
        async with asyncio.timeout(8):
            if section == "calendar":
                from .tools.calendar import AgendaArguments, calendar_tools, shared_agenda

                tool, *_ = calendar_tools(
                    caldav.calendar_for(state.db, state.secret_box, person), owner=person,
                    settings=person_profile, fallback=shared_agenda(state),
                )
                result = await tool.handler(AgendaArguments(range="today"))
                events = [event["summary"] for event in result.data.get("events", []) if event["summary"]]
                return "Calendar — " + ", ".join(events[:3]) if events else None
            if section == "news" and state.settings.web_search_url:
                tool = headlines(state.client, str(state.settings.web_search_url), person_profile)
                result = await tool.handler(HeadlinesArguments())
                return "News — " + ", ".join(row["title"] for row in result.data["headlines"][:2])
            if section == "weather":
                prefs, encrypted = await conversation_settings.get(state.db)
                if encrypted and prefs.weather_city:
                    tool = weather_tool(state.client, prefs.weather_city, prefs.weather_language,
                                        prefs.weather_units, state.secret_box.decrypt(encrypted))
                    result = await tool.handler(WeatherArguments(period="current"))
                    _, temperature, condition, _ = result.data["conditions"][0]
                    unit = {"metric": "Celsius", "imperial": "Fahrenheit"}.get(prefs.weather_units, "Kelvin")
                    return f"Weather in {result.data['city']} — {condition}, {temperature} degrees {unit}"
    except (TimeoutError, httpx.HTTPError, LookupError, ValueError, TypeError, AttributeError,
            SecretStorageUnavailable):
        return None
    return None


def brief_idempotency(person: str, feature: str, day: str):
    """The stable idempotency key of one person's brief or digest for one day."""
    return uuid5(NAMESPACE_URL, f"{persisted_keys.PROACTIVE_PREFIX}/{person}/{feature}/{day}")


async def compose_morning_brief(
    connection, engine, state, person: str, local: datetime, timezone_name: str,
    sections_value, *, morning_line: str, morning_sections_line: str,
) -> str:
    """Build one person's morning brief text from the same fixtures the old loop used."""
    count = await connection.scalar(text("""
        SELECT count(*) FROM jobs WHERE person_key = :person AND kind = 'reminder'
            AND status IN ('queued', 'leased')
            AND (due_at AT TIME ZONE :timezone)::date = CAST(:day AS date)
    """), {"person": person, "timezone": timezone_name, "day": local.date()})
    message = hive_prompts.render(morning_line, count=count)
    sections = section_names(sections_value)
    if sections is not None:
        local_sections = await brief_sections(connection, person, local)
        external = [item for item in dict.fromkeys(sections) if item in {"weather", "calendar", "news"}]
        values = await asyncio.gather(*(external_section(state, person, item) for item in external))
        local_sections.update({item: value for item, value in zip(external, values) if value})
        parts = [local_sections[item] for item in dict.fromkeys(sections) if item in local_sections]
        if parts:
            message = hive_prompts.render(
                morning_sections_line, parts=". ".join(parts)
            )[:1000]
    return message


async def schedule_due(engine, now: datetime | None = None, *, state=None,
                       legacy: bool | None = None) -> int:
    stamp = now or datetime.now(timezone.utc)
    legacy_morning = legacy_morning_brief_enabled(legacy)
    if not legacy_morning:
        # Seed the per-person Morning brief automations; the old loop entry below is
        # skipped so the worker never sends both a direct brief and an automation brief.
        from .hive import morning_brief
        try:
            await morning_brief.seed_opted_in(engine, now=stamp)
        except SQLAlchemyError:
            logger.warning("Biflok could not seed the Morning brief automations")
    total = 0
    morning_line = await hive_prompts.get("proactive.morning", engine)
    morning_sections_line = await hive_prompts.get("proactive.morning_sections", engine)
    async with engine.begin() as connection:
        subscriptions = (await connection.execute(text("""
            SELECT p.key, p.timezone, pref.key AS feature, pref.value AS schedule,
                (SELECT value FROM person_preferences
                    WHERE person_key = p.key AND key = 'brief_sections') AS sections
            FROM people p
            JOIN person_preferences pref ON pref.person_key = p.key
            WHERE p.enabled AND pref.key IN ('morning_brief', 'weekly_digest')
                AND pref.value->>'enabled' = 'true'
        """))).mappings().all()
        for row in subscriptions:
            person, feature, schedule = row["key"], row["feature"], row["schedule"]
            if feature == "morning_brief" and not legacy_morning:
                continue
            local = stamp.astimezone(ZoneInfo(row["timezone"]))
            if feature == "weekly_digest" and local.weekday() != schedule["weekday"]:
                continue
            due = datetime.combine(local.date(), time.fromisoformat(schedule["time"]), local.tzinfo)
            if local < due:
                continue
            day = local.date().isoformat()
            idempotency = brief_idempotency(person, feature, day)
            if await connection.scalar(text("""
                SELECT 1 FROM jobs WHERE owner = :person AND idempotency_key = :idempotency
            """), {"person": person, "idempotency": idempotency}):
                continue
            if feature == "morning_brief":
                message = await compose_morning_brief(
                    connection, engine, state, person, local, row["timezone"], row["sections"],
                    morning_line=morning_line, morning_sections_line=morning_sections_line,
                )
            else:
                counts = (await connection.execute(text("""
                    SELECT count(*) FILTER (WHERE status = 'active') AS active,
                        count(*) FILTER (WHERE status = 'pending') AS pending
                    FROM memories WHERE person = :person AND scope = 'person' AND source = 'learned'
                        AND created_at >= :since AND deleted_at IS NULL
                """), {"person": person, "since": stamp - timedelta(days=7)})).mappings().one()
                message = (f"This week I learned {counts['active']} things about you. "
                           f"You have {counts['pending']} suggestions to review under Memory.")
            queued = await connection.scalar(text("""
                INSERT INTO jobs (owner, person_key, due_at, kind, message, idempotency_key, request_hash)
                SELECT :person, :person, :due, 'intention', :message, :idempotency, :digest
                WHERE EXISTS (SELECT 1 FROM people WHERE key = :person AND enabled)
                ON CONFLICT (owner, idempotency_key) DO NOTHING RETURNING id
            """), {"person": person, "due": due, "message": message, "idempotency": idempotency,
                    "digest": hashlib.sha256(message.encode()).digest()})
            total += queued is not None
    return total


async def run(engine, stopping: asyncio.Event, *, state=None) -> None:
    while not stopping.is_set():
        try:
            await schedule_due(engine, state=state)
        except SQLAlchemyError:
            logger.warning("Biflok could not schedule opted-in summaries")
        try:
            await asyncio.wait_for(stopping.wait(), 60)
        except TimeoutError:
            continue
