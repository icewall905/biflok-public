"""The Hive action registry.

Every console route, ``hive.*`` chat tool and MCP tool is generated from the actions
declared here. The registry deliberately has no verbs for the guardrail G1 areas:
device-control settings, the HA blocklist, permissions, tokens, accounts,
notification channels, model endpoints and global budgets are not Hive definitions.

The write verbs carry the guardrails from ``upgrade-plan/05-guardrails.md`` inside the
action layer: write caps (G5), no self-amplification (G6), schedule floors and daily
limits (G7), secret rejection through the schema (G9), kill-switch rules (G10), tagged
revisions and soft deletes (G11) and webhook read-only tool policy (G12).
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta, timezone
import difflib
import hashlib
import inspect
import json
import logging
from types import SimpleNamespace
from typing import Annotated, Any, Literal
from zoneinfo import ZoneInfo

from dateutil.rrule import rrulestr
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from .. import assistants, db, recurrence
from ..mailtriage.models import ItemDecision, OverviewRange, UserVerdict
from ..research import engine as research_engine
from ..schedules import ScheduleStore
from ..settings_store import public_home_assistant_sections
from . import messages as hive_messages
from . import automations, bees, board as hive_board, digest as hive_digest, events as hive_events, life as hive_life, packs, pets as hive_pets, prompts, revisions, seeds, teams as hive_teams
from . import schema as hive_schema
from .bees import EVIDENCE_RULE
from .context import CallContext
from .probes import KINDS as PROBE_KINDS
from .probes import Observation, ProbeContext, ProbeDeferred, check as probe_rate_check
from .probes.describe import describe_kinds
from .probes.runner_stage import _fetch as _probe_fetch, _host_for as _probe_host
from .revisions import Author, Conflict, Saved
from .schema import (
    AutomationDef,
    AutomationPatch,
    BeeDef,
    BeePatch,
    HiveContext,
    TriggerSpec,
    apply_automation_patch,
    apply_bee_patch,
)

LOGGER = logging.getLogger("biflok.hive.actions")

Access = Literal["read", "write"]


class ActionError(Exception):
    """A caller-facing action failure with a stable code."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class ActionArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")


class EmptyArguments(ActionArguments):
    pass


class BeeListArguments(ActionArguments):
    include_disabled: bool = False
    include_roles: bool = False


class BeeGetArguments(ActionArguments):
    id: str = Field(min_length=2, max_length=40)


class BeeHistoryArguments(ActionArguments):
    id: str = Field(min_length=2, max_length=40)
    limit: int | None = Field(default=None, ge=1, le=200)


class AutomationListArguments(ActionArguments):
    owner: str | None = None
    bee: str | None = None
    status: str | None = None
    text: str | None = Field(default=None, max_length=200)
    limit: int = Field(default=100, ge=1, le=500)
    include_done: bool = False
    # Only what changed in the last N hours, for a digest (turn 1081).
    changed_since_hours: int | None = Field(default=None, ge=1, le=24 * 31)
    # One short line per automation instead of its whole definition and state.
    compact: bool = False


class AutomationGetArguments(ActionArguments):
    ref: str = Field(min_length=1, max_length=128)


class AutomationHistoryArguments(ActionArguments):
    ref: str = Field(min_length=1, max_length=128)
    limit: int | None = Field(default=None, ge=1, le=200)


class _AutomationRefArguments(ActionArguments):
    """An automation may be named by ``ref`` (id or slug) or by ``id``."""

    ref: str | None = Field(default=None, min_length=1, max_length=128)
    id: int | str | None = None


class ProbeTestArguments(ActionArguments):
    """One probe test fetch: a probe spec dictionary, validated with the HA blocklist."""

    probe: dict[str, Any] = Field(...)


class ProbeKindsArguments(ActionArguments):
    pass


_AUTOMATION_FIELD_NAMES = tuple(name for name in AutomationDef.model_fields if name != "rev")
_AUTOMATION_PATCH_FIELD_NAMES = tuple(AutomationPatch.model_fields)
_BEE_FIELD_NAMES = tuple(name for name in BeeDef.model_fields if name != "rev")
_BEE_PATCH_FIELD_NAMES = tuple(BeePatch.model_fields)


class AutomationCreateArguments(ActionArguments):
    """A full automation definition, either flat or nested in ``definition``."""

    definition: dict[str, Any] | None = None
    slug: Any = None
    person_key: Any = None
    title: Any = None
    kind: Any = None
    bee_id: Any = None
    instruction: Any = None
    tools: Any = None
    trigger: Any = None
    condition: Any = None
    match_hint: Any = None
    delivery: Any = None
    budget: Any = None
    probe: Any = None
    status: Any = None
    expires_at: Any = None
    max_runs: Any = None
    reason: str | None = Field(default=None, max_length=1000)


class AutomationUpdateArguments(_AutomationRefArguments):
    """A partial automation patch with optimistic concurrency."""

    base_rev: int = Field(ge=0)
    patch: dict[str, Any] = Field(default_factory=dict)
    reason: str | None = Field(default=None, max_length=1000)
    title: Any = None
    kind: Any = None
    bee_id: Any = None
    instruction: Any = None
    tools: Any = None
    trigger: Any = None
    condition: Any = None
    match_hint: Any = None
    delivery: Any = None
    budget: Any = None
    probe: Any = None
    status: Any = None
    expires_at: Any = None
    max_runs: Any = None


class AutomationDryRunArguments(_AutomationRefArguments):
    patch: dict[str, Any] | None = None
    definition: dict[str, Any] | None = None
    base_rev: int | None = Field(default=None, ge=0)
    execute_once: bool = False
    reason: str | None = Field(default=None, max_length=1000)


class AutomationRunNowArguments(_AutomationRefArguments):
    reason: str | None = Field(default=None, max_length=1000)


class AutomationPauseArguments(_AutomationRefArguments):
    base_rev: int | None = Field(default=None, ge=0)
    reason: str | None = Field(default=None, max_length=1000)


class AutomationResumeArguments(_AutomationRefArguments):
    base_rev: int | None = Field(default=None, ge=0)
    reason: str | None = Field(default=None, max_length=1000)


class AutomationRevertArguments(_AutomationRefArguments):
    to_rev: int = Field(ge=1)
    base_rev: int | None = Field(default=None, ge=0)
    reason: str | None = Field(default=None, max_length=1000)


class AutomationDeleteArguments(_AutomationRefArguments):
    base_rev: int | None = Field(default=None, ge=0)
    reason: str | None = Field(default=None, max_length=1000)


class BeeCreateArguments(ActionArguments):
    """A full bee definition, either flat or nested in ``definition``."""

    definition: dict[str, Any] | None = None
    id: Any = None
    name: Any = None
    role: Any = None
    kind: Any = None
    mascot: Any = None
    accent: Any = None
    description: Any = None
    skills: Any = None
    prompt: Any = None
    model_role: Any = None
    tool_grants: Any = None
    budget: Any = None
    colony_role: Any = None
    owner_person: Any = None
    enabled: Any = None
    seeded_from: Any = None
    tool_pack: Any = None
    avatar: Any = None
    tagline: Any = None
    dry_run: bool = False
    reason: str | None = Field(default=None, max_length=1000)


class BeeUpdateArguments(ActionArguments):
    id: str = Field(min_length=2, max_length=40)
    base_rev: int = Field(ge=1)
    patch: dict[str, Any] = Field(default_factory=dict)
    name: Any = None
    role: Any = None
    mascot: Any = None
    accent: Any = None
    description: Any = None
    skills: Any = None
    prompt: Any = None
    model_role: Any = None
    tool_grants: Any = None
    budget: Any = None
    colony_role: Any = None
    owner_person: Any = None
    enabled: Any = None
    seeded_from: Any = None
    tool_pack: Any = None
    avatar: Any = None
    tagline: Any = None
    reason: str | None = Field(default=None, max_length=1000)


class BeeRevertArguments(ActionArguments):
    id: str = Field(min_length=2, max_length=40)
    to_rev: int | None = Field(default=None, ge=1)
    base_rev: int | None = Field(default=None, ge=0)
    reset_to_template: bool = False
    reason: str | None = Field(default=None, max_length=1000)


class BeeTryArguments(ActionArguments):
    bee: str | None = Field(default=None, min_length=2, max_length=40)
    draft: dict[str, Any] | None = None
    message: str = Field(min_length=1, max_length=1000)


class BeeResetArguments(ActionArguments):
    id: str = Field(min_length=2, max_length=40)
    base_rev: int = Field(ge=1)
    reason: str | None = Field(default=None, max_length=1000)


class RunGetArguments(ActionArguments):
    id: int = Field(ge=1)


class DigestListArguments(ActionArguments):
    person: str | None = Field(default=None, min_length=1, max_length=128)


ForumSlug = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9-]{1,39}$")]


class BoardForumsArguments(ActionArguments):
    pass


class BoardListArguments(ActionArguments):
    limit: int = Field(default=20, ge=1, le=100)
    before: int | None = Field(default=None, ge=1)
    forum: ForumSlug | None = None


class BoardReadArguments(ActionArguments):
    thread_id: int = Field(ge=1)
    since_id: int | None = Field(default=None, ge=1)
    limit: int = Field(default=50, ge=1, le=200)


class BoardPostArguments(ActionArguments):
    topic: str | None = None
    thread_id: int | None = Field(default=None, ge=1)
    forum: ForumSlug | None = None
    body: str
    visibility: Literal["household", "person"] | None = None
    person_key: str | None = Field(default=None, min_length=1, max_length=128)
    reason: str | None = Field(default=None, max_length=1000)


class BoardReplyArguments(ActionArguments):
    post_id: int = Field(ge=1)
    body: str
    reason: str | None = Field(default=None, max_length=1000)


class BoardReactArguments(ActionArguments):
    post_id: int = Field(ge=1)
    emoji: str = Field(min_length=1, max_length=16)
    reason: str | None = Field(default=None, max_length=1000)


class BoardHideArguments(ActionArguments):
    post_id: int = Field(ge=1)
    reason: str | None = Field(default=None, max_length=1000)


class BoardModerateArguments(ActionArguments):
    thread_id: int = Field(ge=1)
    pinned: bool | None = None
    locked: bool | None = None
    forum: ForumSlug | None = None
    reason: str | None = Field(default=None, max_length=1000)


class BoardForumCreateArguments(ActionArguments):
    slug: ForumSlug
    category: str = Field(min_length=1, max_length=60)
    title: str = Field(min_length=1, max_length=80)
    description: str = Field(default="", max_length=300)
    position: int | None = Field(default=None, ge=0, le=100000)
    bees_may_post: bool = True
    locked: bool = False
    reason: str | None = Field(default=None, max_length=1000)


class BoardForumUpdateArguments(ActionArguments):
    forum: ForumSlug
    category: str | None = Field(default=None, min_length=1, max_length=60)
    title: str | None = Field(default=None, min_length=1, max_length=80)
    description: str | None = Field(default=None, max_length=300)
    position: int | None = Field(default=None, ge=0, le=100000)
    bees_may_post: bool | None = None
    locked: bool | None = None
    reason: str | None = Field(default=None, max_length=1000)


class BoardForumDeleteArguments(ActionArguments):
    forum: ForumSlug
    move_to: ForumSlug = "general"
    reason: str | None = Field(default=None, max_length=1000)


class BoardDeleteArguments(ActionArguments):
    post_id: int = Field(ge=1)
    reason: str | None = Field(default=None, max_length=1000)


class BoardWatchArguments(ActionArguments):
    thread_id: int = Field(ge=1)
    mode: Literal["watching", "muted", "default"]
    reason: str | None = Field(default=None, max_length=1000)


class BoardMarkReadArguments(ActionArguments):
    thread_id: int | None = Field(default=None, ge=1)
    forum: ForumSlug | None = None
    reason: str | None = Field(default=None, max_length=1000)


class BoardSearchArguments(ActionArguments):
    query: str = Field(min_length=hive_board.MIN_SEARCH_CHARS, max_length=200)
    forum: ForumSlug | None = None
    author: str | None = Field(default=None, min_length=1, max_length=128)
    limit: int = Field(default=hive_board.SEARCH_LIMIT, ge=1, le=100)


class BoardEditArguments(ActionArguments):
    post_id: int = Field(ge=1)
    body: str
    reason: str | None = Field(default=None, max_length=1000)


class BoardMembersArguments(ActionArguments):
    pass


class BoardInboxArguments(ActionArguments):
    limit: int = Field(default=30, ge=1, le=100)
    before: int | None = Field(default=None, ge=1)
    unread_only: bool = False
    overseen: bool = False


class BoardConversationArguments(ActionArguments):
    conversation_id: int = Field(ge=1)
    since_id: int | None = Field(default=None, ge=1)
    limit: int = Field(default=100, ge=1, le=200)


class BoardMessageArguments(ActionArguments):
    conversation_id: int | None = Field(default=None, ge=1)
    to: list[Annotated[str, StringConstraints(min_length=1, max_length=128)]] | None = Field(
        default=None, min_length=1, max_length=hive_messages.MAX_MEMBERS - 1)
    subject: str | None = Field(default=None, max_length=hive_messages.MAX_SUBJECT_CHARS)
    body: str
    reason: str | None = Field(default=None, max_length=1000)


class BoardConversationLeaveArguments(ActionArguments):
    conversation_id: int = Field(ge=1)
    reason: str | None = Field(default=None, max_length=1000)


class ResearchStartArguments(ActionArguments):
    question: str = Field(min_length=1, max_length=1000)
    depth: Literal["quick", "normal", "deep"] = "normal"
    reason: str | None = Field(default=None, max_length=1000)


class ResearchStatusArguments(ActionArguments):
    report_id: int = Field(ge=1)


class ResearchGetArguments(ActionArguments):
    report_id: int = Field(ge=1)


class ResearchListArguments(ActionArguments):
    limit: int = Field(default=20, ge=1, le=100)
    before: int | None = Field(default=None, ge=1)
    person: str | None = Field(default=None, min_length=1, max_length=128)


class ResearchCancelArguments(ActionArguments):
    report_id: int = Field(ge=1)
    reason: str | None = Field(default=None, max_length=1000)


class ResearchDeleteArguments(ActionArguments):
    report_id: int = Field(ge=1)
    reason: str | None = Field(default=None, max_length=1000)


class PromptListArguments(ActionArguments):
    pass


class PromptGetArguments(ActionArguments):
    key: str = Field(min_length=1, max_length=128)


class PromptSetArguments(ActionArguments):
    key: str = Field(min_length=1, max_length=128)
    body: str
    base_rev: int = Field(ge=0)
    reason: str | None = Field(default=None, max_length=1000)


class PromptResetArguments(ActionArguments):
    key: str = Field(min_length=1, max_length=128)
    base_rev: int = Field(ge=0)
    reason: str | None = Field(default=None, max_length=1000)


class ToolsCatalogArguments(ActionArguments):
    pass


class PackGetArguments(ActionArguments):
    id: str = Field(min_length=1, max_length=64)


class PackUpdateArguments(ActionArguments):
    id: str = Field(min_length=1, max_length=64)
    base_rev: int = Field(ge=1)
    patch: dict[str, Any] = Field(default_factory=dict)
    reason: str | None = Field(default=None, max_length=1000)


_TEAM_FIELD_NAMES = (
    "id", "name", "description", "protocol", "members", "rounds", "budget",
    "owner_person",
)


class TeamGetArguments(ActionArguments):
    id: str = Field(min_length=2, max_length=41)


class TeamCreateArguments(ActionArguments):
    """A full team definition, either flat or nested in ``definition``."""

    definition: dict[str, Any] | None = None
    id: Any = None
    name: Any = None
    description: Any = None
    protocol: Any = None
    members: Any = None
    rounds: Any = None
    budget: Any = None
    owner_person: Any = None
    reason: str | None = Field(default=None, max_length=1000)


class TeamUpdateArguments(ActionArguments):
    id: str = Field(min_length=2, max_length=41)
    base_rev: int = Field(ge=1)
    patch: dict[str, Any] = Field(default_factory=dict)
    reason: str | None = Field(default=None, max_length=1000)


class TeamDeleteArguments(ActionArguments):
    id: str = Field(min_length=2, max_length=41)
    base_rev: int | None = Field(default=None, ge=1)
    reason: str | None = Field(default=None, max_length=1000)


class TeamRevertArguments(ActionArguments):
    id: str = Field(min_length=2, max_length=41)
    to_rev: int = Field(ge=1)
    base_rev: int | None = Field(default=None, ge=0)
    reason: str | None = Field(default=None, max_length=1000)


class TeamStartArguments(ActionArguments):
    team_id: str = Field(min_length=2, max_length=41)
    question: str = Field(min_length=1, max_length=2000)
    reason: str | None = Field(default=None, max_length=1000)


class _TeamRunRefArguments(ActionArguments):
    """A team run named by ``id`` or ``team_run_id``."""

    id: int | None = Field(default=None, ge=1)
    team_run_id: int | None = Field(default=None, ge=1)
    reason: str | None = Field(default=None, max_length=1000)


class TeamRunGetArguments(_TeamRunRefArguments):
    pass


class TeamCancelArguments(_TeamRunRefArguments):
    pass


class RoleListArguments(ActionArguments):
    pass


class PetListArguments(ActionArguments):
    pass


class PetGetArguments(ActionArguments):
    id: str = Field(min_length=2, max_length=40)


class PetCreateArguments(ActionArguments):
    id: str = Field(min_length=2, max_length=40)
    name: str = Field(min_length=1, max_length=120)
    species: str = Field(min_length=1, max_length=32)
    avatar: str | None = None
    owner_person: str = Field(min_length=1, max_length=128)
    seed: dict[str, Any]
    cadence: dict[str, Any] | None = None
    quiet_hours: dict[str, Any] | None = None
    enabled: bool = False
    reason: str | None = Field(default=None, max_length=1000)


class PetUpdateArguments(ActionArguments):
    id: str = Field(min_length=2, max_length=40)
    base_rev: int = Field(ge=1)
    patch: dict[str, Any] = Field(default_factory=dict)
    name: Any = None
    avatar: Any = None
    enabled: Any = None
    cadence: Any = None
    quiet_hours: Any = None
    reason: str | None = Field(default=None, max_length=1000)


class PetSelfHistoryArguments(ActionArguments):
    id: str = Field(min_length=2, max_length=40)


class PetSelfDiffArguments(ActionArguments):
    id: str = Field(min_length=2, max_length=40)
    from_rev: int = Field(ge=1)
    to_rev: int = Field(ge=1)


class PetFreezeArguments(ActionArguments):
    id: str = Field(min_length=2, max_length=40)
    frozen: bool
    reason: str | None = Field(default=None, max_length=1000)


class PetSelfRevertArguments(ActionArguments):
    id: str = Field(min_length=2, max_length=40)
    to_rev: int = Field(ge=1)
    reason: str | None = Field(default=None, max_length=1000)


class PetSelfResetArguments(ActionArguments):
    id: str = Field(min_length=2, max_length=40)
    reason: str | None = Field(default=None, max_length=1000)


class PetSelfEditArguments(ActionArguments):
    id: str = Field(min_length=2, max_length=40)
    base_rev: int = Field(ge=1)
    patch: dict[str, Any] = Field(default_factory=dict)
    reason: str | None = Field(default=None, max_length=1000)


class MailtriageOverviewArguments(ActionArguments):
    """05 §5.3: the overview range, the same literals the console route validates."""

    range: OverviewRange = "24h"


class MailtriageItemsArguments(ActionArguments):
    """05 §5.3: summaries only — ItemSummary carries no body_excerpt, so none can leak."""

    decision: ItemDecision | None = None
    q: str | None = Field(default=None, max_length=200)
    limit: int = Field(default=20, ge=1, le=20)


class MailtriageCorrectArguments(ActionArguments):
    """05 §5.3: the verdict and an optional note; mark_unread is never accepted here."""

    item_id: int = Field(ge=1)
    verdict: UserVerdict
    note: str | None = Field(default=None, max_length=500)
    reason: str | None = Field(default=None, max_length=1000)


class MailtriageRerunArguments(ActionArguments):
    """05 §5.3: re-classify into a new, unapplied decision; the action never applies it."""

    item_id: int = Field(ge=1)
    reason: str | None = Field(default=None, max_length=1000)


class HealthPersonArguments(ActionArguments):
    person: str | None = Field(default=None, max_length=64)

class HealthOverviewArguments(HealthPersonArguments):
    pass

class HealthRoutinesListArguments(HealthPersonArguments):
    pass

class HealthFactsListArguments(HealthPersonArguments):
    pass

class HealthKnowledgeSearchArguments(HealthPersonArguments):
    query: str | None = Field(default=None, min_length=1, max_length=200)
    q: str | None = Field(default=None, min_length=1, max_length=200)
    limit: int = Field(default=5, ge=1, le=20)

class HealthDayArguments(HealthPersonArguments):
    day: str | None = Field(default=None, max_length=10)
    date: str | None = Field(default=None, max_length=10)

class HealthTrendArguments(HealthPersonArguments):
    days: int = Field(default=28, ge=1, le=365)

class HealthBoardArguments(HealthPersonArguments):
    date_from: str | None = Field(default=None, max_length=10)
    days: int = Field(default=14, ge=1, le=31)

class HealthRoutineRunArguments(HealthPersonArguments):
    routine: str = Field(min_length=1, max_length=40)
    dry_run: bool = True
    date: str | None = Field(default=None, max_length=10)
    reason: str = Field(min_length=1, max_length=1000)

class HealthRoutineSetArguments(HealthPersonArguments):
    routine: str = Field(min_length=1, max_length=40)
    enabled: bool | None = None
    at_time: str | None = Field(default=None, max_length=8)
    weekday: int | None = Field(default=None, ge=0, le=6)
    config: dict[str, Any] | None = None
    delivery: Literal["notify", "inbox", "silent"] | None = None
    version: int | None = Field(default=None, ge=1)
    reason: str = Field(min_length=1, max_length=1000)

class HealthFactAddArguments(HealthPersonArguments):
    kind: str = Field(min_length=1, max_length=32)
    title: str = Field(min_length=1, max_length=120)
    detail: str = Field(default="", max_length=2000)
    value_num: float | None = None
    unit: str | None = Field(default=None, max_length=20)
    observed_on: str | None = Field(default=None, max_length=10)
    valid_until: str | None = Field(default=None, max_length=10)
    severity: str | None = Field(default=None, max_length=16)
    visibility: Literal["private", "partner"] = "private"
    reason: str = Field(min_length=1, max_length=1000)

class HealthPlanWeekArguments(HealthPersonArguments):
    slots: list[dict[str, Any]] = Field(min_length=1, max_length=50)
    reason: str = Field(min_length=1, max_length=1000)

Handler = Callable[[ActionArguments, CallContext], Awaitable[Any]]


@dataclass(frozen=True)
class Action:
    """One verb: its access level, argument model, description and handler."""

    name: str
    access: Access
    args_model: type[ActionArguments]
    description: str
    handler: Handler
    household_only: bool = False

    def args_schema(self) -> dict[str, Any]:
        return self.args_model.model_json_schema()


# ---------------------------------------------------------------------------
# Tool catalogue, person permissions and validation context.
# ---------------------------------------------------------------------------

# Virtual ids for the built-in tools that exist even when the caller passed no configured
# registry (the API's ``configured_tools`` only carries external sources). They keep the
# schema's "tool exists" and "grant pattern exists" checks useful at action time.
VIRTUAL_TOOL_IDS = frozenset({
    "web_search", "web.fetch", "hf.search_models", "calculator.evaluate", "ha.state",
    "ha.find", "ha.history", "camera.snapshot", "mail.search", "mail.read",
    "packages.track", "packages.list", "packages.remove", "lists.show", "lists.add",
    "lists.complete", "lists.remove", "reminders.create", "reminders.list",
    "reminders.cancel", "reminders.update", "reminders.snooze", "timers.start",
    "timers.list", "timers.cancel", "calendar.agenda", "calendar.create",
    "calendar.update", "calendar.delete", "calendar.search", "memory.remember",
    "memory.forget", "memory.recall", "preferences.set", "profile.update",
    "conversation.search", "conversation.recent", "syndex.brief", "syndex.section",
    "syndex.health", "syndex.find", "syndex.incident", "syndex.changes", "music.play",
    "music.control", "music.now_playing", "self.read", "self.add", "self.change",
    "self.drop", "self.rewrite", "jellyfin.search", "jellyfin.latest",
    "jellyfin.continue", "jellyfin.playing", "jellyseerr.search", "jellyseerr.requests",
    "jellyseerr.request", "pantry.shopping_add", "pantry.meal_add",
    "pantry.recipe_to_shopping", "watches.create", "watches.list", "watches.pause",
    "watches.cancel", "watches.run_now", "watches.update", "browser.read", "browser.open",
    "news.headlines", "messaging.broadcast", "hive.write", "week.get",
    "health.accomplishment", "health.board", "health.context", "health.cycle",
    "health.daily_summaries",
    "health.day_log", "health.dinner_clear", "health.dinner_proposal", "health.dinners",
    "health.dinner_set", "health.experiments", "health.facts", "health.food_amend",
    "health.food_delete", "health.food_log", "health.food_resolve", "health.food_search",
    "health.goals", "health.journal", "health.knowledge_search", "health.lifehub",
    "health.lifehub_log", "health.manual_entry",
    "health.meal_plan", "health.meal_plan_clear", "health.meal_plan_clear_week",
    "health.meal_plan_set", "health.memory",
    "health.micronutrients", "health.pantry_notes", "health.plan_week", "health.preferences",
    "health.profile_get", "health.profile_set", "health.repertoire", "health.report_detailed", "health.reports",
    "health.saved_food_delete", "health.saved_foods", "health.saved_food_save",
    "health.shopping", "health.thought", "health.training_load", "health.weight_log",
    "health.weight_trend", "health.wellness", "health.workout_amend", "health.workout_delete",
    "health.workout_log", "health.workout_plan_set", "health.workouts",
})

VIRTUAL_WRITE_TOOLS = frozenset({
    "memory.remember", "memory.forget", "preferences.set", "profile.update",
    "lists.add", "lists.complete", "lists.remove", "reminders.create",
    "reminders.cancel", "reminders.update", "reminders.snooze", "timers.start",
    "timers.cancel", "calendar.create", "calendar.update", "calendar.delete",
    "packages.track", "packages.remove", "music.play", "music.control", "self.add",
    "self.change", "self.drop", "self.rewrite", "pantry.shopping_add",
    "pantry.meal_add", "pantry.recipe_to_shopping", "jellyseerr.request",
    "messaging.broadcast", "watches.create", "watches.pause", "watches.cancel",
    "watches.run_now", "watches.update", "browser.open",
    "health.accomplishment", "health.cycle", "health.dinner_clear",
    "health.dinner_proposal", "health.dinner_set",
    "health.experiments", "health.facts", "health.food_amend", "health.food_delete",
    "health.food_log", "health.journal", "health.lifehub_log", "health.manual_entry",
    "health.meal_plan_clear", "health.meal_plan_clear_week",
    "health.meal_plan_set", "health.memory", "health.pantry_notes", "health.plan_week",
    "health.preferences", "health.profile_set", "health.repertoire",
    "health.saved_food_delete", "health.saved_food_save", "health.shopping",
    "health.thought", "health.weight_log", "health.workout_amend", "health.workout_delete",
    "health.workout_log", "health.workout_plan_set",
})

PROTECTED_AUTOMATION_SLUGS = frozenset({"daily-what-changed", "daily-what-changed-digest"})
PROTECTED_AUTOMATION_TITLES = frozenset({"daily what changed", "daily what changed digest"})


def _tool_catalog(context: CallContext) -> tuple[set[str], dict[str, str], dict[str, frozenset[str]]]:
    """Known tool ids, access levels and roles from the optional registry plus built-ins."""
    entries: list[tuple[str, str | None, frozenset[str] | None]] = []
    registry = context.tool_registry
    if registry is not None:
        raw_tools: list[Any] = []
        if hasattr(registry, "tools") and isinstance(registry.tools, Mapping):
            raw_tools = list(registry.tools.values())
        elif hasattr(registry, "describe"):
            raw_tools = list(registry.describe())
        else:
            raw_tools = list(registry)
        for item in raw_tools:
            if isinstance(item, Mapping):
                tool_id = item.get("id")
                if tool_id is None:
                    continue
                roles = item.get("roles")
                entries.append((
                    str(tool_id), str(item.get("access") or "read"),
                    frozenset(str(role) for role in roles) if roles else None,
                ))
            else:
                tool_id = getattr(item, "id", None)
                if tool_id is None:
                    continue
                roles = getattr(item, "roles", None)
                entries.append((
                    str(tool_id), str(getattr(item, "access", "read") or "read"),
                    frozenset(str(role) for role in roles) if roles else None,
                ))
    known = set(VIRTUAL_TOOL_IDS) | set(ACTIONS) | {tool_id for tool_id, _, _ in entries}
    access_map: dict[str, str] = {tool_id: "read" for tool_id in VIRTUAL_TOOL_IDS}
    for tool_id in VIRTUAL_WRITE_TOOLS:
        access_map[tool_id] = "write"
    for name, action in ACTIONS.items():
        access_map[name] = action.access
    access_map["hive.write"] = "write"
    roles_map: dict[str, frozenset[str]] = {}
    for tool_id, access, roles in entries:
        access_map[tool_id] = access
        if roles:
            roles_map[tool_id] = roles
    return known, access_map, roles_map


def _grant_covers(pattern: str, tool_id: str) -> bool:
    if pattern.endswith(".*"):
        return tool_id == pattern[:-1] or tool_id.startswith(pattern[:-1])
    return pattern == tool_id


