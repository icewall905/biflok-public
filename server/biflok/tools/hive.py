"""Model-callable ``hive.*`` tools generated from the Hive action registry.

The action layer (``biflok.hive.actions``) is the only place that enforces guardrails,
scope and attribution. These tools are thin adapters: they build a ``CallContext`` for the
conversation turn, adapt a few argument names (``slug``/``id`` -> action ``ref``), require
a one-line reason on writes, and return action errors as model-visible tool data instead
of transport failures.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from pydantic import Field, ValidationError, create_model
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from ..hive import actions
from ..hive.context import CallContext
from ..hive.schema import SECRET_PATTERNS
from .. import recurrence
from .registry import Tool, ToolArguments, ToolOutput

# Automation-ish words that make the persona index useful even when routing stays on the
# generalist lane (or routing is switched off). ``auto-search`` is a common household term.
AUTOMATION_WORDS = re.compile(
    r"\b(?:automations?|auto[-\s]?search(?:es)?|daily\s+search|standing\s+(?:task|order)s?|"
    r"watches|watch|routines?|scheduled?\s+(?:task|search|run)s?|triggers?|hive|bees?|"
    r"prompts?|daily)\b",
    re.IGNORECASE,
)

AUTOMATION_KEYWORDS = (
    "automation", "automations", "auto-search", "auto search", "daily auto-search",
    "daily search", "daily", "standing task", "routine", "watch", "watches",
    "schedule", "scheduled", "trigger", "hive",
)
BEE_PROMPT_KEYWORDS = ("hive", "bee", "bees", "prompt", "prompts", "automation", "automations")
HIVE_KEYWORDS = ("hive", "automation", "automations")
RESEARCH_KEYWORDS = (
    "research", "researches", "researched", "researching", "deep dive", "deep research",
    "find out properly", "undersøg", "undersøg grundigt", "grundigt", "rapport",
    "lav en rapport", "lav rapport", "skriv en rapport", "write a report", "make a report",
    "research report",
)
TEAM_KEYWORDS = (
    "team", "teams", "panel", "panels", "debate", "debates", "debating", "argue", "argues",
    "arguing", "hold", "holdet", "holdets", "diskutere", "diskuterer", "diskuter",
    "diskussion", "diskussionen", "debattere", "debatterer", "paneldebat",
)

AUTOMATION_REF_ACTIONS = frozenset({
    "hive.automation.history", "hive.automation.get", "hive.automation.update",
    "hive.automation.dry_run", "hive.automation.run_now", "hive.automation.pause",
    "hive.automation.resume", "hive.automation.revert", "hive.automation.delete",
})
AUTOMATION_REF_REQUIRED = frozenset({
    "hive.automation.history", "hive.automation.get", "hive.automation.update",
    "hive.automation.run_now", "hive.automation.pause", "hive.automation.resume",
    "hive.automation.revert", "hive.automation.delete",
})


def _keywords_for(action_name: str) -> tuple[str, ...]:
    if action_name.startswith("hive.automation."):
        return AUTOMATION_KEYWORDS
    if action_name.startswith(("hive.bee.", "hive.prompt.")):
        return BEE_PROMPT_KEYWORDS
    if action_name.startswith("research."):
        return RESEARCH_KEYWORDS
    if action_name.startswith("team."):
        return TEAM_KEYWORDS
    return HIVE_KEYWORDS


def _arguments_model(action: actions.Action) -> type[ToolArguments]:
    """Build a strict tool model aligned with the action's own arguments model."""
    fields: dict[str, Any] = {}
    for name, field in action.args_model.model_fields.items():
        if name == "reason" and action.access == "write":
            fields[name] = (str, Field(..., min_length=1, max_length=1000,
                                       description="One-line reason for this change."))
        else:
            fields[name] = (field.annotation, field)
    if action.name in AUTOMATION_REF_ACTIONS:
        fields["slug"] = (
            str | None,
            Field(default=None, min_length=1, max_length=128,
                  description="Automation slug or id; accepted instead of ref/id."),
        )
        if action.name in {"hive.automation.get", "hive.automation.history"}:
            # The action's own model only knows ``ref``; the tool accepts slug or id too.
            ref = action.args_model.model_fields.get("ref")
            annotation = ref.annotation if ref is not None else str
            fields["ref"] = (annotation, Field(default=None, min_length=1, max_length=128,
                                                description="Automation id or slug."))
            fields["id"] = (int | str | None,
                            Field(default=None, description="Automation numeric id."))
    model_name = action.name.replace(".", "_") + "ToolArguments"
    return create_model(model_name, __base__=ToolArguments, **fields)


