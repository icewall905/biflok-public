"""The mail-triage models: bounds equal the DB CHECKs, unknown fields are refused, defaults match.

MT-02. Every case is synthetic — no database, no mailbox, no model — because this ticket only
describes shapes. The bounds exercised here are the ones 02 writes as CHECKs; the categories
are the ones 04 §4.4 lists; the default criteria are 04 §4.8 verbatim.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from biflok import mailtriage
from biflok.mailtriage import models
from biflok.mailtriage.models import (
    CATEGORIES,
    CLAIM_STALE_MINUTES,
    DEFAULT_CRITERIA,
    EXCERPT_CHARS,
    MAX_PER_TICK,
    Classification,
    Decision,
    ExtractedMail,
    ItemDetail,
    ItemSummary,
    Overview,
    Profile,
    ProfileCreate,
    ProfileUpdate,
    Rule,
    TestResult,
    computed_decision,
)


def _profile_fields() -> dict:
    return {
        "id": 1,
        "person_key": "hugo",
        "name": "Personal mail",
        "created_at": "2026-12-19T10:00:00Z",
    }


def _create_fields() -> dict:
    return {"account_id": 4, "name": "Personal mail"}


# --- Constants ------------------------------------------------------------------------------


def test_constants_match_the_plan() -> None:
    assert MAX_PER_TICK == 10
    assert CLAIM_STALE_MINUTES == 30
    assert EXCERPT_CHARS == 4_000


def test_categories_equal_04_4_4() -> None:
    assert CATEGORIES == (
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


def test_default_criteria_are_04_4_8_verbatim() -> None:
    assert set(DEFAULT_CRITERIA) == {
        "trusted_senders",
        "important_rules",
        "not_important_rules",
        "extra_instructions",
        "offer_interests",
    }
    assert DEFAULT_CRITERIA["trusted_senders"] == ""
    assert DEFAULT_CRITERIA["extra_instructions"] == ""
    assert DEFAULT_CRITERIA["offer_interests"] == ""
    assert DEFAULT_CRITERIA["important_rules"] == (
        "Personal messages written by a real person to me, including casual ones with no "
        "deadline or action required — a personal message is important even if it could "
        "safely wait hours or days; legitimate one-time passwords and verification codes; "
        "account or security alerts; messages with a real deadline or expiring opportunity; "
        "appointments, cancellations, travel changes, order confirmations, or shipping "
        "notifications, delivery notifications which might require someone be home; urgent "
        "work or family matters."
    )
    assert DEFAULT_CRITERIA["not_important_rules"] == (
        "Newsletters and digests; marketing and promotions; product follow-ups, review "
        "requests, onboarding drip campaigns and feature announcements; social notifications; "
        "routine automated reports; ordinary receipts or confirmations requiring no action; "
        "cold outreach; spam, phishing and scams."
    )


def test_package_reexports_the_models() -> None:
    assert mailtriage.Profile is Profile
    assert mailtriage.DEFAULT_CRITERIA is DEFAULT_CRITERIA


# --- Profile defaults equal 02 §2.1 ---------------------------------------------------------


def test_profile_defaults_equal_the_data_model() -> None:
    profile = Profile(**_profile_fields())
    assert profile.folder == "INBOX"
    assert profile.enabled is True
    assert profile.dry_run is True
    assert profile.poll_seconds == 60
    assert profile.backfill_unread_days == 0
    assert profile.trusted_senders == ""
    assert profile.important_rules == DEFAULT_CRITERIA["important_rules"]
    assert profile.not_important_rules == DEFAULT_CRITERIA["not_important_rules"]
    assert profile.extra_instructions == ""
    assert profile.offer_interests == ""
    assert profile.rules == []
    assert profile.uncertain_threshold == pytest.approx(0.8)
    assert profile.mark_important_read is True
    assert profile.skip_if_read is True
    assert profile.fetch_images is False
    assert profile.trusted_always_important is False
    assert profile.max_attempts == 12
    assert profile.retry_seconds == 120
    assert profile.max_body_chars == 30_000
    assert profile.model_role == "primary"
    assert profile.channels == []
    assert profile.retention_days == 365
    assert profile.excerpt_retention_days == 30
    assert profile.cursor is None
    assert profile.outage_alerted is False
    assert profile.version == 1
    assert profile.account_id is None


def test_profile_create_defaults_equal_the_data_model() -> None:
    create = ProfileCreate(**_create_fields())
    assert create.account_id == 4
    assert create.name == "Personal mail"
    assert create.folder == "INBOX"
    assert create.enabled is True
    assert create.dry_run is True
    assert create.poll_seconds == 60
    assert create.backfill_unread_days == 0
    assert create.trusted_senders == ""
    assert create.important_rules == DEFAULT_CRITERIA["important_rules"]
    assert create.not_important_rules == DEFAULT_CRITERIA["not_important_rules"]
    assert create.extra_instructions == ""
    assert create.offer_interests == ""
    assert create.rules == []
    assert create.uncertain_threshold == pytest.approx(0.8)
    assert create.mark_important_read is True
    assert create.skip_if_read is True
    assert create.fetch_images is False
    assert create.trusted_always_important is False
    assert create.max_attempts == 12
    assert create.retry_seconds == 120
    assert create.max_body_chars == 30_000
    assert create.model_role == "primary"
    assert create.channels == []
    assert create.retention_days == 365
    assert create.excerpt_retention_days == 30


# --- Bounds reject what the DB CHECKs reject ------------------------------------------------


@pytest.mark.parametrize(
    "field, value",
    [
        ("poll_seconds", 29),
        ("poll_seconds", 3_601),
        ("backfill_unread_days", -1),
        ("backfill_unread_days", 15),
        ("uncertain_threshold", 0.49),
        ("uncertain_threshold", 0.96),
        ("max_attempts", 0),
        ("max_attempts", 51),
        ("retry_seconds", 29),
        ("retry_seconds", 3_601),
        ("max_body_chars", 1_999),
        ("max_body_chars", 60_001),
        ("retention_days", 6),
        ("retention_days", 3_651),
        ("excerpt_retention_days", -1),
        ("excerpt_retention_days", 366),
        ("model_role", "vision"),
    ],
)
def test_profile_rejects_out_of_range_values(field: str, value: object) -> None:
    with pytest.raises(ValidationError):
        Profile(**{**_profile_fields(), field: value})


@pytest.mark.parametrize(
    "field, value",
    [
        ("poll_seconds", 29),
        ("uncertain_threshold", 0.96),
        ("max_attempts", 51),
        ("max_body_chars", 60_001),
    ],
)
def test_profile_create_rejects_out_of_range_values(field: str, value: object) -> None:
    with pytest.raises(ValidationError):
        ProfileCreate(**{**_create_fields(), field: value})


@pytest.mark.parametrize(
    "field, value",
    [
        ("poll_seconds", 10),
        ("backfill_unread_days", 99),
        ("uncertain_threshold", 0.1),
        ("max_attempts", 500),
        ("retry_seconds", 1),
        ("max_body_chars", 10),
        ("retention_days", 1),
        ("excerpt_retention_days", 9_999),
    ],
)
def test_profile_update_rejects_out_of_range_values(field: str, value: object) -> None:
    with pytest.raises(ValidationError):
        ProfileUpdate(version=2, **{field: value})


@pytest.mark.parametrize("bound", [30, 3_600])
def test_profile_accepts_the_bounds(bound: int) -> None:
    assert Profile(**{**_profile_fields(), "poll_seconds": bound}).poll_seconds == bound
    assert ProfileUpdate(version=2, poll_seconds=bound).poll_seconds == bound


@pytest.mark.parametrize("threshold", [0.5, 0.95])
def test_profile_accepts_the_threshold_bounds(threshold: float) -> None:
    assert Profile(**{**_profile_fields(), "uncertain_threshold": threshold}).uncertain_threshold == threshold


def test_update_needs_its_version() -> None:
    with pytest.raises(ValidationError):
        ProfileUpdate(name="Other mail")
    assert ProfileUpdate(version=1).version == 1


def test_profile_name_is_bounded() -> None:
    with pytest.raises(ValidationError):
        Profile(**{**_profile_fields(), "name": "x" * 65})
    with pytest.raises(ValidationError):
        Profile(**{**_profile_fields(), "name": "   "})
    assert Profile(**{**_profile_fields(), "name": "  Work  "}).name == "Work"


# --- Unknown fields are refused by every model ----------------------------------------------


def test_profile_rejects_unknown_field() -> None:
    with pytest.raises(ValidationError):
        Profile(**{**_profile_fields(), "secret": "x"})


def test_create_and_update_reject_unknown_fields() -> None:
    with pytest.raises(ValidationError):
        ProfileCreate(**{**_create_fields(), "version": 1})
    with pytest.raises(ValidationError):
        ProfileUpdate(version=1, uidvalidity=99)


def test_every_named_model_is_closed() -> None:
    closed = [
        Profile,
        ProfileCreate,
        ProfileUpdate,
        Rule,
        ItemSummary,
        ItemDetail,
        Decision,
        Classification,
        ExtractedMail,
        TestResult,
        Overview,
    ]
    for model in closed:
        assert model.model_config.get("extra") == "forbid", model.__name__


# --- Rules ----------------------------------------------------------------------------------


def test_rule_parses_the_pipeline_example() -> None:
    rule = Rule.model_validate({"match": {"from": "*@bank.dk"}, "then": "important"})
    assert rule.match.from_ == "*@bank.dk"
    assert rule.then == "important"
    dumped = Rule.model_validate({"match": {"from": "*@bank.dk"}, "then": "important"}).model_dump(
        by_alias=True, exclude_none=True
    )
    assert dumped["match"] == {"from": "*@bank.dk"}
    assert Rule.model_validate(
        {"match": {"subject_regex": "(?i)newsletter"}, "then": "not_important"}
    ).match.subject_regex == "(?i)newsletter"


def test_rule_rejects_unknown_match_and_outcome() -> None:
    with pytest.raises(ValidationError):
        Rule.model_validate({"match": {"to": "me@example.dk"}, "then": "important"})
    with pytest.raises(ValidationError):
        Rule.model_validate({"match": {"from": "*@bank.dk"}, "then": "maybe"})


def test_profile_holds_rules() -> None:
    profile = Profile(**{**_profile_fields(), "rules": [{"match": {"from": "*@bank.dk"}, "then": "important"}]})
    assert profile.rules[0].then == "important"


# --- Classification, decision, test result --------------------------------------------------


def _classification_fields() -> dict:
    return {
        "important": True,
        "confidence": 0.91,
        "category": "security",
        "reason": "Account security alert.",
        "notification": "⚠️ Security alert",
    }


def test_classification_defaults() -> None:
    answer = Classification(**_classification_fields())
    assert answer.suspicious is False
    assert answer.upgraded is False
    assert answer.decided_by == "model"


@pytest.mark.parametrize("confidence", [-0.01, 1.01])
def test_classification_confidence_is_bounded(confidence: float) -> None:
    with pytest.raises(ValidationError):
        Classification(**{**_classification_fields(), "confidence": confidence})


def test_classification_rejects_unknown_category_and_blank_reason() -> None:
    with pytest.raises(ValidationError):
        Classification(**{**_classification_fields(), "category": "urgent"})
    with pytest.raises(ValidationError):
        Classification(**{**_classification_fields(), "reason": ""})


@pytest.mark.parametrize(
    "decided_by",
    ["model", "trusted_sender", "empty_message", "rule:0", "rule:12"],
)
def test_decided_by_accepts_rule_hits(decided_by: str) -> None:
    assert Classification(**_classification_fields(), decided_by=decided_by).decided_by == decided_by
    decision = Decision(
        **_classification_fields(),
        id=7,
        item_id=3,
        at="2026-12-19T10:00:00Z",
        kind="initial",
        decided_by=decided_by,
    )
    assert decision.decided_by == decided_by


@pytest.mark.parametrize("decided_by", ["rule:", "rule:x", "rule", "rule:0:1", "user", ""])
def test_decided_by_rejects_anything_else(decided_by: str) -> None:
    with pytest.raises(ValidationError):
        Classification(**_classification_fields(), decided_by=decided_by)


def test_classification_bounds_reason_and_notification() -> None:
    assert len(Classification(**{**_classification_fields(), "reason": "r" * 600}).reason) == 600
    with pytest.raises(ValidationError):
        Classification(**{**_classification_fields(), "reason": "r" * 601})
    with pytest.raises(ValidationError):
        Classification(**{**_classification_fields(), "notification": "n" * 1_501})


def test_decision_and_summary_share_the_decision_fields() -> None:
    decision = Decision(
        **_classification_fields(),
        id=7,
        item_id=3,
        at="2026-12-19T10:00:00Z",
        kind="initial",
    )
    assert decision.applied is False
    with pytest.raises(ValidationError):
        Decision(**_classification_fields(), id=7, item_id=3, at="2026-12-19T10:00:00Z", kind="other")


def test_item_summary_and_detail_carry_the_item_fields() -> None:
    summary = ItemSummary(id=3, profile_id=1, state="done", decision="important", important=True)
    assert summary.corrected is False
    detail = ItemDetail(
        id=3,
        profile_id=1,
        state="done",
        decision="upgraded",
        body_excerpt="e" * EXCERPT_CHARS,
        link_hosts=["shop.example"],
        notify_detail={"matrix": {"ok": True}},
    )
    assert detail.decisions == []
    assert detail.events == []
    with pytest.raises(ValidationError):
        ItemDetail(id=3, profile_id=1, state="done", decision="important", body_excerpt="e" * 4_001)


def test_item_and_extracted_bounds_match_the_data_model() -> None:
    assert ItemSummary(id=3, profile_id=1, state="new", decision="pending", subject="s" * 998).subject
    with pytest.raises(ValidationError):
        ItemSummary(id=3, profile_id=1, state="new", decision="pending", subject="s" * 999)
    assert ExtractedMail(subject="s" * 998).subject
    with pytest.raises(ValidationError):
        ExtractedMail(subject="s" * 999)
    assert ItemDetail(
        id=3, profile_id=1, state="done", decision="important", reason="r" * 600, notification="n" * 1_500
    ).notification
    with pytest.raises(ValidationError):
        ItemDetail(id=3, profile_id=1, state="done", decision="important", reason="r" * 601)
    with pytest.raises(ValidationError):
        ItemDetail(id=3, profile_id=1, state="done", decision="important", notification="n" * 1_501)
    with pytest.raises(ValidationError):
        ItemDetail(
            id=3,
            profile_id=1,
            state="done",
            decision="important",
            link_hosts=[f"h{i}.example" for i in range(21)],
        )


def test_extracted_mail_shape() -> None:
    extracted = ExtractedMail(subject="Hello", text="Body", body_source="text_plain", link_hosts=["a.example"])
    assert extracted.has_attachments is False
    assert extracted.body_source == "text_plain"
    with pytest.raises(ValidationError):
        ExtractedMail(body_source="html")
    with pytest.raises(ValidationError):
        ExtractedMail(link_hosts=[f"h{i}.example" for i in range(21)])


def test_test_result_wraps_a_classification() -> None:
    result = TestResult(classification=Classification(**_classification_fields()), model_role="primary")
    assert result.classification.category == "security"


def test_overview_has_the_api_sections() -> None:
    overview = Overview(range="7d")
    assert overview.profiles == []
    assert overview.totals.handled == 0
    assert overview.totals.agreement_rate is None
    assert overview.by_category == []
    filled = Overview.model_validate(
        {
            "range": "24h",
            "profiles": [{"id": 1, "name": "Personal mail", "status": "active", "mailbox": "me@x / INBOX"}],
            "totals": {"handled": 10, "important": 2, "not_important": 8, "agreement_rate": 0.9},
            "by_category": [{"category": "marketing", "not_important": 5}],
            "timeline": [{"bucket": "2026-12-19T10:00", "important": 1}],
            "top_senders": [{"from_addr": "news@shop.example", "count": 4}],
            "attention": [{"id": 3, "profile_id": 1, "state": "deferred", "decision": "deferred"}],
        }
    )
    assert filled.totals.important == 2
    assert filled.by_category[0].category == "marketing"
    with pytest.raises(ValidationError):
        Overview(range="1y")


# --- Computed decision ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "state, important, upgraded, expected",
    [
        ("new", None, False, "pending"),
        ("processing", None, False, "pending"),
        ("retry_wait", None, False, "pending"),
        ("classified", True, False, "pending"),
        ("done", True, False, "important"),
        ("done", False, False, "not_important"),
        ("done", True, True, "upgraded"),
        ("deferred", None, False, "deferred"),
        ("skipped", None, False, "skipped"),
    ],
)
def test_computed_decision(state: str, important: bool | None, upgraded: bool, expected: str) -> None:
    item = ItemSummary(
        id=1, profile_id=1, state=state, decision="pending", important=important, upgraded=upgraded
    )
    assert computed_decision(item) == expected
    assert computed_decision(item.model_dump()) == expected


def test_model_roles_and_actions_are_closed_sets() -> None:
    assert models.Action.__args__ == ("marked_read", "notified", "notified_failed", "dry_run", "none")
    assert models.State.__args__ == (
        "new",
        "processing",
        "retry_wait",
        "classified",
        "done",
        "deferred",
        "skipped",
    )
    assert models.RetryPhase.__args__ == ("classify", "act", "notify")
    assert models.BodySource.__args__ == ("text_plain", "text_html", "none")