def _person_allowed_tools(
    kind: str,
    rules: Any,
    known: set[str],
    access_map: Mapping[str, str],
    roles_map: Mapping[str, frozenset[str]],
) -> set[str]:
    """The tool ids and grant patterns one person may use (G2)."""
    if isinstance(rules, str):
        try:
            rules = json.loads(rules)
        except ValueError:
            rules = {}
    trust_rules = rules.get("verified", {}) if isinstance(rules, Mapping) else {}
    if not isinstance(trust_rules, Mapping):
        trust_rules = {}

    def operation(name: str, default: bool) -> bool:
        return bool(trust_rules.get(name, default)) and default

    memory = operation("memory", True)
    schedule = operation("schedule", True)
    device_default = kind in {"adult", "child"}
    device_writes = bool(trust_rules.get("device_writes", device_default)) and device_default
    role = kind if kind in {"adult", "child"} else "anonymous"
    allowed: set[str] = set()
    for tool_id in sorted(known):
        access = access_map.get(tool_id, "read")
        roles = roles_map.get(tool_id)
        if roles is not None and role not in roles:
            continue
        if access == "write" and not device_writes:
            continue
        if tool_id.startswith("memory.") and not memory:
            continue
        if tool_id.startswith(("reminders.", "timers.", "watches.", "calendar.")) and not schedule:
            continue
        allowed.add(tool_id)
    # Express full prefixes as grant patterns too, so a bee owning the person may hold a
    # legitimate wildcard grant such as "ha.*" when the person may use every ha tool.
    groups: dict[str, list[str]] = {}
    for tool_id in known:
        if "." in tool_id:
            groups.setdefault(tool_id.split(".", 1)[0], []).append(tool_id)
    for prefix, members in groups.items():
        if members and all(member in allowed for member in members):
            allowed.add(f"{prefix}.*")
    return allowed


def _validation_action_error(error: ValidationError) -> ActionError:
    parts: list[str] = []
    for item in error.errors(include_url=False, include_input=False):
        loc = ".".join(str(part) for part in item.get("loc", ()))
        message = str(item.get("msg", "invalid"))
        parts.append(f"{loc}: {message}" if loc else message)
    return ActionError("invalid", "; ".join(parts)[:1000] or "Invalid definition")


def _validate_model(model_type, data: Any, context: HiveContext):
    try:
        return model_type.model_validate(data, context=context)
    except ValidationError as error:
        raise _validation_action_error(error) from None


async def _hive_settings(engine) -> Any:
    from .runner import HiveSettings, get_hive_settings

    if engine is None:
        return HiveSettings()
    try:
        return await get_hive_settings(engine)
    except SQLAlchemyError:
        return HiveSettings()


async def _validation_context(
    engine,
    context: CallContext,
    person_keys: set[str | None] | dict[str, Any] | list[str | None],
    *,
    primary_person: str | None = None,
    settings: Any | None = None,
) -> HiveContext:
    if settings is None:
        settings = await _hive_settings(engine)
    known, access_map, roles_map = _tool_catalog(context)
    # notify.decide is a run-scoped tool, not an action, but probe blueprints list it.
    # Validation recognises it without exposing it through the chat catalog or MCP.
    known = set(known) | {"notify.decide"}
    access_map = {**access_map, "notify.decide": "read"}
    roles_map = dict(roles_map)
    if engine is None:
        return HiveContext(
            known_tools=known,
            max_runs_per_day=settings.max_runs_per_day,
            hive_max_runs_per_day=settings.max_hive_runs_per_day,
            person_key=primary_person,
        )
    keys = sorted({str(key) for key in person_keys if key})
    bee_lookup: dict[str, dict[str, Any]] = {}
    pack_rows: dict[str, dict[str, Any]] = {}
    persons: dict[str, str] = {}
    permission_rows: dict[str, Any] = {}
    channels: dict[str, set[str]] = {}
    async with engine.connect() as connection:
        pack_rows = await packs.fetch_pack_map(connection)
        bee_rows = (await connection.execute(text(
            "SELECT id, kind, enabled, tool_grants, tool_pack FROM bees"
        ))).mappings().all()
        bee_lookup = {
            str(row["id"]): {
                "kind": str(row["kind"] or "custom"),
                "enabled": bool(row["enabled"]),
                "tool_grants": list(row["tool_grants"] or []),
                "tool_pack": row["tool_pack"],
                "pack": pack_rows.get(str(row["tool_pack"])) if row["tool_pack"] else None,
            }
            for row in bee_rows
        }
        if keys:
            person_rows = (await connection.execute(text(
                "SELECT key, kind FROM people "
                "WHERE key = ANY(CAST(:keys AS text[])) AND enabled"
            ), {"keys": keys})).mappings().all()
            persons = {str(row["key"]): str(row["kind"]) for row in person_rows}
            perms = (await connection.execute(text(
                "SELECT person_key, rules FROM person_permissions "
                "WHERE person_key = ANY(CAST(:keys AS text[]))"
            ), {"keys": keys})).mappings().all()
            permission_rows = {str(row["person_key"]): row["rules"] for row in perms}
            channel_rows = (await connection.execute(text(
                "SELECT person_key, kind, target FROM person_channels "
                "WHERE person_key = ANY(CAST(:keys AS text[])) AND enabled"
            ), {"keys": keys})).mappings().all()
            for row in channel_rows:
                bucket = channels.setdefault(str(row["person_key"]), set())
                if row["target"]:
                    bucket.add(str(row["target"]))
                if row["kind"]:
                    bucket.add(str(row["kind"]))
    person_tools: dict[str, set[str]] = {}
    for key in keys:
        if key not in persons:
            person_tools[key] = set()
            continue
        person_tools[key] = _person_allowed_tools(
            persons[key], permission_rows.get(key), known, access_map, roles_map,
        )
    delivery_channels = {
        key: sorted(channels.get(key, set())) for key in persons
    }
    try:
        _, control = await public_home_assistant_sections(engine)
        ha_blocklist = frozenset((control or {}).get("blocklist") or [])
    except (SQLAlchemyError, ValidationError):
        ha_blocklist = frozenset()
    return HiveContext(
        known_tools=known,
        person_tools=person_tools,
        bee_lookup=bee_lookup,
        packs=pack_rows,
        delivery_channels=delivery_channels,
        person_exists=set(persons),
        person_key=primary_person,
        max_runs_per_day=settings.max_runs_per_day,
        hive_max_runs_per_day=settings.max_hive_runs_per_day,
        ha_blocklist=ha_blocklist,
    )


async def _caller_is_admin(engine, context: CallContext) -> bool:
    """Whether the caller is an admin, resolving the console account link too."""
    if context.is_admin:
        return True
    if engine is None or not context.person_key:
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
            """), {"key": context.person_key})
    except SQLAlchemyError:
        return False
    return bool(found)


async def _effective_context(engine, context: CallContext) -> CallContext:
    if context.is_admin:
        return context
    if await _caller_is_admin(engine, context):
        return replace(context, is_admin=True)
    return context


def _can_edit_automation(context: CallContext, owner: str | None) -> bool:
    return context.is_admin or (
        context.person_key is not None and owner == context.person_key
    )


def _now(context: CallContext) -> datetime:
    value = context.extra.get("now") if context.extra else None
    if isinstance(value, datetime):
        return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc)


# ---------------------------------------------------------------------------
# Write caps (G5), no self-amplification (G6), schedule daily limits (G7).
# ---------------------------------------------------------------------------


def _require_reason(context: CallContext, reason: str | None) -> str | None:
    if context.author_kind == "person":
        return reason.strip() if isinstance(reason, str) and reason.strip() else None
    if reason is None or not str(reason).strip():
        raise ActionError(
            "invalid",
            "A one-line reason is required when an agent or token makes a change",
        )
    value = str(reason).strip()
    if len(value) > 1000:
        raise ActionError("invalid", "A reason must be 1..1000 characters")
    return value


async def _run_row(engine, context: CallContext) -> dict[str, Any] | None:
    if engine is None or context.run_id is None:
        return None
    try:
        async with engine.connect() as connection:
            row = (await connection.execute(text("""
                SELECT id, automation_id, bee_id, started_at
                FROM automation_runs WHERE id = :id
            """), {"id": context.run_id})).mappings().first()
    except SQLAlchemyError:
        return None
    return dict(row) if row is not None else None


async def _acting_bee(engine, context: CallContext) -> str | None:
    if context.author_kind == "bee" and context.author_ref:
        return str(context.author_ref)
    if context.run_id is not None:
        row = await _run_row(engine, context)
        if row is not None:
            return str(row["bee_id"])
    extra_bee = None
    if context.extra:
        extra_bee = context.extra.get("bee_id") or context.extra.get("bee")
    if context.author_kind in {"bee", "run"} and extra_bee:
        return str(extra_bee)
    return None


async def _bee_has_hive_write(engine, bee_id: str | None) -> bool:
    if not bee_id or engine is None:
        return False
    try:
        async with engine.connect() as connection:
            row = (await connection.execute(text("""
                SELECT b.tool_grants, p.grants AS pack_grants
                FROM bees b LEFT JOIN tool_packs p ON p.id = b.tool_pack
                WHERE b.id = :id
            """), {"id": bee_id})).mappings().first()
    except SQLAlchemyError:
        return False
    if row is None:
        return False
    pack = {"grants": list(row["pack_grants"] or [])} if row["pack_grants"] is not None else None
    grants = bees.effective_grants({"tool_grants": row["tool_grants"] or []}, pack)
    return any(_grant_covers(str(grant), "hive.write") for grant in grants)

async def _count_daily_writes(engine, context: CallContext) -> int:
    if engine is None:
        return 0
    try:
        async with engine.connect() as connection:
            if context.author_kind in {"bee", "run"}:
                bee_id = context.author_ref if context.author_kind == "bee" else await _acting_bee(engine, context)
                if bee_id:
                    return int(await connection.scalar(text("""
                        SELECT count(*) FROM definition_revisions
                        WHERE created_at >= date_trunc('day', now())
                          AND (
                            (author_kind = 'bee' AND author_ref = :bee)
                            OR (author_kind = 'run' AND (
                                author_ref = :run_ref
                                OR author_ref IN (
                                    SELECT id::text FROM automation_runs WHERE bee_id = :bee
                                )
                            ))
                          )
                    """), {
                        "bee": bee_id,
                        "run_ref": str(context.author_ref or context.run_id or ""),
                    }) or 0)
            key = str(
                context.author_ref or context.person_key or context.token_name
                or context.username or "unknown"
            )
            return int(await connection.scalar(text("""
                SELECT count(*) FROM definition_revisions
                WHERE created_at >= date_trunc('day', now())
                  AND author_kind = :author_kind AND author_ref = :author_ref
            """), {"author_kind": context.author_kind, "author_ref": key}) or 0)
    except SQLAlchemyError:
        return 0


async def _count_unit_writes(engine, context: CallContext) -> int:
    counter = context.extra.get("write_unit_counter") if context.extra else None
    if isinstance(counter, dict) and counter.get("count") is not None:
        return int(counter.get("count") or 0)
    if engine is None:
        return 0
    try:
        if context.turn_id is not None:
            async with engine.connect() as connection:
                return int(await connection.scalar(text("""
                    SELECT count(*) FROM definition_revisions WHERE turn_id = :turn_id
                """), {"turn_id": context.turn_id}) or 0)
        if context.run_id is not None:
            run = await _run_row(engine, context)
            if run is not None and run.get("started_at") is not None:
                async with engine.connect() as connection:
                    return int(await connection.scalar(text("""
                        SELECT count(*) FROM definition_revisions
                        WHERE created_at >= :started_at
                          AND (
                            (author_kind = :author_kind AND author_ref = :author_ref)
                            OR (author_kind = 'run' AND author_ref = :run_ref)
                          )
                    """), {
                        "started_at": run["started_at"],
                        "author_kind": context.author_kind,
                        "author_ref": str(context.author_ref or ""),
                        "run_ref": str(context.run_id),
                    }) or 0)
        if context.author_kind in {"bee", "run"}:
            # A bee context without an explicit turn or run row still has one write budget
            # for the current session/day; the daily cap tightens further below.
            return await _count_daily_writes(engine, context)
    except SQLAlchemyError:
        return 0
    return 0


async def _before_definition_write(engine, context: CallContext, reason: str | None) -> str | None:
    """Check the reason requirement and the G5 caps before a definition write."""
    clean_reason = _require_reason(context, reason)
    settings = await _hive_settings(engine)
    console_person = context.author_kind == "person" and context.via == "console"
    if not console_person:
        used = await _count_unit_writes(engine, context)
        if used >= settings.write_cap_per_run:
            raise ActionError(
                "write_cap",
                f"This turn or run has reached the limit of {settings.write_cap_per_run} "
                "definition changes. Stop and ask the person before changing anything else.",
            )
    used_today = await _count_daily_writes(engine, context)
    if used_today >= settings.write_cap_per_day:
        raise ActionError(
            "write_cap",
            f"Today's limit of {settings.write_cap_per_day} definition changes for this "
            "author has been reached. Ask the person to make further changes.",
        )
    counter = context.extra.get("write_unit_counter") if context.extra else None
    if isinstance(counter, dict) and not console_person:
        counter["count"] = int(counter.get("count") or 0) + 1
    return clean_reason


def _is_protected_automation(row: Mapping[str, Any]) -> bool:
    slug = str(row.get("slug") or "").casefold()
    title = str(row.get("title") or "").casefold()
    if slug in PROTECTED_AUTOMATION_SLUGS or "what-changed" in slug or "what_changed" in slug:
        return True
    if title in PROTECTED_AUTOMATION_TITLES:
        return True
    if str(row.get("kind") or "") == "digest" and "what changed" in title:
        return True
    return False


async def _check_g6(
    engine,
    context: CallContext,
    *,
    action_kind: str,
    target_automation: Mapping[str, Any] | None = None,
    target_bee_id: str | None = None,
    creating: bool = False,
    check_self_edit: bool = True,
) -> None:
    """G6: no self-amplification by automation runs or bees without hive.write."""
    # The chat persona speaks for the person at the keyboard; it is not an automation run,
    # so G6's self-amplification check applies to real runs and bees only.
    if context.extra and context.extra.get("chat_persona") is True:
        return
    is_agent_bee = context.author_kind in {"bee", "run"} or context.run_id is not None
    if not is_agent_bee:
        return
    acting_bee = await _acting_bee(engine, context)
    if not acting_bee:
        raise ActionError(
            "forbidden",
            "An automation run or bee may not change the Hive without a bee that holds "
            "hive.write",
        )
    if not await _bee_has_hive_write(engine, acting_bee):
        raise ActionError(
            "forbidden",
            f"Bee {acting_bee!r} does not hold hive.write and may not create or edit "
            "automations or bees",
        )
    run_row = await _run_row(engine, context)
    run_automation_id: int | None = None
    if run_row is not None:
        run_automation_id = int(run_row["automation_id"])
    elif context.extra:
        running = context.extra.get("automation_id") or context.extra.get("running_automation_id")
        if running is not None:
            run_automation_id = int(running)
    if target_automation is not None and check_self_edit:
        target_id = int(target_automation["id"])
        if run_automation_id is not None and run_automation_id == target_id:
            raise ActionError("forbidden", "A run may not edit the automation it is running")
        if _is_protected_automation(target_automation):
            raise ActionError(
                "forbidden",
                "The seeded daily what-changed digest is protected from agent edits",
            )
    if target_bee_id is not None and target_bee_id == acting_bee:
        raise ActionError("forbidden", "A bee may not edit its own definition")
    if creating and action_kind in {"automation", "bee"}:
        created_by_run = None
        if run_automation_id is not None and engine is not None:
            try:
                async with engine.connect() as connection:
                    row = (await connection.execute(text(
                        "SELECT id, created_by_run FROM automations WHERE id = :id"
                    ), {"id": run_automation_id})).mappings().first()
            except SQLAlchemyError:
                row = None
            if row is not None:
                created_by_run = row["created_by_run"]
        if created_by_run is not None or (context.extra and context.extra.get("created_by_run") is not None):
            raise ActionError(
                "forbidden",
                "An automation created by a run may not create further automations or bees",
            )


def _schedule_runs_per_day(rrule: str, timezone_name: str) -> int:
    bare = str(rrule).strip().upper().removeprefix("RRULE:")
    if not bare or "FREQ=" not in bare:
        return 0
    try:
        zone = ZoneInfo(timezone_name)
        start = datetime(2024, 1, 1, tzinfo=zone)
        rule = rrulestr(f"RRULE:{bare}", dtstart=start)
        occurrences = rule.between(start, start + timedelta(days=8), inc=True)
    except (TypeError, ValueError):
        return 0
    if not occurrences:
        return 0
    day = timedelta(days=1)
    end = 0
    maximum = 0
    for begin, first in enumerate(occurrences):
        while end < len(occurrences) and occurrences[end] - first < day:
            end += 1
        maximum = max(maximum, end - begin)
    return maximum


def _trigger_from_db(raw: Any) -> TriggerSpec | None:
    try:
        if isinstance(raw, TriggerSpec):
            return raw
        if isinstance(raw, str):
            raw = json.loads(raw)
        return TriggerSpec.model_validate(raw)
    except (ValueError, ValidationError):
        return None


async def _check_hive_daily_cap(
    engine, definition: AutomationDef, *, exclude_id: int | None, settings: Any
) -> None:
    if definition.status != "active" or definition.trigger.type != "schedule":
        return
    spec = definition.trigger.root
    candidate = _schedule_runs_per_day(spec.rrule, spec.timezone)
    if candidate <= 0:
        return
    if engine is None:
        total = candidate
    else:
        total = candidate
        try:
            async with engine.connect() as connection:
                rows = (await connection.execute(text("""
                    SELECT id, trigger FROM automations
                    WHERE status = 'active' AND trigger->>'type' = 'schedule'
                      AND (CAST(:exclude AS bigint) IS NULL OR id <> :exclude)
                """), {"exclude": exclude_id})).mappings().all()
        except SQLAlchemyError:
            rows = []
        for row in rows:
            trigger = _trigger_from_db(row["trigger"])
            if trigger is None or trigger.type != "schedule":
                continue
            total += _schedule_runs_per_day(trigger.root.rrule, trigger.root.timezone)
    if total > settings.max_hive_runs_per_day:
        raise ActionError(
            "invalid",
            f"The Hive may run at most {settings.max_hive_runs_per_day} scheduled runs per "
            f"day; this change would schedule {total}.",
        )


# ---------------------------------------------------------------------------
# Prompt rendering, effective tools and trigger preview (dry_run).
# ---------------------------------------------------------------------------


async def _bee_prompt(engine, bee_id: str) -> str:
    if engine is None:
        return ""
    try:
        async with engine.connect() as connection:
            value = await connection.scalar(text(
                "SELECT prompt FROM bees WHERE id = :id"
            ), {"id": bee_id})
    except SQLAlchemyError:
        return ""
    return str(value or "")


async def _render_prompt(engine, definition: AutomationDef) -> str:
    system = await prompts.get("agent_runs.system", engine)
    bee_prompt = await _bee_prompt(engine, definition.bee_id)
    return prompts.assemble_run_prompt(str(system), bee_prompt, definition.instruction)


def _tool_access(tool_id: str, access_map: Mapping[str, str]) -> str:
    return access_map.get(tool_id, "read")


async def _owner_is_admin(engine, context: CallContext, person_key: str) -> bool:
    if engine is not None and person_key:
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
            if found:
                return True
        except SQLAlchemyError:
            pass
    if context.is_admin and (context.person_key is None or context.person_key == person_key):
        return True
    return False


async def _effective_tools(
    engine,
    definition: AutomationDef,
    context: CallContext,
    hive_ctx: HiveContext,
    *,
    for_execute: bool = False,
) -> tuple[list[str], bool]:
    known, access_map, _ = _tool_catalog(context)
    bee_data = None
    if isinstance(hive_ctx.bee_lookup, Mapping):
        bee_data = hive_ctx.bee_lookup.get(definition.bee_id)
    bee_grants = None
    if isinstance(bee_data, Mapping) and (
        bee_data.get("tool_grants") is not None or bee_data.get("pack") is not None
    ):
        bee_grants = bees.effective_grants(bee_data, bee_data.get("pack"))
    person_patterns = None
    if isinstance(hive_ctx.person_tools, Mapping):
        value = hive_ctx.person_tools.get(definition.person_key)
        if value is not None:
            person_patterns = [str(item) for item in value]
    tools: list[str] = []
    for tool_id in definition.tools:
        if tool_id not in known:
            continue
        if bee_grants is not None and not any(
            _grant_covers(pattern, tool_id) for pattern in bee_grants
        ):
            continue
        if person_patterns is not None and not any(
            _grant_covers(pattern, tool_id) for pattern in person_patterns
        ):
            continue
        tools.append(tool_id)
    owner_admin = await _owner_is_admin(engine, context, definition.person_key)
    webhook_read_only = False
    if definition.trigger.type == "webhook" and not owner_admin:
        webhook_read_only = True
        tools = [tool for tool in tools if _tool_access(tool, access_map) != "write"]
    if for_execute or definition.trigger.type == "ha_state":
        tools = [tool for tool in tools if _tool_access(tool, access_map) != "write"]
    return tools, webhook_read_only


def _next_trigger_times(trigger: TriggerSpec, now: datetime) -> list[str]:
    if trigger.type != "schedule":
        return []
    spec = trigger.root
    threshold = now.astimezone(timezone.utc)
    start = threshold
    after = threshold
    result: list[str] = []
    until = spec.until.astimezone(timezone.utc) if spec.until is not None else None
    for _ in range(3):
        following = recurrence.next_after(spec.rrule, start, spec.timezone, after=after)
        if following is None:
            break
        if until is not None and following > until:
            break
        result.append(following.astimezone(timezone.utc).isoformat())
        after = following
    return result


async def execute_once_hook(
    definition: AutomationDef,
    instruction: str,
    tool_ids: list[str],
    context: CallContext,
) -> Any:
    """Run a dry-run once with no delivery and only read-only tools.

    Tests and callers may supply ``context.extra['execute_once']`` (called with these four
    arguments, sync or async) or a ``runner_state`` for the real headless runner.
    """
    hook = context.extra.get("execute_once") or context.extra.get("execute_once_hook") \
        if context.extra else None
    if hook is not None:
        outcome = hook(definition, instruction, list(tool_ids), context)
        if inspect.isawaitable(outcome):
            outcome = await outcome
        return outcome
    state = None
    if context.extra:
        state = context.extra.get("runner_state") or context.extra.get("state")
    if state is not None:
        from . import runner

        engine = getattr(state, "db", None)
        bee: dict[str, Any] = {
            "id": definition.bee_id, "rev": 1, "enabled": True, "prompt": "",
            "tool_grants": [], "budget": {}, "model_role": "primary",
        }
        if engine is not None:
            try:
                loaded = await runner._load_bee(engine, definition.bee_id)
                if isinstance(loaded, dict):
                    bee = dict(loaded)
            except Exception:  # noqa: BLE001 - a dry run still works with defaults
                pass
        # The dry run executes once with the read-only effective tools it previewed and
        # no delivery; replace its grants/tools with exactly those read-only tools.
        bee = {**bee, "tool_grants": list(tool_ids), "tool_pack": None, "pack": None}
        return await runner.run_instruction(
            state, definition.person_key, instruction, list(tool_ids),
            bee=bee,
            automation_tools=list(tool_ids),
            automation_budget=(definition.budget.model_dump() if definition.budget is not None else None),
            trigger_kind=(definition.trigger.type if definition.trigger.type in {"schedule", "manual", "webhook", "ha_state"} else "manual"),
        )
    raise ActionError("unavailable", "Dry-run execute_once needs a configured runner hook")


async def _preview_automation(
    engine,
    definition: AutomationDef,
    context: CallContext,
    hive_ctx: HiveContext,
) -> dict[str, Any]:
    prompt = await _render_prompt(engine, definition)
    tools, webhook_read_only = await _effective_tools(
        engine, definition, context, hive_ctx,
    )
    return {
        "prompt": prompt,
        "rendered_prompt": prompt,
        "tools": tools,
        "effective_tools": tools,
        "next_runs": _next_trigger_times(definition.trigger, _now(context)),
        "next_trigger_times": _next_trigger_times(definition.trigger, _now(context)),
        "webhook_read_only": webhook_read_only,
    }


# ---------------------------------------------------------------------------
# Automation write verbs and helpers.
# ---------------------------------------------------------------------------


async def _overview(arguments: EmptyArguments, context: CallContext) -> dict[str, Any]:
    counts = {"bees": 0, "automations": 0, "runs_today": 0, "changes_today": 0, "needs_you": 0}
    paused = False
    autonomy = False
    social_cap = 30
    social_used = 0
    if context.engine is not None:
        try:
            settings = await _hive_settings(context.engine)
            paused = bool(settings.paused)
            autonomy = bool(settings.autonomy)
            social_cap = int(settings.social_daily_cap)
            async with context.engine.connect() as connection:
                counts["bees"] = int(await connection.scalar(text(
                    "SELECT count(*) FROM bees WHERE enabled")) or 0)
                counts["automations"] = int(await connection.scalar(text(
                    "SELECT count(*) FROM automations WHERE status IN ('active', 'needs_you')")) or 0)
                counts["runs_today"] = int(await connection.scalar(text("""
                    SELECT count(*) FROM automation_runs
                    WHERE started_at >= date_trunc('day', now())
                """)) or 0)
                counts["changes_today"] = int(await connection.scalar(text("""
                    SELECT count(*) FROM definition_revisions
                    WHERE created_at >= date_trunc('day', now())
                """)) or 0)
                counts["needs_you"] = int(await connection.scalar(text("""
                    SELECT count(*) FROM automations WHERE status = 'needs_you'
                """)) or 0)
            from . import runner as hive_runner

            timezone_name = None
            if context.person_key:
                async with context.engine.connect() as connection:
                    timezone_name = await connection.scalar(text(
                        "SELECT timezone FROM people WHERE key = :key"
                    ), {"key": context.person_key})
            social_used = await hive_runner.social_runs_today(
                context.engine, now=_now(context), timezone_name=timezone_name,
            )
        except (SQLAlchemyError, OSError):
            pass
    return {
        "counts": counts,
        "attention": [],
        "paused": paused,
        "autonomy": autonomy,
        "social_today": {"used": social_used, "cap": social_cap},
    }


AUTOMATION_FIELDS = """
    id, slug, person_key, title, kind, bee_id, instruction, tools, trigger, schedule_id,
    condition, match_hint, delivery, budget, probe, state, status, expires_at, max_runs, runs,
    last_run_at, last_result, legacy_watch_id, created_by_run, consecutive_failures, rev,
    created_at, updated_at
