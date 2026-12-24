"""Pydantic definitions and validation for the Hive's bees and automations.

The shapes follow ``upgrade-plan/02-data-model.md`` and migration ``0046_hive_core``.
Everything here is pure validation: database lookups arrive through
:class:`HiveContext` (passed as the Pydantic validation context), never from this module.
The action layer supplies real lookups and the tests supply small fakes.

Validation covers the schema rules in ``upgrade-plan/03-agent-self-editing.md`` and the
guardrails in ``upgrade-plan/05-guardrails.md``:

- recurrence rules parse with ``dateutil.rrule``, respect the five-minute floor (G7), and
  the per-automation daily run cap (96 by default, admin-configurable via context);
- tools exist and are grantable, and a bee cannot be granted more than its owner (G2);
- the owning person and bee exist, the bee is enabled, and delivery channels exist for
  the person;
- instructions, prompts and JSON bodies are scanned for secret-looking strings and a hit
  rejects the definition rather than stripping it (G9);
- webhook triggers carry only a ``secret_ref`` key, never the secret itself.

Reserved trigger types (``ha_state``, ``mail``, ``after``) are accepted by the schema as
``02-data-model.md`` requires, and are easy to identify with ``TriggerSpec.is_reserved`` or
:func:`is_reserved_trigger` so the runner can reject them later.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass, fields
from datetime import datetime, timedelta
from functools import cache
import re
from typing import Annotated, Any, Literal
from zoneinfo import ZoneInfo, available_timezones

from dateutil.rrule import rrulestr
from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    RootModel,
    StringConstraints,
    ValidationInfo,
    field_validator,
    model_validator,
)

from .. import recurrence
from ..standing_task_settings import StandingTaskLimits

MAX_PROMPT_CHARS = 12_000
MAX_INSTRUCTION_CHARS = 8_000
MAX_NAME_CHARS = 120
MAX_DESCRIPTION_CHARS = 500
MAX_SKILLS = 3
MAX_SKILL_CHARS = 64
MAX_TAGLINE_CHARS = 80
MAX_TOOLS = 32
MAX_TOOL_ID_CHARS = 100
MAX_TITLE_CHARS = 200
MAX_MATCH_HINT_CHARS = 500
MAX_MODEL_ROLE_CHARS = 64
MAX_SEEDED_FROM_CHARS = 64
MAX_PERSON_KEY_CHARS = 128
MAX_AUTOMATION_SLUG_CHARS = 64
MAX_DELIVERY_CHANNELS = 32
MAX_CHANNEL_CHARS = 200
MAX_SECRET_REF_CHARS = 128
MAX_RRULE_CHARS = 512
MIN_INTERVAL_MINUTES = 5
MAX_RUNS_PER_DAY = 96
MAX_HIVE_RUNS_PER_DAY = 500

# Grant patterns that name tools a later wave will add. They are accepted by validation and
# previews already; runtime G2 capping still ignores tools this deployment cannot bind.
RESERVED_FUTURE_GRANT_PATTERNS: frozenset[str] = frozenset({
    "probe.*", "notify.decide",
    # The Desktop bee's tools are offered only by its own session loop, never by the
    # household registry, so a pack may grant them without any tool standing behind them.
    "desktop.*",
})


def is_reserved_future_grant(pattern: str) -> bool:
    """Whether a grant pattern names a reserved future tool family."""
    return isinstance(pattern, str) and pattern.strip() in RESERVED_FUTURE_GRANT_PATTERNS

MIN_SECONDS, MAX_SECONDS = 5, 300
MIN_OUTPUT_TOKENS, MAX_OUTPUT_TOKENS = 128, 32_768
MIN_TOOL_CALLS, MAX_TOOL_CALLS = 0, 32

_DEFAULT_LIMITS = StandingTaskLimits()
DEFAULT_MAX_SECONDS = _DEFAULT_LIMITS.max_seconds
DEFAULT_MAX_OUTPUT_TOKENS = _DEFAULT_LIMITS.max_output_tokens
DEFAULT_MAX_TOOL_CALLS = _DEFAULT_LIMITS.max_tool_calls

BEE_ID_PATTERN = re.compile(r"^[a-z][a-z0-9-]{1,39}$")
AUTOMATION_SLUG_PATTERN = re.compile(r"^[a-z][a-z0-9-]{1,63}$")
PROBE_KIND_PATTERN = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
HA_ENTITY_PATTERN = re.compile(r"^[a-z0-9_]+\.[a-z0-9_]+$")
GITHUB_REPO_PATTERN = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
PYPI_PACKAGE_PATTERN = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9._-]*[A-Za-z0-9])?$")
NPM_PACKAGE_PATTERN = re.compile(r"^(@[a-z0-9][a-z0-9._-]*/)?[a-z0-9][a-z0-9._-]*$")
DOCKER_IMAGE_PATTERN = re.compile(r"^[a-z0-9][a-z0-9._-]*/[a-z0-9][a-z0-9._-]*$")
DEFAULT_DOCKER_TAG_PATTERN = r"^v?(\d+)\.(\d+)\.(\d+)$"
PROBE_KINDS = frozenset({
    "http", "rss", "github_release", "pypi", "npm", "docker_tag", "ha_state", "syndex",
})
TOOL_ID_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,99}$")
SECRET_REF_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
CHANNEL_PATTERN = re.compile(r"^\S{1,200}$")

# The telemetry module in this repository has no redaction regex of its own yet; these
# are the credential shapes the repo's importer already refuses (tools/import_mycroft.py)
# plus the common token assignments from the existing execution redactor. Keep this
# exported so the runner and revisions can share the same scan.
SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"__HA_TOKEN_[0-9a-f]{8}__"),
    re.compile(r"eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{20,}"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9_]{20,}"),
    re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"(?i:Bearer)\s+[A-Za-z0-9_.-]{24,}"),
    re.compile(
        r"(?i)\b(?:password|passwd|secret|api[_-]?key|access[_-]?token|auth[_-]?token)"
        r"\b\s*[:=]\s*[\"']?[^\s\"']{6,}"
    ),
)

# The bee that answers the household by voice and chat (the conversation pipeline).
HOME_ASSISTANT_BEE = "home-assistant"

BeeRole = Literal[
    "coordinator", "worker", "scout", "archivist", "sentinel", "planner", "verifier",
    "speaker", "keeper", "pet", "custom",
]
BeeMascot = Literal[
    "coordinator", "worker", "scout", "archivist", "sentinel", "planner", "verifier",
    "speaker", "keeper", "pet", "bee",
]
BeeKind = Literal["builtin", "custom", "pet", "role"]
Accent = Literal["honey", "bronze", "teal", "hive", "cream"]
ColonyRole = Literal["scout", "worker", "archivist", "sentinel", "verifier"]
AutomationKind = Literal["watch", "digest", "routine", "research", "custom", "board_turn", "pet_activity"]
AutomationStatus = Literal["active", "paused", "done", "failed", "needs_you"]
Condition = Literal["change", "match", "always"]
DeliveryMode = Literal["notify", "silent", "inbox", "speak"]
ReservedTriggerType = Literal["mail", "after"]
RESERVED_TRIGGER_TYPES: frozenset[str] = frozenset({"mail", "after"})

BeeId = Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=40)]
AutomationSlug = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=2, max_length=MAX_AUTOMATION_SLUG_CHARS)
]
Name = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_NAME_CHARS)
]
Description = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_DESCRIPTION_CHARS)
]
Skill = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_SKILL_CHARS)
]
Prompt = Annotated[str, StringConstraints(max_length=MAX_PROMPT_CHARS)]
ModelRole = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_MODEL_ROLE_CHARS)
]
SeededFrom = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_SEEDED_FROM_CHARS)
]
PersonKey = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_PERSON_KEY_CHARS)
]
Title = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_TITLE_CHARS)
]
Instruction = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_INSTRUCTION_CHARS),
]
MatchHint = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_MATCH_HINT_CHARS)
]
ToolId = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_TOOL_ID_CHARS)
]
ChannelToken = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, min_length=1, max_length=MAX_CHANNEL_CHARS, pattern=r"^\S+$"
    ),
]
Rrule = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_RRULE_CHARS)
]
TimezoneName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]
SecretRef = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_SECRET_REF_CHARS)
]
PackId = Annotated[
    str, StringConstraints(strip_whitespace=True, pattern=r"^[a-z][a-z0-9_]{1,40}$")
]
Tagline = Annotated[str, StringConstraints(strip_whitespace=True, max_length=MAX_TAGLINE_CHARS)]


def contains_secret(value: str) -> bool:
    """Whether text contains a credential shape the schema must refuse."""
    return any(pattern.search(value) for pattern in SECRET_PATTERNS)


def secret_path(value: Any, path: str = "") -> str | None:
    """Name the first field that looks like a credential, without echoing the value."""
    if isinstance(value, str):
        return (path or "<value>") if contains_secret(value) else None
    if isinstance(value, BaseModel):
        return secret_path(value.model_dump(mode="python"), path)
    if isinstance(value, Mapping):
        for key, item in value.items():
            if isinstance(key, str) and contains_secret(key):
                return f"{path}.<key>" if path else "<key>"
            child = f"{path}.{key}" if path else str(key)
            found = secret_path(item, child)
            if found is not None:
                return found
        return None
    if isinstance(value, (list, tuple, set, frozenset)):
        for index, item in enumerate(value):
            child = f"{path}.{index}" if path else str(index)
            found = secret_path(item, child)
            if found is not None:
                return found
    return None


def reject_secrets(value: Any, *, label: str = "definition") -> None:
    """Raise when any string in a definition or JSON body looks like a secret (G9)."""
    found = secret_path(value)
    if found is not None:
        name = found if found not in {"<value>", "<key>"} else label
        raise ValueError(f"{name} contains a secret-looking string; remove it from the definition")


@dataclass(frozen=True)
class HiveContext:
    """Lookups the schema may consult without opening a database connection.

    ``known_tools`` may be a collection of tool ids, a mapping keyed by tool id, or a
    zero-argument callable returning either. ``person_tools`` maps a person to grant
    patterns (``web_search`` or ``ha.*``). ``bee_lookup`` maps a bee id to a ``BeeDef``,
    a mapping with ``enabled``/``tool_grants``, or an object carrying those attributes.
    ``packs`` maps a tool pack id to a pack row/mapping with ``grants``, so a bee's
    effective grants can include its tool pack. ``delivery_channels`` maps a person to the channel tokens/targets that exist for
    them (``console``, ``phone``, ``matrix``, a room id, ...). ``person_exists`` may be a
    collection of keys or a predicate. A callable lookup returning ``None`` or a mapping
    missing the key means "not found" (refuse), not "unknown".
    """

    known_tools: (
        Collection[str]
        | Mapping[str, Any]
        | Callable[[], Collection[str] | Mapping[str, Any]]
        | None
    ) = None
    person_tools: (
        Mapping[str, Collection[str]]
        | Callable[[str], Collection[str] | None]
        | None
    ) = None
    bee_lookup: Mapping[str, Any] | Callable[[str], Any | None] | None = None
    packs: Mapping[str, Any] | Callable[[str], Any | None] | None = None
    delivery_channels: (
        Mapping[str, Collection[str]]
        | Callable[[str], Collection[str] | None]
        | None
    ) = None
    person_exists: Collection[str] | Callable[[str], bool] | None = None
    person_key: str | None = None
    max_runs_per_day: int = MAX_RUNS_PER_DAY
    hive_max_runs_per_day: int = MAX_HIVE_RUNS_PER_DAY
    ha_blocklist: frozenset[str] = frozenset()

    @classmethod
    def coerce(cls, value: Any) -> HiveContext:
        if isinstance(value, cls):
            return value
        if isinstance(value, Mapping):
            allowed = {item.name for item in fields(cls)}
            return cls(**{key: item for key, item in value.items() if key in allowed})
        return cls()


def _context(info: ValidationInfo) -> HiveContext:
    return HiveContext.coerce(info.context)


@cache
def _canonical_zones() -> dict[str, str]:
    return {name.lower(): name for name in available_timezones()}


def _zone_name(value: str) -> str:
    canonical = _canonical_zones().get(value.strip().lower())
    if canonical is None:
        raise ValueError(f"Unknown timezone {value!r}")
    return canonical


def _validate_tool_id(value: str) -> str:
    tool = value.strip()
    if "*" in tool or not TOOL_ID_PATTERN.fullmatch(tool):
        raise ValueError(f"Invalid tool id {value!r}")
    return tool


AVATAR_PATTERN = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")


def _validate_avatar(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = value.strip()
    if not AVATAR_PATTERN.fullmatch(cleaned):
        raise ValueError("An avatar is a lowercase slug such as 'keeper' or 'home-helper'")
    return cleaned


def _validate_tagline(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = value.strip()
    if "\n" in cleaned or "\r" in cleaned:
        raise ValueError("A tagline must be a single line")
    if len(cleaned) > MAX_TAGLINE_CHARS:
        raise ValueError(f"A tagline may be at most {MAX_TAGLINE_CHARS} characters")
    return cleaned


def _validate_grant_pattern(value: str) -> str:
    pattern = value.strip()
    if pattern.endswith(".*") and "*" not in pattern[:-2]:
        base = pattern[:-2]
        if TOOL_ID_PATTERN.fullmatch(base):
            return pattern
    elif "*" not in pattern and TOOL_ID_PATTERN.fullmatch(pattern):
        return pattern
    raise ValueError(f"Invalid tool grant pattern {value!r}")


def _pattern_covers(pattern: str, tool_id: str) -> bool:
    if pattern.endswith(".*"):
        return tool_id.startswith(pattern[:-1])
    return pattern == tool_id


def _pattern_covers_pattern(outer: str, inner: str) -> bool:
    if outer == inner:
        return True
    if outer.endswith(".*"):
        if inner.endswith(".*"):
            outer_prefix, inner_prefix = outer[:-2], inner[:-2]
            return inner_prefix == outer_prefix or inner_prefix.startswith(outer_prefix + ".")
        return inner.startswith(outer[:-1])
    return False


def _validate_unique(values: list[str], label: str) -> list[str]:
    if len(set(values)) != len(values):
        raise ValueError(f"{label} may not repeat")
    return values


def _known_tool_ids(context: HiveContext) -> frozenset[str] | None:
    source = context.known_tools
    if source is None:
        return None
    value: Any = source() if callable(source) else source
    if isinstance(value, Mapping):
        return frozenset(str(key) for key in value)
    return frozenset(str(item) for item in value)


def _check_known_tools(tools: Collection[str], context: HiveContext) -> None:
    known = _known_tool_ids(context)
    if known is None:
        return
    for tool in tools:
        if tool not in known:
            raise ValueError(f"Unknown tool {tool!r}")


def _check_grant_patterns(patterns: Collection[str], context: HiveContext) -> None:
    known = _known_tool_ids(context)
    if known is None:
        return
    for pattern in patterns:
        if is_reserved_future_grant(pattern):
            continue
        if pattern.endswith(".*"):
            prefix = pattern[:-1]
            if not any(tool.startswith(prefix) for tool in known):
                raise ValueError(f"Unknown tool pattern {pattern!r}")
        elif pattern not in known:
            raise ValueError(f"Unknown tool {pattern!r}")


def _person_patterns(context: HiveContext, person_key: str) -> frozenset[str] | None:
    source = context.person_tools
    if source is None:
        return None
    value: Collection[str] | None
    if callable(source):
        value = source(person_key)
    elif isinstance(source, Mapping):
        value = source.get(person_key)
    else:
        value = None
    if value is None:
        return frozenset()
    return frozenset(str(pattern) for pattern in value)


def _check_person_tools(
    tools: Collection[str], person_key: str, context: HiveContext, *, label: str = "Tool"
) -> None:
    patterns = _person_patterns(context, person_key)
    if patterns is None:
        return
    for tool in tools:
        if not any(_pattern_covers(pattern, tool) for pattern in patterns):
            raise ValueError(f"{label} {tool!r} is not permitted for {person_key!r}")


def _check_person_grants(
    patterns: Collection[str], person_key: str, context: HiveContext
) -> None:
    allowed = _person_patterns(context, person_key)
    if allowed is None:
        return
    for pattern in patterns:
        if is_reserved_future_grant(pattern):
            continue
        if not any(_pattern_covers_pattern(outer, pattern) for outer in allowed):
            raise ValueError(f"Bee grant {pattern!r} is not permitted for {person_key!r}")


def _check_person_exists(context: HiveContext, person_key: str) -> None:
    source = context.person_exists
    if source is None:
        return
    if callable(source):
        exists = bool(source(person_key))
    else:
        exists = person_key in source
    if not exists:
        raise ValueError(f"Unknown person {person_key!r}")


def _bee_data(context: HiveContext, bee_id: str) -> Mapping[str, Any] | None:
    source = context.bee_lookup
    if source is None:
        return None
    if callable(source):
        value = source(bee_id)
    elif isinstance(source, Mapping):
        value = source.get(bee_id)
    else:
        value = None
    if value is None:
        raise ValueError(f"Unknown bee {bee_id!r}")
    if isinstance(value, BaseModel):
        return value.model_dump(mode="python")
    if isinstance(value, Mapping):
        return value
    return {
        "enabled": getattr(value, "enabled", True),
        "tool_grants": getattr(value, "tool_grants", None),
        "tool_pack": getattr(value, "tool_pack", None),
        "kind": getattr(value, "kind", None),
    }


def _check_bee(context: HiveContext, bee_id: str) -> Mapping[str, Any] | None:
    data = _bee_data(context, bee_id)
    if data is None:
        return None
    if data.get("enabled", True) is False:
        raise ValueError(f"Bee {bee_id!r} is disabled")
    return data


def _pack_for_bee(context: HiveContext, bee: Mapping[str, Any] | Any) -> Any:
    if isinstance(bee, Mapping):
        if bee.get("pack") is not None:
            return bee.get("pack")
        pack_id = bee.get("tool_pack")
    else:
        pack = getattr(bee, "pack", None)
        if pack is not None:
            return pack
        pack_id = getattr(bee, "tool_pack", None)
    if not pack_id:
        return None
    source = context.packs
    if source is None:
        return None
    if callable(source):
        return source(str(pack_id))
    if isinstance(source, Mapping):
        return source.get(str(pack_id))
    return None


def _effective_bee_grants(bee: Mapping[str, Any] | Any, context: HiveContext) -> list[str]:
    from .bees import effective_grants

    return effective_grants(bee, _pack_for_bee(context, bee))


def _check_channels(context: HiveContext, person_key: str, channels: Collection[str]) -> None:
    source = context.delivery_channels
    if source is None:
        return
    value: Collection[str] | None
    if callable(source):
        value = source(person_key)
    elif isinstance(source, Mapping):
        value = source.get(person_key)
    else:
        value = None
    available = frozenset(str(item) for item in (value or ()))
    for channel in channels:
        if channel not in available:
            raise ValueError(f"Delivery channel {channel!r} does not exist for {person_key!r}")


def _validate_rrule(rrule: str, timezone_name: str, *, max_runs_per_day: int) -> None:
    bare = rrule.strip().upper().removeprefix("RRULE:")
    if not bare:
        raise ValueError("A schedule needs a recurrence rule")
    parts = recurrence.parse(rrule)
    frequency = parts.get("FREQ")
    if frequency is None:
        raise ValueError("Recurrence rule is missing FREQ")
    if frequency == "SECONDLY":
        raise ValueError(f"A schedule can repeat at most every {MIN_INTERVAL_MINUTES} minutes")
    interval_text = parts.get("INTERVAL", "1")
    if not interval_text.isdigit() or int(interval_text) < 1:
        raise ValueError("Recurrence INTERVAL must be a positive whole number")
    interval = int(interval_text)
    if frequency == "MINUTELY" and interval < MIN_INTERVAL_MINUTES:
        raise ValueError(f"A schedule can repeat at most every {MIN_INTERVAL_MINUTES} minutes")
    count_text = parts.get("COUNT")
    if count_text is not None and (not count_text.isdigit() or int(count_text) < 1):
        raise ValueError("Recurrence COUNT must be a positive whole number")
    bysecond = parts.get("BYSECOND")
    if bysecond is not None and any(part.strip() != "0" for part in bysecond.split(",")):
        raise ValueError("A schedule may not fire more than once a minute")
    zone = ZoneInfo(timezone_name)
    start = datetime(2024, 1, 1, tzinfo=zone)
    try:
        rule = rrulestr(f"RRULE:{bare}", dtstart=start)
        occurrences = rule.between(start, start + timedelta(days=8), inc=True)
    except (TypeError, ValueError) as error:
        raise ValueError(f"Invalid recurrence rule: {error}") from None
    if not occurrences:
        return
    minimum_gap = timedelta(minutes=MIN_INTERVAL_MINUTES)
    for previous, current in zip(occurrences, occurrences[1:]):
        if current - previous < minimum_gap:
            raise ValueError(f"A schedule can repeat at most every {MIN_INTERVAL_MINUTES} minutes")
    day = timedelta(days=1)
    end = 0
    for begin, first in enumerate(occurrences):
        while end < len(occurrences) and occurrences[end] - first < day:
            end += 1
        if end - begin > max_runs_per_day:
            raise ValueError(f"A schedule may run at most {max_runs_per_day} times per day")


class Budget(BaseModel):
    """Per-run limits for a bee or automation, capped by the global maxima (G8)."""

    model_config = ConfigDict(extra="forbid", strict=True)

    max_seconds: int = Field(default=DEFAULT_MAX_SECONDS, ge=MIN_SECONDS, le=MAX_SECONDS)
    max_output_tokens: int = Field(
        default=DEFAULT_MAX_OUTPUT_TOKENS, ge=MIN_OUTPUT_TOKENS, le=MAX_OUTPUT_TOKENS
    )
    max_tool_calls: int = Field(default=DEFAULT_MAX_TOOL_CALLS, ge=MIN_TOOL_CALLS, le=MAX_TOOL_CALLS)


class ScheduleTrigger(BaseModel):
    """A recurring schedule trigger. ``rrule`` is parsed and held to the G7 floors."""

    model_config = ConfigDict(extra="forbid")

    type: Literal["schedule"] = "schedule"
    rrule: Rrule
    timezone: TimezoneName = "UTC"
    until: AwareDatetime | None = None

    @field_validator("timezone")
    @classmethod
    def _timezone(cls, value: str) -> str:
        return _zone_name(value)

    @model_validator(mode="after")
    def _validate(self, info: ValidationInfo) -> ScheduleTrigger:
        context = _context(info)
        _validate_rrule(
            self.rrule, self.timezone, max_runs_per_day=context.max_runs_per_day
        )
        reject_secrets(self.model_dump(mode="python"), label="trigger")
        return self


class ManualTrigger(BaseModel):
    """A trigger that only run-now and chat can activate."""

    model_config = ConfigDict(extra="forbid")

    type: Literal["manual"] = "manual"

    @model_validator(mode="after")
    def _validate(self) -> ManualTrigger:
        reject_secrets(self.model_dump(mode="python"), label="trigger")
        return self


class WebhookTrigger(BaseModel):
    """A webhook trigger referencing a secret in ``settings_store`` (never the secret)."""

    model_config = ConfigDict(extra="forbid")

    type: Literal["webhook"] = "webhook"
    secret_ref: SecretRef

    @field_validator("secret_ref")
    @classmethod
    def _reference(cls, value: str) -> str:
        if not SECRET_REF_PATTERN.fullmatch(value):
            raise ValueError("secret_ref must be a settings key name")
        return value

    @model_validator(mode="after")
    def _validate(self) -> WebhookTrigger:
        reject_secrets(self.model_dump(mode="python"), label="trigger")
        return self


HaEntity = Annotated[str, StringConstraints(max_length=255, pattern=HA_ENTITY_PATTERN.pattern)]
HaValue = Annotated[str, StringConstraints(min_length=1, max_length=255)]
ClockTime = Annotated[str, StringConstraints(pattern=r"^([01][0-9]|2[0-3]):[0-5][0-9]$")]


class HaStateCondition(BaseModel):
    """Another entity that must be in this state when an ``ha_state`` trigger fires."""

    model_config = ConfigDict(extra="forbid")

    entity_id: HaEntity
    state: HaValue


class HaStateTrigger(BaseModel):
    """A Home Assistant entity that changes to a state, and perhaps stays there for a while.

    Matching is code only (``biflok.house.triggers``). With ``message`` the person is told
    exactly that and no model runs; without it the bee carries out the instruction with
    read-only tools. ``message`` may use {name}, {state} and {minutes}.
    """

    model_config = ConfigDict(extra="forbid")

    type: Literal["ha_state"] = "ha_state"
    entity_id: HaEntity
    from_state: HaValue | None = None
    to: HaValue | None = None
    above: float | None = Field(default=None, allow_inf_nan=False)
    below: float | None = Field(default=None, allow_inf_nan=False)
    for_seconds: int = Field(default=0, ge=0, le=86_400)
    between: tuple[ClockTime, ClockTime] | None = None
    timezone: TimezoneName = "Europe/Copenhagen"
    conditions: list[HaStateCondition] = Field(default_factory=list, max_length=5)
    cooldown_seconds: int = Field(default=1800, ge=60, le=86_400)
    message: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)] | None = None

    @field_validator("timezone")
    @classmethod
    def _timezone(cls, value: str) -> str:
        return _zone_name(value)

    @model_validator(mode="after")
    def _validate(self) -> HaStateTrigger:
        numeric = self.above is not None or self.below is not None
        if (self.to is not None) == numeric:
            raise ValueError("Give either a state to change to, or a number to go above or below")
        if self.above is not None and self.below is not None and self.above >= self.below:
            raise ValueError("above must be lower than below")
        if self.from_state is not None and self.from_state == self.to:
            raise ValueError("from_state and to are the same state")
        if self.between is not None and self.between[0] == self.between[1]:
            raise ValueError("The two times are the same")
        for name in re.findall(r"\{([^{}]*)\}", self.message or ""):
            if name not in {"name", "state", "minutes"}:
                raise ValueError("The message may use {name}, {state} and {minutes}")
        reject_secrets(self.model_dump(mode="python"), label="trigger")
        return self


class ReservedTrigger(BaseModel):
    """A trigger type accepted by the schema and rejected by the runner for now."""

    model_config = ConfigDict(extra="allow")

    type: ReservedTriggerType

    @model_validator(mode="after")
    def _validate(self) -> ReservedTrigger:
        reject_secrets(self.model_dump(mode="python"), label="trigger")
        return self


TriggerUnion = Annotated[
    ScheduleTrigger | ManualTrigger | WebhookTrigger | HaStateTrigger | ReservedTrigger,
    Field(discriminator="type"),
]


class TriggerSpec(RootModel[TriggerUnion]):
    """Discriminated trigger wrapper; ``is_reserved`` flags the later-phase types."""

    @property
    def type(self) -> str:
        return str(self.root.type)

    @property
    def is_reserved(self) -> bool:
        return isinstance(self.root, ReservedTrigger)

    def model_dump(self, **kwargs: Any) -> dict[str, Any]:
        return dict(super().model_dump(**kwargs))

    @model_validator(mode="after")
    def _validate(self) -> TriggerSpec:
        reject_secrets(self.root.model_dump(mode="python"), label="trigger")
        return self


def is_reserved_trigger(
    spec: TriggerSpec | BaseModel | Mapping[str, Any] | str,
) -> bool:
    """Whether a trigger (or its raw type/body) is one of the reserved types."""
    if isinstance(spec, TriggerSpec):
        return spec.is_reserved
    if isinstance(spec, Mapping):
        return spec.get("type") in RESERVED_TRIGGER_TYPES
    if isinstance(spec, BaseModel):
        return getattr(spec, "type", None) in RESERVED_TRIGGER_TYPES
    return spec in RESERVED_TRIGGER_TYPES


class DeliverySpec(BaseModel):
    """Where a run's answer goes. ``channels: null`` means the person's own priority."""

    model_config = ConfigDict(extra="forbid")

    mode: DeliveryMode = "notify"
    channels: list[ChannelToken] | None = Field(default=None, max_length=MAX_DELIVERY_CHANNELS)
    quiet_hours: bool = True

    @field_validator("channels")
    @classmethod
    def _unique_channels(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        return _validate_unique(value, "Delivery channels")

    @model_validator(mode="after")
    def _validate(self, info: ValidationInfo) -> DeliverySpec:
        if self.mode == "speak" and not self.channels:
            raise ValueError("A speak delivery needs at least one area channel")
        reject_secrets(self.model_dump(mode="python"), label="delivery")
        context = _context(info)
        if context.person_key is not None and self.channels:
            _check_channels(context, context.person_key, self.channels)
        return self


class BeeDef(BaseModel):
    """One bee's editable definition (``bees`` table, migrated in 0046)."""

    model_config = ConfigDict(extra="forbid")

    id: BeeId
    name: Name
    role: BeeRole
    kind: BeeKind = "custom"
    mascot: BeeMascot = "bee"
    accent: Accent = "honey"
    description: Description
    skills: list[Skill] = Field(default_factory=list, max_length=MAX_SKILLS)
    prompt: Prompt = ""
    model_role: ModelRole = "primary"
    tool_grants: list[ToolId] = Field(default_factory=list, max_length=MAX_TOOLS)
    budget: Budget = Field(default_factory=Budget)
    colony_role: ColonyRole | None = None
    owner_person: PersonKey | None = None
    enabled: bool = True
    seeded_from: SeededFrom | None = None
    tool_pack: PackId | None = None
    avatar: str | None = None
    tagline: Tagline | None = None
    rev: int = Field(default=1, ge=1)

    @field_validator("id")
    @classmethod
    def _id_slug(cls, value: str) -> str:
        if not BEE_ID_PATTERN.fullmatch(value):
            raise ValueError("A bee id is a lowercase slug such as 'scout' or 'meal-planner'")
        return value

    @field_validator("skills")
    @classmethod
    def _unique_skills(cls, value: list[str]) -> list[str]:
        return _validate_unique(value, "Skills")

    @field_validator("tool_grants")
    @classmethod
    def _grants(cls, value: list[str]) -> list[str]:
        patterns = [_validate_grant_pattern(item) for item in value]
        return _validate_unique(patterns, "Tool grants")

    @field_validator("avatar")
    @classmethod
    def _avatar(cls, value: str | None) -> str | None:
        return _validate_avatar(value)

    @field_validator("tagline")
    @classmethod
    def _tagline(cls, value: str | None) -> str | None:
        return _validate_tagline(value)

    @model_validator(mode="after")
    def _validate(self, info: ValidationInfo) -> BeeDef:
        reject_secrets(self.model_dump(mode="python"), label="bee")
        context = _context(info)
        if self.kind == "pet":
            if self.tool_grants or self.tool_pack not in (None, "social"):
                raise ValueError("Pets can only read and post on the board.")
        effective = _effective_bee_grants(self, context)
        if self.owner_person is not None:
            _check_person_exists(context, self.owner_person)
            _check_person_grants(effective, self.owner_person, context)
        _check_grant_patterns(effective, context)
        return self


