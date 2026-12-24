"""Aggregate persisted spans into the latency and failure views the console shows."""

from collections import Counter
import logging
import os

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from .env_aliases import resolve_setting

LOGGER = logging.getLogger("uvicorn.error")

# Only an assist satellite sends a voice turn, so a satellite is what makes one voice.
SATELLITE = "t.messages::jsonb #>> '{context,satellite_id}'"
# The routing decision `conversation.route_turn` recorded for the turn, if it kept one.
ROUTE = "jsonb_array_elements(COALESCE(t.messages::jsonb -> 'diagnostics', '[]'::jsonb))"
# Test scripts speak through satellites with this in their name; no room said those words.
TEST_SATELLITE = "typed_test"
NOT_TEST = f"COALESCE({SATELLITE}, '') NOT LIKE '%{TEST_SATELLITE}%'"
LANE = f"(SELECT d ->> 'lane' FROM {ROUTE} AS d WHERE d ->> 'stage' = 'route.conversation' LIMIT 1)"
# The router's verdict, else the early gate's, else strict mode: a turn the gate silenced
# before the router ran still says why.
REASON = f"""(SELECT COALESCE(d ->> 'reason', CASE WHEN d ->> 'stage' = 'route.mute' THEN 'muted' END)
    FROM {ROUTE} AS d WHERE d ->> 'stage' IN ('route.conversation', 'route.gate', 'route.mute') LIMIT 1)"""
CLASSIFIER = f"(SELECT d ->> 'classifier' FROM {ROUTE} AS d WHERE d ->> 'stage' = 'route.conversation' LIMIT 1)"
# The TV or the music that was playing when the turn arrived, wherever the turn recorded it:
# the gate's own signals carry `media_active`, and so does any later diagnostic of the turn.
MEDIA = """EXISTS (SELECT 1 FROM jsonb_array_elements(
        COALESCE(t.messages::jsonb -> 'diagnostics', '[]'::jsonb)) AS d
    WHERE d ->> 'media_active' = 'true')"""
# The first audio chunk a voice turn sent: `conversation.stream_turn` records the stage
# against the start of the turn, so its duration is what the person waited for.
FIRST_AUDIO = """(SELECT min((s ->> 'duration_ms')::float8) FROM jsonb_array_elements(t.spans) AS s
    WHERE s ->> 'stage' = 'first_audio')"""
# A speaker the household recognises is not unidentified; an unknown one, or a satellite
# that named nobody, is.
IDENTIFIED = frozenset({"recognized"})
# A fallback turn is one nobody addressed and no word named: the model chose what to answer.
# It must not reach for tools, so a day with more than a fifth of them doing so is a warning.
# A handful of turns cannot tell a trend, so the ratio is only judged on a real sample.
FALLBACK_TOOL_RATIO = .2
MIN_FALLBACK_TURNS = 5
ALERT_HOURS = 24
ALERT_SECONDS = 86_400
WARNING_TITLE = "Biflok: fallback voice turns used tools"
ALERT_URL = "BIFLOK_ALERT_NTFY_URL"
ALERT_TOPIC = "BIFLOK_ALERT_NTFY_TOPIC"
ALERT_TOKEN = "BIFLOK_ALERT_NTFY_TOKEN"

VOICE_TURNS = f"""
    SELECT t.id, t.outcome,
        {SATELLITE} AS satellite,
        CASE WHEN t.messages::jsonb ->> 'silent' IN ('true', 'false')
            THEN (t.messages::jsonb ->> 'silent')::boolean END AS silent,
        t.messages::jsonb #>> '{{context,speaker,status}}' AS speaker_status,
        {LANE} AS lane,
        {REASON} AS reason,
        {CLASSIFIER} AS classifier,
        {MEDIA} AS media_active,
        {FIRST_AUDIO} AS first_audio_ms,
        EXISTS (SELECT 1 FROM jsonb_array_elements(t.spans) AS s
                WHERE s ->> 'stage' LIKE 'tool.%') AS tools
    FROM turns t
    WHERE t.created_at >= now() - make_interval(hours => :hours)
        AND {SATELLITE} IS NOT NULL AND {NOT_TEST}
        $SCOPE
    ORDER BY t.id
"""


# The outcomes a `route.conversation` span carries when the routing model was asked; a
# turn the keywords settled never called it, so its span says nothing about the model.
CLASSIFIER_OUTCOMES = ("selected", "rescued", "low_confidence", "timeout", "unavailable")


async def routing_model_latency(engine: AsyncEngine, *, hours: int = 24) -> dict:
    """How long routing took when it asked the routing model, and how often it gave up."""
    async with engine.connect() as connection:
        row = (await connection.execute(text("""
            SELECT count(*) AS samples,
                percentile_cont(.95) WITHIN GROUP (ORDER BY (s ->> 'duration_ms')::float8) AS p95_ms,
                count(*) FILTER (WHERE s ->> 'outcome' IN ('timeout', 'unavailable')) AS failures
            FROM turns t, jsonb_array_elements(t.spans) AS s
            WHERE t.created_at >= now() - make_interval(hours => :hours)
                AND s ->> 'stage' = 'route.conversation' AND s ->> 'outcome' = ANY(:outcomes)
        """), {"hours": hours, "outcomes": list(CLASSIFIER_OUTCOMES)})).mappings().one()
    return {"hours": hours, "samples": row["samples"] or 0, "failures": row["failures"] or 0,
            "p95_ms": round(row["p95_ms"], 2) if row["p95_ms"] is not None else None}


