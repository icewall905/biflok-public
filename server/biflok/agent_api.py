"""Log access for coding agents, behind their own bearer token.

The GET routes on `/agent/api` read: no conversation, no settings, and not the
console cookie or the service API key. A wrong token and an unset one both answer
401. The one write is `DELETE /turns/<id>/followup`, which clears a follow-up mark
once the agent has dealt with the turn; it needs a stored full token with **Allow
writes** and is recorded in `api_token_audit`. Tokens come from two places:

- `BIFLOK_AGENT_TOKEN`, the deployment's bootstrap token, which has full scope.
- The Settings page, where administrators create either kind and a Basic account
  creates only a limited one. A limited token reads the person its account is
  linked to; a full token reads every person.

Pass either as `Authorization: Bearer <token>`; `?format=text` prints a log an
agent can read without parsing JSON. Listings clip a turn's text at
`MAX_LIST_TEXT` characters.
"""

import json
import logging
import os
from base64 import b64decode, urlsafe_b64encode
from binascii import Error as Base64Error
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from hmac import compare_digest
from typing import Annotated, Any, Literal, NamedTuple
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, Response
from fastapi.responses import PlainTextResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import AwareDatetime, BaseModel, ConfigDict
from sqlalchemy import select, text, tuple_
from sqlalchemy.ext.asyncio import AsyncConnection

from .env_aliases import resolve_setting
from . import api_tokens, db, followups, home_control, locale_settings, memory_embedding, notify, telemetry
from .hive import actions as hive_actions
from .hive.context import CallContext
from .colony import traces
from .colony.schema import MissionMode, MissionStatus, colony_missions as colony_mission_rows
from .mailtriage import store as mail_triage_store
from .mailtriage.models import ItemSummary, OverviewRange, computed_decision

bearer = HTTPBearer(auto_error=False)
logger = logging.getLogger("uvicorn.error")
MAX_TEXT = 24000
MAX_FIELD = 2000
MAX_LIST_TEXT = 1000
_NO_STORE = {"Cache-Control": "no-store"}


class Access(NamedTuple):
    """What a presented token may read: everything, or one person's logs."""

    scope: Literal["full", "limited"]
    person: str | None
    # A stored token's id, for the audit row of a write; None for the deployment token.
    token_id: int | None = None
    # Only a stored full token with "Allow writes" may write, as on /mcp.
    can_write: bool = False