_PROBE_KIND_FIELDS: dict[str, frozenset[str]] = {
    "http": frozenset({"url", "mode", "selector", "json_path", "pattern"}),
    "rss": frozenset({"url"}),
    "github_release": frozenset({"repo", "include_prereleases"}),
    "pypi": frozenset({"package"}),
    "npm": frozenset({"package"}),
    "docker_tag": frozenset({"image", "tag_pattern"}),
    "ha_state": frozenset({"entity_id", "attribute"}),
    "syndex": frozenset({"query", "filter"}),
}
_PROBE_SPECIFIC_FIELDS = frozenset().union(*_PROBE_KIND_FIELDS.values())


def _validate_probe_url(value: Any) -> str:
    if not isinstance(value, str):
        raise ValueError("A probe url must be text")
    url = value.strip()
    if not 8 <= len(url) <= 2048:
        raise ValueError("A probe url must be between 8 and 2048 characters")
    if any(character.isspace() for character in url):
        raise ValueError("A probe url must not include spaces")
    from urllib.parse import urlsplit

    parsed = urlsplit(url)
    if parsed.scheme.casefold() not in {"http", "https"}:
        raise ValueError("A probe url must start with http:// or https://")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("A probe url must not include a username or password")
    if not parsed.hostname:
        raise ValueError("A probe url must include a host")
    try:
        parsed.port
    except ValueError:
        raise ValueError("A probe url must include a valid port") from None
    return url


