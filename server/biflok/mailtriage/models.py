"""The shapes the mail-triage pipeline, store and API pass around (MT-02).

Every model follows ``mail-bee-plan/02-data-model.md`` and ``04-prompt-and-schema.md`` and is
``extra="forbid"``: an unknown field is a caller's mistake, not something to drop. The bounds
on each field equal the DB CHECKs of 02, so a value the API accepts is a value the row can
hold, and a malformed model answer is refused here before it is stored.

Two companions to the plan's field lists are kept here rather than in a later ticket:

- :func:`computed_decision` is the derived ``decision`` of an item (05 §5.1), so the store and
  the API share one definition;
- :class:`Category` is 04 §4.4's enum exactly; an unknown category from the model is coerced
  to ``other`` by the classifier (MT-09), never rejected by this list.

The default criteria (:data:`DEFAULT_CRITERIA`) are 04 §4.8 verbatim, whitespace collapsed to
single spaces so the seeded text reads the same on one line; they are what a new profile starts
from.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal, get_args

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints

# --- Constants the pipeline, store and API all read ---------------------------------------

MAX_PER_TICK = 10
CLAIM_STALE_MINUTES = 30
EXCERPT_CHARS = 4_000

# 04 §4.4, in the order the schema lists it.
CATEGORIES: tuple[str, ...] = (
    "security",
    "financial",
    "work",
    "personal",
    "health",
    "appointment",
    "delivery",
    "infrastructure",
    "marketing",
    "newsletter",
    "social",
    "spam",
    "other",
)
Category = Literal[
    "security",
    "financial",
    "work",
    "personal",
    "health",
    "appointment",
    "delivery",
    "infrastructure",
    "marketing",
    "newsletter",
    "social",
    "spam",
    "other",
]
assert get_args(Category) == CATEGORIES, "Category must list exactly CATEGORIES"

# 04 §4.8, copied from the live n8n settings.
DEFAULT_IMPORTANT_RULES = (
    "Personal messages written by a real person to me, including casual ones with no deadline "
    "or action required \u2014 a personal message is important even if it could safely wait "
    "hours or days; legitimate one-time passwords and verification codes; account or security "
    "alerts; messages with a real deadline or expiring opportunity; appointments, "
    "cancellations, travel changes, order confirmations, or shipping notifications, delivery "
    "notifications which might require someone be home; urgent work or family matters."
)
DEFAULT_NOT_IMPORTANT_RULES = (
    "Newsletters and digests; marketing and promotions; product follow-ups, review requests, "
    "onboarding drip campaigns and feature announcements; social notifications; routine "
    "automated reports; ordinary receipts or confirmations requiring no action; cold outreach; "
    "spam, phishing and scams."
)

DEFAULT_CRITERIA: dict[str, str] = {
    "trusted_senders": "",
    "important_rules": DEFAULT_IMPORTANT_RULES,
    "not_important_rules": DEFAULT_NOT_IMPORTANT_RULES,
    "extra_instructions": "",
    "offer_interests": "",
}

# --- Closed sets (02 §2.2–2.3, 04 §4.6) ---------------------------------------------------

State = Literal["new", "processing", "retry_wait", "classified", "done", "deferred", "skipped"]
SkipReason = Literal["message_gone", "already_read", "uidvalidity_changed"]
RetryPhase = Literal["classify", "act", "notify"]
Action = Literal["marked_read", "notified", "notified_failed", "dry_run", "none"]
BodySource = Literal["text_plain", "text_html", "none"]
ModelRole = Literal["primary", "fallback"]
DecisionKind = Literal["initial", "rerun"]
UserVerdict = Literal["important", "not_important"]
# Who decided: the model, a pre-model rule (``rule:<n>``, 03 §3.4), or a code-side override.
DecidedBy = Annotated[str, StringConstraints(pattern=r"^(model|trusted_sender|empty_message|rule:\d+)$")]
ItemDecision = Literal["important", "not_important", "upgraded", "deferred", "skipped", "pending"]
ProfileStatus = Literal["error", "paused", "dry_run", "active"]
RuleOutcome = Literal["important", "not_important", "ask_model"]
OverviewRange = Literal["24h", "7d", "30d"]

# --- Scalars with the DB's bounds ----------------------------------------------------------

ProfileName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]
FolderName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)]
NonNegativeInt = Annotated[int, Field(ge=0)]
PositiveId = Annotated[int, Field(ge=1)]

# --- Profile --------------------------------------------------------------------------------

# The behaviour defaults of 02 §2.1 and the criteria of 04 §4.8, used by Profile, ProfileCreate
# and the API's GET /defaults alike.
PROFILE_DEFAULTS: dict[str, Any] = {
    "folder": "INBOX",
    "enabled": True,
    "dry_run": True,
    "poll_seconds": 60,
    "backfill_unread_days": 0,
    **DEFAULT_CRITERIA,
    "rules": [],
    "uncertain_threshold": 0.8,
    "mark_important_read": True,
    "skip_if_read": True,
    "fetch_images": False,
    "trusted_always_important": False,
    "max_attempts": 12,
    "retry_seconds": 120,
    "max_body_chars": 30_000,
    "model_role": "primary",
    "channels": [],
    "retention_days": 365,
    "excerpt_retention_days": 30,
    "outage_alerted": False,
}


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ProfileAccount(_Model):
    """The IMAP account a profile reads, as the console shows it; never the secret."""

    id: int
    label: str
    username: str | None = None
    host: str | None = None


class ProfileCursor(_Model):
    uidvalidity: int | None = None
    last_seen_uid: int | None = None


class Profile(_Model):
    """Every column of 02 §2.1 that the console reads, plus the computed extras of 05 §5.1."""

    id: PositiveId
    person_key: str
    account_id: int | None = None
    name: ProfileName
    folder: str = PROFILE_DEFAULTS["folder"]
    enabled: bool = PROFILE_DEFAULTS["enabled"]
    dry_run: bool = PROFILE_DEFAULTS["dry_run"]
    poll_seconds: int = Field(default=PROFILE_DEFAULTS["poll_seconds"], ge=30, le=3_600)
    backfill_unread_days: int = Field(default=PROFILE_DEFAULTS["backfill_unread_days"], ge=0, le=14)
    trusted_senders: str = DEFAULT_CRITERIA["trusted_senders"]
    important_rules: str = DEFAULT_CRITERIA["important_rules"]
    not_important_rules: str = DEFAULT_CRITERIA["not_important_rules"]
    extra_instructions: str = DEFAULT_CRITERIA["extra_instructions"]
    offer_interests: str = DEFAULT_CRITERIA["offer_interests"]
    rules: list[Rule] = Field(default_factory=list)
    uncertain_threshold: float = Field(default=PROFILE_DEFAULTS["uncertain_threshold"], ge=0.5, le=0.95)
    mark_important_read: bool = PROFILE_DEFAULTS["mark_important_read"]
    skip_if_read: bool = PROFILE_DEFAULTS["skip_if_read"]
    fetch_images: bool = PROFILE_DEFAULTS["fetch_images"]
    trusted_always_important: bool = PROFILE_DEFAULTS["trusted_always_important"]
    max_attempts: int = Field(default=PROFILE_DEFAULTS["max_attempts"], ge=1, le=50)
    retry_seconds: int = Field(default=PROFILE_DEFAULTS["retry_seconds"], ge=30, le=3_600)
    max_body_chars: int = Field(default=PROFILE_DEFAULTS["max_body_chars"], ge=2_000, le=60_000)
    model_role: ModelRole = PROFILE_DEFAULTS["model_role"]
    channels: list[str] = Field(default_factory=list)
    retention_days: int = Field(default=PROFILE_DEFAULTS["retention_days"], ge=7, le=3_650)
    excerpt_retention_days: int = Field(default=PROFILE_DEFAULTS["excerpt_retention_days"], ge=0, le=365)
    last_poll_at: AwareDatetime | None = None
    next_poll_at: AwareDatetime | None = None
    last_error: str | None = None
    error_since: AwareDatetime | None = None
    outage_alerted: bool = PROFILE_DEFAULTS["outage_alerted"]
    version: int = Field(default=1, ge=1)
    created_at: AwareDatetime | None = None
    updated_at: AwareDatetime | None = None
    created_by: str | None = None
    cursor: ProfileCursor | None = None
    account: ProfileAccount | None = None
    status: ProfileStatus | None = None


class ProfileCreate(_Model):
    """What a person sends to create a profile; the person is named by the caller."""

    account_id: int
    name: ProfileName
    folder: str = PROFILE_DEFAULTS["folder"]
    enabled: bool = PROFILE_DEFAULTS["enabled"]
    dry_run: bool = PROFILE_DEFAULTS["dry_run"]
    poll_seconds: int = Field(default=PROFILE_DEFAULTS["poll_seconds"], ge=30, le=3_600)
    backfill_unread_days: int = Field(default=PROFILE_DEFAULTS["backfill_unread_days"], ge=0, le=14)
    trusted_senders: str = DEFAULT_CRITERIA["trusted_senders"]
    important_rules: str = DEFAULT_CRITERIA["important_rules"]
    not_important_rules: str = DEFAULT_CRITERIA["not_important_rules"]
    extra_instructions: str = DEFAULT_CRITERIA["extra_instructions"]
    offer_interests: str = DEFAULT_CRITERIA["offer_interests"]
    rules: list[Rule] = Field(default_factory=list)
    uncertain_threshold: float = Field(default=PROFILE_DEFAULTS["uncertain_threshold"], ge=0.5, le=0.95)
    mark_important_read: bool = PROFILE_DEFAULTS["mark_important_read"]
    skip_if_read: bool = PROFILE_DEFAULTS["skip_if_read"]
    fetch_images: bool = PROFILE_DEFAULTS["fetch_images"]
    trusted_always_important: bool = PROFILE_DEFAULTS["trusted_always_important"]
    max_attempts: int = Field(default=PROFILE_DEFAULTS["max_attempts"], ge=1, le=50)
    retry_seconds: int = Field(default=PROFILE_DEFAULTS["retry_seconds"], ge=30, le=3_600)
    max_body_chars: int = Field(default=PROFILE_DEFAULTS["max_body_chars"], ge=2_000, le=60_000)
    model_role: ModelRole = PROFILE_DEFAULTS["model_role"]
    channels: list[str] = Field(default_factory=list)
    retention_days: int = Field(default=PROFILE_DEFAULTS["retention_days"], ge=7, le=3_650)
    excerpt_retention_days: int = Field(default=PROFILE_DEFAULTS["excerpt_retention_days"], ge=0, le=365)


class ProfileUpdate(_Model):
    """Every field optional, ``version`` required: an unset field keeps its stored value."""

    version: int = Field(ge=1)
    account_id: int | None = None
    name: ProfileName | None = None
    folder: str | None = None
    enabled: bool | None = None
    dry_run: bool | None = None
    poll_seconds: int | None = Field(default=None, ge=30, le=3_600)
    backfill_unread_days: int | None = Field(default=None, ge=0, le=14)
    trusted_senders: str | None = None
    important_rules: str | None = None
    not_important_rules: str | None = None
    extra_instructions: str | None = None
    offer_interests: str | None = None
    rules: list[Rule] | None = None
    uncertain_threshold: float | None = Field(default=None, ge=0.5, le=0.95)
    mark_important_read: bool | None = None
    skip_if_read: bool | None = None
    fetch_images: bool | None = None
    trusted_always_important: bool | None = None
    max_attempts: int | None = Field(default=None, ge=1, le=50)
    retry_seconds: int | None = Field(default=None, ge=30, le=3_600)
    max_body_chars: int | None = Field(default=None, ge=2_000, le=60_000)
    model_role: ModelRole | None = None
    channels: list[str] | None = None
    retention_days: int | None = Field(default=None, ge=7, le=3_650)
    excerpt_retention_days: int | None = Field(default=None, ge=0, le=365)


# --- Rules ----------------------------------------------------------------------------------


class RuleMatch(_Model):
    """One matcher of a rule: a sender address glob, a sender domain, or a subject regex."""

    from_: Annotated[str, StringConstraints(max_length=255)] | None = Field(default=None, alias="from")
    from_domain: Annotated[str, StringConstraints(max_length=255)] | None = None
    subject_regex: Annotated[str, StringConstraints(max_length=512)] | None = None

    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class Rule(_Model):
    """A pre-model rule of 03 §3.4: ``{"match": {...}, "then": "not_important"}``."""

    match: RuleMatch
    then: RuleOutcome


# --- Items ----------------------------------------------------------------------------------


class _ClassificationFields(_Model):
    """The decision fields an item, a decision row and a model answer share (02 §2.2–2.3)."""

    important: bool
    confidence: float = Field(ge=0.0, le=1.0)
    category: Category
    reason: str = Field(min_length=1, max_length=600)
    notification: str = Field(max_length=1_500)
    suspicious: bool = False


class Classification(_ClassificationFields):
    """A validated model answer with the code-side safeguard already applied (04 §4.4, §4.6)."""

    upgraded: bool = False
    decided_by: DecidedBy = "model"
    model_name: str | None = None


class TriageDecision(_ClassificationFields):
    """One ``mail_triage_decisions`` row: an initial classification or a re-run (02 §2.3).

    Named apart from ``tools.execution.Decision`` so the OpenAPI component keeps its baseline name.
    """

    id: PositiveId
    item_id: PositiveId
    at: AwareDatetime
    kind: DecisionKind
    applied: bool = False
    upgraded: bool = False
    decided_by: DecidedBy = "model"
    model_name: str | None = None


# The package and its callers say ``Decision``.
Decision = TriageDecision


class ScoreBucket(_Model):
    """One ``by_category`` row of the overview (05 §5.1)."""

    category: Category
    important: int = Field(ge=0, default=0)
    not_important: int = Field(ge=0, default=0)


class TimelineBucket(_Model):
    """One ``timeline`` point: an hour for ``24h``, a day otherwise."""

    bucket: str
    important: int = Field(ge=0, default=0)
    not_important: int = Field(ge=0, default=0)


class SenderCount(_Model):
    from_addr: str
    count: int = Field(ge=0)
    important: int = Field(ge=0, default=0)


class ItemSummary(_Model):
    """One row of the items list (05 §5.1), with the computed ``decision``.

    ``uid`` is the message's UID in the profile's folder, so the console can open it in Mail.
    """

    id: PositiveId
    profile_id: PositiveId
    uid: int | None = None
    received_at: AwareDatetime | None = None
    sent_at: AwareDatetime | None = None
    from_name: str | None = None
    from_addr: str | None = None
    subject: str | None = Field(default=None, max_length=998)
    state: State
    decision: ItemDecision
    important: bool | None = None
    upgraded: bool = False
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    category: Category | None = None
    action: Action | None = None
    decided_by: str | None = None
    model_name: str | None = None
    corrected: bool = False
    user_verdict: UserVerdict | None = None


class ItemEvent(_Model):
    """One ``mail_triage_events`` row; ``detail`` never holds body text or secrets."""

    id: PositiveId
    at: AwareDatetime
    kind: str
    detail: dict[str, Any] = Field(default_factory=dict)


class ItemDetail(ItemSummary):
    """A summary plus what the item page shows (05 §5.1)."""

    reply_to: str | None = None
    to_addr: str | None = None
    message_id: str | None = None
    has_attachments: bool = False
    body_source: BodySource | None = None
    body_excerpt: str | None = Field(default=None, max_length=EXCERPT_CHARS)
    link_hosts: list[str] = Field(default_factory=list, max_length=20)
    images: dict[str, Any] = Field(default_factory=dict)
    suspicious: bool = False
    reason: str | None = Field(default=None, max_length=600)
    notification: str | None = Field(default=None, max_length=1_500)
    model_important: bool | None = None
    model_role: str | None = None
    notify_detail: dict[str, Any] = Field(default_factory=dict)
    job_id: int | None = None
    skip_reason: SkipReason | None = None
    attempts: int = Field(default=0, ge=0)
    retry_phase: RetryPhase | None = None
    last_error: str | None = None
    latency_ms: int | None = Field(default=None, ge=0)
    user_note: str | None = Field(default=None, max_length=500)
    corrected_at: AwareDatetime | None = None
    decisions: list[Decision] = Field(default_factory=list)
    events: list[ItemEvent] = Field(default_factory=list)


# --- Extraction, testing, overview ----------------------------------------------------------


class ExtractedMail(_Model):
    """What ``extract.py`` reads out of one raw message (MT-06, 03 §3.3)."""

    from_addr: str | None = None
    from_name: str | None = None
    reply_to: str | None = None
    to: str | None = None
    # Every distinct To/Cc address (the first 50) and their full count; ``None`` when unknown,
    # as for an item rebuilt from its stored row.
    recipients: list[str] = Field(default_factory=list, max_length=50)
    recipient_count: int | None = Field(default=None, ge=0)
    subject: str = Field(default="", max_length=998)
    date: datetime | None = None
    message_id: str | None = None
    has_attachments: bool = False
    text: str = ""
    body_source: BodySource = "none"
    link_hosts: list[str] = Field(default_factory=list, max_length=20)
    html: str | None = None


class TestResult(_Model):
    """The answer of ``POST /profiles/{id}/test``: classify only, no write, no notify."""

    # A pytest module imports the name; without this pytest would try to collect the class.
    __test__ = False

    classification: Classification
    model_role: str | None = None
    model_name: str | None = None
    latency_ms: int | None = Field(default=None, ge=0)
    tokens_in: int | None = Field(default=None, ge=0)
    tokens_out: int | None = Field(default=None, ge=0)


class OverviewTotals(_Model):
    handled: int = Field(default=0, ge=0)
    important: int = Field(default=0, ge=0)
    not_important: int = Field(default=0, ge=0)
    upgraded: int = Field(default=0, ge=0)
    deferred: int = Field(default=0, ge=0)
    skipped: int = Field(default=0, ge=0)
    alert_failed: int = Field(default=0, ge=0)
    corrections: int = Field(default=0, ge=0)
    agreement_rate: float | None = None
    median_latency_ms: int | None = Field(default=None, ge=0)


class OverviewProfile(_Model):
    id: PositiveId
    name: str
    status: ProfileStatus
    mailbox: str
    last_poll_at: AwareDatetime | None = None
    next_poll_at: AwareDatetime | None = None
    last_error: str | None = None
    dry_run: bool = True


class Overview(_Model):
    """The overview page's payload (05 §5.1)."""

    range: OverviewRange
    profiles: list[OverviewProfile] = Field(default_factory=list)
    totals: OverviewTotals = Field(default_factory=OverviewTotals)
    by_category: list[ScoreBucket] = Field(default_factory=list)
    timeline: list[TimelineBucket] = Field(default_factory=list)
    top_senders: list[SenderCount] = Field(default_factory=list)
    attention: list[ItemSummary] = Field(default_factory=list)


def computed_decision(item: dict[str, Any] | ItemSummary) -> ItemDecision:
    """The ``decision`` the UI shows for an item (05 §5.1).

    ``done`` items read from their final ``important``/``upgraded`` flags; ``deferred`` and
    ``skipped`` read from state; everything before ``done`` is ``pending``.
    """
    get = item.get if isinstance(item, dict) else lambda key, default=None: getattr(item, key, default)
    state = get("state")
    if state == "deferred":
        return "deferred"
    if state == "skipped":
        return "skipped"
    if state == "done":
        if get("upgraded"):
            return "upgraded"
        return "important" if get("important") else "not_important"
    return "pending"