def _automation_payload(action_name: str, arguments: ToolArguments) -> dict[str, Any]:
    """Normalize tool identifier fields into the action's ``ref`` field."""
    if action_name not in AUTOMATION_REF_ACTIONS:
        return arguments.model_dump(exclude_unset=True, mode="python")
    data = arguments.model_dump(exclude_unset=True, mode="python")
    provided = [
        (name, data[name]) for name in ("slug", "ref", "id")
        if data.get(name) is not None and data.get(name) != ""
    ]
    if len(provided) > 1:
        values = {str(value) for _, value in provided}
        if len(values) > 1:
            raise actions.ActionError(
                "invalid", "Name the automation once, by slug, ref or id",
            )
    chosen = provided[0][1] if provided else None
    for name in ("slug", "ref", "id"):
        data.pop(name, None)
    if chosen is not None:
        data["ref"] = str(chosen)
    elif action_name in AUTOMATION_REF_REQUIRED:
        raise actions.ActionError(
            "invalid", "Name the automation by slug, ref or id",
        )
    return data


def _error_output(error: actions.ActionError) -> ToolOutput:
    return ToolOutput({
        "ok": False,
        "outcome": error.code,
        "error": {"code": error.code, "message": error.message},
        "message": error.message,
    }, verified=False)


@dataclass
class _CatalogRegistry:
    """A small registry view with the attributes ``_tool_catalog`` and catalog action use."""

    tools: dict[str, Tool]

    def __init__(self, tools: Sequence[Tool]) -> None:
        self.tools = {}
        for tool in tools:
            self.tools.setdefault(tool.id, tool)

    def describe(self) -> list[dict[str, Any]]:
        return [
            {
                "id": tool.id,
                "description": tool.description,
                "access": tool.access,
                "confirmation": tool.confirmation,
                "parameters": tool.arguments.model_json_schema(),
                "roles": sorted(tool.roles),
            }
            for tool in self.tools.values()
        ]


async def _is_console_admin(engine: Any, person_key: str | None) -> bool:
    """Resolve admin from the console account link, exactly as the action layer does."""
    if engine is None or not person_key:
        return False
    try:
        async with engine.connect() as connection:
            found = await connection.scalar(text("""
                SELECT 1
                FROM local_users u
                JOIN person_identities i
                    ON i.kind = 'console_user' AND i.value = u.username
                WHERE i.person_key = :key AND u.role = 'admin'
                LIMIT 1
            """), {"key": person_key})
    except (SQLAlchemyError, AttributeError, TypeError):
        return False
    return bool(found)


async def _turn_row_id(engine: Any, turn: Any) -> int | None:
    """The trace row for this turn when one already exists (its id links revisions)."""
    if engine is None or turn is None:
        return None
    value = getattr(turn, "turn_id", None)
    if not isinstance(value, UUID):
        return None
    try:
        async with engine.connect() as connection:
            found = await connection.scalar(text("""
                SELECT id FROM turns
                WHERE turn_id = CAST(:turn_id AS uuid)
                ORDER BY id DESC LIMIT 1
            """), {"turn_id": str(value)})
    except (SQLAlchemyError, AttributeError, TypeError):
        return None
    return int(found) if found is not None else None


def _persona_ref(turn: Any) -> str:
    """The persona's attribution id; Biflok unless a custom profile was chosen."""
    for attribute in ("_persona", "assistant_id"):
        value = getattr(turn, attribute, None) if turn is not None else None
        if isinstance(value, str) and value and value not in {"default"}:
            return value
    return "biflok"


def _runner_bee_context() -> dict[str, Any] | None:
    """The active automation-run bee context, if a Hive tool is called from a run."""
    try:
        from ..hive import runner as hive_runner

        return hive_runner._BEE_CONTEXT.get()
    except Exception:  # noqa: BLE001 - a missing runner never breaks a chat turn
        return None