def _validate_json_path(value: str) -> None:
    text = value.strip()
    if not text or text.startswith(".") or text.endswith(".") or ".." in text:
        raise ValueError("Invalid JSON path")
    position = 0
    while position < len(text):
        character = text[position]
        if character == "[":
            end = text.find("]", position + 1)
            if end < 0:
                raise ValueError("Invalid JSON path")
            inner = text[position + 1:end].strip()
            if not inner:
                raise ValueError("Invalid JSON path")
            if inner[0] in "\"'" and inner[-1] == inner[0]:
                if len(inner) < 2:
                    raise ValueError("Invalid JSON path")
            elif not inner.isdigit():
                raise ValueError("Invalid JSON path")
            position = end + 1
        elif character == "]":
            raise ValueError("Invalid JSON path")
        else:
            position += 1


class ProbeSpec(BaseModel):
    """The optional model-free first stage of an automation (``automations.probe``, 0050).

    ``every_minutes`` is None when the probe follows the automation's own schedule; when
    set it may not go below the five-minute floor (G14). The eight built-in kinds carry
    their own strict fields; an unknown kind slug is accepted with common fields only so
    tests and future kinds can register their own handler. A stored ``model_dump`` may
    include every optional field as null/false, so kind checks look at set values rather
    than ``model_fields_set``.
    """

    model_config = ConfigDict(extra="forbid")

    kind: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]
    every_minutes: int | None = Field(default=None, ge=MIN_INTERVAL_MINUTES)
    url: str | None = None
    mode: Literal["status", "hash", "selector", "json_path", "regex"] | None = None
    selector: str | None = None
    json_path: str | None = None
    pattern: str | None = None
    repo: str | None = None
    include_prereleases: bool = False
    package: str | None = None
    image: str | None = None
    tag_pattern: str | None = None
    entity_id: str | None = None
    attribute: str | None = None
    query: Literal["incidents", "health"] | None = None
    filter: str | None = None

    @field_validator("kind")
    @classmethod
    def _kind(cls, value: str) -> str:
        if not PROBE_KIND_PATTERN.fullmatch(value):
            raise ValueError("A probe kind is a lowercase slug such as 'http' or 'rss'")
        return value

    @field_validator("url")
    @classmethod
    def _url(cls, value: str | None) -> str | None:
        return None if value is None else _validate_probe_url(value)

    @model_validator(mode="after")
    def _validate(self, info: ValidationInfo) -> ProbeSpec:
        reject_secrets(self.model_dump(mode="python"), label="probe")
        kind = self.kind
        if kind not in PROBE_KINDS:
            for name in _PROBE_SPECIFIC_FIELDS:
                value = getattr(self, name)
                if value not in (None, False):
                    raise ValueError(f"Probe kind {kind!r} does not use the field {name!r}")
            return self

        allowed = _PROBE_KIND_FIELDS[kind] | {"kind", "every_minutes"}
        for name in _PROBE_SPECIFIC_FIELDS - allowed:
            value = getattr(self, name)
            if value not in (None, False):
                raise ValueError(f"Probe kind {kind!r} does not use the field {name!r}")

        def require(name: str) -> str:
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"A {kind} probe requires {name!r}")
            return value.strip()

        if kind == "http":
            require("url")
            if self.mode is None:
                raise ValueError("An http probe requires a mode")
            if self.mode == "selector":
                require("selector")
            elif self.selector is not None:
                raise ValueError("selector is only used when mode is 'selector'")
            if self.mode == "json_path":
                _validate_json_path(require("json_path"))
            elif self.json_path is not None:
                raise ValueError("json_path is only used when mode is 'json_path'")
            if self.mode == "regex":
                require("pattern")
            elif self.pattern is not None:
                raise ValueError("pattern is only used when mode is 'regex'")
            if self.pattern is not None:
                try:
                    re.compile(self.pattern)
                except re.error as error:
                    raise ValueError(f"Invalid regular expression: {error}") from None
        elif kind == "rss":
            require("url")
        elif kind == "github_release":
            repo = require("repo")
            if len(repo) > 200 or not GITHUB_REPO_PATTERN.fullmatch(repo):
                raise ValueError("A github_release repo must look like owner/name")
        elif kind == "pypi":
            package = require("package")
            if len(package) > 200 or not PYPI_PACKAGE_PATTERN.fullmatch(package):
                raise ValueError("Invalid PyPI package name")
        elif kind == "npm":
            package = require("package")
            if len(package) > 214 or not NPM_PACKAGE_PATTERN.fullmatch(package):
                raise ValueError("Invalid npm package name")
        elif kind == "docker_tag":
            image = require("image")
            if len(image) > 200 or not DOCKER_IMAGE_PATTERN.fullmatch(image):
                raise ValueError("A docker_tag image must look like namespace/name")
            if self.tag_pattern is not None:
                if not self.tag_pattern.strip():
                    raise ValueError("tag_pattern may not be blank")
                try:
                    re.compile(self.tag_pattern)
                except re.error as error:
                    raise ValueError(f"Invalid regular expression: {error}") from None
        elif kind == "ha_state":
            entity = require("entity_id")
            if len(entity) > 255 or not HA_ENTITY_PATTERN.fullmatch(entity):
                raise ValueError("A Home Assistant entity id looks like sensor.name")
            if self.attribute is not None and not self.attribute.strip():
                raise ValueError("attribute may not be blank")
            context = _context(info)
            if entity in context.ha_blocklist:
                raise ValueError("This entity is on the Home Assistant blocklist.")
        elif kind == "syndex":
            if self.query is None:
                raise ValueError("A syndex probe requires query 'incidents' or 'health'")
            if self.filter is not None and not self.filter.strip():
                raise ValueError("filter may not be blank")
        return self