async def stage_summary(engine: AsyncEngine, *, days: int) -> list[dict]:
    async with engine.connect() as connection:
        rows = await connection.execute(text("""
            WITH recent AS (
                SELECT spans FROM turns WHERE created_at >= now() - make_interval(days => :days)
            ), flattened AS (
                SELECT element->>'stage' AS stage,
                       (element->>'duration_ms')::float8 AS duration_ms,
                       element->>'outcome' AS outcome
                FROM recent, jsonb_array_elements(spans) AS element
            )
            SELECT stage,
                   count(*) AS samples,
                   percentile_cont(0.5) WITHIN GROUP (ORDER BY duration_ms) AS p50_ms,
                   percentile_cont(0.95) WITHIN GROUP (ORDER BY duration_ms) AS p95_ms,
                   count(*) FILTER (WHERE outcome <> 'ok') AS failures
            FROM flattened
            WHERE duration_ms >= 0
            GROUP BY stage
            ORDER BY stage
        """), {"days": days})
        return [
            {"stage": row["stage"], "samples": row["samples"],
             "p50_ms": round(row["p50_ms"], 2), "p95_ms": round(row["p95_ms"], 2),
             "failures": row["failures"], "error_rate": round(row["failures"] / row["samples"], 4)}
            for row in rows.mappings()
        ]


async def turn_summary(engine: AsyncEngine, *, days: int) -> dict:
    async with engine.connect() as connection:
        row = (await connection.execute(text("""
            SELECT count(*) AS turns,
                   count(*) FILTER (WHERE outcome <> 'ok') AS failed,
                   percentile_cont(0.5) WITHIN GROUP (ORDER BY duration_ms) AS p50_ms,
                   percentile_cont(0.95) WITHIN GROUP (ORDER BY duration_ms) AS p95_ms
            FROM turns WHERE created_at >= now() - make_interval(days => :days)
        """), {"days": days})).mappings().one()
    turns = row["turns"] or 0
    return {
        "turns": turns,
        "failed": row["failed"] or 0,
        "error_rate": round((row["failed"] or 0) / turns, 4) if turns else 0.0,
        "p50_ms": round(row["p50_ms"], 2) if row["p50_ms"] is not None else None,
        "p95_ms": round(row["p95_ms"], 2) if row["p95_ms"] is not None else None,
    }


def routing_counters(turns: list[dict]) -> dict:
    """What the gate did to a day of voice turns: silence, rescues, fallbacks, hand-offs."""
    silent: Counter = Counter()
    rescued = fallback = fallback_tools = handoffs = 0
    for turn in turns:
        if turn["silent"]:
            silent[turn.get("reason") or "unknown"] += 1
        if turn.get("classifier") == "rescued" and not turn["silent"]:
            rescued += 1
        if turn.get("reason") == "fallback":
            fallback += 1
            fallback_tools += bool(turn.get("tools"))
        if turn.get("outcome") == "handed_off" and (turn.get("speaker_status") or "unknown") not in IDENTIFIED:
            handoffs += 1
    return {
        "silent_turns": sum(silent.values()),
        "silent_by_reason": dict(sorted(silent.items(), key=lambda item: (-item[1], item[0]))),
        "rescued_turns": rescued,
        "fallback_turns": fallback,
        "fallback_tool_turns": fallback_tools,
        "unidentified_handoffs": handoffs,
    }


def percentile(values: list[float], fraction: float) -> float:
    """The value at a fraction of the way through a sample, interpolating between its ends."""
    ordered = sorted(values)
    position = (len(ordered) - 1) * fraction
    low = int(position)
    high = min(low + 1, len(ordered) - 1)
    return round(ordered[low] + (ordered[high] - ordered[low]) * (position - low), 2)


def first_audio_latency(turns: list[dict]) -> list[dict]:
    """How long the person waited to hear something, per route lane."""
    by_lane: dict[str, list[float]] = {}
    for turn in turns:
        if turn.get("first_audio_ms") is not None:
            by_lane.setdefault(turn.get("lane") or "unknown", []).append(float(turn["first_audio_ms"]))
    return [{"lane": lane, "turns": len(samples), "p50_ms": percentile(samples, .5),
             "p95_ms": percentile(samples, .95)}
            for lane, samples in sorted(by_lane.items())]