"""


def _automation_scope(context: CallContext, owner: str | None) -> str | None:
    if context.is_admin:
        return owner
    if not context.person_key:
        raise ActionError("forbidden", "No person is linked to this caller")
    if owner is not None and owner != context.person_key:
        raise ActionError("forbidden", "You can only read your own automations")
    return context.person_key


async def _automation_list(arguments: AutomationListArguments, context: CallContext) -> dict[str, Any]:
    owner = _automation_scope(context, arguments.owner)
    rows: list[dict[str, Any]] = []
    if context.engine is not None:
        params: dict[str, Any] = {"limit": arguments.limit}
        clauses: list[str] = []
        if owner is not None:
            clauses.append("person_key = :owner")
            params["owner"] = owner
        if arguments.bee is not None:
            clauses.append("bee_id = :bee")
            params["bee"] = arguments.bee
        if arguments.status is not None:
            clauses.append("status = :status")
            params["status"] = arguments.status
        elif not arguments.include_done:
            clauses.append("status <> 'done'")
        if arguments.text:
            clauses.append("(title ILIKE :text OR instruction ILIKE :text OR slug ILIKE :text)")
            params["text"] = f"%{arguments.text}%"
        if arguments.changed_since_hours is not None:
            clauses.append("(updated_at >= now() - make_interval(hours => :hours)"
                           " OR last_run_at >= now() - make_interval(hours => :hours))")
            params["hours"] = arguments.changed_since_hours
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        async with context.engine.connect() as connection:
            result = await connection.execute(text(
                f"SELECT {AUTOMATION_FIELDS} FROM automations{where} ORDER BY updated_at DESC, id DESC LIMIT :limit"
            ), params)
            rows = [dict(row) for row in result.mappings()]
    if arguments.compact:
        rows = [_compact_automation(row) for row in rows]
    return {"automations": rows, "rev": None}


COMPACT_FIELDS = ("id", "slug", "title", "kind", "bee_id", "person_key", "status", "rev", "runs",
                  "last_run_at", "updated_at", "consecutive_failures")


def _compact_automation(row: dict[str, Any]) -> dict[str, Any]:
    """One automation as a line in a sweep: what it is, whose, and how it last went."""
    compact = {key: row.get(key) for key in COMPACT_FIELDS}
    result = row.get("last_result")
    compact["last_result"] = result[:160] if isinstance(result, str) else result
    return compact


async def _find_automation(connection, ref: str) -> dict[str, Any] | None:
    if str(ref).isdigit():
        row = (await connection.execute(text(
            f"SELECT {AUTOMATION_FIELDS} FROM automations WHERE id = :id"
        ), {"id": int(ref)})).mappings().first()
    else:
        row = (await connection.execute(text(
            f"SELECT {AUTOMATION_FIELDS} FROM automations WHERE slug = :slug ORDER BY id LIMIT 1"
        ), {"slug": ref})).mappings().first()
    return dict(row) if row is not None else None


async def _load_automation(engine, ref: str) -> dict[str, Any] | None:
    async with engine.connect() as connection:
        return await _find_automation(connection, ref)


def _hide_mail_run(run: dict[str, Any], owner: str | None, context: CallContext) -> dict[str, Any]:
    """Blank what a run that read mail wrote, for anyone but the person it ran for (admins too)."""
    if run.pop("used_mail") and (owner is None or owner != context.person_key):
        for field in ("summary", "error", "ping_reason"):
            if run.get(field):
                run[field] = db.MAIL_HIDDEN
        for step in run.get("steps", ()):
            step["detail"] = {"hidden": db.MAIL_HIDDEN}
    return run


async def _automation_get(arguments: AutomationGetArguments, context: CallContext) -> dict[str, Any] | None:
    if context.engine is None:
        return None
    async with context.engine.connect() as connection:
        row = await _find_automation(connection, arguments.ref)
        if row is None or not context.can_view_automation(row["person_key"]):
            return None
        runs = (await connection.execute(text(f"""
            SELECT id, automation_id, automation_rev, bee_id, bee_rev, trigger_kind, started_at,
                   finished_at, duration_ms, outcome, changed, summary, delivered, tokens_in,
                   tokens_out, tool_calls, error, trace_turn_id, ping, ping_reason,
                   {db.mail_run("automation_runs")} AS used_mail
            FROM automation_runs WHERE automation_id = :id ORDER BY id DESC LIMIT 5
        """), {"id": row["id"]})).mappings()
        row["runs"] = [_hide_mail_run(dict(run), row["person_key"], context) for run in runs]
    return row


def _json_body(value: Any) -> dict[str, Any]:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return {}
    return dict(value) if isinstance(value, Mapping) else {}


def _body_diff(previous: Mapping[str, Any], current: Mapping[str, Any]) -> dict[str, Any]:
    ignore = {"rev"}
    fields: dict[str, dict[str, Any]] = {}
    for key in sorted(set(previous) | set(current)):
        if key in ignore:
            continue
        before = previous.get(key)
        after = current.get(key)
        if before != after:
            fields[key] = {"from": before, "to": after}
    text_parts: list[str] = []
    for key in ("instruction", "prompt", "body"):
        if key in fields:
            before = str(fields[key]["from"] or "").splitlines()
            after = str(fields[key]["to"] or "").splitlines()
            text_parts.extend(difflib.unified_diff(
                before, after, fromfile=f"previous:{key}", tofile=f"current:{key}", lineterm="",
            ))
    if not text_parts and fields:
        before = json.dumps(
            {key: value for key, value in previous.items() if key not in ignore},
            sort_keys=True, indent=2, default=str,
        ).splitlines()
        after = json.dumps(
            {key: value for key, value in current.items() if key not in ignore},
            sort_keys=True, indent=2, default=str,
        ).splitlines()
        text_parts = list(difflib.unified_diff(
            before, after, fromfile="previous", tofile="current", lineterm="",
        ))
    text_diff = "\n".join(text_parts)
    return {
        "changed_fields": sorted(fields),
        "fields": fields,
        "text": text_diff,
        "unified": text_diff,
    }


def _assistant_name(ref: str, configured_name: str, saved: Mapping[str, str]) -> str | None:
    if ref in saved:
        return saved[ref]
    builtin = assistants.PROFILES.get(ref)
    if builtin is not None:
        return builtin[0]
    if ref == assistants.DEFAULT_ASSISTANT:
        return configured_name
    return None


async def _author_names(engine, rows: list[dict[str, Any]]) -> None:
    """Add ``author_name`` to revision rows, leaving ``author_ref`` untouched."""
    for item in rows:
        item["author_name"] = item.get("author_ref")
    if engine is None or not rows:
        return
    person_refs: set[str] = set()
    bee_refs: set[str] = set()
    token_ids: set[int] = set()
    for item in rows:
        kind = item.get("author_kind")
        ref = item.get("author_ref")
        if not isinstance(ref, str):
            continue
        if kind == "person":
            person_refs.add(ref)
        elif kind == "bee":
            bee_refs.add(ref)
        elif kind == "token" and ref.startswith("token:"):
            raw_id = ref[len("token:"):]
            if raw_id.isdigit():
                token_ids.add(int(raw_id))
    try:
        people: dict[str, str] = {}
        bee_names: dict[str, str] = {}
        token_names: dict[int, str] = {}
        assistant_rows: dict[str, str] = {}
        configured_name = "Biflok"
        async with engine.connect() as connection:
            if person_refs:
                result = await connection.execute(text(
                    "SELECT key, display_name FROM people WHERE key = ANY(CAST(:keys AS text[]))"
                ), {"keys": sorted(person_refs)})
                people = {str(row["key"]): str(row["display_name"]) for row in result.mappings()}
            if bee_refs:
                result = await connection.execute(text(
                    "SELECT id, name FROM bees WHERE id = ANY(CAST(:ids AS text[]))"
                ), {"ids": sorted(bee_refs)})
                bee_names = {str(row["id"]): str(row["name"]) for row in result.mappings()}
                remaining = sorted(bee_refs - set(bee_names))
                if remaining:
                    result = await connection.execute(text(
                        "SELECT id, name FROM assistant_profiles "
                        "WHERE id = ANY(CAST(:ids AS text[]))"
                    ), {"ids": remaining})
                    assistant_rows = {str(row["id"]): str(row["name"]) for row in result.mappings()}
                    if assistants.DEFAULT_ASSISTANT in remaining:
                        value = await connection.scalar(text(
                            "SELECT assistant_name FROM config_revisions ORDER BY id DESC LIMIT 1"
                        ))
                        if isinstance(value, str) and value.strip():
                            configured_name = value
            if token_ids:
                result = await connection.execute(text(
                    "SELECT id, name FROM api_tokens WHERE id = ANY(CAST(:ids AS bigint[]))"
                ), {"ids": sorted(token_ids)})
                token_names = {int(row["id"]): str(row["name"]) for row in result.mappings()}
        for item in rows:
            kind = item.get("author_kind")
            ref = item.get("author_ref")
            if not isinstance(ref, str):
                continue
            if kind == "person":
                if ref in people:
                    item["author_name"] = people[ref]
            elif kind == "bee":
                name = bee_names.get(ref)
                if name is None:
                    name = _assistant_name(ref, configured_name, assistant_rows)
                if name is not None:
                    item["author_name"] = name
            elif kind == "token" and ref.startswith("token:"):
                raw_id = ref[len("token:"):]
                if raw_id.isdigit():
                    name = token_names.get(int(raw_id))
                    if name is not None:
                        item["author_name"] = name
    except SQLAlchemyError:
        LOGGER.warning("Could not resolve Hive revision author names", exc_info=True)


async def _automation_history(arguments: AutomationHistoryArguments, context: CallContext) -> dict[str, Any]:
    if context.engine is None:
        return {"ref": arguments.ref, "revisions": []}
    async with context.engine.connect() as connection:
        row = await _find_automation(connection, arguments.ref)
    if row is None or not context.can_view_automation(row["person_key"]):
        return {"ref": arguments.ref, "revisions": []}
    rows = await revisions.history(context.engine, "automation", str(row["id"]), limit=arguments.limit)
    await _author_names(context.engine, rows)
    for item in rows:
        rev = int(item["rev"])
        body = _json_body(item.get("body"))
        item["body"] = body
        if rev <= 1:
            item["diff"] = None
            continue
        previous = await revisions.get_rev(context.engine, "automation", str(row["id"]), rev - 1)
        if previous is None:
            item["diff"] = None
        else:
            diff = _body_diff(_json_body(previous.get("body")), body)
            diff["previous_rev"] = rev - 1
            item["diff"] = diff
            item["diff_text"] = diff["text"]
    return {"ref": str(row["id"]), "revisions": rows}


async def _run_get(arguments: RunGetArguments, context: CallContext) -> dict[str, Any] | None:
    if context.engine is None:
        return None
    async with context.engine.connect() as connection:
        run = (await connection.execute(text(f"""
            SELECT r.id, r.automation_id, r.automation_rev, r.bee_id, r.bee_rev, r.trigger_kind,
                   r.started_at, r.finished_at, r.duration_ms, r.outcome, r.changed, r.summary,
                   r.delivered, r.tokens_in, r.tokens_out, r.tool_calls, r.error,
                   r.trace_turn_id, r.ping, r.ping_reason, {db.mail_run()} AS used_mail,
                   a.person_key, a.title AS automation_title
            FROM automation_runs r JOIN automations a ON a.id = r.automation_id
            WHERE r.id = :id
        """), {"id": arguments.id})).mappings().first()
        if run is None or not context.can_view_automation(run["person_key"]):
            return None
        steps = (await connection.execute(text("""
            SELECT id, run_id, seq, kind, name, started_at, ms, ok, detail
            FROM run_steps WHERE run_id = :id ORDER BY seq, id
        """), {"id": arguments.id})).mappings()
        result = dict(run)
        result["steps"] = [dict(step) for step in steps]
    return _hide_mail_run(result, result["person_key"], context)


@dataclass(frozen=True)
class _BoardActor:
    """Who writes or reads the board, mapped onto the board's three author kinds."""

    author_kind: str
    author_ref: str
    person_key: str | None
    is_admin: bool
    bee_scope: bool
    # An API token with no person of its own: its ref is only a label, never a member's key.
    token: bool = False


async def _board_actor(engine, context: CallContext) -> _BoardActor:
    ctx = await _effective_context(engine, context)
    if ctx.author_kind in {"bee", "run"}:
        bee_id = await _acting_bee(engine, ctx)
        if not bee_id:
            raise ActionError("forbidden", "A bee is required to use the board")
        return _BoardActor(
            "bee", bee_id, ctx.person_key, is_admin=False, bee_scope=True,
        )
    if ctx.author_kind == "person":
        ref = ctx.person_key or ctx.username or ctx.author_ref
        signed_in = bool(ctx.person_key or ctx.username or ctx.is_admin)
        if not signed_in or not ref:
            raise ActionError("forbidden", "Sign in to use the board")
        return _BoardActor("person", str(ref), ctx.person_key, ctx.is_admin, False)
    if ctx.author_kind == "token":
        if not (ctx.person_key or ctx.token_name or ctx.is_admin):
            raise ActionError("forbidden", "Sign in to use the board")
        ref = ctx.person_key or ctx.token_name or ctx.username or "token"
        return _BoardActor("person", str(ref), ctx.person_key, ctx.is_admin, False,
                           token=ctx.person_key is None)
    raise ActionError("forbidden", "This caller cannot use the board")


def _board_validate_body(body: Any) -> str:
    if not isinstance(body, str) or not body.strip():
        raise ActionError("invalid", "A post needs a body")
    if len(body) > hive_board.MAX_BODY_CHARS:
        raise ActionError(
            "invalid", f"A post may be at most {hive_board.MAX_BODY_CHARS} characters",
        )
    if hive_schema.contains_secret(body):
        raise ActionError("invalid", "That looks like a secret, so it wasn't posted.")
    return body


def _board_validate_topic(topic: Any) -> str:
    value = topic.strip() if isinstance(topic, str) else ""
    if not value or len(value) > hive_board.MAX_TOPIC_CHARS:
        raise ActionError(
            "invalid", f"A topic must be 1..{hive_board.MAX_TOPIC_CHARS} characters",
        )
    return value


def _board_validate_emoji(emoji: str) -> str:
    if emoji not in hive_board.EMOJIS:
        raise ActionError(
            "invalid", "Choose one of " + " ".join(hive_board.EMOJIS),
        )
    return emoji


async def _board_run_id(connection, context: CallContext) -> int | None:
    if context.author_kind not in {"bee", "run"}:
        return None
    raw = context.run_id
    if raw is None and context.extra:
        raw = context.extra.get("run_id")
    if raw is None:
        return None
    try:
        run_id = int(raw)
    except (TypeError, ValueError):
        return None
    exists = await connection.scalar(text(
        "SELECT 1 FROM automation_runs WHERE id = :id"
    ), {"id": run_id})
    return run_id if exists is not None else None


async def _board_check_caps(
    connection, context: CallContext, actor: _BoardActor, body: str, *,
    thread_id: int | None = None, topic: str | None = None,
) -> str:
    """Hold an agent to its post limits; returns the body to store."""
    if actor.author_kind != "bee":
        return body
    used_today = await hive_board.count_bee_posts_today(connection, actor.author_ref)
    if used_today >= hive_board.MAX_POSTS_PER_DAY:
        raise ActionError(
            "write_cap",
            f"Bee {actor.author_ref!r} reached its daily board post limit of "
            f"{hive_board.MAX_POSTS_PER_DAY}",
        )
    run_id = await _board_run_id(connection, context)
    if run_id is not None:
        used_run = await hive_board.count_run_posts(connection, run_id)
        if used_run >= hive_board.MAX_POSTS_PER_RUN:
            raise ActionError(
                "write_cap",
                f"This run has reached the limit of {hive_board.MAX_POSTS_PER_RUN} board posts",
            )
        if (len(body) > hive_board.MAX_CASUAL_CHARS
                and await hive_board.is_casual_run(connection, run_id)):
            raise ActionError(
                "invalid",
                f"That is {len(body)} characters, too long for a forum post. Say the one thing "
                "that matters in one to three sentences and post that.",
            )
        if await hive_board.is_social_run(connection, run_id):
            return await _board_own_time(
                connection, actor.author_ref, body, thread_id=thread_id, topic=topic)
    return body


async def _board_own_time(
    connection, bee_id: str, body: str, *, thread_id: int | None, topic: str | None,
) -> str:
    """The rules of an agent's own time on the board: no monologues and no made-up errands."""
    from . import smalltalk, voices

    if (thread_id is not None and await smalltalk.posts_in_a_row(connection, bee_id, thread_id)
            >= smalltalk.POSTS_IN_A_ROW):
        raise ActionError(
            "invalid",
            f"Your last {smalltalk.POSTS_IN_A_ROW} posts in this thread got no answer. Leave it "
            "until somebody else joins in; talk to someone in another thread instead.",
        )
    if topic is not None:
        worn = smalltalk.worn_subjects(await smalltalk.own_posts(
            connection, bee_id, now=datetime.now(timezone.utc)))
        if smalltalk.about_worn(topic, worn):
            raise ActionError(
                "invalid",
                "You have gone on about this lately and nobody joined in ("
                + ", ".join(worn) + "). Start a thread about something else, or join one.",
            )
    if smalltalk.claims_asking(body) and not await smalltalk.has_addressed_agents(connection, bee_id):
        raise ActionError(
            "invalid",
            "You say you asked or told the others, but you haven't. Ask them first with a post "
            "of your own (board.post), then say so; or say that you will.",
        )
    return voices.typed(body) or body


def _board_mention_slug(post_id: int, bee_id: str) -> str:
    slug = f"mention-{post_id}-{bee_id}"
    if len(slug) <= 64:
        return slug
    digest = hashlib.sha1(bee_id.encode("utf-8")).hexdigest()[:12]
    return f"mention-{post_id}-{digest}"[:64]


# The run's message becomes the bee's board reply, so the bee must know to write it as
# the answer itself (without this, models write status lines such as "deploy check
# answered").
BOARD_MENTION_SUFFIX = (
    "\n\n(This was asked on the household board by mentioning you. Your message is posted "
    "as your reply in the thread, so write it as your actual answer to them, in your own "
    "voice, in one to three sentences.)"
)


async def _board_create_mention_automation(
    engine, *, person_key: str, post_id: int, bee_id: str, body: str,
) -> int:
    slug = _board_mention_slug(post_id, bee_id)
    async with engine.begin() as connection:
        return int(await connection.scalar(text("""
            INSERT INTO automations (
                slug, person_key, title, kind, bee_id, instruction, tools, trigger,
                condition, match_hint, delivery, state, status, rev
            ) VALUES (
                :slug, :person_key, 'Board mention', 'custom', :bee_id, :instruction,
                ARRAY[]::text[], '{"type": "manual"}'::jsonb, 'match', NULL,
                '{"mode": "silent", "channels": null, "quiet_hours": true}'::jsonb,
                '{}'::jsonb, 'active', 1
            ) RETURNING id
        """), {
            "slug": slug, "person_key": person_key, "bee_id": bee_id,
            "instruction": body + BOARD_MENTION_SUFFIX,
        }))


async def _board_finish_mention_automation(engine, automation_id: int) -> None:
    try:
        async with engine.begin() as connection:
            await connection.execute(text("""
                UPDATE automations SET status = 'done', updated_at = now()
                WHERE id = :id
            """), {"id": automation_id})
    except SQLAlchemyError:
        LOGGER.warning("Could not mark a board mention automation done", exc_info=True)


async def _board_record_skipped_mention(
    engine, automation_id: int, bee_id: str, reason: str,
):
    from . import runner as hive_runner

    async with engine.connect() as connection:
        row = (await connection.execute(text(f"""
            SELECT {hive_runner.AUTOMATION_FIELDS} FROM automations WHERE id = :id
        """), {"id": automation_id})).mappings().first()
        bee_rev = await connection.scalar(text(
            "SELECT rev FROM bees WHERE id = :id"
        ), {"id": bee_id})
    if row is None:
        return None
    automation = hive_runner.Automation.from_row(row)
    return await hive_runner._record_skipped(
        SimpleNamespace(db=engine), automation, int(bee_rev or 1), "mention",
        datetime.now(timezone.utc), reason,
    )


async def _board_start_mention_runs(
    engine, context: CallContext, actor: _BoardActor, *,
    thread_id: int, post_id: int, body: str, mentions: list[str],
) -> None:
    """Start one normal mention run per mentioned bee for a person's post.

    The ephemeral automation row carries the post body as its instruction and is marked
    done afterwards so it never clutters automation lists. The model answer is stored as a
    reply by that bee with the run id; a missing runtime records a skipped mention run.
    """
    if context.author_kind != "person" or actor.author_kind != "person":
        return
    if not actor.person_key or not mentions:
        return
    from . import runner as hive_runner

    state = None
    if context.extra:
        state = context.extra.get("state") or context.extra.get("runner_state")
    for bee_id in mentions:
        async with engine.connect() as connection:
            used = await hive_board.count_mention_runs_today(connection, actor.person_key)
        if used >= hive_board.MAX_MENTION_RUNS_PER_DAY:
            break
        try:
            automation_id = await _board_create_mention_automation(
                engine, person_key=actor.person_key, post_id=post_id,
                bee_id=bee_id, body=body,
            )
        except Exception:  # noqa: BLE001 - a mention failure never loses the post
            LOGGER.warning("Could not create a board mention automation", exc_info=True)
            continue
        run = None
        try:
            if state is not None:
                run_state = state
                if getattr(run_state, "db", None) is None:
                    run_state = SimpleNamespace(
                        **{**getattr(run_state, "__dict__", {}), "db": engine},
                    )
                run = await hive_runner.run_automation(
                    run_state, automation_id, trigger_kind="mention",
                )
            else:
                run = await _board_record_skipped_mention(
                    engine, automation_id, bee_id,
                    "No runtime is configured to answer board mentions.",
                )
        except Exception:  # noqa: BLE001 - a failed model run must not fail the post
            LOGGER.warning(
                "Board mention run for bee %r could not complete", bee_id, exc_info=True,
            )
        finally:
            await _board_finish_mention_automation(engine, automation_id)
        if run is None or run.outcome not in {"success", "unchanged"}:
            continue
        summary = run.summary
        if not isinstance(summary, str) or not summary.strip():
            continue
        answer = summary.strip()[: hive_board.MAX_BODY_CHARS]
        if hive_schema.contains_secret(answer):
            LOGGER.warning("A board mention answer looked like a secret and was not posted")
            continue
        try:
            async with engine.begin() as connection:
                if await hive_board.count_bee_posts_today(connection, bee_id) >= \
                        hive_board.MAX_POSTS_PER_DAY:
                    continue
                if await hive_board.count_run_posts(connection, int(run.id)) >= \
                        hive_board.MAX_POSTS_PER_RUN:
                    continue
                mentioned = await hive_board.parse_mentions(connection, answer)
                await hive_board.insert_post(
                    connection, thread_id=thread_id, author_kind="bee",
                    author_ref=bee_id, body=answer, reply_to=post_id,
                    mentions=mentioned, run_id=int(run.id),
                )
        except Exception:  # noqa: BLE001 - keep the mention run even if the reply fails
            LOGGER.warning("Could not store a board mention reply", exc_info=True)


async def _board_forums(arguments: BoardForumsArguments, context: CallContext) -> dict[str, Any]:
    actor = await _board_actor(context.engine, context)
    if context.engine is None:
        return {"categories": [], "totals": {"threads": 0, "posts": 0, "members": 0,
                                             "newest_member": None}}
    async with context.engine.connect() as connection:
        return await hive_board.list_forums(
            connection, person_key=actor.person_key, is_admin=actor.is_admin,
            bee_scope=actor.bee_scope, reader=(actor.author_kind, actor.author_ref),
        )


async def _board_forum(connection, slug: str) -> dict[str, Any]:
    forum = await hive_board.fetch_forum(connection, slug=slug)
    if forum is None:
        raise ActionError("not_found", f"No board called {slug!r}. Call board.forums to see them.")
    return forum


def _board_check_open(
    actor: _BoardActor, *, thread: Mapping[str, Any] | None = None,
    forum: Mapping[str, Any] | None = None, new_thread: bool = False,
) -> None:
    """Locked threads and forums take posts from administrators only; agents start threads
    only in forums that allow it."""
    admin = actor.is_admin and not actor.bee_scope
    if forum is not None and forum.get("locked") and not admin:
        raise ActionError("forbidden", "This board is locked")
    if thread is not None and thread.get("locked") and not admin:
        raise ActionError("forbidden", "This thread is locked")
    if (new_thread and actor.author_kind == "bee" and forum is not None
            and not forum.get("bees_may_post", True)):
        raise ActionError(
            "forbidden", f"Agents don't start threads in {forum.get('title')}; pick another board",
        )


async def _board_list(arguments: BoardListArguments, context: CallContext) -> dict[str, Any]:
    actor = await _board_actor(context.engine, context)
    if context.engine is None:
        return {"threads": [], "more": False}
    async with context.engine.connect() as connection:
        forum = await _board_forum(connection, arguments.forum) if arguments.forum else None
        result = await hive_board.list_threads(
            connection, person_key=actor.person_key, is_admin=actor.is_admin,
            bee_scope=actor.bee_scope, limit=arguments.limit, before=arguments.before,
            forum_id=forum["id"] if forum else None,
            reader=(actor.author_kind, actor.author_ref),
        )
    if forum is not None:
        result["forum"] = forum
    return result


async def _board_read(arguments: BoardReadArguments, context: CallContext) -> dict[str, Any]:
    actor = await _board_actor(context.engine, context)
    if context.engine is None:
        raise ActionError("unavailable", "A database is required to read the board")
    async with context.engine.connect() as connection:
        thread = await hive_board.fetch_thread(connection, arguments.thread_id)
        if thread is None:
            raise ActionError("not_found", "Thread not found")
        if not hive_board.thread_visible(
            thread, person_key=actor.person_key, is_admin=actor.is_admin,
            bee_scope=actor.bee_scope,
        ):
            raise ActionError("forbidden", "You cannot read this thread")
        summary = await hive_board.thread_summary(
            connection, thread, reader=(actor.author_kind, actor.author_ref))
        # A long thread is cut to fit the model from its end, so an agent reads the newest
        # posts first; the opening post comes along so it still knows what it is about.
        newest_first = actor.author_kind == "bee"
        posts = await hive_board.fetch_posts(
            connection, arguments.thread_id, since_id=arguments.since_id,
            limit=arguments.limit, newest_first=newest_first,
        )
        opening = None
        if newest_first and posts and arguments.since_id is None:
            first = await hive_board.fetch_posts(connection, arguments.thread_id, limit=1)
            opening = {
                "id": first[0]["id"], "author": first[0]["author"]["name"],
                "body": hive_board.excerpt(first[0]["body"], 500),
            }
        forum = (
            await hive_board.fetch_forum(connection, forum_id=int(thread["forum_id"]))
            if thread.get("forum_id") is not None else None
        )
    async with context.engine.begin() as connection:
        if arguments.since_id is None:
            await hive_board.add_view(connection, arguments.thread_id)
        if posts:
            await hive_board.mark_read(
                connection, arguments.thread_id, kind=actor.author_kind, ref=actor.author_ref,
                post_id=max(int(post["id"]) for post in posts),
            )
    result = {"thread": summary, "posts": posts, "forum": forum,
              "viewer": {"kind": actor.author_kind, "ref": actor.author_ref}}
    if actor.author_kind in {"person", "bee"}:
        async with context.engine.connect() as connection:
            result["watch"] = await hive_board.watch_state(
                connection, thread, kind=actor.author_kind, ref=actor.author_ref,
            )
    if newest_first:
        result["order"] = "newest first"
        result["opening"] = opening
    return result


async def _board_post(arguments: BoardPostArguments, context: CallContext) -> dict[str, Any]:
    _require_reason(context, arguments.reason)
    body = _board_validate_body(arguments.body)
    if context.engine is None:
        raise ActionError("unavailable", "A database is required to post on the board")
    actor = await _board_actor(context.engine, context)
    if (arguments.topic is None) == (arguments.thread_id is None):
        raise ActionError("invalid", "Provide either a topic for a new thread or a thread_id")
    if arguments.forum is not None and arguments.thread_id is not None:
        raise ActionError("invalid", "A forum is only for a new thread")
    mentions: list[str] = []
    event_topic: str
    event_person_key: str | None = None
    if arguments.topic is not None:
        topic = _board_validate_topic(arguments.topic)
        visibility = arguments.visibility or "household"
        target_person: str | None = None
        if visibility == "person":
            target_person = arguments.person_key or actor.person_key
            if not target_person:
                raise ActionError("invalid", "A person thread needs a person_key")
            if actor.bee_scope:
                if actor.person_key is None or target_person != actor.person_key:
                    raise ActionError(
                        "forbidden",
                        "A bee can create a person thread only for the person its run is for",
                    )
            elif not actor.is_admin and (
                actor.person_key is None or target_person != actor.person_key
            ):
                raise ActionError(
                    "forbidden", "You can create a person thread only for yourself",
                )
        event_topic = topic
        event_person_key = target_person if visibility == "person" else None
        async with context.engine.begin() as connection:
            if target_person is not None:
                exists = await connection.scalar(text(
                    "SELECT 1 FROM people WHERE key = :key"
                ), {"key": target_person})
                if exists is None:
                    raise ActionError("invalid", f"Unknown person {target_person!r}")
            if arguments.forum is not None:
                forum = await _board_forum(connection, arguments.forum)
            else:
                forum = await hive_board.fetch_forum(
                    connection, slug=await hive_board.default_forum_slug(
                        connection, actor.author_kind, actor.author_ref),
                ) or await hive_board.fetch_forum(connection, slug=hive_board.DEFAULT_FORUM)
            _board_check_open(actor, forum=forum, new_thread=True)
            body = await _board_check_caps(connection, context, actor, body, topic=topic)
            mentions = await hive_board.parse_mentions(connection, body)
            run_id = await _board_run_id(connection, context)
            thread_id = await hive_board.create_thread(
                connection, topic=topic, visibility=visibility,
                person_key=target_person, author_kind=actor.author_kind,
                author_ref=actor.author_ref, forum_id=forum["id"] if forum else None,
            )
            post_id = await hive_board.insert_post(
                connection, thread_id=thread_id, author_kind=actor.author_kind,
                author_ref=actor.author_ref, body=body, mentions=mentions,
                run_id=run_id,
            )
    else:
        assert arguments.thread_id is not None
        async with context.engine.begin() as connection:
            thread = await hive_board.fetch_thread(connection, arguments.thread_id)
            if thread is None:
                raise ActionError("not_found", "Thread not found")
            if not hive_board.thread_visible(
                thread, person_key=actor.person_key, is_admin=actor.is_admin,
                bee_scope=actor.bee_scope,
            ):
                raise ActionError("forbidden", "You cannot post in this thread")
            forum = (
                await hive_board.fetch_forum(connection, forum_id=int(thread["forum_id"]))
                if thread.get("forum_id") is not None else None
            )
            _board_check_open(actor, thread=thread, forum=forum)
            body = await _board_check_caps(
                connection, context, actor, body, thread_id=int(thread["id"]))
            mentions = await hive_board.parse_mentions(connection, body)
            run_id = await _board_run_id(connection, context)
            thread_id = int(thread["id"])
            event_topic = str(thread["topic"])
            event_person_key = (
                thread["person_key"] if thread["visibility"] == "person" else None
            )
            post_id = await hive_board.insert_post(
                connection, thread_id=thread_id, author_kind=actor.author_kind,
                author_ref=actor.author_ref, body=body, mentions=mentions,
                run_id=run_id,
            )
    await hive_events.publish(context.engine, "board.posted", {
        "thread_id": thread_id, "post_id": post_id,
        "author": {"kind": actor.author_kind, "ref": actor.author_ref},
        "topic": event_topic,
    }, person_key=event_person_key)
    if mentions:
        await _board_start_mention_runs(
            context.engine, context, actor, thread_id=thread_id, post_id=post_id,
            body=body, mentions=mentions,
        )
    return {"thread_id": thread_id, "post_id": post_id}