async def agent_token(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> Access:
    """Accept the deployment token or a stored one; console sessions and the API key do not pass."""
    if credentials is not None:
        presented = credentials.credentials
        expected = request.app.state.settings.agent_token
        if expected is not None and compare_digest(presented.encode(), expected.get_secret_value().encode()):
            return Access("full", None)
        stored = await api_tokens.resolve(request.app.state.db, presented)
        if stored is not None:
            return Access(stored["scope"], stored["person_key"], int(stored["id"]),
                          bool(stored["scope"] == "full" and stored.get("can_write")))
        logger.warning("Biflok refused an agent log request from %s", request.client.host if request.client else "-")
    raise HTTPException(401, "Invalid agent token", headers={"WWW-Authenticate": "Bearer"})


# Checked once on the router so a new endpoint cannot ship unauthenticated; the routes that
# need to know the scope also take `access`, which FastAPI serves from the same call.
router = APIRouter(prefix="/agent/api", dependencies=[Depends(agent_token)])
Scoped = Annotated[Access, Depends(agent_token)]

Limit = Annotated[int, Query(ge=1, le=200)]
Before = Annotated[int, Query(ge=0, description="Return records older than this turn record id.")]
SinceHours = Annotated[int | None, Query(ge=1, le=720, description="Only records this many hours back.")]
Format = Annotated[Literal["json", "text"], Query(alias="format")]
MissionLimit = Annotated[int, Query(ge=1, le=100)]
MissionCursor = Annotated[str | None, Query(min_length=1, max_length=192)]


class AgentMissionSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: UUID
    mode: MissionMode
    status: MissionStatus
    created_at: AwareDatetime
    updated_at: AwareDatetime
    finished_at: AwareDatetime | None


class AgentMissionPage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    collected_at: AwareDatetime
    items: list[AgentMissionSummary]
    next_cursor: str | None


@asynccontextmanager
async def _colony_snapshot(request: Request) -> AsyncIterator[AsyncConnection]:
    async with request.app.state.db.begin() as connection:
        await connection.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        yield connection


async def _collected_at(connection: AsyncConnection) -> datetime:
    instant = (await connection.execute(text("SELECT transaction_timestamp()"))).scalar_one()
    return instant.astimezone(UTC)


def _encode_mission_cursor(item: AgentMissionSummary) -> str:
    return urlsafe_b64encode(json.dumps([item.created_at.isoformat(), str(item.id)]).encode()).decode().rstrip("=")


def _decode_mission_cursor(cursor: str | None) -> tuple[datetime, UUID] | None:
    if cursor is None:
        return None
    if not 1 <= len(cursor) <= 192:
        raise HTTPException(422, "Invalid colony cursor", headers=_NO_STORE)
    try:
        payload = b64decode(cursor + "=" * (-len(cursor) % 4), altchars=b"-_", validate=True)
        values = json.loads(payload)
        if not isinstance(values, list) or len(values) != 2 or not all(isinstance(value, str) for value in values):
            raise ValueError
        stamp, identifier = datetime.fromisoformat(values[0]), UUID(values[1])
        if stamp.tzinfo is None or stamp.utcoffset() is None:
            raise ValueError
        return stamp, identifier
    except (ValueError, Base64Error, OverflowError):
        raise HTTPException(422, "Invalid colony cursor", headers=_NO_STORE) from None


def listed(column: str) -> str:
    """Clip turn text in the database so one page cannot return megabytes."""
    return (f"left({column}, {MAX_LIST_TEXT}) || "
            f"CASE WHEN length({column}) > {MAX_LIST_TEXT} THEN ' …[truncated]' ELSE '' END")


# The routing reason, the silence and the label are read the same way by the console.
ROUTE_REASON, SILENT_TURN, LABEL_FIELDS = db.ROUTE_REASON, db.SILENT_TURN, db.LABEL_FIELDS

TURN_FIELDS = """
    id, turn_id, created_at, source, outcome, duration_ms, revision,
    $INPUT AS input,
    $OUTPUT AS output,
    messages::jsonb #>> '{context,assistant_id}' AS assistant_id,
    messages::jsonb #>> '{context,device_id}' AS device_id,
    COALESCE(
        messages::jsonb #>> '{context,principal,person_key}',
        messages::jsonb #>> '{context,speaker,person}',
        messages::jsonb #>> '{context,user_id}'
    ) AS person,
    EXISTS (SELECT 1 FROM turn_followups f WHERE f.turn_id = turns.id) AS marked,
    $SILENT AS silent,
    $ROUTE_REASON AS route_reason,
    $LABEL_FIELDS,
    $USED_MAIL AS used_mail
""".replace("$INPUT", listed("messages->>'input'")).replace("$OUTPUT", listed("messages->>'output'")) \
    .replace("$SILENT", SILENT_TURN).replace("$ROUTE_REASON", ROUTE_REASON) \
    .replace("$LABEL_FIELDS", LABEL_FIELDS).replace("$USED_MAIL", db.mail_turn())

JOB_FIELDS = """
    id, owner, person_key, kind, message, created_at, due_at, status, attempts,
    delivered_at, notify_status, notified_at, notify_attempts, notify_error, notify_channel,
    schedule_id, acknowledged_at, origin_satellite, origin_area
"""

# What an agent may read of a sent mail row (02 §2.3): never person_key (D9) and never the
# body excerpt or the Postmaster instruction. The body itself is not stored in a listing.
MAIL_SENT_FIELDS = """
    id, account_id, item_id, kind, origin, composed_by, in_reply_to, original_uid,
    original_folder, original_uidvalidity, to_addrs, cc_addrs, bcc_addrs, subject,
    body_chars, message_id, status, error, saved_to_sent, model_name, latency_ms,
    created_by, created_at
"""


# The person a turn was recorded for. Deliberately excludes `context.user_id`, which is a Home
# Assistant user id rather than a person key: a limited token must not match on a foreign id.
TURN_PERSON = """COALESCE(
    messages::jsonb #>> '{context,principal,person_key}',
    messages::jsonb #>> '{context,speaker,person}'
)"""


def scoped(access: Access, expression: str, params: dict) -> str:
    """Hold a limited token to its own person; a full token adds no condition.

    The boundary is the scope, not the person: a limited token without a person is
    refused rather than shown everything.
    """
    if access.scope == "full":
        return ""
    if access.person is None:
        raise HTTPException(403, "This token has no person to read.")
    params["person"] = access.person
    return f"{expression} = :person"


# Mail is private to its owner. A full token acts for no one, so it reads no mail at all: the mail
# routes refuse it, and what mail left in the other logs is blanked (delivery state, timings and
# outcomes stay, which is what debugging needs).
MAIL_REFUSED = "Mail is private to its owner; use that person's own limited token."


def refuse_mail(access: Access) -> None:
    if access.scope == "full":
        raise HTTPException(403, MAIL_REFUSED)


def hide_mail_turn(access: Access, row: Any) -> dict:
    """One turn row, without its words when a full token reads a turn that used mail."""
    found = dict(row)
    if found.pop("used_mail") and access.scope == "full":
        for field in ("input", "output"):
            if found.get(field):
                found[field] = db.MAIL_HIDDEN
        if (messages := found.get("messages")) is not None:
            context = messages.get("context") if isinstance(messages, dict) else None
            found["messages"] = {"input": db.MAIL_HIDDEN, "output": db.MAIL_HIDDEN, "context": context}
    return found


def hide_mail_run(access: Access, row: Any) -> dict:
    """One automation run, without its summary when a full token reads a run that used mail."""
    found = dict(row)
    if found.pop("used_mail") and access.scope == "full":
        for field in ("summary", "error"):
            if found.get(field):
                found[field] = db.MAIL_HIDDEN
    return found


def hide_mail_job(access: Access, row: Any) -> dict:
    """One job, without the alert text when a full token reads a mail alert."""
    found = dict(row)
    if found["kind"] == "mail_alert" and access.scope == "full":
        found["message"] = db.MAIL_HIDDEN
    return found


def and_clause(condition: str) -> str:
    """Attach a scope fragment to a WHERE clause that already has a condition."""
    return f" AND {condition}" if condition else ""


def action_scope(access: Access, params: dict) -> str:
    """Actions belong to a person through the turn that proposed them."""
    if access.scope == "full":
        return ""
    if access.person is None:
        raise HTTPException(403, "This token has no person to read.")
    params["person"] = access.person
    return f"turn_id IN (SELECT turn_id FROM turns WHERE {TURN_PERSON} = :person)"


def cutoff(hours: int | None) -> datetime | None:
    return datetime.now(UTC) - timedelta(hours=hours) if hours else None


def where(*conditions: str) -> str:
    active = [condition for condition in conditions if condition]
    return "WHERE " + " AND ".join(active) if active else ""


def page_bounds(before: int, since_hours: int | None, params: dict) -> list[str]:
    """Add the shared paging and time conditions to `params`; return their SQL fragments."""
    conditions = []
    if before:
        params["before"] = before
        conditions.append("id < :before")
    if since_at := cutoff(since_hours):
        params["since"] = since_at
        conditions.append("created_at >= :since")
    return conditions


def clip(value: object, limit: int = MAX_FIELD) -> str:
    shown = str(value)
    return shown if len(shown) <= limit else shown[:limit] + " …[truncated]"


def one_line(value: object) -> str:
    return clip(" ".join(str(value).split()), 400)


def stamp(value: object) -> str:
    return value.isoformat(timespec="seconds") if isinstance(value, datetime) else str(value)


def millis(value: object) -> str:
    return f"{float(value):.1f}" if isinstance(value, (int, float)) else "-"


def render_turns(turns: list[dict]) -> str:
    if not turns:
        return "No turns matched."
    lines = []
    for turn in turns:
        label = f"turn {turn['id']}  {stamp(turn['created_at'])}  {turn['source']}  {turn['outcome']}"
        label += f"  {millis(turn['duration_ms'])} ms  person={turn['person'] or '-'}"
        label += f"  assistant={turn['assistant_id'] or '-'}"
        label += f"  route={turn['route_reason'] or '-'}"
        label += "  [silent]" if turn["silent"] else ""
        label += f"  [{turn['label']}]" if turn["label"] else ""
        lines.append(label + ("  [marked]" if turn["marked"] else ""))
        if turn["input"] is not None:
            lines.append(f"  in : {one_line(turn['input'])}")
        if turn["output"] is not None:
            lines.append(f"  out: {one_line(turn['output'])}")
    return clip("\n".join(lines), MAX_TEXT)


def render_turn(turn: dict) -> str:
    lines = [
        f"turn {turn['id']}  turn_id={turn['turn_id']}  revision={turn['revision']}",
        f"created {stamp(turn['created_at'])}  source={turn['source']}  outcome={turn['outcome']}"
        f"  duration={millis(turn['duration_ms'])} ms  route={turn['route_reason'] or '-'}",
    ]
    if turn.get("label"):
        lines.append(f"label: {turn['label']} by {turn['labelled_by']} at {stamp(turn['labelled_at'])}")
    messages = turn.get("messages") or {}
    context = messages.get("context") or {}
    if context:
        lines.append("context: " + "  ".join(f"{name}={clip(value, 200)}" for name, value in sorted(context.items())
                                              if isinstance(value, (str, int, float, bool))))
    if followup := turn.get("followup"):
        lines.append(f"marked by {followup['created_by']}: {clip(followup.get('comment') or '(no comment)', 500)}")
    spans = turn.get("spans") or []
    lines.append(f"stages ({len(spans)}):")
    lines.extend(
        f"  {span.get('stage')}  +{millis(span.get('offset_ms'))} ms  {millis(span.get('duration_ms'))} ms"
        f"  {span.get('outcome')}"
        for span in spans[:200]
    )
    if not messages:
        lines.append("messages: not retained for this turn, so only timing, stages and outcome are available.")
        return clip("\n".join(lines), MAX_TEXT)
    lines.append(f"input : {clip(messages.get('input') or '(empty)')}")
    lines.append(f"output: {clip(messages.get('output') or '(no reply)')}")
    if messages.get("silent"):
        lines.append("silent: the assistant stayed silent for this turn.")
    progress = messages.get("progress") or []
    if progress:
        lines.append(f"progress ({len(progress)}):")
        lines.extend(f"  {clip(update, 300)}" for update in progress[:20])
    if models := messages.get("models"):
        lines.append("models: " + json.dumps(models, ensure_ascii=False, default=str))
    for entry in (messages.get("diagnostics") or [])[:20]:
        lines.append("diagnostic: " + clip(json.dumps(entry, ensure_ascii=False, default=str), 1500))
    return clip("\n".join(lines), MAX_TEXT)


def render_noise(noise: dict) -> str:
    """One line for the gate: what it silenced, what it let through, and what it rescued."""
    reasons = ", ".join(f"{reason} {count}" for reason, count in noise["silent_by_reason"].items())
    wakes = ", ".join(f"{wake['satellite']} {wake['turns']} ({wake['per_hour']}/h)"
                      for wake in noise.get("false_wakes") or [])
    audio = ", ".join(f"{lane['lane']} {lane['p50_ms']}/{lane['p95_ms']} ms"
                      for lane in noise.get("first_audio") or [])
    return (f"noise 24h: silent {noise['silent_turns']}" + (f" ({reasons})" if reasons else "")
            + f"  rescued {noise['rescued_turns']}"
            + f"  fallback {noise['fallback_turns']} with tools {noise['fallback_tool_turns']}"
            + f"  unidentified hand-offs {noise['unidentified_handoffs']}"
            + (f"  false wakes {wakes}" if wakes else "")
            + (f"  first audio p50/p95 {audio}" if audio else ""))


def render_recall(recall: dict) -> str:
    """One line that shows at once when recall by meaning is off or has rows left to embed."""
    counts = ", ".join(f"{name} {row['embedded']}/{row['total']}" for name, row in recall["embedded"].items())
    return f"recall by meaning: {'on' if recall['encoder'] else 'off, no encoder'}  embedded {counts}"


def render_overview(data: dict) -> str:
    turns = data["turns_24h"]
    failures = data["failures_24h"]
    channels = data.get("channels") or {}
    degraded = channels.get("degraded") or []
    return "\n".join([
        f"biflok {data.get('release') or '(no release set)'}  database={data['database']}  now={stamp(data['now'])}",
        "token: " + data["access"]["scope"] + " access"
        + (f" for {data['access']['person']}" if data["access"]["person"] else ""),
        ("assistant %s at revision %s" % (data["assistant"]["name"], data["assistant"]["revision"]))
        if "assistant" in data else "assistant: hidden for a limited token",
        f"messages retained: {'yes' if data['messages_retained'] else 'no'}"
        f"  retention={data['retention_days']} days",
        f"turns 24h: {turns['turns']}  failed {turns['failed']}  error rate {turns['error_rate']}"
        f"  p50 {turns['p50_ms'] if turns['p50_ms'] is not None else '-'} ms"
        f"  p95 {turns['p95_ms'] if turns['p95_ms'] is not None else '-'} ms",
        f"failures 24h: turns {failures['failed_turns']}  tool actions {failures['uncertain_actions']}"
        f"  notifications {failures['failed_notifications']}  watch runs {failures['failed_watch_runs']}",
        render_noise(data["noise_24h"]),
        f"last turn: {stamp(data['last_turn_at']) if data['last_turn_at'] else 'none recorded'}",
        (f"notification channels: {len(degraded)} degraded, {len(channels.get('refusing') or [])}"
         f" refusing" + (f"  {', '.join(item['channel'] for item in degraded)}" if degraded else ""))
        if "channels" in data else "notification channels: hidden for a limited token",
        render_recall(data["recall"]) if "recall" in data else "recall: hidden for a limited token",
        "settings: tools={tools} conversation_routing={conversation_routing}"
        " fast_path_mode={fast_path_mode} routing_shadow={routing_shadow}".format(**data["settings"])
        if "settings" in data else "settings: hidden for a limited token",
    ])


def render_errors(data: dict) -> str:
    lines = [f"errors since {data['since']} ({data['since_hours']} h)",
             f"failed turns: {len(data['turns'])}", render_turns(data["turns"])]
    device = data.get("device_commands") or []
    lines.append(f"unconfirmed device commands: {len(device)}")
    lines.extend(
        f"  turn {turn['id']}  {stamp(turn['created_at'])}  {turn['device_outcome']}"
        f"  in={one_line(turn['input'] or '-')}  out={one_line(turn['output'] or '-')}"
        for turn in device
    )
    lines.append(f"uncertain or stuck tool actions: {len(data['tool_actions'])}")
    lines.extend(
        f"  action {action['id']}  {stamp(action['created_at'])}  {action['tool_id']}"
        f"  status={action['status']}  actor={action['actor_id']}  target={one_line(action['target'])}"
        for action in data["tool_actions"]
    )
    lines.append(f"failed notifications: {len(data['notifications'])}")
    lines.extend(
        f"  job {job['id']}  {job['kind']}  {job['status']}  notify={job['notify_status']}"
        f"  owner={job['owner']}  message={one_line(job['message'])}  error={one_line(job['notify_error'] or '-')}"
        for job in data["notifications"]
    )
    lines.append(f"failed watch runs: {len(data['watch_runs'])}")
    lines.extend(
        f"  run {run['id']}  watch {run['watch_id']} '{one_line(run['title'])}'  {stamp(run['started_at'])}"
        f"  outcome={run['outcome']}  {one_line(run['summary'] or '-')}"
        for run in data["watch_runs"]
    )
    return clip("\n".join(lines), MAX_TEXT)


def reply(data: dict, fmt: str, text_body: str) -> dict | PlainTextResponse:
    """Return the JSON document or its text rendering."""
    if fmt == "text":
        return PlainTextResponse(text_body, media_type="text/plain; charset=utf-8")
    return data


@router.get("")
async def index(access: Scoped):
    """Confirm the token works, say what it may read, and name the logs it opens."""
    return {
        "service": "biflok",
        "access": {"scope": access.scope, "person": access.person, "can_write": access.can_write},
        "routes": [
            {"path": "/agent/api/overview", "shows": "release, database, settings flags, last day's counts"},
            {"path": "/agent/api/turns", "shows": "conversation turns, newest first; search=, scope=, source=, "
                                                     "outcome=, silent=, route_reason=, before=, since_hours=, "
                                                     "limit="},
            {"path": "/agent/api/turns/{id-or-uuid}", "shows": "one turn with its stages, messages and context"},
            {"path": "/agent/api/followups", "shows": "turns marked for follow-up, newest mark first (full scope)"},
            {"path": "DELETE /agent/api/turns/{id}/followup",
             "shows": "clears a turn's follow-up mark (full token with Allow writes; audited)"},
            {"path": "/agent/api/errors", "shows": "failed turns, uncertain tool actions, failed notifications, "
                                                  "failed watch runs"},
            {"path": "/agent/api/jobs", "shows": "timers, reminders and intentions with their delivery state"},
            {"path": "/agent/api/actions", "shows": "the tool-action ledger"},
            {"path": "/agent/api/watches", "shows": "standing-watch runs"},
            {"path": "/agent/api/mail-triage/items", "shows": "mail-triage item summaries, newest first; "
                                                             "since_hours=, limit= (the owner's limited "
                                                             "token only)"},
            {"path": "/agent/api/mail-triage/overview", "shows": "mail-triage counts, categories, timeline, "
                                                                 "senders and attention; range=24h|7d|30d "
                                                                 "(the owner's limited token only)"},
            {"path": "/agent/api/mail/sent", "shows": "messages Biflok sent, newest first, "
                                                      "no body excerpt or instruction (the owner's "
                                                      "limited token only)"},
            {"path": "/agent/api/memory-events", "shows": "memory curation events"},
            {"path": "/agent/api/health/routines", "shows": "health routine runs with status, "
                                                             "reason and trace id"},
            {"path": "/agent/api/health/errors", "shows": "failed health routine runs and "
                                                           "HealthHub errors, since_hours="},
            {"path": "/agent/api/health/profiles", "shows": "health connection status per "
                                                             "person, never secrets"},
            {"path": "/agent/api/hive/bees", "shows": "household bee definitions"},
            {"path": "/agent/api/hive/automations", "shows": "automation definitions, scoped to the token"},
            {"path": "/agent/api/hive/runs", "shows": "automation runs, scoped to the token"},
            {"path": "/agent/api/hive/changes", "shows": "definition revisions, scoped to the token"},
            {"path": "/agent/api/colony/missions", "shows": "redacted mission metadata, newest first; limit=, cursor="},
            {"path": "/agent/api/colony/missions/{mission_id}/trace", "shows": "one mission's redacted trace spans"},
        ],
        "format": "Add ?format=text to overview, turns, a turn and errors for a plain-text log.",
    }


@router.get("/overview")
async def overview(request: Request, access: Scoped, fmt: Format = "json"):
    """One call an agent can start with: release, database, settings flags and the last day's counts."""
    engine = request.app.state.db
    settings = request.app.state.settings
    since_at = cutoff(24)
    params: dict = {"since": since_at}
    turns_scope = scoped(access, TURN_PERSON, params)
    jobs_scope = scoped(access, "person_key", params)
    watch_scope = scoped(access, "a.person_key", params)
    actions_scope = action_scope(access, params)
    async with engine.connect() as connection:
        row = (await connection.execute(text(f"""
            SELECT
                (SELECT count(*) FROM turns WHERE created_at >= :since{and_clause(turns_scope)}) AS turns,
                (SELECT count(*) FROM turns WHERE outcome <> 'ok' AND created_at >= :since
                 {and_clause(turns_scope)}) AS failed,
                (SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY duration_ms)
                 FROM turns WHERE created_at >= :since{and_clause(turns_scope)}) AS p50_ms,
                (SELECT percentile_cont(0.95) WITHIN GROUP (ORDER BY duration_ms)
                 FROM turns WHERE created_at >= :since{and_clause(turns_scope)}) AS p95_ms,
                (SELECT count(*) FROM tool_actions WHERE status = 'uncertain' AND created_at >= :since
                 {and_clause(actions_scope)}) AS uncertain_actions,
                (SELECT count(*) FROM jobs WHERE notify_status IN ('failed', 'uncertain')
                 AND COALESCE(notified_at, due_at) >= :since{and_clause(jobs_scope)}) AS failed_notifications,
                (SELECT count(*) FROM automation_runs r
                 JOIN automations a ON a.id = r.automation_id
                 WHERE a.kind = 'watch' AND r.outcome <> 'success'
                     AND r.started_at >= :since{and_clause(watch_scope)})
                 AS failed_watch_runs,
                (SELECT max(created_at) FROM turns WHERE true{and_clause(turns_scope)}) AS last_turn_at
        """), params)).mappings().one()
    turns = row["turns"] or 0
    failed = row["failed"] or 0
    data = {
        "service": "biflok",
        "access": {"scope": access.scope, "person": access.person, "can_write": access.can_write},
        "now": datetime.now(UTC),
        "database": "ok",
        "last_turn_at": row["last_turn_at"],
        "turns_24h": {
            "turns": turns,
            "failed": failed,
            "error_rate": round(failed / turns, 4) if turns else 0.0,
            "p50_ms": round(row["p50_ms"], 2) if row["p50_ms"] is not None else None,
            "p95_ms": round(row["p95_ms"], 2) if row["p95_ms"] is not None else None,
        },
        "failures_24h": {"failed_turns": failed, "uncertain_actions": row["uncertain_actions"],
                         "failed_notifications": row["failed_notifications"],
                         "failed_watch_runs": row["failed_watch_runs"]},
        "noise_24h": await telemetry.noise_counters(
            engine, hours=24, scope=scoped(access, TURN_PERSON, params), params=params),
        "messages_retained": settings.trace_retain_messages,
        "retention_days": settings.trace_retention_days,
    }
    if access.scope == "full":
        # Deployment-wide state stays with a full token; a limited one needs only its own log.
        assistant = await db.active_config(engine)
        data["release"] = resolve_setting(os.environ, "RELEASE") or None
        data["assistant"] = {"name": assistant["assistant_name"], "revision": assistant["id"]}
        data["settings"] = {
            "tools": settings.tools_enabled,
            "tool_selection": settings.tool_selection,
            "conversation_routing": settings.conversation_routing,
            "fast_path_mode": settings.fast_path_mode,
            "routing_shadow": settings.routing_shadow,
        }
        # A channel the worker has taken out of the routing is deployment state, and it names
        # other people's rooms, so only a full token sees it.
        data["channels"] = await notify.public_channels(engine)
        data["recall"] = {"encoder": getattr(request.app.state, "memory_encoder", None) is not None,
                          "embedded": await memory_embedding.coverage(engine)}
    return reply(data, fmt, render_overview(data))


@router.get("/turns")
async def turns(
    request: Request,
    access: Scoped,
    limit: Limit = 25,
    before: Before = 0,
    search: Annotated[str | None, Query(min_length=1, max_length=200)] = None,
    scope: Literal["input", "output", "tags"] = "input",
    source: Annotated[str | None, Query(pattern=r"^[a-z_]+$", max_length=32)] = None,
    outcome: Annotated[str | None, Query(pattern=r"^[a-z_]+$", max_length=32)] = None,
    silent: Annotated[Literal["true", "false"] | None,
                      Query(description="Only turns the assistant stayed silent for, or only answered turns.")] = None,
    route_reason: Annotated[str | None, Query(
        pattern=r"^[a-z0-9_]+$", max_length=64,
        description="Only turns whose routing decision recorded this reason.",
    )] = None,
    since_hours: SinceHours = None,
    fmt: Format = "json",
):
    """Recent conversation turns, newest first, with input, reply, person, outcome and latency."""
    params: dict = {"limit": limit}
    conditions = page_bounds(before, since_hours, params)
    if source:
        params["source"] = source
        conditions.append("source = :source")
    if outcome:
        params["outcome"] = outcome
        conditions.append("outcome = :outcome")
    if silent:
        params["silent"] = silent
        conditions.append("messages::jsonb ->> 'silent' = :silent")
    if route_reason:
        params["route_reason"] = route_reason
        conditions.append(f"{ROUTE_REASON} = :route_reason")
    if search:
        params["search"] = search
        conditions.append(f"strpos(lower({db.TRACE_SEARCH[scope]}), lower(:search)) > 0")
        if access.scope == "full" and scope != "tags":
            # A match on hidden words would give them away.
            conditions.append(f"NOT {db.mail_turn()}")
    if condition := scoped(access, TURN_PERSON, params):
        conditions.append(condition)
    async with request.app.state.db.connect() as connection:
        rows = await connection.execute(text(f"""
            SELECT {TURN_FIELDS} FROM turns {where(*conditions)} ORDER BY id DESC LIMIT :limit
        """), params)
        found = [hide_mail_turn(access, row) for row in rows.mappings()]
    data = {
        "turns": found,
        "next_before": found[-1]["id"] if len(found) == limit else None,
        "messages_retained": any(turn["input"] is not None or turn["output"] is not None for turn in found),
    }
    return reply(data, fmt, render_turns(found))


@router.get("/turns/{ref}")
async def turn_detail(
    request: Request,
    access: Scoped,
    ref: Annotated[str, Path(pattern=r"^([0-9]{1,18}|[0-9a-fA-F-]{36})$",
                             description="Turn record id, or the turn UUID.")],
    fmt: Format = "json",
):
    """One turn with its full trace: stages, retained messages, request context and follow-up mark."""
    engine = request.app.state.db
    numeric = ref.isdecimal() and len(ref) <= 18
    try:
        params = {"ref": int(ref) if numeric else UUID(ref)}
    except ValueError:
        raise HTTPException(422, "Pass a turn record id or a turn UUID.") from None
    column = "id" if numeric else "turn_id"
    condition = f"{column} = :ref"
    if person_condition := scoped(access, TURN_PERSON, params):
        condition += f" AND {person_condition}"
    async with engine.connect() as connection:
        row = (await connection.execute(text(f"""
            SELECT {TURN_FIELDS}, spans, messages FROM turns
            WHERE {condition} ORDER BY id DESC LIMIT 1
        """), params)).mappings().first()
    if row is None:
        raise HTTPException(404, "Turn not found")
    found = hide_mail_turn(access, row)
    found["followup"] = await followups.for_trace(engine, found["id"])
    return reply(found, fmt, render_turn(found))


@router.get("/followups")
async def followup_listing(request: Request, access: Scoped, limit: Annotated[int, Query(ge=1, le=100)] = 50,
                           fmt: Format = "json"):
    """The turns marked for follow-up, newest mark first, with the mark's comment."""
    if access.scope != "full":
        raise HTTPException(403, "Only a full token reads every follow-up mark.")
    found = await followups.listing(request.app.state.db, limit)
    found = [hide_mail_turn(access, row) for row in found]
    lines = [f"{row['id']}  {row['created_at'].isoformat() if row.get('created_at') else '-'}  "
             f"marked by {row.get('marked_by')}: {clip(row.get('comment') or '(no comment)', 200)}\n"
             f"  input : {clip(row.get('input') or '', 200)}" for row in found]
    return reply({"followups": found}, fmt, "\n".join(lines) or "No turns are marked for follow-up.")


@router.delete("/turns/{turn_id}/followup", status_code=204)
async def clear_followup(request: Request, access: Scoped,
                         turn_id: Annotated[int, Path(ge=1, le=2**63 - 1)]) -> Response:
    """Clear a turn's follow-up mark once it has been dealt with. 404 when the turn was not marked."""
    if access.scope != "full" or not access.can_write or access.token_id is None:
        raise HTTPException(403, "Clearing a follow-up mark needs a full API token with Allow writes.")
    engine = request.app.state.db
    removed = await followups.unmark(engine, turn_id)
    await api_tokens.record_audit(engine, access.token_id, "agent_api.followup.clear", {"turn_id": turn_id},
                                  ok=removed, result_summary="cleared" if removed else "not marked")
    if not removed:
        raise HTTPException(404, "That turn is not marked for follow-up.")
    return Response(status_code=204)


@router.get("/errors")
async def errors(
    request: Request,
    access: Scoped,
    since_hours: Annotated[int, Query(ge=1, le=720)] = 24,
    limit: Limit = 20,
    fmt: Format = "json",
):
    """Everything that failed or may still be running: turns, tool actions, notifications, watch runs."""
    since_at = cutoff(since_hours)
    params: dict = {"since": since_at, "limit": limit}
    turns_scope = scoped(access, TURN_PERSON, params)
    jobs_scope = scoped(access, "person_key", params)
    watch_scope = scoped(access, "a.person_key", params)
    actions_scope = action_scope(access, params)
    async with request.app.state.db.connect() as connection:
        failed_turns = (await connection.execute(text(f"""
            SELECT {TURN_FIELDS} FROM turns
            WHERE outcome <> 'ok' AND created_at >= :since{and_clause(turns_scope)}
            ORDER BY id DESC LIMIT :limit
        """), params)).mappings().all()
        # A turn can end "ok" and still have spoken a device command that did not land:
        # the reply says so, but nothing failed. Its home-control span names the outcome.
        device_turns = (await connection.execute(text(f"""
            SELECT {TURN_FIELDS},
                (SELECT span->>'outcome' FROM jsonb_array_elements(spans) span
                 WHERE span->>'stage' = 'route.home_control' LIMIT 1) AS device_outcome
            FROM turns
            WHERE outcome = 'ok' AND created_at >= :since{and_clause(turns_scope)}
                AND EXISTS (SELECT 1 FROM jsonb_array_elements(spans) span
                            WHERE span->>'stage' = 'route.home_control'
                                AND span->>'outcome' = ANY(:device_outcomes))
            ORDER BY id DESC LIMIT :limit
        """), {**params, "device_outcomes": list(home_control.FAILED_OUTCOMES)})).mappings().all()
        actions = (await connection.execute(text(f"""
            SELECT id, turn_id, actor_id, tool_id, target, status, created_at, finished_at
            FROM tool_actions
            WHERE created_at >= :since{and_clause(actions_scope)}
                AND (status = 'uncertain' OR (status = 'running' AND created_at < now() - interval '10 minutes'))
            ORDER BY created_at DESC LIMIT :limit
        """), params)).mappings().all()
        # notified_at records a delivery, so a channel that refused the job never sets it.
        # Counting by due_at keeps a failed delivery visible; filtering on notified_at hid
        # every one of them and reported "failed notifications: 0".
        notifications = (await connection.execute(text(f"""
            SELECT {JOB_FIELDS} FROM jobs
            WHERE notify_status IN ('failed', 'uncertain')
                AND COALESCE(notified_at, due_at) >= :since{and_clause(jobs_scope)}
            ORDER BY id DESC LIMIT :limit
        """), params)).mappings().all()
        runs = (await connection.execute(text(f"""
            SELECT r.id, COALESCE(a.legacy_watch_id, a.id) AS watch_id, a.title,
                r.started_at, r.duration_ms, r.outcome, r.changed, r.summary, r.trace_turn_id,
                {db.mail_run()} AS used_mail
            FROM automation_runs r JOIN automations a ON a.id = r.automation_id
            WHERE a.kind = 'watch' AND r.outcome <> 'success'
                AND r.started_at >= :since{and_clause(watch_scope)}
            ORDER BY r.id DESC LIMIT :limit
        """), params)).mappings().all()
    data = {
        "since_hours": since_hours,
        "since": stamp(since_at),
        "turns": [hide_mail_turn(access, row) for row in failed_turns],
        "device_commands": [hide_mail_turn(access, row) for row in device_turns],
        "tool_actions": [dict(row) for row in actions],
        "notifications": [hide_mail_job(access, row) for row in notifications],
        "watch_runs": [hide_mail_run(access, row) for row in runs],
    }
    return reply(data, fmt, render_errors(data))


@router.get("/jobs")
async def jobs(
    request: Request,
    access: Scoped,
    limit: Limit = 50,
    before: Before = 0,
    status: Annotated[str | None, Query(pattern=r"^[a-z_]+$", max_length=32)] = None,
    owner: Annotated[str | None, Query(min_length=1, max_length=255)] = None,
    since_hours: SinceHours = None,
):
    """Timers, reminders and intentions, including how their notification went out."""
    params: dict = {"limit": limit}
    conditions = page_bounds(before, since_hours, params)
    if status:
        params["status"] = status
        conditions.append("status = :status")
    if owner:
        params["owner"] = owner
        conditions.append("owner = :owner")
    if condition := scoped(access, "person_key", params):
        conditions.append(condition)
    async with request.app.state.db.connect() as connection:
        rows = await connection.execute(text(f"""
            SELECT {JOB_FIELDS} FROM jobs {where(*conditions)} ORDER BY id DESC LIMIT :limit
        """), params)
        found = [hide_mail_job(access, row) for row in rows.mappings()]
    return {"jobs": found, "next_before": found[-1]["id"] if len(found) == limit else None}


@router.get("/actions")
async def actions(
    request: Request,
    access: Scoped,
    limit: Limit = 50,
    status: Annotated[str | None, Query(pattern=r"^[a-z_]+$", max_length=32)] = None,
    since_hours: SinceHours = 24,
):
    """The tool-action ledger: what Biflok claimed it would do and what it recorded afterwards."""
    params: dict = {"limit": limit, "since": cutoff(since_hours)}
    condition = "status = :status" if status else ""
    if status:
        params["status"] = status
    async with request.app.state.db.connect() as connection:
        rows = await connection.execute(text(f"""
            SELECT id, turn_id, actor_id, tool_id, target, status, created_at, finished_at
            FROM tool_actions {where("created_at >= :since", condition, action_scope(access, params))}
            ORDER BY created_at DESC LIMIT :limit
        """), params)
        return {"actions": [dict(row) for row in rows.mappings()]}


@router.get("/watches")
async def watches(
    request: Request,
    access: Scoped,
    limit: Limit = 50,
    outcome: Annotated[str | None, Query(pattern=r"^[a-z_]+$", max_length=32)] = None,
    since_hours: SinceHours = 24,
):
    """Recent standing-watch runs with the watch title they belong to."""
    params: dict = {"limit": limit, "since": cutoff(since_hours)}
    condition = "r.outcome = :outcome" if outcome else ""
    if outcome:
        params["outcome"] = outcome
    async with request.app.state.db.connect() as connection:
        rows = await connection.execute(text(f"""
            SELECT r.id, COALESCE(a.legacy_watch_id, a.id) AS watch_id, a.title,
                a.status AS watch_status, r.started_at, r.duration_ms,
                r.outcome, r.changed, r.summary, r.trace_turn_id,
                NULL::timestamptz AS occurrence, {db.mail_run()} AS used_mail
            FROM automation_runs r JOIN automations a ON a.id = r.automation_id
            WHERE a.kind = 'watch' AND r.started_at >= :since
                {and_clause(scoped(access, "a.person_key", params))}
                {('AND ' + condition) if condition else ''}
            ORDER BY r.id DESC LIMIT :limit
        """), params)
        return {"runs": [hide_mail_run(access, row) for row in rows.mappings()]}


@router.get("/memory-events")
async def memory_events(
    request: Request,
    access: Scoped,
    limit: Limit = 50,
    kind: Annotated[str | None, Query(pattern=r"^[a-z_]+$", max_length=32)] = None,
    since_hours: SinceHours = 24,
):
    """The memory curation log: what was remembered, recalled, forgotten or curated, and from which turn."""
    params: dict = {"limit": limit, "since": cutoff(since_hours)}
    condition = "kind = :kind" if kind else ""
    if kind:
        params["kind"] = kind
    async with request.app.state.db.connect() as connection:
        rows = await connection.execute(text(f"""
            SELECT id, created_at, memory_id, person, kind, detail FROM memory_events
            {where("created_at >= :since", condition, scoped(access, "person", params))}
            ORDER BY id DESC LIMIT :limit
        """), params)
        return {"events": [dict(row) for row in rows.mappings()]}


# --- Mail triage (05 §5.2) ------------------------------------------------------------------


def _mail_triage_scope(access: Access, person: str | None, params: dict) -> str:
    """The condition holding a token to the person whose mail triage it may read.

    A limited token is pinned to its own person and refused (403) when it has none or names
    another. A full token acts for no one and is always refused: mail is private to its owner.
    The person is left in ``params["person"]``.
    """
    refuse_mail(access)
    if person is not None and person != access.person:
        raise HTTPException(403, "This token reads only its own person's mail triage.")
    return scoped(access, "p.person_key", params)


def _mail_triage_summary(row: dict) -> dict:
    """One item row as an :class:`ItemSummary` dict; the route adds any excerpt itself."""
    data = dict(row)
    data["received_at"] = data.pop("created_at")
    return ItemSummary.model_validate({
        **data, "decision": computed_decision(data),
    }).model_dump(mode="json")


async def _mail_triage_timezone(request: Request) -> str:
    """The zone the overview buckets in, as the console route reads it (05 §5.1)."""
    zone = getattr(request.app.state, "locale", None)
    if zone is None:
        zone = await locale_settings.cached(request.app.state.db)
    return getattr(zone, "timezone", None) or locale_settings.LocaleSettings().timezone


@router.get("/mail-triage/items")
async def mail_triage_items(
    request: Request,
    access: Scoped,
    limit: Limit = 50,
    since_hours: SinceHours = 24,
    person: Annotated[str | None, Query(min_length=1, max_length=255)] = None,
):
    """Mail-triage item summaries, newest first, scoped to the token's person (05 §5.2).

    ``since_hours`` maps to a ``created_at`` cutoff the way `/watches` does. Following
    06 §6.5, ``body_excerpt`` is never selected, so no token can receive an excerpt even in
    principle; a full token is refused.
    """
    params: dict = {"limit": limit, "since": cutoff(since_hours)}
    condition = _mail_triage_scope(access, person, params)
    async with request.app.state.db.connect() as connection:
        rows = await connection.execute(text(f"""
            SELECT {mail_triage_store.ITEM_SUMMARY_FIELDS}
            FROM mail_triage_items i JOIN mail_triage_profiles p ON p.id = i.profile_id
            WHERE i.created_at >= :since{and_clause(condition)}
            ORDER BY i.created_at DESC, i.id DESC LIMIT :limit
        """), params)
        items = [_mail_triage_summary(dict(row)) for row in rows.mappings()]
    return {"items": items}


@router.get("/mail/sent")
async def mail_sent(
    request: Request,
    access: Scoped,
    limit: Limit = 50,
):
    """Messages Biflok sent, newest first, scoped to the token (02 §2.3).

    Rows omit ``body_excerpt`` and ``instruction`` (02 §2.3) and never carry ``person_key``.
    A limited token reads only its own person's rows; a full token is refused.
    """
    refuse_mail(access)
    params: dict[str, Any] = {"limit": limit}
    condition = scoped(access, "person_key", params)
    async with request.app.state.db.connect() as connection:
        rows = await connection.execute(text(f"""
            SELECT {MAIL_SENT_FIELDS} FROM mail_sent
            {where(condition)} ORDER BY id DESC LIMIT :limit
        """), params)
        found = [dict(row) for row in rows.mappings()]
    return {"sent": found}


@router.get("/mail-triage/overview")
async def mail_triage_overview(
    request: Request,
    access: Scoped,
    range: Annotated[OverviewRange, Query()] = "24h",
    person: Annotated[str | None, Query(min_length=1, max_length=255)] = None,
):
    """The console overview's shape for the token's person (05 §5.2), via `store.overview`.

    ``range`` is validated like the console route (24h|7d|30d); a limited token reads its
    own person only and a full token is refused.
    """
    engine = request.app.state.db
    params: dict = {}
    _mail_triage_scope(access, person, params)
    profiles = await mail_triage_store.list_profiles(engine, params.get("person"))
    overview = await mail_triage_store.overview(
        engine, [profile.id for profile in profiles], range,
        await _mail_triage_timezone(request))
    return overview.model_dump(mode="json")


def _hive_context(request: Request, access: Access) -> CallContext:
    return CallContext.for_person(
        access.person, is_admin=access.scope == "full", via="console",
        author_kind="token", author_ref="agent-token", token_name="agent-token",
        engine=request.app.state.db,
        tool_registry=getattr(request.app.state, "configured_tools", None),
    )


@router.get("/hive/bees")
async def hive_bees(request: Request, access: Scoped, include_disabled: bool = False):
    """Readable bee definitions; limited tokens see household bees and their own."""
    try:
        return await hive_actions.call("hive.bee.list", {"include_disabled": include_disabled},
                                       _hive_context(request, access))
    except hive_actions.ActionError as error:
        raise HTTPException(403, error.message) from None


@router.get("/hive/automations")
async def hive_automations(
    request: Request, access: Scoped, bee: str | None = None,
    status: Annotated[str | None, Query(pattern=r"^[a-z_]+$", max_length=32)] = None,
    text: Annotated[str | None, Query(max_length=200)] = None,
    limit: Limit = 100,
):
    """Automation definitions visible to this token."""
    try:
        return await hive_actions.call("hive.automation.list", {
            "bee": bee, "status": status, "text": text, "limit": limit,
        }, _hive_context(request, access))
    except hive_actions.ActionError as error:
        raise HTTPException(403, error.message) from None


@router.get("/hive/runs")
async def hive_runs(
    request: Request, access: Scoped,
    automation_id: int | None = Query(default=None, ge=1),
    outcome: Annotated[str | None, Query(pattern=r"^[a-z_]+$", max_length=32)] = None,
    limit: Limit = 100,
):
    """Automation runs, scoped to the token's person for limited tokens."""
    params: dict[str, Any] = {"limit": limit}
    clauses = []
    if access.scope == "limited":
        if not access.person:
            return {"runs": []}
        clauses.append("a.person_key = :person")
        params["person"] = access.person
    if automation_id is not None:
        clauses.append("r.automation_id = :automation_id")
        params["automation_id"] = automation_id
    if outcome:
        clauses.append("r.outcome = :outcome")
        params["outcome"] = outcome
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    async with request.app.state.db.connect() as connection:
        rows = await connection.execute(text(f"""
            SELECT r.id, r.automation_id, r.automation_rev, r.bee_id, r.bee_rev,
                   r.trigger_kind, r.started_at, r.finished_at, r.duration_ms, r.outcome,
                   r.changed, r.summary, r.delivered, r.tokens_in, r.tokens_out, r.tool_calls,
                   r.error, r.trace_turn_id, a.title AS automation_title,
                   {db.mail_run()} AS used_mail
            FROM automation_runs r JOIN automations a ON a.id = r.automation_id
            {where}
            ORDER BY r.id DESC LIMIT :limit
        """), params)
        return {"runs": [hide_mail_run(access, row) for row in rows.mappings()]}


@router.get("/hive/changes")
async def hive_changes(
    request: Request, access: Scoped,
    kind: Annotated[str | None, Query(pattern=r"^[a-z_]+$", max_length=32)] = None,
    author_kind: Annotated[str | None, Query(pattern=r"^[a-z_]+$", max_length=32)] = None,
    limit: Limit = 100,
):
    """Definition revisions, scoped to the token (limited tokens see their own automations)."""
    params: dict[str, Any] = {"limit": limit}
    clauses = []
    if access.scope == "limited":
        if not access.person:
            return {"changes": []}
        params["person"] = access.person
        clauses.append("""
            ((kind = 'automation' AND ref IN (
                SELECT id::text FROM automations WHERE person_key = :person))
             OR (kind = 'bee' AND ref IN (
                SELECT id FROM bees WHERE owner_person = :person)))
        """)
    if kind:
        clauses.append("kind = :kind")
        params["kind"] = kind
    if author_kind:
        clauses.append("author_kind = :author_kind")
        params["author_kind"] = author_kind
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    async with request.app.state.db.connect() as connection:
        rows = await connection.execute(text(f"""
            SELECT id, kind, ref, rev, body, op, author_kind, author_ref, via, reason,
                   turn_id, reverted_from, created_at
            FROM definition_revisions{where}
            ORDER BY id DESC LIMIT :limit
        """), params)
        return {"changes": [dict(row) for row in rows.mappings()]}


@router.get("/colony/missions")
async def colony_missions(
    request: Request,
    response: Response,
    access: Scoped,
    limit: MissionLimit = 25,
    cursor: MissionCursor = None,
) -> AgentMissionPage:
    """Redacted mission metadata, newest first, with identity filtered before cursor or limit."""
    response.headers.update(_NO_STORE)
    key = _decode_mission_cursor(cursor)
    async with _colony_snapshot(request) as connection:
        collected_at = await _collected_at(connection)
        if access.scope == "limited" and not access.person:
            return AgentMissionPage(collected_at=collected_at, items=[], next_cursor=None)
        statement = select(*(colony_mission_rows.c[name] for name in AgentMissionSummary.model_fields))
        if access.scope == "limited":
            statement = statement.where(
                colony_mission_rows.c.owner_key == access.person,
                text("EXISTS (SELECT 1 FROM people p "
                     "WHERE p.key = colony_missions.owner_key AND p.enabled)"),
            )
        if key is not None:
            statement = statement.where(
                tuple_(colony_mission_rows.c.created_at, colony_mission_rows.c.id) < key,
            )
        statement = (
            statement
            .order_by(colony_mission_rows.c.created_at.desc(), colony_mission_rows.c.id.desc())
            .limit(limit + 1)
        )
        rows = (await connection.execute(statement)).mappings().all()
        items = [AgentMissionSummary.model_validate(row) for row in rows[:limit]]
        next_cursor = _encode_mission_cursor(items[-1]) if len(rows) > limit else None
        return AgentMissionPage(collected_at=collected_at, items=items, next_cursor=next_cursor)


@router.get("/colony/missions/{mission_id}/trace")
async def colony_mission_trace(
    request: Request,
    response: Response,
    access: Scoped,
    mission_id: UUID,
) -> traces.MissionTrace:
    """One mission's redacted trace hierarchy, scoped to the token."""
    response.headers.update(_NO_STORE)
    owner_key = None if access.scope == "full" else access.person
    if access.scope == "limited" and not owner_key:
        raise HTTPException(404, "Colony resource not found", headers=_NO_STORE)
    async with _colony_snapshot(request) as connection:
        trace = await traces.read_mission_trace(connection, mission_id=mission_id, owner_key=owner_key)
    if trace is None:
        raise HTTPException(404, "Colony resource not found", headers=_NO_STORE)
    return trace

# --- Health logs (HB-24, 06 §6.3) -----------------------------------------------------------


def _render_health_runs(data: dict) -> str:
    lines = [f"health {data['kind']} since {data['since'] or 'start'}"]
    for run in data["runs"]:
        line = (f"run {run['id']}  {stamp(run['started_at'])}  {run['person_key']}  "
                f"{run['routine']}  {run['slot']}  status={run['status']}")
        if run.get("reason"):
            line += f"  reason={clip(run['reason'], 200)}"
        if run.get("trace_id") is not None:
            line += f"  trace={run['trace_id']}"
        lines.append(line)
    return clip("\n".join(lines), MAX_TEXT)


@router.get("/health/routines")
async def health_routines(
    request: Request,
    access: Scoped,
    limit: Limit = 50,
    since_hours: SinceHours = None,
    before: Before = 0,
    fmt: Format = "json",
):
    """Health routine runs, newest first, with status, reason and trace id."""
    params: dict = {"limit": limit}
    conditions: list[str] = []
    if before:
        params["before"] = before
        conditions.append("u.id < :before")
    if since_at := cutoff(since_hours):
        params["since"] = since_at
        conditions.append("u.started_at >= :since")
    if condition := scoped(access, "r.person_key", params):
        conditions.append(condition)
    async with request.app.state.db.connect() as connection:
        rows = await connection.execute(text(f"""
            SELECT u.id, r.person_key, r.routine, u.slot, u.status, u.reason, u.trace_id,
                   u.started_at, u.finished_at
            FROM health_routine_runs u JOIN health_routines r ON r.id = u.routine_id
            {where(*conditions)}
            ORDER BY u.started_at DESC, u.id DESC LIMIT :limit
        """), params)
        runs = [dict(row) for row in rows.mappings()]
    since_at = cutoff(since_hours)
    data = {"kind": "routines", "since_hours": since_hours,
            "since": stamp(since_at) if since_at else None, "runs": runs}
    return reply(data, fmt, _render_health_runs(data))


@router.get("/health/errors")
async def health_errors(
    request: Request,
    access: Scoped,
    since_hours: SinceHours = 24,
    limit: Limit = 20,
    fmt: Format = "json",
):
    """Failed health routine runs and the latest HealthHub error recorded per routine."""
    since_at = cutoff(since_hours)
    params: dict = {"since": since_at, "limit": limit}
    scope = scoped(access, "r.person_key", params)
    condition = f" AND {scope}" if scope else ""
    async with request.app.state.db.connect() as connection:
        failed = (await connection.execute(text(f"""
            SELECT u.id, r.person_key, r.routine, u.slot, u.status, u.reason, u.trace_id,
                   u.started_at, u.finished_at
            FROM health_routine_runs u JOIN health_routines r ON r.id = u.routine_id
            WHERE u.status = 'failed' AND u.started_at >= :since{condition}
            ORDER BY u.started_at DESC, u.id DESC LIMIT :limit
        """), params)).mappings().all()
        routine_errors = (await connection.execute(text(f"""
            SELECT r.person_key, r.routine, r.enabled, r.last_status, r.last_error,
                   r.failures, r.last_run_at
            FROM health_routines r
            WHERE r.last_error IS NOT NULL{condition}
            ORDER BY r.last_run_at DESC NULLS LAST LIMIT :limit
        """), params)).mappings().all()
    data = {
        "since_hours": since_hours,
        "since": stamp(since_at),
        "failed_runs": [dict(row) for row in failed],
        "healthhub_errors": [dict(row) for row in routine_errors],
    }
    lines = [f"health errors since {stamp(since_at)} ({since_hours} h)",
             f"failed runs: {len(data['failed_runs'])}",
             _render_health_runs({**data, "kind": "failed runs", "runs": data["failed_runs"]}),
             f"HealthHub errors: {len(data['healthhub_errors'])}"]
    lines.extend(
        f"  {row['person_key']}  {row['routine']}  status={row['last_status']}"
        f"  failures={row['failures']}  {clip(row['last_error'] or '', 300)}"
        for row in data["healthhub_errors"]
    )
    return reply(data, fmt, clip("\n".join(lines), MAX_TEXT))


@router.get("/health/profiles")
async def health_profiles(request: Request, access: Scoped):
    """Per-person health connection status, scoped to the token; never a secret."""
    params: dict = {}
    condition = scoped(access, "p.person_key", params)
    async with request.app.state.db.connect() as connection:
        rows = await connection.execute(text(f"""
            SELECT p.person_key, p.enabled, p.healthhub_subject, p.partner_person_key,
                   p.matrix_room, p.coach_tone, p.reply_length, p.share_with_partner,
                   p.version, p.created_at, p.updated_at,
                   EXISTS (SELECT 1 FROM person_accounts a WHERE a.person_key = p.person_key
                       AND a.kind = 'healthhub' AND a.enabled) AS healthhub_connected,
                   EXISTS (SELECT 1 FROM person_accounts a WHERE a.person_key = p.person_key
                       AND a.kind = 'lifehub_mcp' AND a.enabled) AS lifehub_connected
            FROM health_profiles p
            {where(condition)} ORDER BY p.person_key
        """), params)
        profiles = [dict(row) for row in rows.mappings()]
    return {"profiles": profiles}
