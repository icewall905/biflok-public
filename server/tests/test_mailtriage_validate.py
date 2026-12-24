"""Parse, validate and safeguard a model answer (MT-10, 04 §4.4–4.6, 03 §3.5).

Pure tests over synthetic answers and messages: no model endpoint, no mailbox, no network
(06 §6.7). The table cases pin the n8n-parity parsing, the §4.5 validation rules, the
§4.6 uncertain-dismissal upgrade at the default 0.80 threshold and the trusted-sender forcing.
"""

from __future__ import annotations

import json

import pytest

from biflok.mailtriage import prompt, validate
from biflok.mailtriage.models import Classification, ExtractedMail

# --- Fixtures ----------------------------------------------------------------------------


def email(**overrides) -> ExtractedMail:
    values = {
        "from_name": "Ada Lovelace",
        "from_addr": "ada@example.org",
        "subject": "Dinner tonight?",
        "text": "Are you free at seven?",
    }
    values.update(overrides)
    return ExtractedMail(**values)


def answer(**overrides) -> dict:
    values = {
        "important": False,
        "confidence": 0.9,
        "category": "marketing",
        "reason": "A routine newsletter.",
        "notification": "",
    }
    values.update(overrides)
    return values


def checked(raw: object, mail: ExtractedMail | None = None):
    return validate.validate(raw, mail or email())


# --- parse_answer --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (json.dumps(answer()), answer()),
        ('```json\n{"important": true}\n```\n', {"important": True}),
        ('```\n{"important": true}\n```', {"important": True}),
        ('{"output": {"important": true}}', {"important": True}),
        ('{"output": {"output": {"output": {"important": true}}}}', {"important": True}),
        (answer(), answer()),
        ("", None),
        ("   ", None),
        ("not json at all", None),
        ("[1, 2, 3]", None),
        ('```json\n{"broken": \n```', None),
    ],
)
def test_parse_answer_tolerates_fences_and_wrappers(raw, expected):
    parsed = validate.parse_answer(raw)
    if expected is None:
        assert parsed is None
    else:
        assert parsed is not None and {k: parsed[k] for k in expected} == expected


def test_parse_answer_stops_unwrapping_after_three_levels():
    four = '{"output": {"output": {"output": {"output": {"important": true}}}}}'
    parsed = validate.parse_answer(four)
    assert parsed == {"output": {"important": True}}


def test_parse_answer_never_executes_the_answer():
    # A value that reads like code is just a string field; nothing runs.
    raw = json.dumps({"important": True, "reason": '__import__("os").system("id")'})
    parsed = validate.parse_answer(raw)
    assert parsed is not None and parsed["reason"].startswith("__import__")


# --- validate: 04 §4.5 ---------------------------------------------------------------------

VALID = answer(important=True, category="work", notification="Call back today.")


@pytest.mark.parametrize(
    ("name", "raw", "mail", "ok", "error", "expected_category"),
    [
        ("valid important", VALID, None, True, "", "work"),
        ("unknown category coerced to other",
         answer(category="finance-ish"), None, True, "", "other"),
        ("category is trimmed", answer(category="  work  "), None, True, "", "work"),
        ("important with empty notification is invalid",
         answer(important=True, notification="   "), None, False,
         "notification_empty_for_important", None),
        ("not important with empty notification is fine", answer(), None, True, "",
         "marketing"),
        ("missing field is invalid",
         {k: v for k, v in answer().items() if k != "notification"}, None, False,
         "missing:notification", None),
        ("important must be a bool", answer(important="yes"), None, False,
         "important_not_bool", None),
        ("confidence must be a number", answer(confidence="0.5"), None, False,
         "confidence_not_number", None),
        ("confidence over 1 is invalid", answer(confidence=1.2), None, False,
         "confidence_out_of_range", None),
        ("confidence under 0 is invalid", answer(confidence=-0.1), None, False,
         "confidence_out_of_range", None),
        ("a huge JSON integer confidence is out of range, not a crash",
         answer(confidence=10**400), None, False, "confidence_out_of_range", None),
        ("a huge negative JSON integer confidence is out of range",
         answer(confidence=-(10**400)), None, False, "confidence_out_of_range", None),
        ("confidence at both bounds is fine", answer(confidence=1.0), None, True, "",
         "marketing"),
        ("empty category is invalid", answer(category="  "), None, False,
         "category_empty", None),
        ("blank reason is invalid", answer(reason=" \n "), None, False, "reason_empty", None),
        ("empty-content claim is invalid (n8n regex)",
         answer(reason="No email content was provided."), None, False,
         "reason_claims_empty_content", None),
        ("another empty-content claim is invalid",
         answer(reason="The message body was empty."), None, False,
         "reason_claims_empty_content", None),
        ("body unavailable is invalid",
         answer(reason="The body is unavailable."), None, False,
         "reason_claims_empty_content", None),
        ("a close miss of the regex is accepted",
         answer(reason="Unable to access the content."), None, True, "", "marketing"),
        ("a code that only looks like a claim still matches",
         answer(reason="Without message content I cannot judge."), None, False,
         "reason_claims_empty_content", None),
        ("a normal reason mentioning the body is fine",
         answer(reason="The body is a marketing pitch with no deadline."), None, True, "",
         "marketing"),
        ("empty body without a claim is fine",
         answer(reason="Sender is a known newsletter."), email(text="", subject="Weekly"),
         True, "", "marketing"),
        ("an empty-body claim is true when the body is empty",
         answer(reason="The subject is '...' and the body is empty, so nothing to act on."),
         email(text="", subject="..."), True, "", "marketing"),
        ("an empty-body claim with a whitespace body is accepted",
         answer(reason="No message content beyond the subject."),
         email(text="  \n ", subject="Hi"), True, "", "marketing"),
        ("an empty-body claim is still refused when there is a body",
         answer(reason="The message body was empty."),
         email(text="Please pay invoice 42 by Friday.", subject="Invoice"), False,
         "reason_claims_empty_content", None),
        ("empty message skips the model", answer(), email(subject="", text=" "), False,
         "empty_message", None),
        ("an answer that is not an object is invalid", "nope", None, False,
         "not_an_object", None),
    ],
)
def test_validate_table(name, raw, mail, ok, error, expected_category):
    classification, got_error = checked(raw, mail)
    assert got_error == error, name
    if not ok:
        assert classification is None, name
        return
    assert isinstance(classification, Classification), name
    assert classification.category == expected_category, name