async def _board_reply(arguments: BoardReplyArguments, context: CallContext) -> dict[str, Any]:
    _require_reason(context, arguments.reason)
    body = _board_validate_body(arguments.body)
    if context.engine is None:
        raise ActionError("unavailable", "A database is required to post on the board")
    actor = await _board_actor(context.engine, context)
    async with context.engine.begin() as connection:
        post = await hive_board.fetch_post(connection, arguments.post_id)
        if post is None or post.get("hidden_at") is not None:
            raise ActionError("not_found", "Post not found")
        thread = await hive_board.fetch_thread(connection, int(post["thread_id"]))
        if thread is None:
            raise ActionError("not_found", "Thread not found")
        if not hive_board.thread_visible(
            thread, person_key=actor.person_key, is_admin=actor.is_admin,
            bee_scope=actor.bee_scope,
        ):
            raise ActionError("forbidden", "You cannot post in this thread")
        forum = (
            await hive_board.fetch_forum(connection, forum_id=int(thread["forum_id"]))
            if thread.get("forum_id") is not None else None
        )
        _board_check_open(actor, thread=thread, forum=forum)
        body = await _board_check_caps(
            connection, context, actor, body, thread_id=int(thread["id"]))
        mentions = await hive_board.parse_mentions(connection, body)
        run_id = await _board_run_id(connection, context)
        thread_id = int(thread["id"])
        event_topic = str(thread["topic"])
        event_person_key = (
            thread["person_key"] if thread["visibility"] == "person" else None
        )
        post_id = await hive_board.insert_post(
            connection, thread_id=thread_id, author_kind=actor.author_kind,
            author_ref=actor.author_ref, body=body, reply_to=arguments.post_id,
            mentions=mentions, run_id=run_id,
        )
    await hive_events.publish(context.engine, "board.posted", {
        "thread_id": thread_id, "post_id": post_id,
        "author": {"kind": actor.author_kind, "ref": actor.author_ref},
        "topic": event_topic, "reply_to": arguments.post_id,
    }, person_key=event_person_key)
    if mentions:
        await _board_start_mention_runs(
            context.engine, context, actor, thread_id=thread_id, post_id=post_id,
            body=body, mentions=mentions,
        )
    return {"thread_id": thread_id, "post_id": post_id}


async def _board_react(arguments: BoardReactArguments, context: CallContext) -> dict[str, Any]:
    _require_reason(context, arguments.reason)
    emoji = _board_validate_emoji(arguments.emoji)
    if context.engine is None:
        raise ActionError("unavailable", "A database is required to react on the board")
    actor = await _board_actor(context.engine, context)
    async with context.engine.begin() as connection:
        post = await hive_board.fetch_post(connection, arguments.post_id)
        if post is None or post.get("hidden_at") is not None:
            raise ActionError("not_found", "Post not found")
        thread = await hive_board.fetch_thread(connection, int(post["thread_id"]))
        if thread is None:
            raise ActionError("not_found", "Thread not found")
        if not hive_board.thread_visible(
            thread, person_key=actor.person_key, is_admin=actor.is_admin,
            bee_scope=actor.bee_scope,
        ):
            raise ActionError("forbidden", "You cannot react in this thread")
        if actor.author_kind == "bee" and (
            str(post.get("author_kind")), str(post.get("author_ref")),
        ) == ("bee", actor.author_ref):
            raise ActionError("invalid", "React to posts by others, not your own")
        await hive_board.insert_reaction(
            connection, post_id=arguments.post_id, author_kind=actor.author_kind,
            author_ref=actor.author_ref, emoji=emoji,
        )
    return {"ok": True}


async def _board_hide(arguments: BoardHideArguments, context: CallContext) -> dict[str, Any]:
    if context.engine is None:
        raise ActionError("unavailable", "A database is required to hide a board post")
    ctx = await _effective_context(context.engine, context)
    if not ctx.can_edit_household():
        raise ActionError("forbidden", "Only an administrator can hide board posts")
    reason = _require_reason(ctx, arguments.reason)
    if not reason:
        raise ActionError("invalid", "A reason is required to hide a post")
    async with context.engine.begin() as connection:
        post = await hive_board.fetch_post(connection, arguments.post_id)
        if post is None:
            raise ActionError("not_found", "Post not found")
        await hive_board.hide_post(connection, arguments.post_id)
    return {"ok": True}


async def _board_moderate(
    arguments: BoardModerateArguments, context: CallContext,
) -> dict[str, Any]:
    if context.engine is None:
        raise ActionError("unavailable", "A database is required to moderate the board")
    ctx = await _effective_context(context.engine, context)
    if ctx.author_kind in {"bee", "run"} or not ctx.can_edit_household():
        raise ActionError("forbidden", "Only an administrator can pin, lock or move threads")
    _require_reason(ctx, arguments.reason)
    async with context.engine.begin() as connection:
        forum_id = None
        if arguments.forum is not None:
            forum_id = int((await _board_forum(connection, arguments.forum))["id"])
        if not await hive_board.moderate_thread(
            connection, arguments.thread_id, pinned=arguments.pinned,
            locked=arguments.locked, forum_id=forum_id,
        ):
            raise ActionError("not_found", "Thread not found")
        thread = await hive_board.fetch_thread(connection, arguments.thread_id)
        assert thread is not None
        summary = await hive_board.thread_summary(connection, thread)
    return {"thread": summary}


async def _board_admin(context: CallContext, what: str) -> CallContext:
    """An administrator in person; agents never run board administration."""
    if context.engine is None:
        raise ActionError("unavailable", "A database is required to manage the board")
    ctx = await _effective_context(context.engine, context)
    if ctx.author_kind in {"bee", "run"} or not ctx.can_edit_household():
        raise ActionError("forbidden", f"Only an administrator can {what}")
    return ctx


async def _board_forum_create(
    arguments: BoardForumCreateArguments, context: CallContext,
) -> dict[str, Any]:
    ctx = await _board_admin(context, "add boards")
    _require_reason(ctx, arguments.reason)
    category, title = arguments.category.strip(), arguments.title.strip()
    if not category or not title:
        raise ActionError("invalid", "A board needs a category and a title")
    async with context.engine.begin() as connection:
        forum = await hive_board.create_forum(
            connection, slug=arguments.slug, category=category, title=title,
            description=arguments.description.strip(), position=arguments.position,
            bees_may_post=arguments.bees_may_post, locked=arguments.locked,
        )
    if forum is None:
        raise ActionError("conflict", f"A board called {arguments.slug!r} already exists")
    return {"forum": forum}


async def _board_forum_update(
    arguments: BoardForumUpdateArguments, context: CallContext,
) -> dict[str, Any]:
    ctx = await _board_admin(context, "change boards")
    _require_reason(ctx, arguments.reason)
    async with context.engine.begin() as connection:
        forum = await _board_forum(connection, arguments.forum)
        updated = await hive_board.update_forum(
            connection, int(forum["id"]),
            category=arguments.category.strip() if arguments.category else None,
            title=arguments.title.strip() if arguments.title else None,
            description=arguments.description.strip() if arguments.description is not None else None,
            position=arguments.position, bees_may_post=arguments.bees_may_post,
            locked=arguments.locked,
        )
    return {"forum": updated}


async def _board_forum_delete(
    arguments: BoardForumDeleteArguments, context: CallContext,
) -> dict[str, Any]:
    ctx = await _board_admin(context, "remove boards")
    _require_reason(ctx, arguments.reason)
    if arguments.forum in hive_board.PROTECTED_FORUMS:
        raise ActionError("invalid", f"{arguments.forum!r} is where new threads land; it stays")
    if arguments.move_to == arguments.forum:
        raise ActionError("invalid", "Move the threads to another board")
    async with context.engine.begin() as connection:
        forum = await _board_forum(connection, arguments.forum)
        target = await _board_forum(connection, arguments.move_to)
        moved = await hive_board.delete_forum(connection, int(forum["id"]), int(target["id"]))
    return {"ok": True, "moved_threads": moved, "moved_to": target["slug"]}


async def _board_delete(arguments: BoardDeleteArguments, context: CallContext) -> dict[str, Any]:
    ctx = await _board_admin(context, "delete board posts")
    _require_reason(ctx, arguments.reason)
    async with context.engine.begin() as connection:
        result = await hive_board.delete_post(connection, arguments.post_id)
    if result is None:
        raise ActionError("not_found", "Post not found")
    return {"ok": True, **result}


async def _board_watch(arguments: BoardWatchArguments, context: CallContext) -> dict[str, Any]:
    _require_reason(context, arguments.reason)
    if context.engine is None:
        raise ActionError("unavailable", "A database is required to watch a thread")
    actor = await _board_actor(context.engine, context)
    async with context.engine.begin() as connection:
        thread = await hive_board.fetch_thread(connection, arguments.thread_id)
        if thread is None or not hive_board.thread_visible(
            thread, person_key=actor.person_key, is_admin=actor.is_admin,
            bee_scope=actor.bee_scope,
        ):
            raise ActionError("not_found", "Thread not found")
        await hive_board.set_watch(
            connection, arguments.thread_id, kind=actor.author_kind, ref=actor.author_ref,
            mode=arguments.mode,
        )
        state = await hive_board.watch_state(
            connection, thread, kind=actor.author_kind, ref=actor.author_ref,
        )
    return {"thread_id": arguments.thread_id, "watch": state}


async def _board_mark_read(
    arguments: BoardMarkReadArguments, context: CallContext,
) -> dict[str, Any]:
    """Mark one thread, one board or the whole forum read for the caller."""
    _require_reason(context, arguments.reason)
    if context.engine is None:
        raise ActionError("unavailable", "A database is required to mark the board read")
    actor = await _board_actor(context.engine, context)
    if arguments.thread_id is not None and arguments.forum is not None:
        raise ActionError("invalid", "Give a thread_id or a forum, not both")
    async with context.engine.begin() as connection:
        if arguments.thread_id is not None:
            thread = await hive_board.fetch_thread(connection, arguments.thread_id)
            if thread is None or not hive_board.thread_visible(
                thread, person_key=actor.person_key, is_admin=actor.is_admin,
                bee_scope=actor.bee_scope,
            ):
                raise ActionError("not_found", "Thread not found")
            await hive_board.mark_read(
                connection, arguments.thread_id, kind=actor.author_kind, ref=actor.author_ref)
            return {"ok": True, "threads": 1}
        forum = await _board_forum(connection, arguments.forum) if arguments.forum else None
        marked = await hive_board.mark_all_read(
            connection, kind=actor.author_kind, ref=actor.author_ref,
            person_key=actor.person_key, is_admin=actor.is_admin, bee_scope=actor.bee_scope,
            forum_id=int(forum["id"]) if forum else None,
        )
    return {"ok": True, "threads": marked}


async def _board_search(arguments: BoardSearchArguments, context: CallContext) -> dict[str, Any]:
    actor = await _board_actor(context.engine, context)
    if context.engine is None:
        return {"results": []}
    async with context.engine.connect() as connection:
        forum = await _board_forum(connection, arguments.forum) if arguments.forum else None
        author = None
        if arguments.author is not None:
            author = await hive_messages.resolve_member(connection, arguments.author)
            if author is None:
                raise ActionError("not_found", f"Nobody called {arguments.author!r}")
        results = await hive_board.search_posts(
            connection, arguments.query, person_key=actor.person_key, is_admin=actor.is_admin,
            bee_scope=actor.bee_scope, forum_id=int(forum["id"]) if forum else None,
            author=author, limit=arguments.limit,
        )
    return {"query": arguments.query, "results": results}


async def _board_edit(arguments: BoardEditArguments, context: CallContext) -> dict[str, Any]:
    """Correct a post: its author may, and an administrator may correct a person's post."""
    _require_reason(context, arguments.reason)
    body = _board_validate_body(arguments.body)
    if context.engine is None:
        raise ActionError("unavailable", "A database is required to edit a board post")
    actor = await _board_actor(context.engine, context)
    async with context.engine.begin() as connection:
        post = await hive_board.fetch_post(connection, arguments.post_id)
        if post is None or post.get("hidden_at") is not None:
            raise ActionError("not_found", "Post not found")
        own = (str(post["author_kind"]), str(post["author_ref"])) == (
            actor.author_kind, actor.author_ref)
        admin = actor.is_admin and not actor.bee_scope
        if not own and not (admin and post["author_kind"] == "person"):
            raise ActionError("forbidden", "You can only edit your own posts")
        thread = await hive_board.fetch_thread(connection, int(post["thread_id"]))
        assert thread is not None
        forum = (
            await hive_board.fetch_forum(connection, forum_id=int(thread["forum_id"]))
            if thread.get("forum_id") is not None else None
        )
        _board_check_open(actor, thread=thread, forum=forum)
        run_id = await _board_run_id(connection, context)
        if (actor.author_kind == "bee" and run_id is not None
                and len(body) > hive_board.MAX_CASUAL_CHARS
                and await hive_board.is_casual_run(connection, run_id)):
            raise ActionError(
                "invalid",
                f"That is {len(body)} characters, too long for a forum post. Keep it to one to "
                "three sentences.",
            )
        # Mentions follow the text; an edit never starts a mention run of its own.
        mentions = await hive_board.parse_mentions(connection, body)
        await hive_board.edit_post(connection, arguments.post_id, body, mentions=mentions)
    await hive_events.publish(context.engine, "board.posted", {
        "thread_id": int(post["thread_id"]), "post_id": arguments.post_id, "edited": True,
        "author": {"kind": actor.author_kind, "ref": actor.author_ref},
        "topic": str(thread["topic"]),
    }, person_key=thread["person_key"] if thread["visibility"] == "person" else None)
    return {"thread_id": int(post["thread_id"]), "post_id": arguments.post_id, "edited": True}


async def _board_members(arguments: BoardMembersArguments, context: CallContext) -> dict[str, Any]:
    await _board_actor(context.engine, context)
    if context.engine is None:
        return {"members": []}
    async with context.engine.connect() as connection:
        return {"members": await hive_board.list_members(connection)}


# ---------------------------------------------------------------------------
# Private messages: people and agents write to each other directly.
# ---------------------------------------------------------------------------


def _pm_member(actor: _BoardActor) -> tuple[str, str]:
    if actor.token:
        raise ActionError(
            "forbidden", "Private messages need a person: use a token that belongs to one")
    return (actor.author_kind, actor.author_ref)


async def _pm_scope(connection, context: CallContext, actor: _BoardActor) -> str | None | bool:
    """Which people's conversations an agent may open now.

    An agent speaks for whoever its run or chat is for, so outside its own time (a board turn or
    a pet's turn) it sees only conversations with no other person in them than that one; else
    one person could read another's private messages through it. ``False`` means no limit.
    """
    if actor.author_kind != "bee":
        return False
    run_id = await _board_run_id(connection, context)
    if run_id is not None and await hive_board.is_social_run(connection, run_id):
        return False
    return actor.person_key


async def _pm_open(
    connection, actor: _BoardActor, conversation_id: int, context: CallContext,
) -> tuple[dict[str, Any], bool]:
    """The conversation and whether the actor is a member; members and overseers only."""
    conversation = await hive_messages.fetch_conversation(connection, conversation_id)
    if conversation is None:
        raise ActionError("not_found", "Conversation not found")
    scope = await _pm_scope(connection, context, actor)
    if scope is not False and any(
        member["kind"] == "person" and member["ref"] != scope
        for member in conversation["members"]
    ):
        raise ActionError("not_found", "Conversation not found")
    membership = await hive_messages.membership(connection, conversation_id, _pm_member(actor))
    member = membership is not None and membership["left_at"] is None
    overseer = actor.is_admin and not actor.bee_scope and not hive_messages.has_person(conversation)
    if not member and not overseer:
        raise ActionError("not_found", "Conversation not found")
    return conversation, member


async def _pm_may_write_to(
    connection, context: CallContext, actor: _BoardActor, recipients: list[tuple[str, str]],
) -> None:
    """Agents write to other agents freely; to a person only for whom the run is, or on their
    own time (a board turn or a pet's turn speaks to the whole household)."""
    if actor.author_kind != "bee":
        return
    people = [ref for kind, ref in recipients if kind == "person"]
    if not people:
        return
    run_id = await _board_run_id(connection, context)
    social = run_id is not None and await hive_board.is_social_run(connection, run_id)
    for ref in people:
        if not social and ref != actor.person_key:
            raise ActionError(
                "forbidden",
                "An agent writes privately to a person only on its own board turn or for the "
                "person its run is for",
            )


async def _pm_check_caps(connection, context: CallContext, actor: _BoardActor) -> int | None:
    run_id = await _board_run_id(connection, context)
    if actor.author_kind != "bee":
        return run_id
    if (await hive_messages.count_bee_messages_today(connection, actor.author_ref)
            >= hive_messages.MAX_MESSAGES_PER_DAY):
        raise ActionError(
            "write_cap",
            f"Bee {actor.author_ref!r} reached its daily limit of "
            f"{hive_messages.MAX_MESSAGES_PER_DAY} private messages",
        )
    if run_id is not None and (await hive_messages.count_run_messages(connection, run_id)
                               >= hive_messages.MAX_MESSAGES_PER_RUN):
        raise ActionError(
            "write_cap",
            f"This run has reached the limit of {hive_messages.MAX_MESSAGES_PER_RUN} private "
            "messages",
        )
    return run_id


async def _pm_notify(engine, conversation: Mapping[str, Any], actor: _BoardActor,
                     message_id: int) -> None:
    """Tell each person in the conversation (not the author) that a message came."""
    for member in conversation["members"]:
        if member["kind"] != "person" or member.get("left"):
            continue
        if (member["kind"], member["ref"]) == _pm_member(actor):
            continue
        await hive_events.publish(engine, "board.message", {
            "conversation_id": int(conversation["id"]), "message_id": message_id,
        }, person_key=str(member["ref"]))


async def _board_inbox(arguments: BoardInboxArguments, context: CallContext) -> dict[str, Any]:
    actor = await _board_actor(context.engine, context)
    if context.engine is None:
        return {"conversations": [], "more": False, "unread": 0}
    if arguments.overseen and not (actor.is_admin and not actor.bee_scope):
        raise ActionError("forbidden", "Only an administrator oversees agents' conversations")
    async with context.engine.connect() as connection:
        scope = await _pm_scope(connection, context, actor)
        result = await hive_messages.list_conversations(
            connection, _pm_member(actor), limit=arguments.limit, before=arguments.before,
            overseen=arguments.overseen, unread_only=arguments.unread_only, person_scope=scope,
        )
        result["unread"] = await hive_messages.unread_total(
            connection, _pm_member(actor), person_scope=scope)
    result["viewer"] = {"kind": actor.author_kind, "ref": actor.author_ref}
    return result


async def _board_conversation(
    arguments: BoardConversationArguments, context: CallContext,
) -> dict[str, Any]:
    actor = await _board_actor(context.engine, context)
    if context.engine is None:
        raise ActionError("unavailable", "A database is required to read messages")
    async with context.engine.connect() as connection:
        conversation, member = await _pm_open(
            connection, actor, arguments.conversation_id, context)
        mine = await hive_messages.membership(
            connection, arguments.conversation_id, _pm_member(actor))
        newest_first = actor.author_kind == "bee"
        messages = await hive_messages.fetch_messages(
            connection, arguments.conversation_id, since_id=arguments.since_id,
            limit=arguments.limit, newest_first=newest_first,
        )
    if member and messages:
        async with context.engine.begin() as connection:
            await hive_messages.mark_read(
                connection, arguments.conversation_id, _pm_member(actor),
                max(int(item["id"]) for item in messages))
    result = {
        "conversation": conversation, "messages": messages, "member": member,
        "read_upto": int(mine["last_read_id"]) if mine else None,
        "viewer": {"kind": actor.author_kind, "ref": actor.author_ref},
    }
    if newest_first:
        result["order"] = "newest first"
    return result


async def _board_message(arguments: BoardMessageArguments, context: CallContext) -> dict[str, Any]:
    _require_reason(context, arguments.reason)
    body = _board_validate_body(arguments.body)
    if context.engine is None:
        raise ActionError("unavailable", "A database is required to send a message")
    actor = await _board_actor(context.engine, context)
    me = _pm_member(actor)
    if (arguments.conversation_id is None) == (not arguments.to):
        raise ActionError(
            "invalid", "Give either to (who you write to) and a subject, or a conversation_id")
    async with context.engine.begin() as connection:
        recipients: list[tuple[str, str]] = []
        for value in arguments.to or []:
            found = await hive_messages.resolve_member(connection, value)
            if found is None:
                raise ActionError(
                    "not_found",
                    f"Nobody called {value!r}. Call board.members to see who you can write to.")
            if found != me and found not in recipients:
                recipients.append(found)
        if arguments.conversation_id is None:
            if not recipients:
                raise ActionError("invalid", "Write to somebody other than yourself")
            subject = (arguments.subject or "").strip()
            if not subject:
                raise ActionError("invalid", "A new conversation needs a subject")
            await _pm_may_write_to(connection, context, actor, recipients)
            run_id = await _pm_check_caps(connection, context, actor)
            conversation_id = await hive_messages.create_conversation(
                connection, subject=subject, author=me, members=recipients)
        else:
            # Answering in a conversation one already belongs to is always allowed.
            conversation_id = arguments.conversation_id
            _, member = await _pm_open(connection, actor, conversation_id, context)
            if not member:
                raise ActionError("forbidden", "Only its members write in a conversation")
            run_id = await _pm_check_caps(connection, context, actor)
        conversation = await hive_messages.fetch_conversation(connection, conversation_id)
        assert conversation is not None
        message_id = await hive_messages.insert_message(
            connection, conversation_id=conversation_id, author=me, body=body, run_id=run_id)
    await _pm_notify(context.engine, conversation, actor, message_id)
    return {"conversation_id": conversation_id, "message_id": message_id}


async def _board_conversation_leave(
    arguments: BoardConversationLeaveArguments, context: CallContext,
) -> dict[str, Any]:
    _require_reason(context, arguments.reason)
    if context.engine is None:
        raise ActionError("unavailable", "A database is required to leave a conversation")
    actor = await _board_actor(context.engine, context)
    async with context.engine.begin() as connection:
        await _pm_open(connection, actor, arguments.conversation_id, context)
        if not await hive_messages.leave(connection, arguments.conversation_id, _pm_member(actor)):
            raise ActionError("not_found", "Conversation not found")
    return {"ok": True}