async def fallback_tool_usage(engine: AsyncEngine, *, hours: int = ALERT_HOURS, scope: str = "",
                              params: dict | None = None) -> dict:
    """The fallback voice turns of the window, and how many of them reached for a tool."""
    counters = await noise_counters(engine, hours=hours, scope=scope, params=params)
    turns, with_tools = counters["fallback_turns"], counters["fallback_tool_turns"]
    return {"hours": hours, "turns": turns, "with_tools": with_tools,
            "ratio": round(with_tools / turns, 4) if turns else 0.0}


def fallback_tool_warning(usage: dict) -> str | None:
    """The warning a day of fallback voice turns deserves, or None when they stayed clean."""
    if usage["turns"] < MIN_FALLBACK_TURNS:
        return None
    if usage["with_tools"] / usage["turns"] <= FALLBACK_TOOL_RATIO:
        return None
    return (f"{usage['with_tools']} of {usage['turns']} fallback voice turns used tools in the last "
            f"{usage['hours']} h ({usage['ratio']:.0%}); the target is at most {FALLBACK_TOOL_RATIO:.0%}.")


def alert_target() -> tuple[str, str, str | None] | None:
    """The ntfy topic a deployment raises its warnings on, or None when it names none."""
    url = resolve_setting(os.environ, "ALERT_NTFY_URL")
    topic = resolve_setting(os.environ, "ALERT_NTFY_TOPIC")
    if not url or not topic:
        return None
    return url, topic, resolve_setting(os.environ, "ALERT_NTFY_TOKEN") or None


async def publish_warning(message: str, *, target: tuple[str, str, str | None] | None = None,
                          transport=None) -> tuple[str, str | None]:
    """Raise one warning, or log it when this deployment has no topic to raise it on."""
    from . import notify  # imported here so reading the counters stays free of the notifiers

    if target is None:
        target = alert_target()
    if target is None:
        LOGGER.warning("Biflok has no alert topic; the warning is logged only: %s", message)
        return "skipped", None
    url, topic, token = target
    return await notify.send_ntfy(url, token, topic, WARNING_TITLE, message, transport=transport)


async def warn_fallback_tools(engine: AsyncEngine, *, hours: int = ALERT_HOURS, scope: str = "",
                              params: dict | None = None, publish=publish_warning) -> dict:
    """Warn when a day's fallback voice turns used tools, and say what was counted either way."""
    usage = await fallback_tool_usage(engine, hours=hours, scope=scope, params=params)
    message = fallback_tool_warning(usage)
    published = await publish(message) if message is not None else None
    return {"usage": usage, "warning": message, "published": published}


def false_wake_rate(turns: list[dict], *, hours: int) -> list[dict]:
    """Silent turns the television or the music explains, per satellite, per hour.

    A wake word fires on a word from the room's speakers, so the interesting count is how
    often a room's satellite went quiet while something was playing in it.
    """
    wakes: Counter = Counter(turn["satellite"] for turn in turns if turn["silent"] and turn.get("media_active"))
    return [{"satellite": satellite, "turns": count, "per_hour": round(count / hours, 3)}
            for satellite, count in sorted(wakes.items(), key=lambda item: (-item[1], item[0]))]


async def noise_counters(engine: AsyncEngine, *, hours: int = 24, scope: str = "",
                         params: dict | None = None) -> dict:
    """Read a window of voice turns and count what the gate did with them.

    `scope` is an optional condition on the `turns` row (the agent API passes its person
    scope); `params` carries its bindings.
    """
    query = VOICE_TURNS.replace("$SCOPE", f"AND {scope}" if scope else "")
    async with engine.connect() as connection:
        rows = await connection.execute(text(query), {"hours": hours, **(params or {})})
        turns = [dict(row) for row in rows.mappings()]
    return {**routing_counters(turns), "false_wakes": false_wake_rate(turns, hours=hours),
            "first_audio": first_audio_latency(turns)}


# The two kinds of speech call the console records, in the order Home lists them.
SPEECH_KINDS = ("stt", "tts")


async def speech_summary(engine: AsyncEngine, hours: int = 24) -> dict:
    """How speech has gone in the window: calls per backend, failures, and how slow they were.

    A window with no calls reports zero calls and no p95 rather than a made-up latency. The
    two blocks are always both present, so a caller can read `["stt"]` without checking.
    """
    async with engine.connect() as connection:
        rows = (await connection.execute(text("""
            SELECT kind,
                   count(*) AS calls,
                   count(*) FILTER (WHERE NOT ok) AS failed,
                   percentile_cont(0.95) WITHIN GROUP (ORDER BY ms) AS p95_ms
            FROM speech_calls
            WHERE created_at >= now() - make_interval(hours => :hours)
            GROUP BY kind
        """), {"hours": hours})).mappings()
        found = {row["kind"]: row for row in rows}
    summary = {}
    for kind in SPEECH_KINDS:
        row = found.get(kind)
        p95 = row["p95_ms"] if row is not None else None
        summary[kind] = {
            "calls": (row["calls"] or 0) if row is not None else 0,
            "failed": (row["failed"] or 0) if row is not None else 0,
            "p95_ms": round(p95, 2) if p95 is not None else None,
        }
    return summary