class AutomationDef(BaseModel):
    """One automation's editable definition (``automations`` table, 0047)."""

    model_config = ConfigDict(extra="forbid")

    slug: AutomationSlug
    person_key: PersonKey
    title: Title
    kind: AutomationKind = "custom"
    bee_id: BeeId = "worker"
    instruction: Instruction
    tools: list[ToolId] = Field(default_factory=list, max_length=MAX_TOOLS)
    trigger: TriggerSpec
    condition: Condition = "change"
    match_hint: MatchHint | None = None
    delivery: DeliverySpec = Field(default_factory=DeliverySpec)
    budget: Budget | None = None
    probe: ProbeSpec | None = None
    status: AutomationStatus = "active"
    expires_at: AwareDatetime | None = None
    max_runs: int | None = Field(default=None, ge=1)
    rev: int = Field(default=1, ge=1)

    @field_validator("slug")
    @classmethod
    def _slug(cls, value: str) -> str:
        if not AUTOMATION_SLUG_PATTERN.fullmatch(value):
            raise ValueError("An automation slug is a lowercase slug such as 'daily-auto-search'")
        return value

    @field_validator("person_key")
    @classmethod
    def _owner(cls, value: str) -> str:
        if value == "household":
            raise ValueError("An automation belongs to a person, not 'household'")
        return value

    @field_validator("tools")
    @classmethod
    def _tools(cls, value: list[str]) -> list[str]:
        tools = [_validate_tool_id(item) for item in value]
        return _validate_unique(tools, "Tools")

    @model_validator(mode="after")
    def _validate(self, info: ValidationInfo) -> AutomationDef:
        reject_secrets(self.model_dump(mode="python"), label="automation")
        context = _context(info)
        _check_person_exists(context, self.person_key)
        bee_data = _bee_data(context, self.bee_id)
        if (
            bee_data is not None
            and str(bee_data.get("kind") or "") == "pet"
            and self.kind != "pet_activity"
        ):
            raise ValueError("A pet can't be the bee of an automation.")
        if (
            bee_data is not None
            and self.kind == "pet_activity"
            and str(bee_data.get("kind") or "") != "pet"
        ):
            raise ValueError("A pet_activity automation must use a pet bee.")
        bee = _check_bee(context, self.bee_id)
        _check_known_tools(self.tools, context)
        _check_person_tools(self.tools, self.person_key, context)
        if bee is not None:
            has_grants = "tool_grants" in bee and bee.get("tool_grants") is not None
            if has_grants or _pack_for_bee(context, bee) is not None:
                patterns = _effective_bee_grants(bee, context)
                for tool in self.tools:
                    if not any(_pattern_covers(pattern, tool) for pattern in patterns):
                        raise ValueError(
                            f"Tool {tool!r} is not granted to bee {self.bee_id!r}"
                        )
        if self.delivery.channels:
            _check_channels(context, self.person_key, self.delivery.channels)
        return self