def test_empty_message_answer_matches_04_4_5_1():
    mail = email(subject="  ", text="")
    assert validate.is_message_empty(mail) is True
    empty = validate.empty_message()
    assert empty.important is True
    assert empty.category == "other"
    assert empty.reason == "Empty message"
    assert empty.notification == ""
    assert empty.decided_by == "empty_message"


def test_validate_clips_reason_and_notification():
    long_reason = "r" * 700
    long_notification = "n" * 1_800
    classification, error = checked(
        answer(important=True, reason=long_reason, notification=long_notification)
    )
    assert error == ""
    assert classification is not None
    assert len(classification.reason) == validate.REASON_CHARS == 600
    assert len(classification.notification) == validate.NOTIFICATION_CHARS == 1_500


# --- safeguard: 04 §4.6 --------------------------------------------------------------------


def test_dismissal_at_079_is_upgraded_at_080():
    c = Classification(**answer(confidence=0.79))
    out = validate.safeguard(c, email(), 0.8)
    assert out.important is True and out.upgraded is True
    assert out.reason.startswith("Uncertain dismissal (confidence 0.79): ")
    assert out.reason.endswith("A routine newsletter.")
    assert out.notification.startswith("⚠️ Email worth a look")


def test_dismissal_at_080_is_not_upgraded():
    c = Classification(**answer(confidence=0.80))
    out = validate.safeguard(c, email(), 0.8)
    assert out == c
    assert out.important is False and out.upgraded is False


def test_upgrade_renders_the_uncertain_alert_without_formatting_mail():
    subject = "Reset {from} now {subject} {0}"
    mail = email(from_name="", from_addr="bot@example.org", subject=subject)
    out = validate.safeguard(Classification(**answer(confidence=0.5)), mail, 0.8)
    assert out.notification.startswith("⚠️ Email worth a look (uncertain classification)")
    assert "From: bot@example.org" in out.notification
    assert f"Subject: {subject}" in out.notification
    assert out.notification == validate.render_alert(
        prompt.MAILTRIAGE_UNCERTAIN_ALERT, mail
    )


def test_safeguard_leaves_an_important_answer_alone():
    c = Classification(**answer(important=True, confidence=0.3, notification="Look now."))
    assert validate.safeguard(c, email(), 0.8) == c


# --- force_trusted: 04 §4.6 ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("senders", "matched"),
    [
        ("ada@example.org", True),
        ("mom@example.org\nADA@Example.ORG", True),
        ("ada@example.org, other@example.org", True),
        ("@example.org", True),
        ("@Example.ORG", True),
        ("@example.com", False),
        ("ada@example.com", False),
        ("", False),
    ],
)
def test_trusted_sender_by_address_and_domain(senders, matched):
    c = Classification(**answer(confidence=0.95))
    out = validate.force_trusted(c, email(), senders)
    if matched:
        assert out.important is True
        assert out.decided_by == "trusted_sender"
        assert out.notification  # an important verdict carries a non-empty alert
        assert out.upgraded is False
    else:
        assert out == c


def test_force_trusted_keeps_the_models_notification():
    c = Classification(**answer(important=True, notification="Your code is 123456."))
    out = validate.force_trusted(c, email(), "@example.org")
    assert out.notification == "Your code is 123456."
    assert out.decided_by == "trusted_sender"


def test_render_alert_leaves_the_failure_placeholder_alone():
    text = validate.render_alert(prompt.MAILTRIAGE_FAILURE_ALERT, email())
    assert "{attempts}" in text
    assert "From: Ada Lovelace" in text
    assert "Subject: Dinner tonight?" in text
