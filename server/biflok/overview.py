"""What the Home page shows: one person's own day, and the deployment's health.

Two readers, one module. :func:`personal` answers a signed-in person with their greeting,
their assistant, their day, their setup and, for an adult with a hub connected, their
homelab. :func:`operations` answers an administrator with the status of every service, the
counts of the day, the household and the release.

Every block is built on its own and guarded: a source that is down, misconfigured or slow
is a gap in the page, never an error, so opening Home cannot fail because one integration
did. A source this deployment does not have says ``off`` rather than ``down``. The probes
are cached on the app for half a minute, and the slower reads (the forecast, the homelab
brief) for longer, so opening the page costs one round of reads rather than one per card.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import date, datetime, timezone
import inspect
import logging
import math
import os
from time import monotonic, perf_counter
from typing import Any
from zoneinfo import ZoneInfo

import httpx
from fastapi import HTTPException, Request
from mcp.types import TextContent
from sqlalchemy import text

from .env_aliases import resolve_setting
from . import (
    heartbeat,
    accounts, assistants, caldav, conversation_settings, db, identity, llm, matrix_bot, notify,
    persona_self, settings_store, telemetry, voice_id,
)
from .schedules import ScheduleStore
from .tools.calendar import AgendaArguments, calendar_tools, shared_agenda
from .tools.providers.mcp_client import session as mcp_session
from .tools.syndex import NoHub, compact_brief, hub_for_person, parsed
from .tools.weather import WeatherArguments, weather_tool

LOGGER = logging.getLogger("uvicorn.error")

# A probe answers within this long, and is trusted for the next half minute.
PROBE_SECONDS = 3.0
PROBE_CACHE_SECONDS = 30.0
# The whole speech pair asks both backends, so it gets two probes' worth of time.
SPEECH_SECONDS = PROBE_SECONDS * 2
WEATHER_SECONDS = 4.0
WEATHER_CACHE_SECONDS = 900.0
CALENDAR_SECONDS = 5.0
LAB_SECONDS = 5.0
LAB_CACHE_SECONDS = 300.0
LAB_ERROR_SECONDS = 60.0
NO_ANSWER = "It did not answer just now."
MAX_TRAITS = 6
MAX_TOP_ITEMS = 3
FUN_FACTS = (
    "Honey never spoils: jars sealed in Egyptian tombs were still edible.",
    "A day on Venus lasts longer than its year.",
    "Octopuses have three hearts and blue blood.",
    "Ada Lovelace wrote the first published algorithm in 1843.",
    "Bananas are berries, but strawberries are not.",
    "A group of flamingos is called a flamboyance.",
    "The Eiffel Tower grows about 15 cm taller in summer as its iron expands.",
    "Wombats leave cube-shaped droppings.",
)
# The weather description decides the little picture the card draws.
WEATHER_ICONS = (
    ("thunder", "storm"), ("snow", "snow"), ("sleet", "snow"), ("rain", "rain"),
    ("drizzle", "rain"), ("shower", "rain"), ("mist", "fog"), ("fog", "fog"),
    ("haze", "fog"), ("wind", "wind"), ("cloud", "cloud"), ("clear", "sun"), ("sun", "sun"),
)
# When this process started reading the page, which is as long as the API has been up.
STARTED = monotonic()


class Unconfigured(Exception):
    """A source this deployment does not have: the page says off, not down."""


class InFlight:
    """How many conversations this process is answering right now."""

    def __init__(self) -> None:
        self.count = 0

    def __enter__(self) -> "InFlight":
        self.count += 1
        return self

    def __exit__(self, *_exc) -> None:
        self.count = max(0, self.count - 1)


def in_flight(state) -> InFlight:
    """The counter of running conversations, kept on the app so every request shares it."""
    counter = getattr(state, "overview_in_flight", None)
    if not isinstance(counter, InFlight):
        counter = InFlight()
        state.overview_in_flight = counter
    return counter


@asynccontextmanager
async def tracking(state):
    """Count one conversation for as long as it runs, so the overview can say how many are."""
    counter = in_flight(state)
    counter.count += 1
    try:
        yield counter
    finally:
        counter.count = max(0, counter.count - 1)


async def counted(state, stream):
    """Pass a streamed turn through the counter for as long as it is being read."""
    async with tracking(state):
        async for part in stream:
            yield part


def satellite_turns(state) -> int:
    """Voice turns still working at a satellite, which conversation.py keeps per room."""
    running = getattr(getattr(state, "turns", None), "running", None) or {}
    return sum(len(turns) for turns in running.values())


def zone_of(name: str | None) -> ZoneInfo:
    """The zone a person keeps, falling back to UTC rather than failing the page."""
    try:
        return ZoneInfo(name or "UTC")
    except (KeyError, ValueError):
        return ZoneInfo("UTC")


def part_of_day(moment: datetime) -> str:
    """Which part of the day a local time falls in, in the words the greeting uses."""
    if 5 <= moment.hour < 12:
        return "morning"
    if 12 <= moment.hour < 18:
        return "afternoon"
    if 18 <= moment.hour < 22:
        return "evening"
    return "night"


def first_sentence(value: str, limit: int = 200) -> str:
    """One line from an assistant's prompt, for the card that says who is answering."""
    for line in (value or "").splitlines():
        said = " ".join(line.split())
        if said.startswith("You are "):
            # A prompt is written at the assistant; the card speaks about it.
            said = said.removeprefix("You are ")
        if said:
            return said if len(said) <= limit else said[:limit - 3].rstrip() + "..."
    return ""