async def _build_context(
    state: Any, turn: Any, owner: str | None, tool_registry: Any, *,
    channel: str | None = None, write_counter: dict[str, int] | None = None,
) -> CallContext:
    engine = getattr(state, "db", None)
    principal = getattr(turn, "_principal", None) if turn is not None else None
    person_key = owner or getattr(principal, "person_key", None)
    is_admin = await _is_console_admin(engine, person_key)
    extra: dict[str, Any] = {}
    runner_ctx = _runner_bee_context()
    if runner_ctx:
        bee = runner_ctx.get("bee") if isinstance(runner_ctx, Mapping) else None
        bee_id = bee.get("id") if isinstance(bee, Mapping) else None
        bee_id = str(bee_id or "unknown")
        author_kind = "bee"
        author_ref = bee_id
        extra.update({
            "bee_id": bee_id,
            "trigger_kind": runner_ctx.get("trigger_kind"),
        })
        if runner_ctx.get("automation_id") is not None:
            extra["automation_id"] = runner_ctx["automation_id"]
        if runner_ctx.get("run_id") is not None:
            extra["run_id"] = runner_ctx["run_id"]
    else:
        author_kind = "bee"
        author_ref = _persona_ref(turn)
        # Only a real chat turn gets the persona exemption; headless callers of runtime_for
        # keep G6 aimed at bees/runs. The channel is passed explicitly from the chat paths.
        if channel == "chat":
            extra["chat_persona"] = True
    dispatcher = getattr(state, "runner_dispatcher", None)
    if dispatcher is not None:
        extra["dispatcher"] = dispatcher
    if (getattr(state, "client", None) is not None
            and getattr(state, "settings", None) is not None
            and engine is not None):
        # dry_run's execute_once hook can run one instruction without delivery.
        extra["state"] = state
    if write_counter is not None:
        extra["write_unit_counter"] = write_counter
    turn_id = await _turn_row_id(engine, turn)
    return CallContext(
        person_key=person_key,
        is_admin=is_admin,
        via="chat",
        author_kind=author_kind,
        author_ref=author_ref,
        turn_id=turn_id,
        engine=engine,
        tool_registry=tool_registry,
        extra=extra,
    )


def hive_tools(state: Any, turn: Any, *, owner: str | None = None,
               channel: str | None = None) -> list[Tool]:
    """Every Hive action as a model tool, bound to one conversation turn."""
    tools: list[Tool] = []
    write_counter = getattr(turn, "_hive_write_counter", None) if turn is not None else None
    if not isinstance(write_counter, dict) or "started_at" not in write_counter:
        if isinstance(write_counter, dict):
            counter = write_counter
        else:
            counter = {}
        write_counter = {
            **counter, "count": int(counter.get("count") or 0),
            "started_at": datetime.now(timezone.utc),
            "author_ref": _persona_ref(turn),
        }
        try:
            turn._hive_write_counter = write_counter
        except Exception:  # noqa: BLE001 - a simple namespace still works with a local counter
            pass
    for action in actions.list_actions():
        arguments = _arguments_model(action)

        def make_handler(bound_action: actions.Action):
            async def handler(arguments: ToolArguments) -> ToolOutput:
                try:
                    payload = _automation_payload(bound_action.name, arguments)
                    context = await _build_context(
                        state, turn, owner, catalog_registry, channel=channel,
                        write_counter=write_counter,
                    )
                    result = await actions.call(bound_action.name, payload, context)
                except actions.ActionError as error:
                    return _error_output(error)
                except ValidationError as error:
                    message = "; ".join(
                        f"{'.'.join(str(part) for part in item.get('loc', ()))}: {item.get('msg', 'invalid')}"
                        for item in error.errors(include_url=False, include_input=False)
                    ) or "Invalid action arguments"
                    return _error_output(actions.ActionError("invalid", message[:1000]))
                except SQLAlchemyError:
                    return _error_output(actions.ActionError(
                        "unavailable", "The Hive store could not be reached; nothing was changed",
                    ))
                except Exception:  # noqa: BLE001 - never let a Hive failure end the turn uncertain
                    return _error_output(actions.ActionError(
                        "unavailable",
                        "The Hive action could not be completed, so nothing was changed. "
                        "Please try again or ask the person to check it.",
                    ))
                if result is None:
                    return ToolOutput({"ok": False, "outcome": "not_found"})
                if not isinstance(result, dict):
                    result = {"result": result}
                if bound_action.access == "write":
                    if result.get("conflict") is True:
                        return ToolOutput(result)
                    return ToolOutput(result, verified=True)
                return ToolOutput(result)

            return handler

        tools.append(Tool(
            action.name,
            action.description,
            arguments,
            make_handler(action),
            action.access,
            roles=frozenset({"adult", "child"}),
            target_source="context",
            confirmation=False,
            timeout=60.0,
            keywords=_keywords_for(action.name),
        ))
    configured = [tool for tool in (getattr(state, "configured_tools", None) or [])
                  if isinstance(tool, Tool)]
    catalog_registry = _CatalogRegistry([*configured, *tools])
    return tools