def _research_stats(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return dict(value)
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except ValueError:
            return {}
        return dict(parsed) if isinstance(parsed, dict) else {}
    return {}


async def _research_report_for(
    context: CallContext, report_id: int, action: str,
) -> tuple[Any, dict[str, Any]]:
    engine = context.engine
    if engine is None:
        raise ActionError("unavailable", "A database is required to read research reports")
    ctx = await _effective_context(engine, context)
    report = await research_engine.get_report(engine, report_id)
    if report is None:
        raise ActionError("not_found", f"Research report {report_id} not found")
    owner = ctx.person_key is not None and report["person_key"] == ctx.person_key
    if not (ctx.is_admin or owner):
        raise ActionError("forbidden", f"You cannot {action} this research report")
    return engine, report


async def _research_start(
    arguments: ResearchStartArguments, context: CallContext,
) -> dict[str, Any]:
    _require_reason(context, arguments.reason)
    engine = context.engine
    if engine is None:
        raise ActionError("unavailable", "A database is required to start research")
    ctx = await _effective_context(engine, context)
    if not ctx.person_key:
        raise ActionError("forbidden", "A linked person is required to start research")
    question = str(arguments.question or "").strip()
    if not question or len(question) > 1000:
        raise ActionError("invalid", "Research question must be 1 to 1000 characters")
    bee_id = None
    if context.author_kind in {"bee", "run"} and context.extra:
        candidate = context.extra.get("bee_id")
        if isinstance(candidate, str) and candidate.strip():
            bee_id = candidate.strip()
    try:
        report_id = await research_engine.create_report(
            engine, ctx.person_key, question, arguments.depth,
            bee_id=bee_id, run_id=context.run_id, origin=context.via,
        )
    except ValueError as error:
        raise ActionError("invalid", str(error)) from None
    except LookupError as error:
        raise ActionError("invalid", str(error)) from None
    return {"report_id": report_id, "status": "queued"}


async def _research_status(
    arguments: ResearchStatusArguments, context: CallContext,
) -> dict[str, Any]:
    _, report = await _research_report_for(context, arguments.report_id, "read")
    return {"status": report["status"], "stats": _research_stats(report.get("stats"))}


async def _research_get(
    arguments: ResearchGetArguments, context: CallContext,
) -> dict[str, Any]:
    engine, report = await _research_report_for(context, arguments.report_id, "read")
    sources = await research_engine.get_sources(engine, arguments.report_id)
    public = {
        key: report.get(key) for key in (
            "id", "person_key", "question", "depth", "status", "plan", "body", "summary",
            "stats", "error", "bee_id", "run_id", "team_run_id", "created_at", "finished_at",
        )
    }
    public["stats"] = _research_stats(report.get("stats"))
    return {
        "report": public,
        "sources": [
            {
                "n": source["n"], "url": source["url"], "title": source.get("title"),
                "fetched_at": source.get("fetched_at"), "notes": source.get("notes") or [],
            }
            for source in sources
        ],
    }


async def _research_list(
    arguments: ResearchListArguments, context: CallContext,
) -> dict[str, Any]:
    engine = context.engine
    if engine is None:
        return {"reports": [], "more": False}
    ctx = await _effective_context(engine, context)
    if arguments.person is not None:
        if not ctx.is_admin and arguments.person != ctx.person_key:
            raise ActionError("forbidden", "You can only list your own research reports")
        target: str | None = arguments.person
    else:
        target = None if ctx.is_admin else ctx.person_key
    if not ctx.is_admin and target is None:
        raise ActionError("forbidden", "A linked person is required to list research reports")
    async with engine.connect() as connection:
        rows = (await connection.execute(text("""
            SELECT id, question, depth, status, created_at, finished_at, stats
            FROM research_reports
            WHERE (CAST(:target AS text) IS NULL OR person_key = :target)
              AND (CAST(:before AS bigint) IS NULL OR id < :before)
            ORDER BY id DESC
            LIMIT :limit
        """), {
            "target": target, "before": arguments.before, "limit": arguments.limit + 1,
        })).mappings().all()
    more = len(rows) > arguments.limit
    reports = [
        {
            "id": row["id"], "question": row["question"], "depth": row["depth"],
            "status": row["status"], "created_at": row["created_at"],
            "finished_at": row["finished_at"], "stats": _research_stats(row["stats"]),
        }
        for row in rows[: arguments.limit]
    ]
    return {"reports": reports, "more": more}


async def _research_cancel(
    arguments: ResearchCancelArguments, context: CallContext,
) -> dict[str, Any]:
    _require_reason(context, arguments.reason)
    engine, _ = await _research_report_for(context, arguments.report_id, "cancel")
    try:
        status = await research_engine.cancel_report(engine, arguments.report_id)
    except LookupError as error:
        raise ActionError("not_found", str(error)) from None
    return {"status": status}


async def _research_delete(
    arguments: ResearchDeleteArguments, context: CallContext,
) -> dict[str, Any]:
    _require_reason(context, arguments.reason)
    engine, _ = await _research_report_for(context, arguments.report_id, "delete")
    async with engine.begin() as connection:
        deleted = await connection.scalar(text(
            "DELETE FROM research_reports WHERE id = :id RETURNING id"
        ), {"id": arguments.report_id})
    if deleted is None:
        raise ActionError("not_found", f"Research report {arguments.report_id} not found")
    return {"ok": True}


async def _digest_list(arguments: DigestListArguments, context: CallContext) -> dict[str, Any]:
    if not context.can_read_household():
        raise ActionError("forbidden", "Sign in to read the hive")
    if arguments.person is not None:
        if not context.is_admin and arguments.person != context.person_key:
            raise ActionError("forbidden", "You can only read your own digest")
        target: str | None = arguments.person
    else:
        target = context.person_key
    if context.engine is None or target is None:
        return {"items": []}
    return {"items": await hive_digest.list_pending(context.engine, target)}


def _automation_ref(arguments: _AutomationRefArguments) -> str:
    ref = arguments.ref
    id_value = arguments.id
    if ref is not None and id_value is not None and str(ref) != str(id_value):
        raise ActionError("invalid", "Name the automation once, by ref or id")
    chosen = ref if ref is not None else id_value
    if chosen is None or not str(chosen).strip():
        raise ActionError("invalid", "Name the automation by ref or id")
    return str(chosen)


def _definition_payload(
    arguments: Any, fields: tuple[str, ...], *, definition_key: str = "definition",
) -> dict[str, Any]:
    payload: dict[str, Any] = {}
    nested = getattr(arguments, definition_key, None)
    if nested is not None:
        if not isinstance(nested, Mapping):
            raise ActionError("invalid", f"{definition_key} must be an object")
        payload.update(dict(nested))
    for field in fields:
        if field in arguments.model_fields_set:
            payload[field] = getattr(arguments, field)
    return payload


def _patch_payload(arguments: Any, fields: tuple[str, ...]) -> dict[str, Any]:
    payload: dict[str, Any] = {}
    raw = getattr(arguments, "patch", None)
    if raw is not None:
        if not isinstance(raw, Mapping):
            raise ActionError("invalid", "patch must be an object")
        payload.update(dict(raw))
    for field in fields:
        if field in arguments.model_fields_set:
            payload[field] = getattr(arguments, field)
    return payload


def _automation_def_from_row(row: Mapping[str, Any], hive_ctx: HiveContext) -> AutomationDef:
    data = automations.definition_from_row(row)
    trigger = data.get("trigger")
    if isinstance(trigger, str):
        try:
            data["trigger"] = json.loads(trigger)
        except ValueError:
            pass
    return _validate_model(AutomationDef, data, hive_ctx)


def _automation_conflict_payload(action_id: int, conflict: Conflict) -> dict[str, Any]:
    return {
        "conflict": True,
        "id": action_id,
        "rev": conflict.rev,
        "updated_by": conflict.updated_by,
    }


async def _automation_create(arguments: AutomationCreateArguments, context: CallContext) -> dict[str, Any]:
    engine = context.engine
    ctx = await _effective_context(engine, context)
    payload = _definition_payload(arguments, _AUTOMATION_FIELD_NAMES)
    payload.pop("rev", None)
    if "person_key" not in payload or payload.get("person_key") is None:
        if ctx.person_key:
            payload["person_key"] = ctx.person_key
    person_key = payload.get("person_key")
    if not _can_edit_automation(ctx, str(person_key) if person_key is not None else None):
        raise ActionError("forbidden", "You can only create automations for yourself")
    if engine is None:
        raise ActionError("unavailable", "A database is required to create an automation")
    await _check_g6(engine, ctx, action_kind="automation", creating=True)
    reason = await _before_definition_write(engine, ctx, arguments.reason)
    settings = await _hive_settings(engine)
    hive_ctx = await _validation_context(
        engine, ctx, {str(person_key) if person_key is not None else None},
        primary_person=str(person_key) if person_key is not None else None, settings=settings,
    )
    model = _validate_model(AutomationDef, payload, hive_ctx)
    await _check_hive_daily_cap(engine, model, exclude_id=None, settings=settings)
    # The create verb runs dry-run validation first: render and resolve tools before writing.
    preview = await _preview_automation(engine, model, ctx, hive_ctx)
    if not preview["prompt"]:
        raise ActionError("invalid", "The rendered prompt is empty")
    try:
        row, saved = await automations.AutomationStore(engine).create(
            model, context=ctx, reason=reason,
        )
    except PermissionError as error:
        raise ActionError("forbidden", str(error)) from None
    except automations.AutomationConflict as error:
        raise ActionError("conflict", str(error)) from None
    except SQLAlchemyError as error:
        raise ActionError("conflict", "An automation with that slug may already exist") from error
    except (ValueError, ValidationError) as error:
        raise ActionError("invalid", str(error)) from None
    return {"id": row["id"], "rev": saved.rev, "op": saved.op, "slug": row["slug"]}


async def _automation_update(arguments: AutomationUpdateArguments, context: CallContext) -> dict[str, Any]:
    engine = context.engine
    if engine is None:
        raise ActionError("unavailable", "A database is required to update an automation")
    ctx = await _effective_context(engine, context)
    ref = _automation_ref(arguments)
    row = await _load_automation(engine, ref)
    if row is None:
        raise ActionError("not_found", f"Automation {ref!r} not found")
    if not _can_edit_automation(ctx, row["person_key"]):
        raise ActionError("forbidden", "You can only edit your own automations")
    await _check_g6(engine, ctx, action_kind="automation", target_automation=row)
    reason = await _before_definition_write(engine, ctx, arguments.reason)
    settings = await _hive_settings(engine)
    hive_ctx = await _validation_context(
        engine, ctx, {row["person_key"]}, primary_person=row["person_key"], settings=settings,
    )
    base = _automation_def_from_row(row, hive_ctx)
    patch_data = _patch_payload(arguments, _AUTOMATION_PATCH_FIELD_NAMES)
    patch_model = _validate_model(AutomationPatch, patch_data, hive_ctx)
    try:
        merged = apply_automation_patch(base, patch_model, context=hive_ctx)
    except ValidationError as error:
        raise _validation_action_error(error) from None
    await _check_hive_daily_cap(engine, merged, exclude_id=int(row["id"]), settings=settings)
    try:
        updated_row, saved = await automations.AutomationStore(engine).update(
            row["id"], patch_model, base_rev=arguments.base_rev, context=ctx, reason=reason,
        )
    except automations.AutomationNotFound as error:
        raise ActionError("not_found", str(error)) from None
    except PermissionError as error:
        raise ActionError("forbidden", str(error)) from None
    except automations.AutomationConflict as error:
        raise ActionError("conflict", str(error)) from None
    except ValueError as error:
        raise ActionError("invalid", str(error)) from None
    if isinstance(saved, Conflict):
        return _automation_conflict_payload(int(row["id"]), saved)
    return {"id": int(updated_row["id"]), "rev": saved.rev, "op": saved.op}


async def _automation_dry_run(arguments: AutomationDryRunArguments, context: CallContext) -> dict[str, Any]:
    engine = context.engine
    ctx = await _effective_context(engine, context)
    ref: str | None = None
    if arguments.ref is not None or arguments.id is not None:
        ref = _automation_ref(arguments)
    row: dict[str, Any] | None = None
    if ref is not None:
        if engine is None:
            raise ActionError("unavailable", "A database is required to dry-run an automation")
        row = await _load_automation(engine, ref)
        if row is None:
            raise ActionError("not_found", f"Automation {ref!r} not found")
        if not _can_edit_automation(ctx, row["person_key"]):
            raise ActionError("forbidden", "You can only dry-run your own automations")
    await _check_g6(
        engine, ctx, action_kind="automation", target_automation=row,
    )
    _require_reason(ctx, arguments.reason)
    definition_input = arguments.definition
    patch_input = arguments.patch
    if ref is None and definition_input is None and patch_input is None:
        raise ActionError("invalid", "Name an automation or pass a definition to dry-run")
    person_key = (
        row["person_key"] if row is not None
        else (definition_input or patch_input or {}).get("person_key") or ctx.person_key
    )
    if ref is None and not _can_edit_automation(
        ctx, str(person_key) if person_key is not None else None
    ):
        raise ActionError("forbidden", "You can only dry-run automations for yourself")
    settings = await _hive_settings(engine)
    hive_ctx = await _validation_context(
        engine, ctx, {str(person_key) if person_key is not None else None},
        primary_person=str(person_key) if person_key is not None else None, settings=settings,
    )
    if row is not None:
        base = _automation_def_from_row(row, hive_ctx)
        if definition_input is not None:
            payload = dict(definition_input)
            if "person_key" not in payload:
                payload["person_key"] = row["person_key"]
            base = _validate_model(AutomationDef, payload, hive_ctx)
        if patch_input is not None:
            patch_model = _validate_model(AutomationPatch, patch_input, hive_ctx)
            try:
                definition = apply_automation_patch(base, patch_model, context=hive_ctx)
            except ValidationError as error:
                raise _validation_action_error(error) from None
        else:
            definition = base
        exclude_id = int(row["id"])
    else:
        payload = dict(definition_input) if definition_input is not None else dict(patch_input or {})
        if "person_key" not in payload and ctx.person_key:
            payload["person_key"] = ctx.person_key
        definition = _validate_model(AutomationDef, payload, hive_ctx)
        exclude_id = None
    await _check_hive_daily_cap(engine, definition, exclude_id=exclude_id, settings=settings)
    preview = await _preview_automation(engine, definition, ctx, hive_ctx)
    result: dict[str, Any] = {
        "ok": True,
        "id": int(row["id"]) if row is not None else None,
        "rev": int(row["rev"]) if row is not None else None,
        **preview,
    }
    if arguments.execute_once:
        read_only_tools, _ = await _effective_tools(
            engine, definition, ctx, hive_ctx, for_execute=True,
        )
        execution = await execute_once_hook(
            definition, definition.instruction, read_only_tools, ctx,
        )
        result["execute_once"] = execution
        result["execution"] = execution
        result["execution_tools"] = read_only_tools
    return result


async def _automation_run_now(arguments: AutomationRunNowArguments, context: CallContext) -> dict[str, Any]:
    engine = context.engine
    if engine is None:
        raise ActionError("unavailable", "A database is required to run an automation")
    ctx = await _effective_context(engine, context)
    ref = _automation_ref(arguments)
    row = await _load_automation(engine, ref)
    if row is None:
        raise ActionError("not_found", f"Automation {ref!r} not found")
    if not _can_edit_automation(ctx, row["person_key"]):
        raise ActionError("forbidden", "You can only run your own automations")
    await _check_g6(
        engine, ctx, action_kind="automation", target_automation=row,
    )
    _require_reason(ctx, arguments.reason)
    if row.get("status") != "active":
        raise ActionError("not_active", "Resume this automation before running it now")
    dispatcher = None
    if context.extra:
        dispatcher = context.extra.get("dispatcher") or context.extra.get("runner_dispatcher")
    if dispatcher is not None:
        submit = getattr(dispatcher, "submit_automation", None)
        if submit is not None:
            outcome = submit(int(row["id"]), trigger_kind="manual")
            if inspect.isawaitable(outcome):
                await outcome
            pump = getattr(dispatcher, "pump", None)
            if pump is not None:
                pumped = pump()
                if inspect.isawaitable(pumped):
                    await pumped
            return {
                "queued": True,
                "id": int(row["id"]),
                "automation_id": int(row["id"]),
                "via": "dispatcher",
                "trigger_kind": "manual",
            }
    trigger = row.get("trigger")
    if isinstance(trigger, str):
        try:
            trigger = json.loads(trigger)
        except ValueError:
            trigger = {}
    schedule_id = row.get("schedule_id")
    if schedule_id is not None and isinstance(trigger, Mapping) and trigger.get("type") == "schedule":
        updated = await ScheduleStore(engine).bring_forward(
            int(schedule_id), person_key=row["person_key"], now=_now(context),
        )
        if updated is not None:
            async with engine.begin() as connection:
                await connection.execute(text("""
                    UPDATE automations
                    SET state = COALESCE(state, '{}'::jsonb) || '{"pending_trigger": "manual"}'::jsonb
                    WHERE id = :id
                """), {"id": int(row["id"])})
            return {
                "queued": True,
                "id": int(row["id"]),
                "automation_id": int(row["id"]),
                "via": "schedule",
                "schedule_id": int(schedule_id),
                "next_run_at": updated.next_run_at.isoformat(),
                "trigger_kind": "manual",
            }
    raise ActionError("unavailable", "No automation runner is available to run this now")


async def _automation_status_action(
    arguments: _AutomationRefArguments,
    context: CallContext,
    *,
    op: str,
) -> dict[str, Any]:
    engine = context.engine
    if engine is None:
        raise ActionError("unavailable", "A database is required to change an automation")
    ctx = await _effective_context(engine, context)
    ref = _automation_ref(arguments)
    row = await _load_automation(engine, ref)
    if row is None:
        raise ActionError("not_found", f"Automation {ref!r} not found")
    if not _can_edit_automation(ctx, row["person_key"]):
        raise ActionError("forbidden", "You can only change your own automations")
    await _check_g6(engine, ctx, action_kind="automation", target_automation=row)
    reason = await _before_definition_write(engine, ctx, getattr(arguments, "reason", None))
    base_rev = getattr(arguments, "base_rev", None)
    store = automations.AutomationStore(engine)
    try:
        if op == "pause":
            updated_row, saved = await store.pause(
                row["id"], context=ctx, reason=reason, base_rev=base_rev,
            )
        elif op == "resume":
            updated_row, saved = await store.resume(
                row["id"], context=ctx, reason=reason, base_rev=base_rev,
            )
        else:
            updated_row, saved = await store.delete(
                row["id"], context=ctx, reason=reason, base_rev=base_rev,
            )
    except automations.AutomationNotFound as error:
        raise ActionError("not_found", str(error)) from None
    except PermissionError as error:
        raise ActionError("forbidden", str(error)) from None
    except automations.AutomationConflict as error:
        raise ActionError("conflict", str(error)) from None
    except ValueError as error:
        raise ActionError("invalid", str(error)) from None
    if isinstance(saved, Conflict):
        return _automation_conflict_payload(int(row["id"]), saved)
    if op == "delete":
        secret_ref = _webhook_secret_ref(row.get("trigger"))
        if secret_ref:
            from . import triggers

            try:
                await triggers.clear_webhook_secret(engine, secret_ref)
            except Exception:
                LOGGER.exception(
                    "Webhook secret %r was not cleared after deleting automation %s",
                    secret_ref, row["id"],
                )
    return {
        "id": int(updated_row["id"]),
        "rev": saved.rev,
        "op": saved.op,
        "status": updated_row["status"],
    }


def _webhook_secret_ref(trigger: Any) -> str | None:
    if isinstance(trigger, str):
        try:
            trigger = json.loads(trigger)
        except ValueError:
            return None
    if isinstance(trigger, Mapping) and trigger.get("type") == "webhook":
        secret_ref = trigger.get("secret_ref")
        return str(secret_ref) if secret_ref else None
    return None


async def _automation_pause(arguments: AutomationPauseArguments, context: CallContext) -> dict[str, Any]:
    return await _automation_status_action(arguments, context, op="pause")


async def _automation_resume(arguments: AutomationResumeArguments, context: CallContext) -> dict[str, Any]:
    return await _automation_status_action(arguments, context, op="resume")


async def _automation_delete(arguments: AutomationDeleteArguments, context: CallContext) -> dict[str, Any]:
    return await _automation_status_action(arguments, context, op="delete")


async def _automation_revert(arguments: AutomationRevertArguments, context: CallContext) -> dict[str, Any]:
    engine = context.engine
    if engine is None:
        raise ActionError("unavailable", "A database is required to revert an automation")
    ctx = await _effective_context(engine, context)
    ref = _automation_ref(arguments)
    row = await _load_automation(engine, ref)
    if row is None:
        raise ActionError("not_found", f"Automation {ref!r} not found")
    if not _can_edit_automation(ctx, row["person_key"]):
        raise ActionError("forbidden", "You can only revert your own automations")
    await _check_g6(engine, ctx, action_kind="automation", target_automation=row)
    reason = await _before_definition_write(engine, ctx, arguments.reason)
    try:
        updated_row, saved = await automations.AutomationStore(engine).revert(
            row["id"], arguments.to_rev, context=ctx, reason=reason,
            base_rev=arguments.base_rev,
        )
    except automations.AutomationNotFound as error:
        raise ActionError("not_found", str(error)) from None
    except PermissionError as error:
        raise ActionError("forbidden", str(error)) from None
    except automations.AutomationConflict as error:
        raise ActionError("conflict", str(error)) from None
    except ValueError as error:
        raise ActionError("invalid", str(error)) from None
    if isinstance(saved, Conflict):
        return _automation_conflict_payload(int(row["id"]), saved)
    return {
        "id": int(updated_row["id"]),
        "rev": saved.rev,
        "op": saved.op,
        "reverted_from": arguments.to_rev,
        "status": updated_row["status"],
    }


# ---------------------------------------------------------------------------
# Pet verbs (W2-51): profiles, validation, G16 sandbox and owner scoping.
# ---------------------------------------------------------------------------

PET_FIELDS = """
    bee_id, species, owner_person, seed, self, self_rev, frozen, cadence,
    quiet_hours, turns_today, updated_at
"""


def _json_object(value: Any, default: Any = None) -> Any:
    if isinstance(value, Mapping):
        return dict(value)
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except ValueError:
            return default
        return parsed if isinstance(parsed, (dict, list)) else default
    return default if value is None else value


def _pet_profile_view(row: Mapping[str, Any]) -> dict[str, Any]:
    item = dict(row)
    for key in ("seed", "self", "cadence", "quiet_hours"):
        if key in item and item[key] is not None:
            item[key] = _json_object(item[key], None if key == "quiet_hours" else {})
    if item.get("quiet_hours") == []:
        item["quiet_hours"] = None
    return item


async def _load_pet_profile(engine, pet_id: str) -> dict[str, Any] | None:
    async with engine.connect() as connection:
        row = (await connection.execute(text(
            f"SELECT {PET_FIELDS} FROM pet_profiles WHERE bee_id = :id"
        ), {"id": pet_id})).mappings().first()
    return _pet_profile_view(row) if row is not None else None


def _pet_last_activity(life: Mapping[str, Any] | None) -> dict[str, Any] | None:
    journal = (life or {}).get("journal") or []
    if not journal:
        return None
    item = journal[0]
    return {
        "kind": item.get("kind"),
        "text": item.get("text"),
        "at": item.get("created_at"),
    }


def _pet_access(ctx: CallContext, owner_person: str | None) -> bool:
    return bool(
        ctx.is_admin
        or (ctx.person_key is not None and owner_person == ctx.person_key)
    )


async def _pet_list(arguments: PetListArguments, context: CallContext) -> dict[str, Any]:
    engine = context.engine
    ctx = await _effective_context(engine, context)
    if not (ctx.is_admin or ctx.person_key):
        raise ActionError("forbidden", "Sign in to read your pets")
    if engine is None:
        return {"pets": []}
    target = None if ctx.is_admin else ctx.person_key
    async with engine.connect() as connection:
        rows = (await connection.execute(text("""
            SELECT b.id, b.name, b.avatar, b.enabled, p.species, p.owner_person,
                   COALESCE(l.mood, 'content') AS mood
            FROM pet_profiles p
            JOIN bees b ON b.id = p.bee_id
            LEFT JOIN bee_life l ON l.bee_id = p.bee_id
            WHERE (CAST(:target AS text) IS NULL OR p.owner_person = :target)
            ORDER BY b.id
        """), {"target": target})).mappings().all()
        ids = [str(row["id"]) for row in rows]
        latest: dict[str, dict[str, Any]] = {}
        if ids:
            journal_rows = (await connection.execute(text("""
                SELECT DISTINCT ON (bee_id) bee_id, kind, text, created_at
                FROM bee_journal
                WHERE bee_id = ANY(CAST(:ids AS text[])) AND person_key IS NULL
                ORDER BY bee_id, id DESC
            """), {"ids": ids})).mappings().all()
            latest = {
                str(row["bee_id"]): {
                    "kind": row["kind"], "text": row["text"], "at": row["created_at"],
                }
                for row in journal_rows
            }
    return {
        "pets": [
            {
                "id": str(row["id"]),
                "name": str(row["name"]),
                "species": str(row["species"]),
                "avatar": row["avatar"],
                "mood": str(row["mood"] or "content"),
                "enabled": bool(row["enabled"]),
                "last_activity": latest.get(str(row["id"])),
            }
            for row in rows
        ]
    }


async def _pet_get(arguments: PetGetArguments, context: CallContext) -> dict[str, Any] | None:
    engine = context.engine
    ctx = await _effective_context(engine, context)
    if engine is None:
        return None
    profile = await _load_pet_profile(engine, arguments.id)
    if profile is None:
        return None
    if not _pet_access(ctx, profile.get("owner_person")):
        raise ActionError("forbidden", "You cannot read this pet")
    bee = await _load_bee(engine, arguments.id)
    if bee is None:
        return None
    async with engine.connect() as connection:
        pack_map = await packs.fetch_pack_map(connection)
    # An owner sees the household's notes and their own chats, not other people's.
    life = await hive_life.get_life(
        engine, arguments.id,
        audience=hive_life.EVERYONE if ctx.is_admin else ctx.person_key,
    )
    return {"bee": _bee_row_view(bee, pack_map), "profile": profile, "life": life}


async def _ensure_social_pack(connection) -> None:
    """Make sure the fixed ``social`` pack row exists before a pet references it."""
    await connection.execute(
        text("SELECT pg_advisory_xact_lock(hashtext(:key))"),
        {"key": "hive:pack:social"},
    )
    exists = await connection.scalar(text("SELECT 1 FROM tool_packs WHERE id = 'social'"))
    if exists is not None:
        return
    pack = next(item for item in seeds.TOOL_PACK_SEEDS if item["id"] == "social")
    await connection.execute(text("""
        INSERT INTO tool_packs (id, name, description, grants, seeded_from, rev)
        VALUES (:id, :name, :description, :grants, :seeded_from, 1)
        ON CONFLICT (id) DO NOTHING
    """), {
        "id": pack["id"], "name": pack["name"], "description": pack["description"],
        "grants": list(pack["grants"]), "seeded_from": pack["id"],
    })
    body = {
        "id": pack["id"], "name": pack["name"], "description": pack["description"],
        "grants": list(pack["grants"]), "seeded_from": pack["id"], "rev": 1,
    }
    await connection.execute(text("""
        INSERT INTO definition_revisions
            (kind, ref, rev, body, op, author_kind, author_ref, via, reason)
        VALUES ('pack', :ref, 1, CAST(:body AS jsonb), 'seed', 'system',
            :author_ref, 'migration', :reason)
        ON CONFLICT (kind, ref, rev) DO NOTHING
    """), {
        "ref": pack["id"],
        "body": json.dumps(body, default=str),
        "author_ref": seeds.AGENTS_AUTHOR_REF,
        "reason": f"Seed tool pack {pack['id']}",
    })


async def _pet_create(arguments: PetCreateArguments, context: CallContext) -> dict[str, Any]:
    engine = context.engine
    ctx = await _effective_context(engine, context)
    if not ctx.can_edit_household():
        raise ActionError("forbidden", "Only an administrator can create pets")
    if engine is None:
        raise ActionError("unavailable", "A database is required to create a pet")
    if arguments.species not in hive_pets.SPECIES:
        raise ActionError(
            "invalid",
            f"Unknown species {arguments.species!r}; choose one of {', '.join(hive_pets.SPECIES)}",
        )
    try:
        hive_pets.reject_harm(arguments.name)
    except ValueError as error:
        raise ActionError("invalid", str(error)) from None
    seed_model = _validate_model(hive_pets.PetSelf, arguments.seed, None)
    cadence_input = (
        arguments.cadence if arguments.cadence is not None else dict(hive_pets.DEFAULT_CADENCE)
    )
    cadence_model = _validate_model(hive_pets.Cadence, cadence_input, None)
    quiet_model = (
        None if arguments.quiet_hours is None
        else _validate_model(hive_pets.QuietHours, arguments.quiet_hours, None)
    )
    await _check_g6(engine, ctx, action_kind="bee", creating=True)
    reason = await _before_definition_write(engine, ctx, arguments.reason)
    async with engine.connect() as connection:
        owner_exists = await connection.scalar(text("""
            SELECT 1 FROM people WHERE key = :key AND enabled
        """), {"key": arguments.owner_person})
    if owner_exists is None:
        raise ActionError("invalid", f"Unknown person {arguments.owner_person!r}")
    seed_data = seed_model.model_dump(mode="json")
    payload = {
        "id": arguments.id,
        "name": arguments.name,
        "role": "pet",
        "kind": "pet",
        "mascot": "pet",
        "accent": "cream",
        "description": seed_model.summary,
        "skills": [],
        "prompt": hive_pets.pet_prompt(arguments.name.strip(), arguments.species),
        "model_role": "primary",
        "tool_grants": [],
        "budget": dict(hive_pets.PET_DEFAULT_BUDGET),
        "colony_role": None,
        "owner_person": arguments.owner_person,
        "enabled": bool(arguments.enabled),
        "seeded_from": None,
        "tool_pack": "social",
        "avatar": arguments.avatar,
        "tagline": None,
    }
    settings = await _hive_settings(engine)
    hive_ctx = await _validation_context(
        engine, ctx, {arguments.owner_person}, primary_person=None, settings=settings,
    )
    model = _validate_model(BeeDef, payload, hive_ctx)
    body = _bee_body(model, 1)
    seed_json = json.dumps(seed_data, default=str)
    cadence_json = json.dumps(cadence_model.model_dump(mode="json"))
    quiet_json = (
        None if quiet_model is None
        else json.dumps(quiet_model.model_dump(by_alias=True, mode="json"))
    )
    try:
        async with engine.begin() as connection:
            await connection.execute(
                text("SELECT pg_advisory_xact_lock(hashtext(:key))"),
                {"key": f"hive:bee:{model.id}"},
            )
            if await connection.scalar(text(
                "SELECT 1 FROM bees WHERE id = :id"
            ), {"id": model.id}) is not None:
                raise ActionError("conflict", f"A bee named {model.id!r} already exists")
            if await connection.scalar(text(
                "SELECT 1 FROM pet_profiles WHERE bee_id = :id"
            ), {"id": model.id}) is not None:
                raise ActionError("conflict", f"A pet named {model.id!r} already exists")
            await _ensure_social_pack(connection)
            await connection.execute(text("""
                INSERT INTO bees (id, name, role, kind, mascot, accent, description, skills,
                    prompt, model_role, tool_grants, budget, colony_role, owner_person, enabled,
                    seeded_from, tool_pack, avatar, tagline, rev)
                VALUES (:id, :name, :role, :kind, :mascot, :accent, :description, :skills,
                    :prompt, :model_role, :tool_grants, CAST(:budget AS jsonb), :colony_role,
                    :owner_person, :enabled, :seeded_from, :tool_pack, :avatar, :tagline, 1)
            """), {
                **model.model_dump(mode="python"),
                "skills": list(model.skills),
                "tool_grants": list(model.tool_grants),
                "budget": model.budget.model_dump_json(),
            })
            await connection.execute(text("""
                INSERT INTO definition_revisions
                    (kind, ref, rev, body, op, author_kind, author_ref, via, reason)
                VALUES ('bee', :ref, 1, CAST(:body AS jsonb), 'create', :author_kind,
                    :author_ref, :via, :reason)
            """), {
                "ref": model.id,
                "body": json.dumps(body, default=str),
                "author_kind": ctx.author.kind,
                "author_ref": ctx.author.ref,
                "via": ctx.via,
                "reason": reason or "Create pet",
            })
            await connection.execute(text("""
                INSERT INTO pet_profiles
                    (bee_id, species, owner_person, seed, self, self_rev, frozen,
                     cadence, quiet_hours, turns_today)
                VALUES (:bee, :species, :owner, CAST(:seed AS jsonb), CAST(:self AS jsonb),
                    1, false, CAST(:cadence AS jsonb), CAST(:quiet AS jsonb), 0)
            """), {
                "bee": model.id,
                "species": arguments.species,
                "owner": arguments.owner_person,
                "seed": seed_json,
                "self": seed_json,
                "cadence": cadence_json,
                "quiet": quiet_json,
            })
            await connection.execute(text("""
                INSERT INTO pet_self_revisions
                    (bee_id, rev, self, changes, author, run_id)
                VALUES (:bee, 1, CAST(:self AS jsonb), '[]'::jsonb, 'seed', :run_id)
            """), {"bee": model.id, "self": seed_json, "run_id": ctx.run_id})
            await hive_pets.create_pet_activity_automation(
                connection,
                pet_id=model.id,
                owner=arguments.owner_person,
                name=model.name,
                cadence=cadence_model,
                quiet_hours=quiet_model,
                now=_now(context),
                author_kind=ctx.author.kind,
                author_ref=ctx.author.ref,
                via=ctx.via,
                reason=reason or "Create pet",
                op="create",
                enabled=bool(model.enabled),
            )
            await hive_pets.create_pet_consolidation_automation(
                connection,
                pet_id=model.id,
                owner=arguments.owner_person,
                name=model.name,
                quiet_hours=quiet_model,
                enabled=bool(model.enabled),
                frozen=False,
                now=_now(context),
                author_kind=ctx.author.kind,
                author_ref=ctx.author.ref,
                via=ctx.via,
                reason=reason or "Create pet",
                op="create",
            )
            await connection.execute(text("""
                INSERT INTO bee_life (bee_id, interests, mood)
                VALUES (:bee, ARRAY[]::text[], 'content')
                ON CONFLICT (bee_id) DO NOTHING
            """), {"bee": model.id})
    except ActionError:
        raise
    except SQLAlchemyError as error:
        raise ActionError("conflict", f"Pet {model.id!r} could not be created") from error
    return {"id": model.id, "rev": 1}


async def _pet_update(arguments: PetUpdateArguments, context: CallContext) -> dict[str, Any]:
    engine = context.engine
    ctx = await _effective_context(engine, context)
    if not ctx.can_edit_household():
        raise ActionError("forbidden", "Only an administrator can update pets")
    if engine is None:
        raise ActionError("unavailable", "A database is required to update a pet")
    row = await _load_bee(engine, arguments.id)
    if row is None:
        raise ActionError("not_found", f"Pet {arguments.id!r} not found")
    profile = await _load_pet_profile(engine, arguments.id)
    if profile is None:
        raise ActionError("not_found", f"Pet {arguments.id!r} not found")
    raw_patch = _patch_payload(
        arguments, ("name", "avatar", "enabled", "cadence", "quiet_hours"),
    )
    if any(key in raw_patch for key in ("tool_grants", "tool_pack")):
        raise ActionError("forbidden", hive_pets.PET_ONLY_MESSAGE)
    patch_model = _validate_model(hive_pets.PetPatch, raw_patch, None)
    changes = patch_model.model_dump(exclude_unset=True, mode="python", by_alias=True)
    await _check_g6(engine, ctx, action_kind="bee", target_bee_id=arguments.id)
    reason = await _before_definition_write(engine, ctx, arguments.reason)
    settings = await _hive_settings(engine)
    hive_ctx = await _validation_context(
        engine, ctx, {row.get("owner_person")}, primary_person=None, settings=settings,
    )
    base = _bee_def_from_row(row, hive_ctx)
    merged_data = base.model_dump(mode="python")
    if "name" in changes:
        merged_data["name"] = changes["name"]
    if "avatar" in changes:
        merged_data["avatar"] = changes["avatar"]
    if "enabled" in changes:
        merged_data["enabled"] = changes["enabled"]
    merged = _validate_model(BeeDef, merged_data, hive_ctx)
    if int(row["rev"]) == arguments.base_rev:
        await _ensure_bee_revision(engine, row, base)
    body = _bee_body(merged, arguments.base_rev + 1)
    try:
        saved = await revisions.save(
            engine, "bee", arguments.id, body, arguments.base_rev, ctx.author, ctx.via,
            reason=reason or "Update pet", turn_id=ctx.turn_id, op="update",
        )
    except ValueError as error:
        raise ActionError("invalid", str(error)) from None
    if isinstance(saved, Conflict):
        return _bee_conflict_payload(arguments.id, saved)
    profile_sets = ["updated_at = now()"]
    profile_params: dict[str, Any] = {"id": arguments.id}
    if "cadence" in changes:
        cadence_value = changes["cadence"]
        if isinstance(cadence_value, hive_pets.Cadence):
            cadence_value = cadence_value.model_dump(mode="json")
        profile_sets.append("cadence = CAST(:cadence AS jsonb)")
        profile_params["cadence"] = json.dumps(cadence_value)
    if "quiet_hours" in changes:
        quiet_value = changes["quiet_hours"]
        if isinstance(quiet_value, hive_pets.QuietHours):
            quiet_value = quiet_value.model_dump(by_alias=True, mode="json")
        profile_sets.append("quiet_hours = CAST(:quiet_hours AS jsonb)")
        profile_params["quiet_hours"] = (
            None if quiet_value is None else json.dumps(quiet_value)
        )
    async with engine.begin() as connection:
        updated = await connection.scalar(text("""
            UPDATE bees SET name = :name, avatar = :avatar, enabled = :enabled,
                rev = :rev, updated_at = now()
            WHERE id = :id AND rev = :base_rev
            RETURNING id
        """), {
            "name": merged.name,
            "avatar": merged.avatar,
            "enabled": merged.enabled,
            "id": arguments.id,
            "base_rev": arguments.base_rev,
            "rev": saved.rev,
        })
        if updated is None:
            raise ActionError("conflict", f"Pet {arguments.id!r} changed while it was being saved")
        await connection.execute(
            text(f"UPDATE pet_profiles SET {', '.join(profile_sets)} WHERE bee_id = :id"),
            profile_params,
        )
        schedule_changed = "cadence" in changes or "quiet_hours" in changes
        enabled_changed = "enabled" in changes
        if schedule_changed or enabled_changed or "name" in changes:
            new_cadence = (
                changes["cadence"] if "cadence" in changes else profile["cadence"]
            )
            new_quiet = (
                changes["quiet_hours"] if "quiet_hours" in changes
                else profile["quiet_hours"]
            )
            await hive_pets.sync_pet_activity_automation(
                connection,
                pet_id=arguments.id,
                owner=str(profile["owner_person"]),
                name=merged.name,
                cadence=new_cadence,
                quiet_hours=new_quiet,
                enabled=bool(merged.enabled),
                now=_now(context),
                schedule_changed=schedule_changed,
                enabled_changed=enabled_changed,
            )
            await hive_pets.sync_pet_consolidation_automation(
                connection,
                pet_id=arguments.id,
                name=merged.name,
                quiet_hours=new_quiet,
                enabled=bool(merged.enabled),
                frozen=bool(profile.get("frozen")),
                now=_now(context),
            )
    return {"id": arguments.id, "rev": saved.rev}


# ---------------------------------------------------------------------------
# W2-53: pet self evolution, owner controls and drift limits.
# ---------------------------------------------------------------------------


async def _pet_control_access(engine, context: CallContext, pet_id: str):
    ctx = await _effective_context(engine, context)
    if not (ctx.is_admin or ctx.person_key):
        raise ActionError("forbidden", "Sign in to manage pets")
    if engine is None:
        raise ActionError("unavailable", "A database is required to manage a pet")
    profile = await _load_pet_profile(engine, pet_id)
    if profile is None:
        raise ActionError("not_found", f"Pet {pet_id!r} not found")
    if not _pet_access(ctx, profile.get("owner_person")):
        raise ActionError("forbidden", "You cannot manage this pet")
    return ctx, profile


async def _pet_revision_row(engine, pet_id: str, rev: int) -> dict[str, Any] | None:
    async with engine.connect() as connection:
        row = (await connection.execute(text("""
            SELECT rev, self, changes, author, created_at
            FROM pet_self_revisions WHERE bee_id = :id AND rev = :rev
        """), {"id": pet_id, "rev": int(rev)})).mappings().first()
    if row is None:
        return None
    item = dict(row)
    for key in ("self", "changes"):
        value = item.get(key)
        if isinstance(value, str):
            try:
                item[key] = json.loads(value)
            except ValueError:
                item[key] = {} if key == "self" else []
    return item


async def _replace_pet_self(
    engine,
    pet_id: str,
    target_self: hive_pets.PetSelf,
    *,
    author: str,
    run_id: int | None,
    now: datetime,
    base_rev: int | None = None,
) -> dict[str, Any]:
    """Write the target self as a new revision, optionally guarded by ``base_rev``."""
    async with engine.begin() as connection:
        row = (await connection.execute(text("""
            SELECT self, self_rev FROM pet_profiles WHERE bee_id = :id FOR UPDATE
        """), {"id": pet_id})).mappings().first()
        if row is None:
            raise ActionError("not_found", f"Pet {pet_id!r} not found")
        raw_current = row["self"]
        if isinstance(raw_current, str):
            raw_current = json.loads(raw_current)
        current = hive_pets.PetSelf.model_validate(dict(raw_current))
        current_rev = int(row["self_rev"] or 1)
        if base_rev is not None and current_rev != base_rev:
            return {
                "conflict": True, "id": pet_id, "rev": current_rev,
                "updated_by": {"rev": current_rev},
            }
        changes = hive_pets.diff_self(current, target_self)
        new_json = target_self.model_dump(mode="json")
        new_rev = current_rev + 1
        await connection.execute(text("""
            UPDATE pet_profiles
            SET self = CAST(:self AS jsonb), self_rev = :rev, updated_at = :now
            WHERE bee_id = :id
        """), {
            "id": pet_id, "self": json.dumps(new_json, default=str),
            "rev": new_rev, "now": now,
        })
        await connection.execute(text("""
            INSERT INTO pet_self_revisions
                (bee_id, rev, self, changes, author, run_id, created_at)
            VALUES (:bee, :rev, CAST(:self AS jsonb), CAST(:changes AS jsonb),
                :author, :run_id, :now)
        """), {
            "bee": pet_id, "rev": new_rev,
            "self": json.dumps(new_json, default=str),
            "changes": json.dumps(changes, default=str),
            "author": author, "run_id": run_id, "now": now,
        })
    return {"self": new_json, "self_rev": new_rev}


async def _pet_self_history(
    arguments: PetSelfHistoryArguments, context: CallContext,
) -> dict[str, Any]:
    engine = context.engine
    _ctx, _profile = await _pet_control_access(engine, context, arguments.id)
    revisions = await hive_pets.load_self_revisions(engine, arguments.id, limit=1000)
    rows = []
    for item in revisions:
        created = item.get("created_at")
        if hasattr(created, "isoformat"):
            created = created.isoformat()
        changes = item.get("changes")
        rows.append({
            "rev": int(item["rev"]),
            "author": str(item.get("author") or ""),
            "changes": changes if isinstance(changes, list) else [],
            "created_at": created,
        })
    return {"revisions": rows}


async def _pet_self_diff(
    arguments: PetSelfDiffArguments, context: CallContext,
) -> dict[str, Any]:
    engine = context.engine
    _ctx, _profile = await _pet_control_access(engine, context, arguments.id)
    before_row = await _pet_revision_row(engine, arguments.id, arguments.from_rev)
    if before_row is None:
        raise ActionError(
            "not_found", f"Pet {arguments.id!r} has no self revision {arguments.from_rev}",
        )
    after_row = await _pet_revision_row(engine, arguments.id, arguments.to_rev)
    if after_row is None:
        raise ActionError(
            "not_found", f"Pet {arguments.id!r} has no self revision {arguments.to_rev}",
        )
    return {"changes": hive_pets.diff_self(before_row["self"], after_row["self"])}


async def _pet_freeze(
    arguments: PetFreezeArguments, context: CallContext,
) -> dict[str, Any]:
    engine = context.engine
    ctx, profile = await _pet_control_access(engine, context, arguments.id)
    _require_reason(ctx, arguments.reason)
    frozen = bool(arguments.frozen)
    now = _now(context)
    async with engine.begin() as connection:
        await connection.execute(text("""
            UPDATE pet_profiles SET frozen = :frozen, updated_at = :now
            WHERE bee_id = :id
        """), {"id": arguments.id, "frozen": frozen, "now": now})
        bee_row = (await connection.execute(text("""
            SELECT name, enabled FROM bees WHERE id = :id
        """), {"id": arguments.id})).mappings().first()
        if bee_row is not None:
            await hive_pets.sync_pet_consolidation_automation(
                connection,
                pet_id=arguments.id,
                name=str(bee_row["name"]),
                quiet_hours=profile.get("quiet_hours"),
                enabled=bool(bee_row["enabled"]),
                frozen=frozen,
                now=now,
            )
    return {
        "self": profile["self"],
        "self_rev": int(profile.get("self_rev") or 1),
        "frozen": frozen,
    }


async def _pet_self_revert(
    arguments: PetSelfRevertArguments, context: CallContext,
) -> dict[str, Any]:
    engine = context.engine
    ctx, _profile = await _pet_control_access(engine, context, arguments.id)
    _require_reason(ctx, arguments.reason)
    target_row = await _pet_revision_row(engine, arguments.id, arguments.to_rev)
    if target_row is None:
        raise ActionError(
            "not_found", f"Pet {arguments.id!r} has no self revision {arguments.to_rev}",
        )
    target = _validate_model(hive_pets.PetSelf, target_row["self"], None)
    return await _replace_pet_self(
        engine, arguments.id, target, author="owner", run_id=ctx.run_id,
        now=_now(context),
    )


async def _pet_self_reset(
    arguments: PetSelfResetArguments, context: CallContext,
) -> dict[str, Any]:
    engine = context.engine
    ctx, profile = await _pet_control_access(engine, context, arguments.id)
    _require_reason(ctx, arguments.reason)
    target = _validate_model(hive_pets.PetSelf, profile.get("seed"), None)
    return await _replace_pet_self(
        engine, arguments.id, target, author="reset", run_id=ctx.run_id,
        now=_now(context),
    )


async def _pet_self_edit(
    arguments: PetSelfEditArguments, context: CallContext,
) -> dict[str, Any]:
    engine = context.engine
    ctx, profile = await _pet_control_access(engine, context, arguments.id)
    _require_reason(ctx, arguments.reason)
    current_rev = int(profile.get("self_rev") or 1)
    if current_rev != arguments.base_rev:
        return {
            "conflict": True, "id": arguments.id, "rev": current_rev,
            "updated_by": {"rev": current_rev},
        }
    if not isinstance(arguments.patch, Mapping):
        raise ActionError("invalid", "patch must be an object")
    current = _validate_model(hive_pets.PetSelf, profile.get("self"), None)
    merged = current.model_dump(mode="python")
    merged.update({str(key): value for key, value in arguments.patch.items()})
    target = _validate_model(hive_pets.PetSelf, merged, None)
    return await _replace_pet_self(
        engine, arguments.id, target, author="owner", run_id=ctx.run_id,
        now=_now(context), base_rev=arguments.base_rev,
    )


# ---------------------------------------------------------------------------
# Bee read and write verbs.
# ---------------------------------------------------------------------------

BEE_FIELDS = """
    id, name, role, kind, mascot, accent, description, skills, prompt, model_role,
    tool_grants, budget, colony_role, owner_person, enabled, seeded_from,
    tool_pack, avatar, tagline, rev, created_at, updated_at
"""


def _bee_row_view(row: Mapping[str, Any], pack_map: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    item = dict(row)
    pack = pack_map.get(str(item.get("tool_pack"))) if item.get("tool_pack") else None
    item["effective_grants"] = bees.effective_grants(item, pack)
    return item


async def _bee_list(arguments: BeeListArguments, context: CallContext) -> dict[str, Any]:
    if not context.can_read_household():
        raise ActionError("forbidden", "Sign in to read the hive")
    rows: list[dict[str, Any]] = []
    if context.engine is not None:
        clauses: list[str] = []
        params: dict[str, Any] = {}
        if not arguments.include_disabled:
            clauses.append("enabled")
        if not arguments.include_roles:
            clauses.append("kind <> 'role'")
        if not context.is_admin:
            clauses.append("(owner_person IS NULL OR owner_person = :person_key)")
            params["person_key"] = context.person_key
        clause = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        async with context.engine.connect() as connection:
            pack_map = await packs.fetch_pack_map(connection)
            result = await connection.execute(
                text(f"SELECT {BEE_FIELDS} FROM bees{clause} ORDER BY id"), params
            )
            rows = [_bee_row_view(row, pack_map) for row in result.mappings()]
    return {"bees": rows, "rev": None}


async def _bee_get(arguments: BeeGetArguments, context: CallContext) -> dict[str, Any] | None:
    if not context.can_read_household():
        raise ActionError("forbidden", "Sign in to read the hive")
    if context.engine is None:
        return None
    async with context.engine.connect() as connection:
        row = (await connection.execute(text(f"SELECT {BEE_FIELDS} FROM bees WHERE id = :id"),
                                         {"id": arguments.id})).mappings().first()
        if row is None:
            return None
        pack_map = await packs.fetch_pack_map(connection)
    return _bee_row_view(row, pack_map)


async def _bee_history(arguments: BeeHistoryArguments, context: CallContext) -> dict[str, Any]:
    if not context.can_read_household():
        raise ActionError("forbidden", "Sign in to read the hive")
    if context.engine is None:
        return {"id": arguments.id, "revisions": []}
    rows = await revisions.history(context.engine, "bee", arguments.id, limit=arguments.limit)
    await _author_names(context.engine, rows)
    return {"id": arguments.id, "revisions": rows}


async def _load_bee(engine, bee_id: str) -> dict[str, Any] | None:
    async with engine.connect() as connection:
        row = (await connection.execute(text(
            f"SELECT {BEE_FIELDS} FROM bees WHERE id = :id"
        ), {"id": bee_id})).mappings().first()
    return dict(row) if row is not None else None


def _bee_def_from_row(row: Mapping[str, Any], hive_ctx: HiveContext) -> BeeDef:
    data = {field: row.get(field) for field in _BEE_FIELD_NAMES if field in row}
    if data.get("budget") is None:
        data["budget"] = {}
    elif isinstance(data.get("budget"), str):
        try:
            data["budget"] = json.loads(data["budget"])
        except ValueError:
            data["budget"] = {}
    return _validate_model(BeeDef, data, hive_ctx)


def _bee_body(model: BeeDef, rev: int) -> dict[str, Any]:
    body = model.model_dump(mode="json")
    body["rev"] = rev
    return body


def _bee_conflict_payload(bee_id: str, conflict: Conflict) -> dict[str, Any]:
    return {
        "conflict": True,
        "id": bee_id,
        "rev": conflict.rev,
        "updated_by": conflict.updated_by,
    }


async def _ensure_bee_revision(engine, row: Mapping[str, Any], model: BeeDef) -> None:
    """Backfill the initial revision row for a minimal migration bee, if missing."""
    existing = await revisions.get_rev(engine, "bee", str(row["id"]), int(row["rev"]))
    if existing is not None:
        return
    stored_rev = int(row["rev"])
    await revisions.save(
        engine, "bee", str(row["id"]), _bee_body(model, stored_rev),
        stored_rev - 1, Author("system", "migration"), "migration",
        reason="Backfill bee revision from its row", op="seed",
    )


async def _apply_role_defaults(engine, payload: dict[str, Any]) -> None:
    """Fill role template fields a wizard draft left out (mascot, accent, prompt, description)."""
    role_value = payload.get("role")
    role_row = None
    if engine is not None and isinstance(role_value, str) and role_value.strip():
        role_row = await packs.get_role(engine, role_value.strip())
    if role_row is not None:
        if payload.get("name") is None:
            payload["name"] = role_row["name"]
        if payload.get("mascot") is None:
            payload["mascot"] = role_row["mascot"]
        if payload.get("accent") is None:
            payload["accent"] = role_row["accent"]
        if not payload.get("prompt"):
            payload["prompt"] = role_row["default_prompt"]
    if payload.get("description") is None:
        tagline = payload.get("tagline")
        if isinstance(tagline, str) and tagline.strip():
            payload["description"] = tagline.strip()
        else:
            label = role_row["name"] if role_row is not None else payload.get("name")
            payload["description"] = f"{label or 'Household'} agent"


def _preview_bee_grants(
    ctx: CallContext, model: BeeDef, grants: list[str], hive_ctx: HiveContext,
) -> tuple[list[dict[str, str]], list[str]]:
    """Explain rejected grants and non-blocking warnings for a bee preview."""
    known, access_map, _ = _tool_catalog(ctx)
    non_person_granting = ctx.author_kind != "person" and (
        model.tool_pack is not None or bool(model.tool_grants)
    )
    allowed: set[str] | None = None
    if model.owner_person is not None and isinstance(hive_ctx.person_tools, Mapping):
        raw_allowed = hive_ctx.person_tools.get(model.owner_person)
        allowed = {str(pattern) for pattern in (raw_allowed or ())}
    rejected: list[dict[str, str]] = []
    future_included = False
    for grant in grants:
        future = hive_schema.is_reserved_future_grant(grant)
        if future:
            future_included = True
        matched = [] if future else [tool for tool in known if _grant_covers(grant, tool)]
        reason = None
        if not future and not matched:
            reason = "This tool doesn't exist."
        if reason is None and non_person_granting:
            reason = "Only an administrator can grant this."
        if reason is None and allowed is not None and not future and any(
            not any(_grant_covers(pattern, tool) for pattern in allowed) for tool in matched
        ):
            reason = "This agent's owner isn't allowed to use this."
        if reason is not None:
            rejected.append({"grant": grant, "reason": reason})
    warnings: list[str] = []
    if any(
        access_map.get(tool, "read") == "write"
        and any(_grant_covers(grant, tool) for grant in grants)
        for tool in known
    ):
        warnings.append("This agent includes tools that can change things.")
    if future_included:
        warnings.append(
            "Some granted tools are not available yet and will take effect later."
        )
    if not grants:
        warnings.append("This agent has no tools.")
    return rejected, warnings


async def _bee_dry_run_payload(
    engine,
    ctx: CallContext,
    payload: dict[str, Any],
    *,
    settings: Any | None = None,
) -> tuple[BeeDef, dict[str, Any]]:
    """Validate a create draft without writing and build its preview result."""
    await _apply_role_defaults(engine, payload)
    owner_person = payload.get("owner_person")
    hive_ctx = await _validation_context(
        engine, ctx, {str(owner_person) if owner_person is not None else None},
        primary_person=None, settings=settings,
    )
    # Structural validation now; tool existence and owner permission become preview rows.
    relaxed = replace(hive_ctx, known_tools=None, person_tools=None)
    model = _validate_model(BeeDef, payload, relaxed)
    if model.tool_pack is not None and isinstance(hive_ctx.packs, Mapping) and \
            model.tool_pack not in hive_ctx.packs:
        raise ActionError("invalid", f"Unknown tool pack {model.tool_pack!r}")
    pack = (
        hive_ctx.packs.get(model.tool_pack)
        if isinstance(hive_ctx.packs, Mapping) and model.tool_pack else None
    )
    grants = bees.effective_grants(model, pack)
    rejected, warnings = _preview_bee_grants(ctx, model, grants, hive_ctx)
    result = {
        "preview": {"bee": model.model_dump(mode="json")},
        "effective_grants": grants,
        "rejected": rejected,
        "warnings": warnings,
    }
    return model, result


def _bee_draft_payload(draft: Mapping[str, Any]) -> dict[str, Any]:
    """Normalize a try draft (flat create args or nested ``definition``)."""
    payload: dict[str, Any] = {}
    nested = draft.get("definition")
    if nested is not None:
        if not isinstance(nested, Mapping):
            raise ActionError("invalid", "definition must be an object")
        payload.update(dict(nested))
    for key, value in draft.items():
        if key in {"definition", "reason", "dry_run", "rev"}:
            continue
        payload[key] = value
    return payload


async def _bee_create(arguments: BeeCreateArguments, context: CallContext) -> dict[str, Any]:
    engine = context.engine
    ctx = await _effective_context(engine, context)
    if not ctx.can_edit_household():
        raise ActionError("forbidden", "Only an administrator can edit household bees")
    if engine is None:
        raise ActionError("unavailable", "A database is required to create a bee")
    payload = _definition_payload(arguments, _BEE_FIELD_NAMES)
    payload.pop("rev", None)
    if payload.get("kind") == "pet" or payload.get("role") == "pet" or payload.get("mascot") == "pet":
        raise ActionError("invalid", "Use pet.create to create pets.")
    # A pet is created through pet.create only; ordinary bee creates are custom bees.
    payload["kind"] = "custom"
    settings = await _hive_settings(engine)
    if arguments.dry_run:
        _, preview = await _bee_dry_run_payload(
            engine, ctx, payload, settings=settings,
        )
        return preview
    await _check_g6(engine, ctx, action_kind="bee", creating=True)
    reason = await _before_definition_write(engine, ctx, arguments.reason)
    if ctx.author_kind != "person" and (
        payload.get("tool_pack") is not None or payload.get("tool_grants")
    ):
        raise ActionError(
            "forbidden",
            "Only a human administrator may give a bee a tool pack or tool grants",
        )
    await _apply_role_defaults(engine, payload)
    owner_person = payload.get("owner_person")
    hive_ctx = await _validation_context(
        engine, ctx, {str(owner_person) if owner_person is not None else None},
        primary_person=None, settings=settings,
    )
    model = _validate_model(BeeDef, payload, hive_ctx)
    if model.tool_pack is not None and isinstance(hive_ctx.packs, Mapping) and \
            model.tool_pack not in hive_ctx.packs:
        raise ActionError("invalid", f"Unknown tool pack {model.tool_pack!r}")
    existing = await _load_bee(engine, model.id)
    if existing is not None:
        raise ActionError("conflict", f"A bee named {model.id!r} already exists")
    params = model.model_dump(mode="python")
    params.pop("rev", None)
    params.update({
        "skills": list(model.skills),
        "tool_grants": list(model.tool_grants),
        "budget": model.budget.model_dump_json(),
    })
    try:
        async with engine.begin() as connection:
            await connection.execute(text("""
                INSERT INTO bees (id, name, role, kind, mascot, accent, description, skills,
                    prompt, model_role, tool_grants, budget, colony_role, owner_person, enabled,
                    seeded_from, tool_pack, avatar, tagline, rev)
                VALUES (:id, :name, :role, :kind, :mascot, :accent, :description, :skills,
                    :prompt, :model_role, :tool_grants, CAST(:budget AS jsonb), :colony_role,
                    :owner_person, :enabled, :seeded_from, :tool_pack, :avatar, :tagline, 1)
            """), params)
    except SQLAlchemyError as error:
        raise ActionError("conflict", f"Bee {model.id!r} could not be created") from error
    body = _bee_body(model, 1)
    try:
        saved = await revisions.save(
            engine, "bee", model.id, body, 0, ctx.author, ctx.via,
            reason=reason or "Create bee", turn_id=ctx.turn_id, op="create",
        )
    except ValueError as error:
        raise ActionError("invalid", str(error)) from None
    if isinstance(saved, Conflict):
        async with engine.begin() as connection:
            await connection.execute(text("DELETE FROM bees WHERE id = :id"), {"id": model.id})
        raise ActionError("conflict", f"Bee {model.id!r} already has revision {saved.rev}")
    pack = (
        hive_ctx.packs.get(model.tool_pack)
        if isinstance(hive_ctx.packs, Mapping) and model.tool_pack else None
    )
    result = {"id": model.id, "rev": saved.rev, "op": saved.op}
    result.update({
        key: model.model_dump(mode="json")[key] for key in (
            "name", "role", "kind", "mascot", "accent", "description", "skills",
            "prompt", "model_role", "tool_grants", "budget", "colony_role",
            "owner_person", "enabled", "seeded_from", "tool_pack", "avatar", "tagline",
        )
    })
    result["effective_grants"] = bees.effective_grants(model, pack)
    if model.enabled and model.owner_person is None:
        # A household agent takes part in the board from the day it is made.
        from .seeds import seed_custom_board_turns

        try:
            await seed_custom_board_turns(engine)
        except Exception:  # noqa: BLE001 - the agent exists; its board turn is seeded on restart
            LOGGER.warning("Could not give %s a board turn yet", model.id, exc_info=True)
    return result


async def _bee_update(arguments: BeeUpdateArguments, context: CallContext) -> dict[str, Any]:
    engine = context.engine
    ctx = await _effective_context(engine, context)
    if not ctx.can_edit_household():
        raise ActionError("forbidden", "Only an administrator can edit household bees")
    if engine is None:
        raise ActionError("unavailable", "A database is required to update a bee")
    row = await _load_bee(engine, arguments.id)
    if row is None:
        raise ActionError("not_found", f"Bee {arguments.id!r} not found")
    patch_data = _patch_payload(arguments, _BEE_PATCH_FIELD_NAMES)
    if str(row.get("kind") or "") == "pet":
        # G16: a pet's sandbox is fixed. It cannot become another kind/role or leave
        # its fixed grants, pack and budget through a normal bee update.
        # Its budget is editable: the run treats it as a soft limit within the schema caps.
        if any(field in patch_data for field in ("kind", "role", "mascot")):
            raise ActionError("forbidden", hive_pets.PET_ONLY_MESSAGE)
        if any(field in patch_data for field in ("tool_pack", "tool_grants")):
            current_grants = list(row.get("tool_grants") or [])
            current_pack = row.get("tool_pack")
            grants_unchanged = (
                "tool_grants" not in patch_data
                or list(patch_data.get("tool_grants") or []) == current_grants
            )
            pack_unchanged = (
                "tool_pack" not in patch_data
                or patch_data.get("tool_pack") == current_pack
            )
            if not (grants_unchanged and pack_unchanged):
                raise ActionError("forbidden", hive_pets.PET_ONLY_MESSAGE)
    if ctx.author_kind != "person" and any(
        field in patch_data for field in ("tool_pack", "tool_grants")
    ):
        raise ActionError(
            "forbidden",
            "Only a human administrator may change a bee's tool pack or tool grants",
        )
    await _check_g6(engine, ctx, action_kind="bee", target_bee_id=arguments.id)
    reason = await _before_definition_write(engine, ctx, arguments.reason)
    settings = await _hive_settings(engine)
    person_keys: set[str | None] = {row.get("owner_person"), patch_data.get("owner_person")}
    hive_ctx = await _validation_context(
        engine, ctx, person_keys, primary_person=None, settings=settings,
    )
    base = _bee_def_from_row(row, hive_ctx)
    patch_model = _validate_model(BeePatch, patch_data, hive_ctx)
    try:
        merged = apply_bee_patch(base, patch_model, context=hive_ctx)
    except ValidationError as error:
        raise _validation_action_error(error) from None
    if merged.tool_pack is not None and isinstance(hive_ctx.packs, Mapping) and \
            merged.tool_pack not in hive_ctx.packs:
        raise ActionError("invalid", f"Unknown tool pack {merged.tool_pack!r}")
    if int(row["rev"]) == arguments.base_rev:
        await _ensure_bee_revision(engine, row, base)
    body = _bee_body(merged, arguments.base_rev + 1)
    try:
        saved = await revisions.save(
            engine, "bee", arguments.id, body, arguments.base_rev, ctx.author, ctx.via,
            reason=reason or "Update bee", turn_id=ctx.turn_id, op="update",
        )
    except ValueError as error:
        raise ActionError("invalid", str(error)) from None
    if isinstance(saved, Conflict):
        return _bee_conflict_payload(arguments.id, saved)
    async with engine.begin() as connection:
        updated = await connection.scalar(text("""
            UPDATE bees SET name = :name, role = :role, kind = :kind, mascot = :mascot,
                accent = :accent, description = :description, skills = :skills,
                prompt = :prompt, model_role = :model_role, tool_grants = :tool_grants,
                budget = CAST(:budget AS jsonb), colony_role = :colony_role,
                owner_person = :owner_person, enabled = :enabled,
                seeded_from = :seeded_from, tool_pack = :tool_pack, avatar = :avatar,
                tagline = :tagline, rev = :rev, updated_at = now()
            WHERE id = :id AND rev = :base_rev
            RETURNING id
        """), {
            **merged.model_dump(mode="python"),
            "skills": list(merged.skills),
            "tool_grants": list(merged.tool_grants),
            "budget": merged.budget.model_dump_json(),
            "id": arguments.id, "base_rev": arguments.base_rev, "rev": saved.rev,
        })
    if updated is None:
        raise ActionError("conflict", f"Bee {arguments.id!r} changed while it was being saved")
    return {"id": arguments.id, "rev": saved.rev, "op": saved.op}


def _bee_budget_value(value: Any) -> Any:
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return value
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="python")
    return value


async def _bee_revert(arguments: BeeRevertArguments, context: CallContext) -> dict[str, Any]:
    engine = context.engine
    ctx = await _effective_context(engine, context)
    if not ctx.can_edit_household():
        raise ActionError("forbidden", "Only an administrator can edit household bees")
    if engine is None:
        raise ActionError("unavailable", "A database is required to revert a bee")
    row = await _load_bee(engine, arguments.id)
    if row is None:
        raise ActionError("not_found", f"Bee {arguments.id!r} not found")
    await _check_g6(engine, ctx, action_kind="bee", target_bee_id=arguments.id)
    reason = await _before_definition_write(engine, ctx, arguments.reason)
    if arguments.reset_to_template or (
        arguments.to_rev is None and row.get("seeded_from")
    ):
        settings = await _hive_settings(engine)
        hive_ctx_reset = await _validation_context(
            engine, ctx, {row.get("owner_person")}, primary_person=None, settings=settings,
        )
        await _ensure_bee_revision(
            engine, row, _bee_def_from_row(row, hive_ctx_reset),
        )
        template_id = row.get("seeded_from") or arguments.id
        if template_id not in bees.TEMPLATES_BY_ID:
            raise ActionError("invalid", f"Bee {arguments.id!r} has no brand template to reset to")
        template = bees.template_body(template_id)
        if ctx.author_kind != "person" and (
            list(template.get("tool_grants") or []) != list(row.get("tool_grants") or [])
            or template.get("tool_pack") != row.get("tool_pack")
        ):
            raise ActionError(
                "forbidden",
                "Only a human administrator may change a bee's tool pack or tool grants",
            )
        try:
            result = await bees.reset_bee(
                engine, str(template_id), context=ctx,
                reason=reason or f"Reset {arguments.id} to its brand template",
                base_rev=arguments.base_rev,
            )
        except ValueError as error:
            raise ActionError("invalid", str(error)) from None
        if isinstance(result, Conflict):
            return _bee_conflict_payload(arguments.id, result)
        return {
            "id": arguments.id, "rev": result.rev, "op": result.op,
            "reverted_from": 1, "reset_to_template": True,
        }
    if arguments.to_rev is None:
        raise ActionError("invalid", "A bee revert needs to_rev or reset_to_template")
    settings = await _hive_settings(engine)
    hive_ctx = await _validation_context(
        engine, ctx, {row.get("owner_person")}, primary_person=None, settings=settings,
    )
    base = _bee_def_from_row(row, hive_ctx)
    await _ensure_bee_revision(engine, row, base)
    target = await revisions.get_rev(engine, "bee", arguments.id, arguments.to_rev)
    if target is None:
        raise ActionError(
            "invalid", f"Revision {arguments.to_rev} of bee {arguments.id!r} does not exist",
        )
    target_body = _json_body(target.get("body"))
    if str(row.get("kind") or "") == "pet" and (
        any(key in target_body and target_body.get(key) != row.get(key)
            for key in ("kind", "role", "mascot"))
        or ("budget" in target_body
            and target_body.get("budget") != _bee_budget_value(row.get("budget")))
        or ("tool_grants" in target_body
            and list(target_body.get("tool_grants") or []) != list(row.get("tool_grants") or []))
        or ("tool_pack" in target_body and target_body.get("tool_pack") != row.get("tool_pack"))
    ):
        raise ActionError("forbidden", hive_pets.PET_ONLY_MESSAGE)
    if ctx.author_kind != "person" and (
        ("tool_grants" in target_body
         and list(target_body.get("tool_grants") or []) != list(row.get("tool_grants") or []))
        or ("tool_pack" in target_body and target_body.get("tool_pack") != row.get("tool_pack"))
    ):
        raise ActionError(
            "forbidden",
            "Only a human administrator may change a bee's tool pack or tool grants",
        )
    merged_data = base.model_dump(mode="python")
    for key, value in target_body.items():
        if key in BeeDef.model_fields and key not in {"id"}:
            if key == "budget" and isinstance(value, Mapping):
                value = dict(value)
            merged_data[key] = value
    merged = _validate_model(BeeDef, merged_data, hive_ctx)
    current_rev = arguments.base_rev if arguments.base_rev is not None else int(row["rev"])
    try:
        saved = await revisions.revert(
            engine, "bee", arguments.id, arguments.to_rev, ctx.author, ctx.via, reason,
            ctx.turn_id, base_rev=current_rev,
        )
    except ValueError as error:
        raise ActionError("invalid", str(error)) from None
    if isinstance(saved, Conflict):
        return _bee_conflict_payload(arguments.id, saved)
    async with engine.begin() as connection:
        updated = await connection.scalar(text("""
            UPDATE bees SET name = :name, role = :role, kind = :kind, mascot = :mascot,
                accent = :accent, description = :description, skills = :skills,
                prompt = :prompt, model_role = :model_role, tool_grants = :tool_grants,
                budget = CAST(:budget AS jsonb), colony_role = :colony_role,
                owner_person = :owner_person, enabled = :enabled,
                seeded_from = :seeded_from, tool_pack = :tool_pack, avatar = :avatar,
                tagline = :tagline, rev = :rev, updated_at = now()
            WHERE id = :id AND rev = :base_rev
            RETURNING id
        """), {
            **merged.model_dump(mode="python"),
            "skills": list(merged.skills),
            "tool_grants": list(merged.tool_grants),
            "budget": merged.budget.model_dump_json(),
            "id": arguments.id, "base_rev": current_rev, "rev": saved.rev,
        })
    if updated is None:
        raise ActionError("conflict", f"Bee {arguments.id!r} changed while it was being reverted")
    return {
        "id": arguments.id, "rev": saved.rev, "op": saved.op,
        "reverted_from": arguments.to_rev,
    }


async def _bee_try(arguments: BeeTryArguments, context: CallContext) -> dict[str, Any]:
    """Run one test model turn for a saved bee or an unsaved draft."""
    engine = context.engine
    ctx = await _effective_context(engine, context)
    if (arguments.bee is None) == (arguments.draft is None):
        raise ActionError("invalid", "Name a bee or pass a draft, not both")
    message = str(arguments.message).strip()
    if not message:
        raise ActionError("invalid", "A try message may not be empty")
    if engine is None:
        raise ActionError("unavailable", "A database is required to try a bee")
    if arguments.bee is not None:
        row = await _load_bee(engine, arguments.bee)
        if row is None:
            raise ActionError("not_found", f"Bee {arguments.bee!r} not found")
        owner = row.get("owner_person")
        if not (
            ctx.is_admin
            or (ctx.person_key is not None and owner == ctx.person_key)
        ):
            raise ActionError(
                "forbidden", "Only an administrator or the bee's owner can try this bee",
            )
        async with engine.connect() as connection:
            pack_map = await packs.fetch_pack_map(connection)
        pack = pack_map.get(str(row.get("tool_pack"))) if row.get("tool_pack") else None
        grants = bees.effective_grants(row, pack)
        bee_payload = dict(row)
        if isinstance(bee_payload.get("budget"), str):
            try:
                bee_payload["budget"] = json.loads(bee_payload["budget"])
            except ValueError:
                bee_payload["budget"] = {}
        principal_person = owner or ctx.person_key
    else:
        payload = _bee_draft_payload(arguments.draft or {})
        owner = payload.get("owner_person")
        if not (
            ctx.is_admin
            or (ctx.person_key is not None and owner == ctx.person_key)
        ):
            raise ActionError(
                "forbidden", "Only an administrator or the bee's owner can try this bee",
            )
        settings = await _hive_settings(engine)
        model, preview = await _bee_dry_run_payload(
            engine, ctx, payload, settings=settings,
        )
        rejected_grants = {str(item.get("grant")) for item in preview["rejected"]}
        grants = [
            grant for grant in preview["effective_grants"]
            if grant not in rejected_grants
        ]
        bee_payload = dict(preview["preview"]["bee"])
        principal_person = model.owner_person or ctx.person_key
    from . import runner as hive_runner

    raw_state = None
    if context.extra:
        raw_state = context.extra.get("state") or context.extra.get("runner_state")
    state = hive_runner.try_state(raw_state, engine)
    if state is None:
        raise ActionError(
            "unavailable",
            "Trying a bee needs a configured model client, settings and a database",
        )
    from .. import llm

    try:
        outcome = await hive_runner.try_bee_turn(
            state, bee=bee_payload, grants=grants, message=message,
            person_key=principal_person,
        )
    except ValueError as error:
        raise ActionError("invalid", str(error)) from None
    except (llm.ModelError, TimeoutError):
        raise ActionError(
            "unavailable", "The model could not answer this test conversation",
        ) from None
    return {"reply": outcome["reply"], "calls": outcome["calls"]}


async def _bee_reset(arguments: BeeResetArguments, context: CallContext) -> dict[str, Any]:
    """Restore a built-in bee's seeded name, tagline, prompt and pack as a new revision."""
    engine = context.engine
    ctx = await _effective_context(engine, context)
    if not ctx.can_edit_household():
        raise ActionError("forbidden", "Only an administrator can edit household bees")
    if engine is None:
        raise ActionError("unavailable", "A database is required to reset a bee")
    row = await _load_bee(engine, arguments.id)
    if row is None:
        raise ActionError("not_found", f"Bee {arguments.id!r} not found")
    await _check_g6(engine, ctx, action_kind="bee", target_bee_id=arguments.id)
    reason = await _before_definition_write(engine, ctx, arguments.reason)
    seed_entry = next(
        (item for item in seeds.AGENT_SEEDS if item["id"] == arguments.id), None,
    )
    if row.get("kind") != "builtin" or seed_entry is None:
        raise ActionError(
            "invalid", f"Bee {arguments.id!r} is not a built-in agent to reset",
        )
    if ctx.author_kind != "person" and seed_entry.get("pack") != row.get("tool_pack"):
        raise ActionError(
            "forbidden",
            "Only a human administrator may change a bee's tool pack or tool grants",
        )
    settings = await _hive_settings(engine)
    hive_ctx = await _validation_context(
        engine, ctx, {row.get("owner_person")}, primary_person=None, settings=settings,
    )
    base = _bee_def_from_row(row, hive_ctx)
    merged_data = base.model_dump(mode="python")
    merged_data["name"] = seed_entry["name"]
    merged_data["tagline"] = seed_entry.get("tagline")
    merged_data["prompt"] = seed_entry["prompt"]
    merged_data["tool_pack"] = seed_entry.get("pack")
    merged = _validate_model(BeeDef, merged_data, hive_ctx)
    if int(row["rev"]) == arguments.base_rev:
        await _ensure_bee_revision(engine, row, base)
    body = _bee_body(merged, arguments.base_rev + 1)
    try:
        saved = await revisions.save(
            engine, "bee", arguments.id, body, arguments.base_rev, ctx.author, ctx.via,
            reason=reason or f"Reset {arguments.id} to its built-in definition",
            turn_id=ctx.turn_id, op="reset",
        )
    except ValueError as error:
        raise ActionError("invalid", str(error)) from None
    if isinstance(saved, Conflict):
        return _bee_conflict_payload(arguments.id, saved)
    async with engine.begin() as connection:
        updated = await connection.scalar(text("""
            UPDATE bees SET name = :name, role = :role, kind = :kind, mascot = :mascot,
                accent = :accent, description = :description, skills = :skills,
                prompt = :prompt, model_role = :model_role, tool_grants = :tool_grants,
                budget = CAST(:budget AS jsonb), colony_role = :colony_role,
                owner_person = :owner_person, enabled = :enabled,
                seeded_from = :seeded_from, tool_pack = :tool_pack, avatar = :avatar,
                tagline = :tagline, rev = :rev, updated_at = now()
            WHERE id = :id AND rev = :base_rev
            RETURNING id
        """), {
            **merged.model_dump(mode="python"),
            "skills": list(merged.skills),
            "tool_grants": list(merged.tool_grants),
            "budget": merged.budget.model_dump_json(),
            "id": arguments.id, "base_rev": arguments.base_rev, "rev": saved.rev,
        })
    if updated is None:
        raise ActionError(
            "conflict", f"Bee {arguments.id!r} changed while it was being reset",
        )
    return {"id": arguments.id, "rev": saved.rev, "op": saved.op}


# ---------------------------------------------------------------------------
# Prompt verbs (registry read and admin writes with caps).
# ---------------------------------------------------------------------------


async def _prompt_list(arguments: PromptListArguments, context: CallContext) -> dict[str, Any]:
    if not context.can_read_household():
        raise ActionError("forbidden", "Sign in to read the hive")
    rows = await prompts.list_prompts(context.engine)
    return {"prompts": rows, "rev": None}


async def _prompt_get(arguments: PromptGetArguments, context: CallContext) -> dict[str, Any] | None:
    if not context.can_read_household():
        raise ActionError("forbidden", "Sign in to read the hive")
    return await prompts.get_prompt(arguments.key, context.engine)


def _prompt_result(key: str, result: revisions.Saved | revisions.Conflict) -> dict[str, Any]:
    if isinstance(result, revisions.Conflict):
        return {
            "conflict": True,
            "key": key,
            "rev": result.rev,
            "updated_by": result.updated_by,
        }
    return {"key": key, "rev": result.rev, "op": result.op, "body": result.body}


async def _prompt_set(arguments: PromptSetArguments, context: CallContext) -> dict[str, Any]:
    ctx = await _effective_context(context.engine, context)
    if not ctx.can_edit_household():
        raise ActionError("forbidden", "Only an administrator can edit household prompts")
    reason = await _before_definition_write(ctx.engine, ctx, arguments.reason)
    try:
        result = await prompts.set_prompt(
            ctx.engine, arguments.key, arguments.body, arguments.base_rev, ctx,
            reason=reason,
        )
    except prompts.UnknownPromptError as error:
        raise ActionError("unknown_prompt", str(error)) from None
    except PermissionError as error:
        raise ActionError("forbidden", str(error)) from None
    except ValueError as error:
        raise ActionError("invalid", str(error)) from None
    return _prompt_result(arguments.key, result)


async def _prompt_reset(arguments: PromptResetArguments, context: CallContext) -> dict[str, Any]:
    ctx = await _effective_context(context.engine, context)
    if not ctx.can_edit_household():
        raise ActionError("forbidden", "Only an administrator can edit household prompts")
    reason = await _before_definition_write(ctx.engine, ctx, arguments.reason)
    try:
        result = await prompts.reset_prompt(
            ctx.engine, arguments.key, arguments.base_rev, ctx,
            reason=reason,
        )
    except prompts.UnknownPromptError as error:
        raise ActionError("unknown_prompt", str(error)) from None
    except PermissionError as error:
        raise ActionError("forbidden", str(error)) from None
    except ValueError as error:
        raise ActionError("invalid", str(error)) from None
    return _prompt_result(arguments.key, result)


async def _tools_catalog(arguments: ToolsCatalogArguments, context: CallContext) -> dict[str, Any]:
    if not context.can_read_household():
        raise ActionError("forbidden", "Sign in to read the hive")
    tools: list[dict[str, Any]] = []
    registry = context.tool_registry
    if registry is not None:
        # A Registry describes itself; the app keeps its configured tools as a plain list of
        # Tool objects (`app.state.configured_tools`), which the agent API passes as is.
        described = registry.describe() if hasattr(registry, "describe") else [
            {"id": tool.id, "access": tool.access, "description": tool.description,
             "confirmation": tool.confirmation} for tool in registry]
        for item in described:
            tools.append({
                "id": item["id"],
                "access": item["access"],
                "description": item["description"],
                "confirmation": item.get("confirmation", False),
            })
    # The built-in tools are made per turn, so no registry the API holds lists them. Add them
    # by id, or a bee's grant of web_search reads as "not granted" in the console.
    listed = {tool["id"] for tool in tools}
    for tool_id in sorted(VIRTUAL_TOOL_IDS - listed):
        tools.append({
            "id": tool_id,
            "access": "write" if tool_id in VIRTUAL_WRITE_TOOLS or tool_id == "hive.write" else "read",
            "description": "Built-in tool.",
            "confirmation": False,
        })
    return {"tools": tools}


async def _pack_list(arguments: EmptyArguments, context: CallContext) -> dict[str, Any]:
    if not context.can_read_household():
        raise ActionError("forbidden", "Sign in to read the hive")
    if context.engine is None:
        return {"packs": []}
    return {"packs": await packs.list_packs(context.engine)}


async def _pack_get(arguments: PackGetArguments, context: CallContext) -> dict[str, Any] | None:
    if not context.can_read_household():
        raise ActionError("forbidden", "Sign in to read the hive")
    if context.engine is None:
        return None
    return await packs.get_pack(context.engine, arguments.id)


async def _pack_update(arguments: PackUpdateArguments, context: CallContext) -> dict[str, Any]:
    engine = context.engine
    ctx = await _effective_context(engine, context)
    if not ctx.can_edit_household():
        raise ActionError("forbidden", "Only an administrator can edit tool packs")
    if engine is None:
        raise ActionError("unavailable", "A database is required to update a tool pack")
    await _check_g6(engine, ctx, action_kind="pack")
    reason = await _before_definition_write(engine, ctx, arguments.reason)
    try:
        saved = await packs.update_pack(
            engine, arguments.id, arguments.patch, arguments.base_rev, ctx, reason,
        )
    except packs.PackNotFound as error:
        raise ActionError("not_found", str(error)) from None
    except packs.PackConflict as error:
        raise ActionError("conflict", str(error)) from None
    except ValidationError as error:
        raise _validation_action_error(error) from None
    except ValueError as error:
        raise ActionError("invalid", str(error)) from None
    if isinstance(saved, Conflict):
        return {
            "conflict": True,
            "id": arguments.id,
            "rev": saved.rev,
            "updated_by": saved.updated_by,
        }
    return {"id": arguments.id, "rev": saved.rev}


# ---------------------------------------------------------------------------
# Teams (W2-43): household definitions, member views, runs and the chat start verb.
# ---------------------------------------------------------------------------


def _team_visible(row: Mapping[str, Any], ctx: CallContext) -> bool:
    if ctx.is_admin:
        return True
    owner = row.get("owner_person")
    if owner is None:
        return True
    return ctx.person_key is not None and owner == ctx.person_key


def _team_read_context(context: CallContext) -> None:
    if not context.can_read_household():
        raise ActionError("forbidden", "Sign in to read teams")


async def _team_management_access(
    engine, context: CallContext,
) -> CallContext:
    ctx = await _effective_context(engine, context)
    if ctx.author_kind != "person":
        raise ActionError("forbidden", "Only a person administrator can manage teams")
    if not ctx.can_edit_household():
        raise ActionError("forbidden", "Only an administrator can manage teams")
    if engine is None:
        raise ActionError("unavailable", "A database is required to manage teams")
    return ctx


def _team_run_id(arguments: Any) -> int:
    provided = [
        value for value in (
            getattr(arguments, "id", None), getattr(arguments, "team_run_id", None),
        ) if value is not None
    ]
    if not provided:
        raise ActionError("invalid", "Name the team run by id or team_run_id")
    if len(set(provided)) > 1:
        raise ActionError("invalid", "Name the team run once, by id or team_run_id")
    return int(provided[0])


def _team_run_visible(row: Mapping[str, Any], ctx: CallContext, person_key: str | None) -> bool:
    if ctx.is_admin:
        return True
    key = ctx.person_key or person_key
    return key is not None and row.get("person_key") == key


def _team_run_view(row: Mapping[str, Any]) -> dict[str, Any]:
    value = dict(row)
    if isinstance(value.get("stats"), str):
        try:
            value["stats"] = json.loads(value["stats"])
        except ValueError:
            value["stats"] = {}
    if value.get("stats") is None:
        value["stats"] = {}
    return value


async def _team_list(arguments: EmptyArguments, context: CallContext) -> dict[str, Any]:
    _team_read_context(context)
    engine = context.engine
    if engine is None:
        return {"teams": []}
    ctx = await _effective_context(engine, context)
    if ctx.is_admin:
        rows = await hive_teams.list_teams(engine)
    elif ctx.person_key is not None:
        rows = await hive_teams.list_teams(engine, person_key=ctx.person_key)
    else:
        rows = [
            row for row in await hive_teams.list_teams(engine)
            if row.get("owner_person") is None
        ]
    bee_rows = await hive_teams.resolve_bee_rows(engine, rows)
    return {"teams": [hive_teams.team_view(row, bee_rows) for row in rows]}


async def _team_get(arguments: TeamGetArguments, context: CallContext) -> dict[str, Any] | None:
    _team_read_context(context)
    engine = context.engine
    if engine is None:
        return None
    ctx = await _effective_context(engine, context)
    row = await hive_teams.get_team(engine, arguments.id)
    if row is None or not _team_visible(row, ctx):
        return None
    bee_rows = await hive_teams.resolve_bee_rows(engine, [row])
    return hive_teams.team_view(row, bee_rows)


async def _team_create(arguments: TeamCreateArguments, context: CallContext) -> dict[str, Any]:
    engine = context.engine
    ctx = await _team_management_access(engine, context)
    payload = _definition_payload(arguments, _TEAM_FIELD_NAMES)
    payload.pop("rev", None)
    payload.pop("seeded_from", None)
    await _check_g6(engine, ctx, action_kind="team", creating=True)
    reason = await _before_definition_write(engine, ctx, arguments.reason)
    try:
        created_row, saved = await hive_teams.create_team(
            engine, payload, author=ctx.author, via=ctx.via,
            reason=reason or "Create team", turn_id=ctx.turn_id,
        )
    except hive_teams.TeamConflict as error:
        raise ActionError("conflict", str(error)) from None
    except ValidationError as error:
        raise _validation_action_error(error) from None
    except ValueError as error:
        raise ActionError("invalid", str(error)) from None
    return {"id": created_row["id"], "rev": saved.rev}


async def _team_update(arguments: TeamUpdateArguments, context: CallContext) -> dict[str, Any]:
    engine = context.engine
    ctx = await _team_management_access(engine, context)
    row = await hive_teams.get_team(engine, arguments.id)
    if row is None:
        raise ActionError("not_found", f"Team {arguments.id!r} not found")
    await _check_g6(engine, ctx, action_kind="team")
    reason = await _before_definition_write(engine, ctx, arguments.reason)
    try:
        _updated, saved = await hive_teams.update_team(
            engine, arguments.id, arguments.patch, base_rev=arguments.base_rev,
            author=ctx.author, via=ctx.via, reason=reason or "Update team",
            turn_id=ctx.turn_id,
        )
    except hive_teams.TeamNotFound as error:
        raise ActionError("not_found", str(error)) from None
    except ValidationError as error:
        raise _validation_action_error(error) from None
    except ValueError as error:
        raise ActionError("invalid", str(error)) from None
    if isinstance(saved, Conflict):
        return hive_teams.conflict_payload(arguments.id, saved)
    return {"id": arguments.id, "rev": saved.rev}


async def _team_delete(arguments: TeamDeleteArguments, context: CallContext) -> dict[str, Any]:
    engine = context.engine
    ctx = await _team_management_access(engine, context)
    row = await hive_teams.get_team(engine, arguments.id)
    if row is None:
        raise ActionError("not_found", f"Team {arguments.id!r} not found")
    await _check_g6(engine, ctx, action_kind="team")
    reason = await _before_definition_write(engine, ctx, arguments.reason)
    try:
        _row, saved = await hive_teams.delete_team(
            engine, arguments.id, author=ctx.author, via=ctx.via,
            reason=reason or "Delete team", base_rev=arguments.base_rev,
            turn_id=ctx.turn_id,
        )
    except hive_teams.TeamNotFound as error:
        raise ActionError("not_found", str(error)) from None
    except ValueError as error:
        raise ActionError("invalid", str(error)) from None
    if isinstance(saved, Conflict):
        return hive_teams.conflict_payload(arguments.id, saved)
    return {"ok": True}


async def _team_revert(arguments: TeamRevertArguments, context: CallContext) -> dict[str, Any]:
    engine = context.engine
    ctx = await _team_management_access(engine, context)
    row = await hive_teams.get_team(engine, arguments.id)
    if row is None:
        raise ActionError("not_found", f"Team {arguments.id!r} not found")
    await _check_g6(engine, ctx, action_kind="team")
    reason = await _before_definition_write(engine, ctx, arguments.reason)
    try:
        _updated, saved = await hive_teams.revert_team(
            engine, arguments.id, arguments.to_rev, author=ctx.author, via=ctx.via,
            reason=reason or f"Revert team to revision {arguments.to_rev}",
            base_rev=arguments.base_rev, turn_id=ctx.turn_id,
        )
    except hive_teams.TeamNotFound as error:
        raise ActionError("not_found", str(error)) from None
    except ValidationError as error:
        raise _validation_action_error(error) from None
    except ValueError as error:
        raise ActionError("invalid", str(error)) from None
    if isinstance(saved, Conflict):
        return hive_teams.conflict_payload(arguments.id, saved)
    return {"id": arguments.id, "rev": saved.rev}


def _team_thread_topic(name: str, question: str) -> str:
    raw = " ".join(f"Team: {name}: {question}".split())
    if len(raw) <= hive_board.MAX_TOPIC_CHARS:
        return raw
    return raw[: hive_board.MAX_TOPIC_CHARS - 1].rstrip() + "…"


def _team_task_done(task: asyncio.Task, tasks: set) -> None:
    tasks.discard(task)
    if task.cancelled():
        return
    error = task.exception()
    if error is not None:
        LOGGER.warning("A team run background task failed", exc_info=error)


async def _team_start(arguments: TeamStartArguments, context: CallContext) -> dict[str, Any]:
    _require_reason(context, arguments.reason)
    engine = context.engine
    if engine is None:
        raise ActionError("unavailable", "A database is required to start a team")
    ctx = await _effective_context(engine, context)
    if not ctx.person_key:
        raise ActionError("forbidden", "A linked person is required to start a team")
    team = await hive_teams.get_team(engine, arguments.team_id)
    if team is None or not _team_visible(team, ctx):
        raise ActionError("not_found", f"Team {arguments.team_id!r} not found")
    try:
        run = await hive_teams.create_team_run(
            engine, arguments.team_id, ctx.person_key, arguments.question,
        )
    except hive_teams.TeamNotFound as error:
        raise ActionError("not_found", str(error)) from None
    except ValueError as error:
        raise ActionError("invalid", str(error)) from None
    run_id = int(run["id"])
    try:
        async with engine.begin() as connection:
            thread_id = await hive_board.create_thread(
                connection,
                topic=_team_thread_topic(str(team.get("name") or arguments.team_id),
                                         str(run.get("question") or arguments.question)),
                visibility="person",
                person_key=run["person_key"],
                author_kind="team",
                author_ref=arguments.team_id,
            )
        await hive_teams.update_team_run(engine, run_id, {"thread_id": int(thread_id)})
    except SQLAlchemyError as error:
        await hive_teams.update_team_run(engine, run_id, {
            "status": "failed", "finished_at": datetime.now(timezone.utc),
        })
        raise ActionError("unavailable", "The team thread could not be created") from error
    raw_state = None
    if context.extra:
        raw_state = context.extra.get("state") or context.extra.get("runner_state")
    inline = bool(context.extra and context.extra.get("run_team_inline"))
    from . import runner as hive_runner
    from . import team_runner as hive_team_runner

    run_state = hive_runner.try_state(raw_state, engine) if raw_state is not None else None
    if inline:
        target = run_state if run_state is not None else (
            raw_state if raw_state is not None else SimpleNamespace(db=engine)
        )
        await hive_team_runner.run_team(target, run_id)
    elif run_state is not None and raw_state is not None:
        tasks = getattr(raw_state, "team_tasks", None)
        if tasks is None:
            tasks = set()
            try:
                setattr(raw_state, "team_tasks", tasks)
            except Exception:  # noqa: BLE001 - an immutable state simply stays queued
                tasks = None
        if tasks is not None:
            task = asyncio.create_task(hive_team_runner.run_team(run_state, run_id))
            tasks.add(task)
            task.add_done_callback(lambda finished, bucket=tasks: _team_task_done(finished, bucket))
    return {"team_run_id": run_id, "thread_id": int(thread_id)}


async def _team_run_get(arguments: TeamRunGetArguments, context: CallContext) -> dict[str, Any]:
    engine = context.engine
    if engine is None:
        raise ActionError("unavailable", "A database is required to read team runs")
    if not context.can_read_household():
        raise ActionError("forbidden", "Sign in to read team runs")
    ctx = await _effective_context(engine, context)
    run_id = _team_run_id(arguments)
    run = await hive_teams.get_team_run(engine, run_id)
    if run is None:
        raise ActionError("not_found", f"Team run {run_id} not found")
    if not _team_run_visible(run, ctx, context.person_key):
        raise ActionError("forbidden", "You cannot read this team run")
    return {"run": _team_run_view(run), "thread_id": run.get("thread_id")}


async def _team_cancel(arguments: TeamCancelArguments, context: CallContext) -> dict[str, Any]:
    _require_reason(context, arguments.reason)
    engine = context.engine
    if engine is None:
        raise ActionError("unavailable", "A database is required to cancel a team run")
    ctx = await _effective_context(engine, context)
    run_id = _team_run_id(arguments)
    run = await hive_teams.get_team_run(engine, run_id)
    if run is None:
        raise ActionError("not_found", f"Team run {run_id} not found")
    if not _team_run_visible(run, ctx, context.person_key):
        raise ActionError("forbidden", "You cannot cancel this team run")
    status = str(run.get("status") or "")
    if status in {"queued", "running"}:
        updated = await hive_teams.update_team_run(engine, run_id, {
            "status": "cancelled", "finished_at": datetime.now(timezone.utc),
        })
        status = str(updated["status"])
    return {"status": status}


async def _role_list(arguments: RoleListArguments, context: CallContext) -> dict[str, Any]:
    if not context.can_read_household():
        raise ActionError("forbidden", "Sign in to read the hive")
    if context.engine is None:
        return {"roles": []}
    async with context.engine.connect() as connection:
        rows = (await connection.execute(text("""
            SELECT id, name, mascot, accent FROM bee_roles ORDER BY id
        """))).mappings().all()
    return {"roles": [dict(row) for row in rows]}


async def _probe_test(arguments: ProbeTestArguments, context: CallContext) -> dict[str, Any]:
    """Fetch one observation from a probe spec without storing anything."""
    raw = arguments.probe
    state = None
    if context.extra:
        state = context.extra.get("state") or context.extra.get("runner_state")
    if state is None:
        raise ActionError(
            "unavailable",
            "Testing a probe needs a configured server runtime with an HTTP client and settings",
        )
    engine = context.engine or getattr(state, "db", None)
    settings = await _hive_settings(engine)
    hive_ctx = await _validation_context(
        engine, context, {context.person_key}, primary_person=context.person_key,
        settings=settings,
    )
    try:
        spec = hive_schema.ProbeSpec.model_validate(raw, context=hive_ctx)
    except ValidationError as error:
        raise _validation_action_error(error) from None
    kind = PROBE_KINDS.get(spec.kind)
    if kind is None:
        raise ActionError("invalid", f"Unknown probe kind {spec.kind!r}")
    host = _probe_host(raw, SimpleNamespace(person_key=context.person_key))
    try:
        probe_rate_check(kind.rate, spec.kind, host)
    except ProbeDeferred as error:
        raise ActionError("unavailable", error.reason) from None
    now = datetime.now(timezone.utc)
    probe_ctx = ProbeContext(
        state=state,
        automation=None,
        person_key=context.person_key,
        engine=getattr(state, "db", None) or engine,
        settings=getattr(state, "settings", None),
        secret_box=getattr(state, "secret_box", None),
        now=now,
    )
    try:
        observation = await _probe_fetch(kind, spec, state, probe_ctx)
        if not isinstance(observation, Observation) or not isinstance(observation.value, dict):
            raise ValueError("probe fetch did not return an Observation with a dict value")
    except ProbeDeferred as error:
        raise ActionError("unavailable", error.reason) from None
    except Exception as error:  # noqa: BLE001 - report a probe fetch failure to the editor
        message = " ".join(str(error).split())[:300]
        for pattern in hive_schema.SECRET_PATTERNS:
            message = pattern.sub("[redacted]", message)
        raise ActionError(
            "unavailable",
            f"Probe {spec.kind!r} failed: {type(error).__name__}: {message}",
        ) from None
    display = " ".join(str(observation.display or "").split())[:500]
    return {"display": display, "value": observation.value}


async def _probe_kinds(arguments: ProbeKindsArguments, context: CallContext) -> dict[str, Any]:
    """Every registered probe kind with its form fields and rate limit."""
    return {"kinds": describe_kinds()}


# --- Mail triage (05 §5.3) ------------------------------------------------------------------
# Read summaries plus two write verbs that go through the same service guardrails as the
# console. No action here changes a profile, marks a message read or unread, or applies a
# decision: correct always passes mark_unread=False and rerun never applies (06 §6.2, §6.5).


def _mailtriage_person(context: CallContext) -> str:
    """The person whose mail triage the caller may touch: always their own.

    Mail is private to its owner, so the admin role does not widen this; a caller with no
    linked person is refused rather than shown everything.
    """
    if not context.person_key:
        raise ActionError("forbidden", "No person is linked to this caller")
    return context.person_key


def _mailtriage_state(context: CallContext, engine: Any) -> Any:
    """The app state the mail-triage service works against.

    MCP and chat carry it in ``context.extra['state']``; a bare call gets a namespace with
    just the database, which is all a correction needs when it never marks mail unread.
    """
    extra = context.extra or {}
    state = extra.get("state") or extra.get("runner_state")
    return state if state is not None else SimpleNamespace(db=engine)


async def _mailtriage_item_person(engine: Any, item_id: int) -> str | None:
    """The person who owns the item's profile, or None when no such item exists."""
    async with engine.connect() as connection:
        return await connection.scalar(text("""
            SELECT p.person_key FROM mail_triage_items i
            JOIN mail_triage_profiles p ON p.id = i.profile_id
            WHERE i.id = :id
        """), {"id": item_id})


def _mailtriage_visible(context: CallContext, owner: str | None) -> None:
    """Refuse a caller with no person; answer a foreign or missing item as not_found (admins too).

    The not_found answer for another person's item keeps ids from being probed (05 §5.1).
    """
    own = _mailtriage_person(context)
    if owner is None or owner != own:
        raise ActionError("not_found", "That item does not exist")


async def _mailtriage_overview(
    arguments: MailtriageOverviewArguments, context: CallContext,
) -> dict[str, Any]:
    """The console overview's shape for the caller's person (05 §5.3), via `store.overview`."""
    engine = context.engine
    if engine is None:
        raise ActionError("unavailable", "A database is required to read mail triage")
    from .. import locale_settings
    from ..mailtriage import store as mail_triage_store

    profiles = await mail_triage_store.list_profiles(engine, _mailtriage_person(context))
    state = (context.extra or {}).get("state")
    zone = getattr(state, "locale", None)
    if zone is None:
        zone = await locale_settings.cached(engine)
    zone_name = getattr(zone, "timezone", None) or locale_settings.LocaleSettings().timezone
    overview = await mail_triage_store.overview(
        engine, [profile.id for profile in profiles], arguments.range, zone_name)
    return overview.model_dump(mode="json")


async def _mailtriage_items(
    arguments: MailtriageItemsArguments, context: CallContext,
) -> dict[str, Any]:
    """Item summaries for the caller's person, newest first; never any body excerpt."""
    engine = context.engine
    if engine is None:
        raise ActionError("unavailable", "A database is required to read mail triage")
    from ..mailtriage import store as mail_triage_store

    filters = {
        "person": _mailtriage_person(context),
        "decision": arguments.decision,
        "q": arguments.q,
    }
    items, _ = await mail_triage_store.list_items(
        engine, {key: value for key, value in filters.items() if value is not None},
        limit=arguments.limit)
    return {"items": [item.model_dump(mode="json") for item in items]}


async def _mailtriage_correct(
    arguments: MailtriageCorrectArguments, context: CallContext,
) -> dict[str, Any]:
    """Record the caller's verdict on one of their items; the message is never re-marked."""
    engine = context.engine
    if engine is None:
        raise ActionError("unavailable", "A database is required to correct an item")
    from ..mailtriage import service as mail_triage_service

    _require_reason(context, arguments.reason)
    _mailtriage_visible(context, await _mailtriage_item_person(engine, arguments.item_id))
    try:
        # 05 §5.3: mark_unread is always False here — the -FLAGS \Seen write stays UI-only.
        await mail_triage_service.correct(
            _mailtriage_state(context, engine), arguments.item_id, arguments.verdict,
            arguments.note, mark_unread=False)
    except mail_triage_service.NotFound as error:
        raise ActionError("not_found", error.message) from None
    except mail_triage_service.GuardError as error:
        raise ActionError("conflict", error.message) from None
    except mail_triage_service.Unavailable as error:
        raise ActionError("unavailable", error.message) from None
    return {"corrected": True, "item_id": arguments.item_id, "verdict": arguments.verdict}


async def _mailtriage_rerun(
    arguments: MailtriageRerunArguments, context: CallContext,
) -> dict[str, Any]:
    """Re-classify one of the caller's items into a new, unapplied decision; it never acts."""
    engine = context.engine
    if engine is None:
        raise ActionError("unavailable", "A database is required to re-run an item")
    from ..mailtriage import service as mail_triage_service

    _require_reason(context, arguments.reason)
    _mailtriage_visible(context, await _mailtriage_item_person(engine, arguments.item_id))
    try:
        decision = await mail_triage_service.rerun(
            _mailtriage_state(context, engine), arguments.item_id)
    except mail_triage_service.NotFound as error:
        raise ActionError("not_found", error.message) from None
    except mail_triage_service.GuardError as error:
        raise ActionError("conflict", error.message) from None
    except mail_triage_service.Unavailable as error:
        raise ActionError("unavailable", error.message) from None
    return decision.model_dump(mode="json")


def _health_person(arguments: HealthPersonArguments, context: CallContext) -> str:
    target = arguments.person or context.person_key
    if not target:
        raise ActionError("forbidden", "No person is linked to this caller")
    if not context.is_admin and target != context.person_key:
        raise ActionError("forbidden", "You can only access your own health data")
    return target

def _health_owner(arguments: HealthPersonArguments, context: CallContext) -> str:
    target = _health_person(arguments, context)
    if not context.can_edit_person(target):
        raise ActionError("forbidden", "You can only change your own health data")
    return target

def _health_engine(context: CallContext) -> Any:
    if context.engine is None:
        raise ActionError("unavailable", "A database is required for health actions")
    return context.engine

def _health_state(context: CallContext) -> Any:
    extra = context.extra or {}
    state = extra.get("state") or extra.get("runner_state")
    return state if state is not None else SimpleNamespace(db=context.engine)

def _health_hub_error(error: BaseException) -> ActionError:
    kind = getattr(error, "kind", "unavailable")
    code = {"not_found": "not_found", "invalid": "invalid", "conflict": "conflict",
            "forbidden": "forbidden", "forbidden_person": "forbidden",
            "missing_scope": "forbidden"}.get(str(kind), "unavailable")
    return ActionError(code, str(error)[:500])

async def _health_hub(context: CallContext, person: str, call: Any) -> dict[str, Any]:
    from ..health.accounts import account_for
    from ..health.client import HealthHubClient, HealthHubError, compact
    engine, state = _health_engine(context), _health_state(context)
    try:
        account = await account_for(engine, getattr(state, "secret_box", None), person, "healthhub")
    except Exception as error:
        raise ActionError("unavailable", str(error)[:300]) from None
    if account is None:
        raise ActionError("unavailable", "HealthHub is not connected for this person")
    transport = (getattr(state, "health_transport", None)
                 or getattr(state, "account_transport", None))
    try:
        async with HealthHubClient(account.url, account.secret, transport=transport) as client:
            payload = await call(client)
    except HealthHubError as error:
        raise _health_hub_error(error) from None
    except ValueError as error:
        raise ActionError("invalid", str(error)[:300]) from None
    return compact(payload, max_chars=12_000)

async def _health_overview(arguments: HealthOverviewArguments, context: CallContext) -> dict[str, Any]:
    person, engine = _health_person(arguments, context), _health_engine(context)
    from ..health import store
    profile = await store.get_profile(engine, person)
    routines = await store.list_routines(engine, person) if profile is not None else []
    facts = await store.list_facts(engine, person, viewer_key=person, confirmed_only=True)
    goals = await store.list_goals(engine, person, viewer_key=person)
    documents = await store.list_documents(engine, person, viewer_key=person)
    async with engine.connect() as connection:
        kinds = {str(row[0]) for row in await connection.execute(text("""
            SELECT DISTINCT kind FROM person_accounts
            WHERE person_key = :person AND enabled AND kind IN ('healthhub', 'lifehub_mcp')
        """), {"person": person})}
    return {
        "person": person, "profile": profile is not None,
        "enabled": bool(profile.enabled) if profile is not None else False,
        "connections": {"healthhub": "healthhub" in kinds, "lifehub_mcp": "lifehub_mcp" in kinds},
        "routines": [{"routine": row.routine, "enabled": row.enabled,
                      "last_status": row.last_status, "last_error": row.last_error,
                      "failures": row.failures, "last_run_at": row.last_run_at}
                     for row in routines],
        "counts": {"facts": len(facts), "goals": len(goals), "documents": len(documents)},
    }

async def _health_routines_list(arguments: HealthRoutinesListArguments, context: CallContext) -> dict[str, Any]:
    person, engine = _health_person(arguments, context), _health_engine(context)
    from ..health import store
    rows = await store.list_routines(engine, person)
    return {"person": person, "routines": [row.model_dump(mode="json") for row in rows]}

async def _health_facts_list(arguments: HealthFactsListArguments, context: CallContext) -> dict[str, Any]:
    person, engine = _health_person(arguments, context), _health_engine(context)
    from ..health import store
    rows = await store.list_facts(engine, person, viewer_key=person, confirmed_only=True)
    return {"person": person, "facts": [row.model_dump(mode="json") for row in rows]}

async def _health_knowledge_search(arguments: HealthKnowledgeSearchArguments, context: CallContext) -> dict[str, Any]:
    person, engine = _health_person(arguments, context), _health_engine(context)
    query = (arguments.query or arguments.q or "").strip()
    if not query:
        raise ActionError("invalid", "A search query is required")
    from ..health import knowledge, store
    matches = await store.search_chunks(
        engine, person, viewer_key=person, query=query, k=arguments.limit)
    results = [{"document_id": match.document_id, "title": match.title,
                "ord": match.ord, "snippet": knowledge.snippet(match.text),
                "score": round(match.score, 4)}
               for match in matches]
    return {"person": person, "query": query, "results": results}

async def _health_day(arguments: HealthDayArguments, context: CallContext) -> dict[str, Any]:
    person, engine = _health_person(arguments, context), _health_engine(context)
    day = (arguments.day or arguments.date or "").strip()
    if not day:
        async with engine.connect() as connection:
            zone = await connection.scalar(
                text("SELECT timezone FROM people WHERE key = :person"), {"person": person})
        try:
            day = datetime.now(ZoneInfo(str(zone or "UTC"))).date().isoformat()
        except Exception:
            day = datetime.now(timezone.utc).date().isoformat()
    try:
        if len(day) != 10:
            raise ValueError
        date.fromisoformat(day)
    except ValueError:
        raise ActionError("invalid", "The day must be YYYY-MM-DD") from None
    return await _health_hub(context, person, lambda client: client.get_day_log(day))

async def _health_trend(arguments: HealthTrendArguments, context: CallContext) -> dict[str, Any]:
    person = _health_person(arguments, context)
    return await _health_hub(context, person, lambda client: client.get_weight_trend(days=arguments.days))

async def _health_board(arguments: HealthBoardArguments, context: CallContext) -> dict[str, Any]:
    person = _health_person(arguments, context)
    date_from = arguments.date_from
    if date_from is not None:
        try:
            if len(date_from) != 10:
                raise ValueError
            date.fromisoformat(date_from)
        except ValueError:
            raise ActionError("invalid", "date_from must be YYYY-MM-DD") from None
    return await _health_hub(
        context, person, lambda client: client.week_board(date_from=date_from, days=arguments.days))

async def _health_routine_run(arguments: HealthRoutineRunArguments, context: CallContext) -> dict[str, Any]:
    _require_reason(context, arguments.reason)
    person, engine = _health_owner(arguments, context), _health_engine(context)
    from ..health import routines
    state = _health_state(context)
    extra = {"trigger": "hive"}
    if arguments.date:
        extra["date"] = arguments.date
    try:
        return await routines.run_now(person, arguments.routine, extra, state=state,
                                      dry_run=arguments.dry_run)
    except routines.RoutineUnavailable as error:
        raise ActionError("unavailable", str(error)[:300]) from None
    except ValueError as error:
        raise ActionError("invalid", str(error)[:300]) from None

async def _health_routine_set(arguments: HealthRoutineSetArguments, context: CallContext) -> dict[str, Any]:
    _require_reason(context, arguments.reason)
    person, engine = _health_owner(arguments, context), _health_engine(context)
    from ..health import models as health_models, store
    rows = await store.list_routines(engine, person)
    current = next((row for row in rows if row.routine == arguments.routine), None)
    if current is None:
        raise ActionError("not_found", "Routine not found")
    given = {field: getattr(arguments, field)
             for field in ("enabled", "at_time", "weekday", "config", "delivery")
             if getattr(arguments, field) is not None}
    if not given:
        raise ActionError("invalid", "Change at least one routine field")
    if "at_time" in given:
        try:
            given["at_time"] = time.fromisoformat(str(given["at_time"]))
        except ValueError:
            raise ActionError("invalid", "at_time must be HH:MM") from None
    try:
        update = health_models.RoutineUpdate(version=arguments.version or current.version, **given)
    except ValidationError as error:
        raise ActionError("invalid", str(error)[:300]) from None
    try:
        updated = await store.update_routine(engine, person, arguments.routine, update)
    except store.VersionConflict as error:
        raise ActionError("conflict", str(error)) from None
    except ValueError as error:
        raise ActionError("invalid", str(error)) from None
    if updated is None:
        raise ActionError("not_found", "Routine not found")
    return updated.model_dump(mode="json")

async def _health_fact_add(arguments: HealthFactAddArguments, context: CallContext) -> dict[str, Any]:
    _require_reason(context, arguments.reason)
    person, engine = _health_owner(arguments, context), _health_engine(context)
    import math
    from ..health import models as health_models, store
    if arguments.value_num is not None and not math.isfinite(arguments.value_num):
        raise ActionError("invalid", "Fact values must be finite numbers")
    try:
        hive_schema.reject_secrets(
            {"title": arguments.title, "detail": arguments.detail, "unit": arguments.unit},
            label="fact")
    except ValueError as error:
        raise ActionError("invalid", str(error)) from None
    data = arguments.model_dump(mode="json", exclude={"person", "reason"})
    try:
        fact = health_models.FactCreate.model_validate(data)
    except ValidationError as error:
        raise ActionError("invalid", str(error)[:300]) from None
    if fact.observed_on and fact.valid_until and fact.valid_until < fact.observed_on:
        raise ActionError("invalid", "valid_until must be on or after observed_on")
    source = "hale" if context.author_kind == "bee" else "user"
    try:
        row = await store.create_fact(engine, person, fact, source=source)
    except ValueError as error:
        raise ActionError("invalid", str(error)) from None
    return row.model_dump(mode="json")

async def _health_plan_week(arguments: HealthPlanWeekArguments, context: CallContext) -> dict[str, Any]:
    _require_reason(context, arguments.reason)
    person = _health_owner(arguments, context)
    return await _health_hub(context, person, lambda client: client.plan_week(arguments.slots))

def _action(
    name: str, access: Access, args_model: type[ActionArguments], description: str,
    handler: Handler, *, household_only: bool = False,
) -> Action:
    return Action(name, access, args_model, description, handler, household_only=household_only)


ACTIONS: dict[str, Action] = {
    action.name: action
    for action in (
        _action("hive.overview", "read", EmptyArguments,
                "Bees with live state, counts and attention items.", _overview),
        _action("hive.automation.list", "read", AutomationListArguments,
                "List automations, filtered by owner, bee, status or text. For a sweep, pass "
                "changed_since_hours and compact=true to get one short line per automation.",
                _automation_list),
        _action("hive.automation.get", "read", AutomationGetArguments,
                "Read one automation definition with its revision and last five runs.", _automation_get),
        _action("hive.automation.history", "read", AutomationHistoryArguments,
                "Revision history for one automation, with author, reason and a diff.",
                _automation_history),
        _action("hive.automation.create", "write", AutomationCreateArguments,
                "Create an automation after dry-run validation; returns id and rev.",
                _automation_create),
        _action("hive.automation.update", "write", AutomationUpdateArguments,
                "Update an automation with base_rev and a partial patch.",
                _automation_update),
        _action("hive.automation.dry_run", "write", AutomationDryRunArguments,
                "Validate a patch, render the prompt and tools, and show the next trigger times.",
                _automation_dry_run),
        _action("hive.automation.run_now", "write", AutomationRunNowArguments,
                "Queue an immediate normal run of an automation.", _automation_run_now),
        _action("hive.automation.pause", "write", AutomationPauseArguments,
                "Pause an automation.", _automation_pause),
        _action("hive.automation.resume", "write", AutomationResumeArguments,
                "Resume a paused automation.", _automation_resume),
        _action("hive.automation.revert", "write", AutomationRevertArguments,
                "Restore an automation to a previous revision as a new revision.",
                _automation_revert),
        _action("hive.automation.delete", "write", AutomationDeleteArguments,
                "Soft-delete an automation (status done, revertable).", _automation_delete),
        _action("hive.run.get", "read", RunGetArguments,
                "Read one run with its redacted step trace.", _run_get),
        _action("hive.digest.list", "read", DigestListArguments,
                "List your pending agent digest items, oldest first.", _digest_list,
                household_only=True),
        _action("board.forums", "read", BoardForumsArguments,
                "List the board's forums by category, with thread and post counts and the "
                "latest post in each.", _board_forums),
        _action("board.list", "read", BoardListArguments,
                "List board threads you can see, pinned first then newest activity. "
                "Pass forum (a slug from board.forums) to list one forum.", _board_list),
        _action("board.read", "read", BoardReadArguments,
                "Read one board thread with its visible posts and reactions. Agents get the newest "
                "posts first.", _board_read),
        _action("board.post", "write", BoardPostArguments,
                "Start a board thread (topic, and forum: a slug from board.forums) or post "
                "in an existing thread (thread_id).", _board_post),
        _action("board.reply", "write", BoardReplyArguments,
                "Reply to a board post.", _board_reply),
        _action("board.react", "write", BoardReactArguments,
                "Add an emoji reaction to a board post.", _board_react),
        _action("board.hide", "write", BoardHideArguments,
                "Hide a board post (administrator only).", _board_hide),
        _action("board.moderate", "write", BoardModerateArguments,
                "Pin, lock or move a board thread (administrator only).", _board_moderate),
        _action("board.delete", "write", BoardDeleteArguments,
                "Delete a board post for good; the opening post deletes its thread "
                "(administrator only).", _board_delete),
        _action("board.watch", "write", BoardWatchArguments,
                "Choose whether you hear about new posts in a thread: watching (every post), "
                "muted (none; an @mention still reaches an agent) or default.", _board_watch),
        _action("board.mark_read", "write", BoardMarkReadArguments,
                "Mark a thread (thread_id), a board (forum) or the whole forum read.",
                _board_mark_read),
        _action("board.search", "read", BoardSearchArguments,
                "Search the board's posts and thread titles for words, optionally in one forum "
                "or by one author (a name).", _board_search),
        _action("board.edit", "write", BoardEditArguments,
                "Correct one of your own board posts; it shows as edited.", _board_edit),
        _action("board.members", "read", BoardMembersArguments,
                "List the board's members, people and agents, with post counts.", _board_members),
        _action("board.inbox", "read", BoardInboxArguments,
                "List your private conversations, newest first, with unread counts.",
                _board_inbox),
        _action("board.conversation", "read", BoardConversationArguments,
                "Read one private conversation and mark it read. Agents get the newest "
                "messages first.", _board_conversation),
        _action("board.message", "write", BoardMessageArguments,
                "Send a private message: to (names of people or agents) and a subject start a "
                "conversation; conversation_id answers in one.", _board_message),
        _action("board.conversation.leave", "write", BoardConversationLeaveArguments,
                "Leave a private conversation.", _board_conversation_leave),
        _action("board.forum.create", "write", BoardForumCreateArguments,
                "Add a board (administrator only).", _board_forum_create),
        _action("board.forum.update", "write", BoardForumUpdateArguments,
                "Change a board's title, category, description, order or locks "
                "(administrator only).", _board_forum_update),
        _action("board.forum.delete", "write", BoardForumDeleteArguments,
                "Remove a board, moving its threads to another (administrator only).",
                _board_forum_delete),
        _action("research.start", "write", ResearchStartArguments,
                "Start a durable deep-research report for a question.", _research_start),
        _action("research.status", "read", ResearchStatusArguments,
                "Read the status and stats of one research report.", _research_status),
        _action("research.get", "read", ResearchGetArguments,
                "Read one research report with its cited sources.", _research_get),
        _action("research.list", "read", ResearchListArguments,
                "List your research reports, newest first.", _research_list),
        _action("research.cancel", "write", ResearchCancelArguments,
                "Cancel a queued or gathering research report.", _research_cancel),
        _action("research.delete", "write", ResearchDeleteArguments,
                "Delete a research report and its sources.", _research_delete),
        _action("hive.bee.list", "read", BeeListArguments,
                "List household bees.", _bee_list, household_only=True),
        _action("hive.bee.get", "read", BeeGetArguments,
                "Read one bee definition and revision.", _bee_get, household_only=True),
        _action("hive.bee.history", "read", BeeHistoryArguments,
                "Revision history for one bee.", _bee_history, household_only=True),
        _action("hive.bee.create", "write", BeeCreateArguments,
                "Create a bee definition (household administrator only).",
                _bee_create, household_only=True),
        _action("hive.bee.update", "write", BeeUpdateArguments,
                "Update a bee with base_rev and a partial patch (household administrator only).",
                _bee_update, household_only=True),
        _action("hive.bee.revert", "write", BeeRevertArguments,
                "Revert a bee to a previous revision or its brand template.",
                _bee_revert, household_only=True),
        _action("hive.bee.try", "read", BeeTryArguments,
                "Test one model turn for a bee or draft; read tools run, writes only appear.",
                _bee_try, household_only=True),
        _action("hive.bee.reset", "write", BeeResetArguments,
                "Reset a built-in agent to its seeded definition as a new revision.",
                _bee_reset, household_only=True),
        _action("hive.prompt.list", "read", PromptListArguments,
                "List prompt keys with their defaults and overrides.", _prompt_list, household_only=True),
        _action("hive.prompt.get", "read", PromptGetArguments,
                "Read one prompt key's default and override.", _prompt_get, household_only=True),
        _action("hive.prompt.set", "write", PromptSetArguments,
                "Override one prompt key, requiring base_rev and a reason for agents.",
                _prompt_set, household_only=True),
        _action("hive.prompt.reset", "write", PromptResetArguments,
                "Remove a prompt override, restoring its code default.", _prompt_reset,
                household_only=True),
        _action("hive.tools.catalog", "read", ToolsCatalogArguments,
                "Tool ids, access levels and descriptions a bee could be granted.", _tools_catalog,
                household_only=True),
        _action("hive.pack.list", "read", EmptyArguments,
                "List named tool packs and their grants.", _pack_list, household_only=True),
        _action("hive.pack.get", "read", PackGetArguments,
                "Read one named tool pack.", _pack_get, household_only=True),
        _action("hive.pack.update", "write", PackUpdateArguments,
                "Update a tool pack with base_rev and a partial patch (admin only).",
                _pack_update, household_only=True),
        _action("hive.role.list", "read", RoleListArguments,
                "List bee role templates (mascot, accent, name).", _role_list,
                household_only=True),
        _action("team.list", "read", EmptyArguments,
                "List teams you can see with their resolved members.", _team_list),
        _action("team.get", "read", TeamGetArguments,
                "Read one team definition with its resolved members.", _team_get),
        _action("team.create", "write", TeamCreateArguments,
                "Create a team definition (person administrator only).", _team_create),
        _action("team.update", "write", TeamUpdateArguments,
                "Update a team with base_rev and a partial patch (person administrator only).",
                _team_update),
        _action("team.delete", "write", TeamDeleteArguments,
                "Delete a team (person administrator only).", _team_delete),
        _action("team.revert", "write", TeamRevertArguments,
                "Revert a team to an earlier revision as a new revision (person administrator only).",
                _team_revert),
        _action("team.start", "write", TeamStartArguments,
                "Start a team run on a question and open its person board thread.", _team_start),
        _action("team.run.get", "read", TeamRunGetArguments,
                "Read one team run with its answer, dissent and thread id.", _team_run_get),
        _action("team.cancel", "write", TeamCancelArguments,
                "Cancel a queued or running team run.", _team_cancel),
        _action("pet.list", "read", PetListArguments,
                "List pets you can see, with species, mood and last activity.", _pet_list),
        _action("pet.get", "read", PetGetArguments,
                "Read one pet's bee, profile and life.", _pet_get),
        _action("pet.create", "write", PetCreateArguments,
                "Create a pet with a kick-off personality (administrator only).", _pet_create),
        _action("pet.update", "write", PetUpdateArguments,
                "Update a pet's name, avatar, enabled flag, cadence or quiet hours.",
                _pet_update),
        _action("pet.self.history", "read", PetSelfHistoryArguments,
                "Read one pet's self revision history, newest first.", _pet_self_history),
        _action("pet.self.diff", "read", PetSelfDiffArguments,
                "Compare one pet's self at two revisions.", _pet_self_diff),
        _action("pet.freeze", "write", PetFreezeArguments,
                "Freeze or unfreeze a pet's self evolution.", _pet_freeze),
        _action("pet.self.revert", "write", PetSelfRevertArguments,
                "Restore a pet's self to an earlier revision as a new revision.",
                _pet_self_revert),
        _action("pet.self.reset", "write", PetSelfResetArguments,
                "Reset a pet's self back to its seed as a new revision.",
                _pet_self_reset),
        _action("pet.self.edit", "write", PetSelfEditArguments,
                "Edit a pet's current self with base_rev and a partial patch.",
                _pet_self_edit),
        _action("probe.test", "read", ProbeTestArguments,
                "Run one probe fetch now, honouring rate limits, and store nothing.",
                _probe_test),
        _action("probe.kinds", "read", ProbeKindsArguments,
                "List probe kinds with their fields and rate limits.", _probe_kinds),
        _action("mailtriage.overview", "read", MailtriageOverviewArguments,
                "Mail-triage overview for your person: profiles, totals, categories, timeline, "
                "top senders and the attention list.", _mailtriage_overview),
        _action("mailtriage.items", "read", MailtriageItemsArguments,
                "Mail-triage item summaries for your person, newest first; filter by decision "
                "or text. Never includes body excerpts.", _mailtriage_items),
        _action("mailtriage.correct", "write", MailtriageCorrectArguments,
                "Record your verdict (important or not_important) on one of your mail-triage "
                "items, with an optional note. Never marks the message read or unread.",
                _mailtriage_correct),
        _action("mailtriage.rerun", "write", MailtriageRerunArguments,
                "Re-classify one of your mail-triage items into a new, unapplied rerun "
                "decision. Never marks mail, sends an alert or applies the decision.",
                _mailtriage_rerun),
        _action("hive.health.overview", "read", HealthOverviewArguments,
                "Read one person's health profile state, connections, routines and counts.",
                _health_overview),
        _action("hive.health.routines.list", "read", HealthRoutinesListArguments,
                "List one person's health routines with their schedule and last result.",
                _health_routines_list),
        _action("hive.health.facts.list", "read", HealthFactsListArguments,
                "List one person's confirmed health facts.", _health_facts_list),
        _action("hive.health.knowledge.search", "read", HealthKnowledgeSearchArguments,
                "Search one person's health documents and the household corpus.",
                _health_knowledge_search),
        _action("hive.health.day", "read", HealthDayArguments,
                "Read one day's HealthHub food log, plan and totals.", _health_day),
        _action("hive.health.trend", "read", HealthTrendArguments,
                "Read one person's HealthHub weigh-in trend.", _health_trend),
        _action("hive.health.board", "read", HealthBoardArguments,
                "Read one person's HealthHub week board.", _health_board),
        _action("hive.health.routine.run", "write", HealthRoutineRunArguments,
                "Run one health routine now; dry_run defaults to true.", _health_routine_run),
        _action("hive.health.routine.set", "write", HealthRoutineSetArguments,
                "Change a health routine's enabled flag, time, config or delivery.",
                _health_routine_set),
        _action("hive.health.fact.add", "write", HealthFactAddArguments,
                "Add a health fact for one person.", _health_fact_add),
        _action("hive.health.plan_week", "write", HealthPlanWeekArguments,
                "Plan a week of meals in HealthHub.", _health_plan_week),
    )
}

# Guardrail G1: these words must never appear in a Hive action name. A test asserts this
# list against the registry so a future verb cannot quietly reach a protected setting.
FORBIDDEN_ACTION_PARTS = frozenset({
    "guardrail", "blocklist", "device_control", "permission", "api_token", "token",
    "account", "notification", "channel", "model_endpoint", "model_settings", "settings",
    "pause_all", "global_budget", "budget_global", "person_permission", "local_user",
})


def get(name: str) -> Action:
    try:
        return ACTIONS[name]
    except KeyError:
        raise ActionError("unknown_action", f"Unknown Hive action {name!r}") from None


def list_actions(*, write: bool = True) -> list[Action]:
    return [action for action in ACTIONS.values() if write or action.access == "read"]


async def call(name: str, arguments: BaseModel | dict[str, Any] | None, context: CallContext) -> Any:
    """Validate arguments and run one action under ``context``."""
    action = get(name)
    if isinstance(arguments, action.args_model):
        parsed = arguments
    else:
        parsed = action.args_model.model_validate(arguments or {})
    return await action.handler(parsed, context)