class Patch(BaseModel):
    """Base for partial-definition patches: unset fields keep their stored value."""

    model_config = ConfigDict(extra="forbid")

    def apply(self, base: Any, *, context: Any = None) -> Any:
        raise NotImplementedError


_AUTOMATION_PATCH_REQUIRED = frozenset(
    {"title", "kind", "bee_id", "instruction", "tools", "trigger", "condition", "delivery", "status"}
)
_BEE_PATCH_REQUIRED = frozenset(
    {
        "name", "role", "mascot", "accent", "description", "skills", "prompt", "model_role",
        "tool_grants", "budget", "enabled",
    }
)


class AutomationPatch(Patch):
    """A partial automation update; fields left unset keep their stored value."""

    title: Title | None = None
    kind: AutomationKind | None = None
    bee_id: BeeId | None = None
    instruction: Instruction | None = None
    tools: list[ToolId] | None = Field(default=None, max_length=MAX_TOOLS)
    trigger: TriggerSpec | None = None
    condition: Condition | None = None
    match_hint: MatchHint | None = None
    delivery: DeliverySpec | None = None
    budget: Budget | None = None
    probe: ProbeSpec | None = None
    status: AutomationStatus | None = None
    expires_at: AwareDatetime | None = None
    max_runs: int | None = Field(default=None, ge=1)

    @field_validator("tools")
    @classmethod
    def _tools(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        tools = [_validate_tool_id(item) for item in value]
        return _validate_unique(tools, "Tools")

    @model_validator(mode="after")
    def _validate(self, info: ValidationInfo) -> AutomationPatch:
        for name in self.model_fields_set & _AUTOMATION_PATCH_REQUIRED:
            if getattr(self, name) is None:
                raise ValueError(f"{name} may not be null")
        provided = self.model_dump(exclude_unset=True, mode="python")
        reject_secrets(provided, label="patch")
        context = _context(info)
        if "tools" in self.model_fields_set and self.tools is not None:
            _check_known_tools(self.tools, context)
            if context.person_key is not None:
                _check_person_tools(self.tools, context.person_key, context)
        if "bee_id" in self.model_fields_set and self.bee_id is not None:
            _check_bee(context, self.bee_id)
        return self

    def apply(self, base: AutomationDef, *, context: Any = None) -> AutomationDef:
        return apply_automation_patch(base, self, context=context)


class BeePatch(Patch):
    """A partial bee update; fields left unset keep their stored value."""

    name: Name | None = None
    role: BeeRole | None = None
    mascot: BeeMascot | None = None
    accent: Accent | None = None
    description: Description | None = None
    skills: list[Skill] | None = Field(default=None, max_length=MAX_SKILLS)
    prompt: Prompt | None = None
    model_role: ModelRole | None = None
    tool_grants: list[ToolId] | None = Field(default=None, max_length=MAX_TOOLS)
    budget: Budget | None = None
    colony_role: ColonyRole | None = None
    owner_person: PersonKey | None = None
    enabled: bool | None = None
    seeded_from: SeededFrom | None = None
    tool_pack: PackId | None = None
    avatar: str | None = None
    tagline: Tagline | None = None

    @field_validator("avatar")
    @classmethod
    def _avatar(cls, value: str | None) -> str | None:
        return _validate_avatar(value)

    @field_validator("tagline")
    @classmethod
    def _tagline(cls, value: str | None) -> str | None:
        return _validate_tagline(value)

    @field_validator("skills")
    @classmethod
    def _skills(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        return _validate_unique(value, "Skills")

    @field_validator("tool_grants")
    @classmethod
    def _grants(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        patterns = [_validate_grant_pattern(item) for item in value]
        return _validate_unique(patterns, "Tool grants")

    @model_validator(mode="after")
    def _validate(self, info: ValidationInfo) -> BeePatch:
        for name in self.model_fields_set & _BEE_PATCH_REQUIRED:
            if getattr(self, name) is None:
                raise ValueError(f"{name} may not be null")
        provided = self.model_dump(exclude_unset=True, mode="python")
        reject_secrets(provided, label="patch")
        context = _context(info)
        if "tool_grants" in self.model_fields_set and self.tool_grants is not None:
            _check_grant_patterns(self.tool_grants, context)
        if "owner_person" in self.model_fields_set and self.owner_person is not None:
            _check_person_exists(context, self.owner_person)
        return self

    def apply(self, base: BeeDef, *, context: Any = None) -> BeeDef:
        return apply_bee_patch(base, self, context=context)


def apply_automation_patch(
    base: AutomationDef,
    patch: AutomationPatch | Mapping[str, Any],
    *,
    context: HiveContext | Mapping[str, Any] | None = None,
) -> AutomationDef:
    """Merge a patch onto an automation definition and validate the complete result."""
    update = (
        patch
        if isinstance(patch, AutomationPatch)
        else AutomationPatch.model_validate(patch, context=context)
    )
    changes = update.model_dump(exclude_unset=True, mode="python")
    merged = {**base.model_dump(mode="python"), **changes}
    return AutomationDef.model_validate(merged, context=context)


def apply_bee_patch(
    base: BeeDef,
    patch: BeePatch | Mapping[str, Any],
    *,
    context: HiveContext | Mapping[str, Any] | None = None,
) -> BeeDef:
    """Merge a patch onto a bee definition and validate the complete result."""
    update = patch if isinstance(patch, BeePatch) else BeePatch.model_validate(patch, context=context)
    changes = update.model_dump(exclude_unset=True, mode="python")
    merged = {**base.model_dump(mode="python"), **changes}
    return BeeDef.model_validate(merged, context=context)


def apply_patch(
    base: BeeDef | AutomationDef,
    patch: BeePatch | AutomationPatch | Mapping[str, Any],
    *,
    context: HiveContext | Mapping[str, Any] | None = None,
) -> BeeDef | AutomationDef:
    """Apply a bee or automation patch to the matching definition type."""
    if isinstance(base, BeeDef):
        if isinstance(patch, AutomationPatch):
            raise TypeError("An automation patch cannot be applied to a bee")
        return apply_bee_patch(base, patch, context=context)
    if isinstance(patch, BeePatch):
        raise TypeError("A bee patch cannot be applied to an automation")
    return apply_automation_patch(base, patch, context=context)