# ---------------------------------------------------------------------------
# Persona automation index.
# ---------------------------------------------------------------------------

def automation_turn(text: str | None, expert: str | None = None) -> bool:
    """Whether this turn should see the persona's automation index and hive tools."""
    if expert in {"organize", "research"}:
        return True
    return bool(AUTOMATION_WORDS.search(text or ""))


def _one_line(value: Any, limit: int = 120) -> str:
    if value is None:
        return ""
    line = " ".join(str(value).split())
    for pattern in SECRET_PATTERNS:
        line = pattern.sub("[redacted]", line)
    if len(line) > limit:
        line = line[: max(0, limit - 1)].rstrip() + "…"
    return line


def schedule_words(trigger: Any) -> str:
    """A trigger's schedule in human words, e.g. ``every day 09:00``."""
    raw = trigger
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return "scheduled"
    if not isinstance(raw, Mapping):
        return "manual"
    kind = str(raw.get("type") or "manual")
    if kind == "schedule":
        rrule = raw.get("rrule")
        if not rrule:
            return "scheduled"
        try:
            return recurrence.describe(str(rrule)).replace(" at ", " ")
        except Exception:  # noqa: BLE001 - a malformed stored rule still renders
            return "scheduled"
    if kind in {"manual", "webhook"}:
        return kind
    return kind.replace("_", " ")


def automation_index(
    rows: Sequence[Mapping[str, Any]], *, limit_lines: int = 20, person_key: str | None = None,
) -> str:
    """Compact ``Your automations`` block, at most ``limit_lines`` lines including header."""
    if limit_lines <= 0 or not rows:
        return ""
    header = "Your automations:"
    if limit_lines == 1:
        return header
    ordered = list(rows)
    if person_key is not None:
        ordered.sort(key=lambda row: 0 if row.get("person_key") == person_key else 1)
    available = limit_lines - 1
    overflow = len(ordered) > available
    if overflow:
        available -= 1
    shown = ordered[: max(0, available)]
    lines = [header]
    for row in shown:
        slug = _one_line(row.get("slug"), 80)
        title = _one_line(row.get("title"), 100)
        bee = _one_line(row.get("bee_name") or row.get("bee_id") or "bee", 60)
        schedule = schedule_words(row.get("trigger"))
        status = str(row.get("status") or "active")
        marker = "" if status == "active" else f" [{_one_line(status, 32)}]"
        result = _one_line(row.get("last_result"), 80) or "nothing yet"
        lines.append(f"- {slug} · {title}{marker} · {bee} · {schedule} · last: {result}")
    hidden = len(ordered) - len(shown)
    if hidden > 0:
        lines.append(f"- … and {hidden} more (use hive.automation.list to search)")
    return "\n".join(lines[:limit_lines])


async def automation_index_for(
    engine: Any, person_key: str | None, *, is_admin: bool | None = None,
    limit_lines: int = 20,
) -> str:
    """Read visible automations (own first, others only for admins) and render the index."""
    if is_admin is None:
        is_admin = await _is_console_admin(engine, person_key)
    if engine is None or (not person_key and not is_admin):
        return ""
    try:
        async with engine.connect() as connection:
            result = await connection.execute(text("""
                SELECT a.slug, a.title, a.bee_id,
                       COALESCE(b.name, a.bee_id) AS bee_name,
                       a.trigger, a.last_result, a.status, a.person_key
                FROM automations a
                LEFT JOIN bees b ON b.id = a.bee_id
                WHERE a.status <> 'done'
                  AND (:is_admin OR a.person_key = :person_key)
                ORDER BY CASE WHEN a.person_key = :person_key THEN 0 ELSE 1 END,
                         a.updated_at DESC, a.id DESC
                LIMIT 60
            """), {"is_admin": bool(is_admin), "person_key": person_key})
            rows = [dict(row) for row in result.mappings().all()]
    except (SQLAlchemyError, AttributeError, TypeError):
        return ""
    return automation_index(rows, limit_lines=limit_lines, person_key=person_key)