def icon_for(condition: str | None) -> str:
    """The little picture a weather description draws as."""
    said = str(condition or "").casefold()
    return next((icon for word, icon in WEATHER_ICONS if word in said), "cloud")


def celsius(value: Any, units: str) -> float:
    """A temperature from the provider in Celsius, whatever unit it was asked for."""
    if not isinstance(value, (int, float)):
        raise ValueError("The forecast carried no temperature")
    if units == "imperial":
        return (float(value) - 32) * 5 / 9
    if units == "standard":
        return float(value) - 273.15
    return float(value)


def local_day(moment: datetime, zone: ZoneInfo) -> date:
    """The calendar day an instant falls on where the person lives."""
    return moment.astimezone(zone).date()


def hours_since_midnight(now: datetime, zone: ZoneInfo) -> int:
    """Whole hours since local midnight, at least one, for the windows that count back."""
    local = now.astimezone(zone)
    midnight = local.replace(hour=0, minute=0, second=0, microsecond=0)
    return max(1, math.ceil((local - midnight).total_seconds() / 3600))


def probe(identifier: str, label: str, group: str, state: str = "up", *,
          latency_ms: float | None = None, detail: str | None = None,
          checked_at: datetime | None = None) -> dict:
    """One status pill in the shape the console reads (C3)."""
    return {
        "id": identifier,
        "label": label,
        "group": group,
        "state": state,
        "latency_ms": round(latency_ms, 1) if latency_ms is not None else None,
        "detail": detail,
        "checked_at": (checked_at or datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat(),
    }


async def measured(identifier: str, label: str, group: str,
                   work: Callable[[], Awaitable[tuple[str, str | None]]]) -> dict:
    """Run one probe; whatever it says, the page gets a probe and never an exception.

    A probe's own words are kept to what the console may show: an upstream URL can carry
    a key, so an exception is reported as silence rather than as its message.
    """
    started = perf_counter()
    try:
        word, detail = await work()
    except Unconfigured as error:
        return probe(identifier, label, group, "off", latency_ms=(perf_counter() - started) * 1000,
                     detail=str(error) or None)
    except Exception:  # noqa: BLE001 - one source must never fail the page
        LOGGER.warning("The overview's %s probe failed", identifier)
        return probe(identifier, label, group, "down", latency_ms=(perf_counter() - started) * 1000,
                     detail=NO_ANSWER)
    return probe(identifier, label, group, word, latency_ms=(perf_counter() - started) * 1000,
                 detail=detail)


async def block(work: Callable[[], Awaitable[Any]]) -> Any | None:
    """Build one block of the page; a source that fails is a gap, not an error."""
    try:
        return await work()
    except Exception:  # noqa: BLE001 - the page shows a muted line instead of failing
        LOGGER.warning("An overview block could not be built")
        return None


async def call_speech_probe(func, state) -> tuple[dict, dict]:
    """Call the speech backend's module-level probe the way its signature asks.

    The speech module offers ``probe`` either with the app's state or with the settings
    and the secret box, so the wrapper reads which of the two this deployment has.
    """
    positional = [parameter for parameter in inspect.signature(func).parameters.values()
                  if parameter.kind in (parameter.POSITIONAL_ONLY, parameter.POSITIONAL_OR_KEYWORD)]
    if len(positional) >= 2:
        return await func(state.settings, state.secret_box)
    return await func(state)


async def voice_probes(state) -> tuple[dict, dict]:
    """The STT and TTS probes, from the speech backend workstream A ships.

    The import waits for this call so the overview reads the same whether or not the
    speech backend is installed; a deployment without it shows both as off.
    """
    try:
        from .speech import probe as speech_probe
    except ImportError:
        LOGGER.warning("The speech backend is not installed; the voice probes are off")
        return (probe("voice.stt", "Speech to text", "voice", "off", detail="Speech is not configured."),
                probe("voice.tts", "Text to speech", "voice", "off", detail="Speech is not configured."))
    return await call_speech_probe(speech_probe, state)


async def speech_pair(state) -> tuple[dict, dict]:
    """The speech probes, or two down probes when the backend cannot say."""
    try:
        async with asyncio.timeout(SPEECH_SECONDS):
            return await voice_probes(state)
    except Exception:  # noqa: BLE001 - two pills go down, the page still loads
        LOGGER.warning("The speech probes could not be read")
        return (probe("voice.stt", "Speech to text", "voice", "down", detail=NO_ANSWER),
                probe("voice.tts", "Text to speech", "voice", "down", detail=NO_ANSWER))


async def _database_probe(state) -> tuple[str, str | None]:
    async with asyncio.timeout(PROBE_SECONDS):
        async with state.db.connect() as connection:
            await connection.execute(text("SELECT 1"))
    return "up", "PostgreSQL answered."


async def _worker_probe(state) -> tuple[str, str | None]:
    """The worker is well when it was heard from and nothing due has waited five minutes on it."""
    async with asyncio.timeout(PROBE_SECONDS):
        async with state.db.connect() as connection:
            silent = await connection.scalar(text("""
                SELECT extract(epoch FROM now() - (value->>'at')::timestamptz) FROM settings WHERE key = :key
            """), {"key": heartbeat.KEY})
            overdue = await connection.scalar(text("""
                SELECT count(*) FROM jobs
                WHERE status IN ('queued', 'leased') AND due_at < now() - interval '5 minutes'
            """))
    if silent is not None and silent > heartbeat.STALE_SECONDS:
        return "down", f"The worker was last heard from {silent / 60:.0f} minutes ago."
    if overdue:
        return "degraded", f"{overdue} due job(s) have waited over five minutes."
    return "up", "Nothing due is waiting."


async def _release_probe(state) -> tuple[str, str | None]:
    return "up", resolve_setting(os.environ, "RELEASE", "local")


async def model_probe(state, backend) -> tuple[str, str | None]:
    """Ask a model endpoint which models it serves, and whether it serves the saved one."""
    base = str(backend.url).rstrip("/")
    url = f"{base}/models" if base.endswith("/v1") else f"{base}/v1/models"
    headers = {}
    if backend.api_key is not None:
        headers["Authorization"] = f"Bearer {backend.api_key.get_secret_value()}"
    async with asyncio.timeout(PROBE_SECONDS):
        async with httpx.AsyncClient(
            timeout=PROBE_SECONDS, trust_env=False, headers=headers,
            transport=getattr(state, "overview_transport", None),
        ) as client:
            response = await client.get(url)
    if response.status_code in settings_store.REJECTED:
        return "down", f"The endpoint refused the key ({response.status_code})."
    if not response.is_success:
        return "down", f"The endpoint answered {response.status_code}."
    try:
        body = response.json()
        rows = [item for item in body.get("data") or [] if isinstance(item, dict)]
        # llama-swap and vLLM also answer to a model's aliases, which they list beside its name.
        listed = {str(name) for item in rows for name in (item.get("id"), *(item.get("aliases") or []))}
    except (ValueError, AttributeError):
        return "degraded", "The endpoint answered with something unreadable."
    if backend.model not in listed and not await answers_to(state, base, backend, frozenset(listed), headers):
        return "degraded", f"It does not list {backend.model}."
    return "up", backend.model


async def answers_to(state, base: str, backend, listed: frozenset[str], headers: dict) -> bool:
    """Whether a server answers to a name it does not list: some take any name. One token
    settles it, and is asked for again only when the list changes."""
    known = getattr(state, "model_names", None)
    if known is None:
        known = state.model_names = {}
    key = (base, backend.model, listed)
    if key not in known:
        url = f"{base}/chat/completions" if base.endswith("/v1") else f"{base}/v1/chat/completions"
        async with httpx.AsyncClient(timeout=PROBE_SECONDS, trust_env=False, headers=headers,
                                     transport=getattr(state, "overview_transport", None)) as client:
            response = await client.post(url, json={
                "model": backend.model, "max_tokens": 1, "messages": [{"role": "user", "content": "Hi"}]})
        if response.status_code >= 500:
            return False
        known[key] = response.is_success
    return known[key]


async def _primary_probe(state) -> tuple[str, str | None]:
    return await model_probe(state, state.settings.primary)


async def _fallback_probe(state) -> tuple[str, str | None]:
    if state.settings.fallback is None:
        raise Unconfigured("No fallback model is set.")
    return await model_probe(state, state.settings.fallback)


async def _routing_probe(state) -> tuple[str, str | None]:
    """The routing model, with how it has answered for a day beside it."""
    settings = state.settings
    if settings.routing is None:
        word, detail = "up", f"Runs on the primary ({settings.primary.model})."
    else:
        word, detail = await model_probe(state, settings.routing)
    try:
        async with asyncio.timeout(PROBE_SECONDS):
            summary = await telemetry.routing_model_latency(state.db, hours=24)
    except Exception:  # noqa: BLE001 - the endpoint's answer is still worth showing
        summary = None
    if summary and summary["samples"]:
        detail = f"{detail} p95 {summary['p95_ms']:.0f} ms over {summary['samples']} asks in 24 h."
    elif summary:
        detail = f"{detail} No routing asks in 24 h."
    return word, detail


async def _voice_id_probe(state) -> tuple[str, str | None]:
    """The Speaker ID backend, read through the same client the console's pages use."""
    stored = await settings_store.read_voice_id(state.db, state.secret_box)
    if not stored.backend_url:
        raise Unconfigured("No Speaker ID backend is set.")
    client = voice_id.Backend(
        stored.backend_url, stored.token.get_secret_value() if stored.token else None,
        transport=getattr(state, "overview_transport", None),
    )
    async with asyncio.timeout(PROBE_SECONDS):
        await client.info()
    return "up", stored.backend_url


async def _home_assistant_probe(state) -> tuple[str, str | None]:
    """Home Assistant's read-only API root, which needs nothing from the house itself."""
    stored = await settings_store.read_home_assistant(state.db, state.secret_box)
    if not stored.url:
        raise Unconfigured("No Home Assistant is connected.")
    if stored.token is None:
        return "degraded", "The URL is saved, but no access token is."
    async with asyncio.timeout(PROBE_SECONDS):
        async with httpx.AsyncClient(
            base_url=stored.url, verify=stored.verify_tls, timeout=PROBE_SECONDS, trust_env=False,
            headers={"Authorization": f"Bearer {stored.token.get_secret_value()}"},
            transport=getattr(state, "overview_transport", None),
        ) as client:
            response = await client.get("/api/")
    if response.status_code in settings_store.REJECTED:
        return "down", settings_store.REJECTED_MESSAGE
    if not response.is_success:
        return "down", f"Home Assistant answered {response.status_code}."
    return "up", "Home Assistant answered."


async def _bridge_probe(state) -> tuple[str, str | None]:
    stored = await settings_store.read_home_assistant(state.db, state.secret_box)
    if not stored.url or stored.token is None:
        raise Unconfigured("Home Assistant is not connected.")
    connected = state.bridge.active_connections
    if connected <= 0:
        return "down", "No bridge is connected."
    return "up", f"{connected} bridge(s) connected."


async def _home_control_probe(state) -> tuple[str, str | None]:
    _, control = await settings_store.public_home_assistant_sections(state.db)
    if not control.get("enabled"):
        raise Unconfigured("Device control is switched off.")
    return "up", f"The {control.get('mode')} policy is in force."


async def _channels_probe(state) -> tuple[str, str | None]:
    listed = await notify.public_channels(state.db)
    troubled = sorted({row["channel"] for row in listed["degraded"] + listed["refusing"]})
    if troubled:
        return "degraded", f"{', '.join(troubled[:4])} need attention."
    return "up", "No channel is out of the routing."


async def _matrix_probe(state) -> tuple[str, str | None]:
    stored = await matrix_bot.read_matrix_bot(state.db, state.secret_box)
    if not stored.enabled or not stored.url:
        raise Unconfigured("The Matrix bot is switched off.")
    if stored.token is None:
        return "degraded", "The bot is switched on, but no access token is stored."
    return "up", f"Signs in as {stored.user_id or stored.username}."


# The worker reads every mailbox every few minutes; one this far behind is not being read.
MAIL_LATE_MINUTES = 60


async def _mail_probe(state) -> tuple[str, str | None]:
    async with asyncio.timeout(PROBE_SECONDS):
        async with state.db.connect() as connection:
            total, late = (await connection.execute(text("""
                SELECT count(*), count(*) FILTER (WHERE synced IS NULL
                                                  OR synced < now() - make_interval(mins => :late))
                FROM (SELECT a.id, max(c.synced_at) AS synced FROM person_accounts a
                      LEFT JOIN mail_cache_state c ON c.account_id = a.id
                      WHERE a.kind = 'imap' AND a.enabled GROUP BY a.id) boxes
            """), {"late": MAIL_LATE_MINUTES})).one()
    if not total:
        raise Unconfigured("Nobody has connected a mailbox.")
    if late:
        return "down" if late == total else "degraded", f"{late} of {total} mailboxes were not read for an hour."
    return "up", f"{total} mailbox(es) read within the hour."


async def _calendar_probe(state) -> tuple[str, str | None]:
    async with asyncio.timeout(PROBE_SECONDS):
        async with state.db.connect() as connection:
            total, tested = (await connection.execute(text("""
                SELECT count(*), count(verified_at) FROM person_accounts
                WHERE kind = 'caldav' AND enabled
            """))).one()
    if not total:
        raise Unconfigured("Nobody has connected a calendar.")
    if tested < total:
        return "degraded", f"{total - tested} of {total} calendars never passed their test."
    return "up", f"{total} calendar(s) connected."


def endpoint_name(url) -> str:
    """A configured endpoint's host, which is what the console shows and never its key."""
    return f"{url.host}:{url.port}" if getattr(url, "port", None) else str(url.host)


async def _web_search_probe(state) -> tuple[str, str | None]:
    if state.settings.web_search_url is None:
        raise Unconfigured("No web search endpoint is configured.")
    return "up", endpoint_name(state.settings.web_search_url)


async def _browser_probe(state) -> tuple[str, str | None]:
    if state.settings.browser_url is None:
        raise Unconfigured("No browser is configured.")
    return "up", endpoint_name(state.settings.browser_url)


async def _mcp_probe(state) -> tuple[str, str | None]:
    servers = state.settings.mcp_servers or {}
    if not servers:
        raise Unconfigured("No MCP servers are configured.")
    failed = len(getattr(state, "tool_errors", ()) or ())
    if failed:
        return "degraded", f"{len(servers)} configured; {failed} could not be registered."
    return "up", f"{len(servers)} configured."


async def probes(state) -> list[dict]:
    """Every status pill, each measured on its own so no source can fail the page."""
    measured_probes = await asyncio.gather(
        measured("core.database", "Database", "core", lambda: _database_probe(state)),
        measured("core.worker", "Worker", "core", lambda: _worker_probe(state)),
        measured("core.release", "Release", "core", lambda: _release_probe(state)),
        measured("model.primary", "Primary model", "models", lambda: _primary_probe(state)),
        measured("model.fallback", "Fallback model", "models", lambda: _fallback_probe(state)),
        measured("model.routing", "Routing model", "models", lambda: _routing_probe(state)),
        speech_pair(state),
        measured("voice.voice_id", "Speaker ID", "voice", lambda: _voice_id_probe(state)),
        measured("home.assistant", "Home Assistant", "home", lambda: _home_assistant_probe(state)),
        measured("home.bridge", "Home Assistant bridge", "home", lambda: _bridge_probe(state)),
        measured("home.control", "Device control", "home", lambda: _home_control_probe(state)),
        measured("messaging.channels", "Notification channels", "messaging", lambda: _channels_probe(state)),
        measured("messaging.matrix", "Matrix bot", "messaging", lambda: _matrix_probe(state)),
        measured("messaging.mail", "Mail", "messaging", lambda: _mail_probe(state)),
        measured("messaging.calendar", "Calendars", "messaging", lambda: _calendar_probe(state)),
        measured("lab.web_search", "Web search", "lab", lambda: _web_search_probe(state)),
        measured("lab.browser", "Browser", "lab", lambda: _browser_probe(state)),
        measured("lab.mcp", "MCP servers", "lab", lambda: _mcp_probe(state)),
    )
    rows: list[dict] = []
    for row in measured_probes:
        if isinstance(row, tuple):
            rows.extend(row)
        else:
            rows.append(row)
    return rows


def cached_probes(state) -> list[dict] | None:
    """The probes measured in the last half minute, if there are any."""
    cached = getattr(state, "overview_probes", None)
    if isinstance(cached, tuple) and len(cached) == 2 and cached[0] >= monotonic():
        return cached[1]
    return None


async def services(request: Request, *, fresh: bool = False) -> list[dict]:
    """The status of every source, cached for half a minute unless asked to look again."""
    state = request.app.state
    if not fresh and (cached := cached_probes(state)) is not None:
        return cached
    rows = await probes(state)
    state.overview_probes = (monotonic() + PROBE_CACHE_SECONDS, rows)
    return rows


async def now_block(state) -> dict:
    """What is happening at this moment: conversations, model slots, bridges, due jobs."""
    slots: list[dict] = []
    seen: set[str] = set()
    for role, backend in (("primary", state.settings.primary), ("fallback", state.settings.fallback),
                          ("routing", state.settings.routing)):
        if backend is None:
            continue
        url = str(backend.url).rstrip("/")
        if url in seen:
            continue
        seen.add(url)
        live = llm.endpoint_slots(backend)
        slots.append({"backend": role, "used": live.in_use, "max": live.capacity})
    async with state.db.connect() as connection:
        due = await connection.scalar(text("""
            SELECT count(*) FROM jobs
            WHERE status IN ('queued', 'leased') AND due_at < now() + interval '1 hour'
        """))
    return {
        "in_flight": in_flight(state).count + satellite_turns(state),
        "llm_slots": slots,
        "bridges_connected": state.bridge.active_connections,
        "jobs_due_next_hour": due or 0,
    }


def rounded(value: Any, digits: int = 2) -> float | None:
    return round(value, digits) if value is not None else None


async def today_block(state) -> dict:
    """The day's turns since local midnight, with the speech counters beside them."""
    zone = zone_of(state.settings.timezone)
    hours = hours_since_midnight(datetime.now(timezone.utc), zone)
    async with asyncio.timeout(PROBE_SECONDS * 3):
        async with state.db.connect() as connection:
            row = (await connection.execute(text(f"""
                WITH clock AS (
                    SELECT (date_trunc('day', now() AT TIME ZONE :zone) AT TIME ZONE :zone) AS midnight
                )
                SELECT count(*) AS turns,
                    count(*) FILTER (WHERE t.outcome <> 'ok') AS failed,
                    percentile_cont(.5) WITHIN GROUP (ORDER BY t.duration_ms) AS p50_ms,
                    percentile_cont(.95) WITHIN GROUP (ORDER BY t.duration_ms) AS p95_ms,
                    count(*) FILTER (WHERE t.source = 'stream') AS voice,
                    count(*) FILTER (WHERE t.source = 'console') AS chat,
                    count(*) FILTER (WHERE t.source = 'api') AS api,
                    percentile_cont(.95) WITHIN GROUP (ORDER BY (
                        SELECT min((span ->> 'duration_ms')::float8)
                        FROM jsonb_array_elements(t.spans) AS span
                        WHERE span ->> 'stage' = 'first_token'
                    )) AS first_token_p95_ms
                FROM turns t, clock
                WHERE t.created_at >= clock.midnight AND {telemetry.NOT_TEST}
            """), {"zone": zone.key})).mappings().one()
    turns = row["turns"] or 0
    voice, chat, api = row["voice"] or 0, row["chat"] or 0, row["api"] or 0
    speech = await speech_counts(state)
    return {
        "turns": turns,
        "failed": row["failed"] or 0,
        "by_source": {"voice": voice, "chat": chat, "api": api,
                      "other": max(0, turns - voice - chat - api)},
        "p50_ms": rounded(row["p50_ms"]),
        "p95_ms": rounded(row["p95_ms"]),
        "first_token_p95_ms": rounded(row["first_token_p95_ms"]),
        "overheard": await overheard(state, hours),
        "stt": speech["stt"],
        "tts": speech["tts"],
    }


def speech_part(value: Any) -> dict:
    """One backend's counters, in the shape the card reads."""
    stored = value if isinstance(value, dict) else {}
    return {"calls": int(stored.get("calls") or 0), "failed": int(stored.get("failed") or 0),
            "p95_ms": rounded(stored.get("p95_ms"))}


async def speech_counts(state) -> dict:
    """What the speech backend recorded in the last day, read from the telemetry module."""
    empty = {"stt": speech_part(None), "tts": speech_part(None)}
    summary = getattr(telemetry, "speech_summary", None)
    if summary is None:
        return empty
    try:
        async with asyncio.timeout(PROBE_SECONDS * 2):
            recorded = await summary(state.db, hours=24)
    except Exception:  # noqa: BLE001 - the rest of the day's counts stand on their own
        LOGGER.warning("The speech counters could not be read")
        return empty
    stored = recorded if isinstance(recorded, dict) else {}
    return {"stt": speech_part(stored.get("stt")), "tts": speech_part(stored.get("tts"))}


async def overheard(state, hours: int) -> int:
    """Speech the noise gate decided was not for the assistant, since local midnight."""
    try:
        async with asyncio.timeout(PROBE_SECONDS * 2):
            counters = await telemetry.noise_counters(state.db, hours=hours)
    except Exception:  # noqa: BLE001
        LOGGER.warning("The noise counters could not be read")
        return 0
    return int(counters.get("silent_turns") or 0)


async def hourly_block(state) -> list[dict]:
    """Each hour of today beside the mean of the last seven days at that hour."""
    zone = zone_of(state.settings.timezone)
    async with asyncio.timeout(PROBE_SECONDS * 3):
        async with state.db.connect() as connection:
            rows = await connection.execute(text(f"""
                WITH clock AS (
                    SELECT (date_trunc('day', now() AT TIME ZONE :zone) AT TIME ZONE :zone) AS midnight
                ), hours AS (
                    SELECT generate_series(0, 23) AS hour
                ), today AS (
                    SELECT extract(hour FROM (t.created_at AT TIME ZONE :zone))::int AS hour,
                        count(*) AS turns
                    FROM turns t, clock WHERE t.created_at >= clock.midnight AND {telemetry.NOT_TEST} GROUP BY 1
                ), week AS (
                    SELECT extract(hour FROM (t.created_at AT TIME ZONE :zone))::int AS hour,
                        count(*) AS turns
                    FROM turns t, clock
                    WHERE t.created_at >= clock.midnight - interval '7 days'
                        AND t.created_at < clock.midnight AND {telemetry.NOT_TEST}
                    GROUP BY 1
                )
                SELECT hours.hour AS hour, COALESCE(today.turns, 0) AS turns_today,
                    round(COALESCE(week.turns, 0) / 7.0, 2) AS turns_avg_7d
                FROM hours
                LEFT JOIN today ON today.hour = hours.hour
                LEFT JOIN week ON week.hour = hours.hour
                ORDER BY hours.hour
            """), {"zone": zone.key})
            return [{"hour": row["hour"], "turns_today": row["turns_today"] or 0,
                     "turns_avg_7d": float(row["turns_avg_7d"] or 0)}
                    for row in rows.mappings()]


async def last_7d_block(state) -> list[dict]:
    """Turns and failures for each of the last seven days, oldest first."""
    zone = zone_of(state.settings.timezone)
    async with asyncio.timeout(PROBE_SECONDS * 3):
        async with state.db.connect() as connection:
            rows = await connection.execute(text(f"""
                WITH clock AS (
                    SELECT (date_trunc('day', now() AT TIME ZONE :zone))::date AS today
                ), days AS (
                    SELECT (today - back)::date AS day
                    FROM clock, generate_series(0, 6) AS back
                )
                SELECT days.day AS day, count(t.id) AS turns,
                    count(t.id) FILTER (WHERE t.outcome <> 'ok') AS failed
                FROM days LEFT JOIN turns t
                    ON t.created_at >= (days.day::timestamp AT TIME ZONE :zone)
                    AND t.created_at < ((days.day + 1)::timestamp AT TIME ZONE :zone)
                    AND {telemetry.NOT_TEST}
                GROUP BY days.day ORDER BY days.day
            """), {"zone": zone.key})
            return [{"day": row["day"].isoformat(), "turns": row["turns"] or 0,
                     "failed": row["failed"] or 0} for row in rows.mappings()]


async def household_block(state) -> dict:
    """Who lives here, which rooms can hear the assistant, and who it does not recognise."""
    async with asyncio.timeout(PROBE_SECONDS * 2):
        async with state.db.connect() as connection:
            people = await connection.scalar(text("SELECT count(*) FROM people WHERE enabled"))
            unrecognized = await connection.scalar(text("""
                SELECT count(*) FROM heard_identities h
                LEFT JOIN person_identities i ON i.kind = h.kind AND i.value = h.value
                WHERE h.kind = 'speaker_id' AND i.value IS NULL AND NOT h.dismissed
            """))
    satellites = [
        {"room": entity.area_id or "Unassigned",
         "name": entity_id.split(".", 1)[1].replace("_", " ").strip().title(),
         "online": str(entity.state) not in {"unavailable", "unknown"}}
        for entity_id, entity in state.bridge.states().items()
        if entity_id.startswith("assist_satellite.")
    ]
    satellites.sort(key=lambda row: (row["room"].casefold(), row["name"].casefold()))
    return {"people": people or 0, "satellites": satellites,
            "entities_bridged": sum(state.bridge.sizes().values()),
            "voices_unrecognized": unrecognized or 0}


async def operations(request: Request, *, fresh: bool = False) -> dict:
    """The administrator's half of the Home page: every probe, count and the release."""
    state = request.app.state
    measured_services, now, today, hourly, week, household = await asyncio.gather(
        block(lambda: services(request, fresh=fresh)),
        block(lambda: now_block(state)),
        block(lambda: today_block(state)),
        block(lambda: hourly_block(state)),
        block(lambda: last_7d_block(state)),
        block(lambda: household_block(state)),
    )
    return {
        "services": measured_services or [],
        "now": now,
        "today": today,
        "hourly": hourly,
        "last_7d": week,
        "household": household,
        "release": resolve_setting(os.environ, "RELEASE", "local"),
        "uptime_s": round(monotonic() - STARTED, 1),
    }


async def assistant_block(state, key: str) -> dict:
    """The assistant this person hears, what it sounds like, and how it sees itself."""
    engine = state.db
    config = await db.active_config(engine)
    assistant_id = await assistants.chosen(engine, key)
    described = await assistants.describe(engine, assistant_id)
    name = described[0] if described is not None else (config.get("assistant_name") or "Biflok")
    prompt = described[1] if described is not None else (config.get("system_prompt") or "")
    try:
        traits = await persona_self.SelfStore(engine, assistant_id).list()
    except Exception:  # noqa: BLE001 - a self that cannot be read leaves the rest of the card
        LOGGER.warning("The assistant's self could not be read")
        traits = []
    return {
        "id": assistant_id,
        "name": name,
        "blurb": first_sentence(prompt),
        "voice": await speech_voice(state),
        "self_mood": next((row.text for row in traits if row.section == "mood"), None),
        "traits": [row.text for row in traits if row.section != "mood"][:MAX_TRAITS],
    }


async def speech_voice(state) -> str | None:
    """The voice the speech backend speaks with, when one is saved; never the key."""
    try:
        async with state.db.connect() as connection:
            return await connection.scalar(text(
                "SELECT value ->> 'tts_voice' FROM settings WHERE key = 'speech'"
            ))
    except Exception:  # noqa: BLE001
        return None


def event_moment(value: Any, zone: ZoneInfo) -> datetime | None:
    """An event's start as a moment, reading a whole-day event as its local midnight."""
    try:
        moment = datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None
    return moment.replace(tzinfo=zone) if moment.tzinfo is None else moment


async def next_event(state, key: str, zone: ZoneInfo, now: datetime) -> dict | None:
    """The next thing on this person's calendar today, if their calendar can be read."""
    tool, *_ = calendar_tools(
        caldav.calendar_for(state.db, state.secret_box, key), owner=key,
        settings=lambda: identity.person_settings(state, key), fallback=shared_agenda(state),
    )
    try:
        async with asyncio.timeout(CALENDAR_SECONDS):
            data = (await tool.handler(AgendaArguments(range="today"))).data
    except (TimeoutError, LookupError, ValueError, TypeError, AttributeError):
        return None
    for event in data.get("events") or []:
        start = str(event.get("start") or "")
        summary = event.get("summary") or "Untitled"
        if "T" not in start:
            # A whole-day event belongs to today, so it is still ahead whatever the clock says.
            if start[:10] == now.astimezone(zone).date().isoformat():
                return {"summary": summary, "start": start}
            continue
        moment = event_moment(start, zone)
        if moment is not None and moment >= now:
            return {"summary": summary, "start": start}
    return None


async def personal_day(state, key: str, zone: ZoneInfo, now: datetime) -> dict:
    """What is on today: the next event, the reminders due and what is waiting."""
    async with asyncio.timeout(PROBE_SECONDS * 2):
        async with state.db.connect() as connection:
            counts = (await connection.execute(text("""
                SELECT
                    (SELECT count(*) FROM packages
                        WHERE person_key = :key AND status NOT IN ('delivered', 'archived')) AS packages,
                    (SELECT count(*) FROM automations
                        WHERE kind = 'watch' AND person_key = :key AND status = 'active') AS watches,
                    (SELECT count(*) FROM memories
                        WHERE person = :key AND scope = 'person' AND status = 'pending') AS suggestions
            """), {"key": key})).mappings().one()
    today = now.astimezone(zone).date()
    reminders = sorted(
        (schedule for schedule in await ScheduleStore(state.db).list(key, kinds=("reminder",))
         if schedule.enabled and local_day(schedule.next_run_at, zone) == today),
        key=lambda schedule: schedule.next_run_at,
    )
    return {
        "next_event": await next_event(state, key, zone, now),
        "reminders_due_today": len(reminders),
        "next_reminder": ({"summary": reminders[0].title,
                           "start": reminders[0].next_run_at.astimezone(zone).isoformat()}
                          if reminders else None),
        "packages_on_way": counts["packages"] or 0,
        "active_watches": counts["watches"] or 0,
        "pending_suggestions": counts["suggestions"] or 0,
    }


async def memory_block(state, key: str) -> dict:
    """What the assistant knows about this person: facts, preferences and instructions."""
    async with asyncio.timeout(PROBE_SECONDS * 2):
        async with state.db.connect() as connection:
            row = (await connection.execute(text("""
                SELECT count(*) FILTER (WHERE category = 'fact') AS facts,
                    count(*) FILTER (WHERE category = 'preference') AS preferences
                FROM memories
                WHERE person = :key AND status = 'active' AND deleted_at IS NULL
            """), {"key": key})).mappings().one()
            instructions = await connection.scalar(text("""
                SELECT count(*) FROM person_rules
                WHERE person_key = :key AND status = 'active'
                    AND (valid_until IS NULL OR valid_until > now())
            """), {"key": key})
    return {"facts": row["facts"] or 0, "preferences": row["preferences"] or 0,
            "instructions": instructions or 0}


async def accounts_block(state, key: str) -> list[dict]:
    """The services this person connected, with the last test result and no secret."""
    listed = await accounts.AccountStore(state.db, state.secret_box).list(key)
    return [{"kind": account.kind, "label": account.label,
             "ok": True if account.verified_at is not None else None}
            for account in listed]


async def weather_block(state) -> dict | None:
    """The forecast where the household lives, cached for a quarter of an hour."""
    preferences, sealed = await conversation_settings.get(state.db)
    if not preferences.weather_city or not sealed:
        return None
    wanted = (preferences.weather_city, preferences.weather_language, preferences.weather_units)
    cached = getattr(state, "overview_weather", None)
    if (isinstance(cached, tuple) and len(cached) == 3 and cached[0] >= monotonic()
            and cached[1] == wanted):
        return cached[2]
    key = state.secret_box.decrypt(sealed)
    async with asyncio.timeout(WEATHER_SECONDS):
        current = await weather_tool(
            state.client, preferences.weather_city, preferences.weather_language,
            preferences.weather_units, key,
        ).handler(WeatherArguments(period="current"))
    rows = (current.data or {}).get("conditions") or []
    if not rows:
        return None
    _, temperature, condition, *_ = rows[0]
    found = {"summary": str(condition or "").strip().capitalize() or "Clear",
             "temp_c": round(celsius(temperature, preferences.weather_units), 1),
             "icon": icon_for(condition)}
    state.overview_weather = (monotonic() + WEATHER_CACHE_SECONDS, wanted, found)
    return found


def lab_cache(state) -> dict:
    cache = getattr(state, "overview_lab", None)
    if not isinstance(cache, dict):
        cache = {}
        state.overview_lab = cache
    return cache


def item_title(item: dict) -> str:
    """One open item's line, from whichever of its fields says what it is."""
    return str(item.get("what") or item.get("service") or item.get("host") or "Open item")


def item_ref(item: dict) -> str | None:
    """Where one open item is, for the line under its title."""
    tickets = item.get("tickets") if isinstance(item.get("tickets"), list) else []
    ticket = next((entry for entry in tickets if isinstance(entry, str)), None)
    found = item.get("host") or item.get("service") or ticket
    return str(found) if found else None


def lab_view(brief: dict) -> dict:
    """The hub's brief, winnowed to the counts and the three items the card shows."""
    sections = (compact_brief(brief).get("sections") or {}) if isinstance(brief, dict) else {}
    act = sections.get("act_now") or {}
    needs = sections.get("needs_hugo") or {}
    return {
        "connected": True,
        "act_now": int(act.get("count") or 0),
        "needs_you": int(needs.get("count") or 0),
        "top": [{"title": item_title(item), "ref": item_ref(item)}
                for item in (act.get("items") or [])[:MAX_TOP_ITEMS] if isinstance(item, dict)],
    }


async def lab_block(state, key: str) -> dict | None:
    """The homelab hub's brief, for an adult who connected one; nothing for anyone else."""
    async with state.db.connect() as connection:
        kind = await connection.scalar(text(
            "SELECT kind FROM people WHERE key = :key AND enabled"
        ), {"key": key})
    if kind != "adult":
        return None
    try:
        server = await hub_for_person(state.db, state.secret_box, key)
    except NoHub:
        return None
    except LookupError as error:
        return {"connected": True, "act_now": 0, "needs_you": 0, "top": [], "error": str(error)}
    cache = lab_cache(state)
    cache_key = f"{key}:{server.url}"
    cached = cache.get(cache_key)
    if isinstance(cached, tuple) and cached[0] >= monotonic():
        return cached[1]
    try:
        async with asyncio.timeout(LAB_SECONDS):
            async with mcp_session(server) as connection:
                result = await connection.call_tool("lab_brief", {})
        texts = [item.text for item in result.content if isinstance(item, TextContent)]
        if result.isError:
            raise LookupError("The Syndex hub did not answer just now.")
        brief = dict(result.structuredContent) if result.structuredContent is not None else parsed(texts)
        found = lab_view(brief)
    except Exception:  # noqa: BLE001 - the card says so rather than failing the page
        LOGGER.warning("The homelab brief could not be read")
        found = {"connected": True, "act_now": 0, "needs_you": 0, "top": [],
                 "error": "The Syndex hub did not answer just now."}
        cache[cache_key] = (monotonic() + LAB_ERROR_SECONDS, found)
        return found
    cache[cache_key] = (monotonic() + LAB_CACHE_SECONDS, found)
    return found


async def fun_fact_block(state) -> str | None:
    """A fact for the day, when the household asked for one."""
    preferences, _ = await conversation_settings.get(state.db)
    if not preferences.daily_fun_fact:
        return None
    return FUN_FACTS[datetime.now(timezone.utc).date().toordinal() % len(FUN_FACTS)]


async def personal(request: Request, key: str) -> dict:
    """The signed-in person's half of the Home page: their greeting, day and setup."""
    state = request.app.state
    now = datetime.now(timezone.utc)
    settings = await identity.person_settings(state, key)
    if settings is None:
        raise HTTPException(404, "Person not found")
    zone = zone_of(settings.timezone)
    assistant, today, weather, memory, listed, lab, fun_fact = await asyncio.gather(
        block(lambda: assistant_block(state, key)),
        block(lambda: personal_day(state, key, zone, now)),
        block(lambda: weather_block(state)),
        block(lambda: memory_block(state, key)),
        block(lambda: accounts_block(state, key)),
        block(lambda: lab_block(state, key)),
        block(lambda: fun_fact_block(state)),
    )
    return {
        "greeting": {"name": settings.display_name, "part_of_day": part_of_day(now.astimezone(zone)),
                     "timezone": settings.timezone, "now": now.astimezone(zone).isoformat()},
        "assistant": assistant,
        "today": today,
        "weather": weather,
        "memory": memory,
        "accounts": listed,
        "lab": lab,
        "fun_fact": fun_fact,
    }
