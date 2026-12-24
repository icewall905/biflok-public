"""The mail-send models: per-kind rules, limits, address parsing and the 03 §3.7 messages.

MC-02. Every case is synthetic — no database, no mailbox, no SMTP — because this ticket only
describes shapes. The rules under test are 02 §2.3's per-kind requirements and limits, the
plain-address parsing of 03 §3.2, the CR/LF refusal of 03 §3.6 at the model boundary, and
the error codes with their messages of 03 §3.7 verbatim.
"""

from __future__ import annotations

from typing import get_args

import pytest
from pydantic import ValidationError

from biflok import mailsend
from biflok.mailsend.models import (
    ERROR_MESSAGES,
    MAX_ADDRESSES,
    MAX_EXCERPT_CHARS,
    MAX_INSTRUCTION_CHARS,
    MAX_SIGNATURE_CHARS,
    MAX_SUBJECT_CHARS,
    MAX_TEXT_CHARS,
    AskPostmasterRequest,
    AttachmentEntry,
    ErrorCode,
    FolderEntry,
    MailAccountSummary,
    MailPreferences,
    MessageDetail,
    MessageSummary,
    MessageTriage,
    ReplyPreview,
    SendRequest,
    SentMail,
)


def _addresses(count: int, start: int = 0) -> list[str]:
    return [f"user{start + index}@example.com" for index in range(count)]


def _new(**overrides) -> dict:
    payload = {
        "kind": "new",
        "to": ["hugo@example.com"],
        "subject": "Hello",
        "text": "A body with\na newline",
    }
    payload.update(overrides)
    return payload


def _reply(**overrides) -> dict:
    payload = {"kind": "reply", "uid": 42, "folder": "INBOX", "text": "Got it, thanks"}
    payload.update(overrides)
    return payload


def _forward(**overrides) -> dict:
    payload = {
        "kind": "forward",
        "uid": 42,
        "folder": "INBOX",
        "to": ["hugo@example.com"],
        "text": "Look at this",
    }
    payload.update(overrides)
    return payload


def _sent_row(**overrides) -> dict:
    row = {
        "id": 1,
        "account_id": 4,
        "item_id": 7,
        "kind": "reply",
        "origin": "console",
        "composed_by": "postmaster",
        "instruction": "Tell him I got it",
        "in_reply_to": "<original@example.com>",
        "original_uid": 42,
        "original_folder": "INBOX",
        "original_uidvalidity": 99,
        "to_addrs": ["Hugo <hugo@example.com>"],
        "cc_addrs": ["copy@example.com"],
        "bcc_addrs": [],
        "subject": "Re: Hello",
        "text": "Got it, thanks",
        "body_excerpt": "Got it, thanks",
        "body_chars": 15,
        "message_id": "<sent@example.com>",
        "status": "sent",
        "error": None,
        "saved_to_sent": True,
        "model_name": "primary",
        "latency_ms": 120,
        "created_by": "hugo",
        "created_at": "2026-12-19T10:00:00Z",
    }
    row.update(overrides)
    return row


# --- Constants and the 03 §3.7 error codes ---------------------------------------------------


def test_limits_match_the_plan() -> None:
    assert MAX_ADDRESSES == 20
    assert MAX_TEXT_CHARS == 20_000
    assert MAX_SUBJECT_CHARS == 300
    assert MAX_INSTRUCTION_CHARS == 1_000
    assert MAX_SIGNATURE_CHARS == 500
    assert MAX_EXCERPT_CHARS == 2_000


def test_error_messages_are_03_3_7_verbatim() -> None:
    assert ERROR_MESSAGES == {
        "send_disabled": "Sending mail is switched off on this server.",
        "smtp_not_configured": (
            "This account has no outgoing mail server. Add it under Settings → Accounts."
        ),
        "rate_limited": "You have sent a lot of mail in a short time. Try again later.",
        "no_reply_address": "This mail has no address to reply to.",
        "compose_failed": "Postmaster could not write that reply. Nothing was sent.",
        "smtp_auth_failed": "The mail server refused the login.",
        "smtp_refused_recipient": "The mail server refused one of the addresses.",
        "smtp_unreachable": "The mail server could not send this message.",
        "smtp_timeout": "The mail server could not send this message.",
        "smtp_tls_failed": "The mail server could not send this message.",
        "smtp_rejected": "The mail server could not send this message.",
        "original_gone": "That mail is no longer in the mailbox.",
    }


def test_the_four_transport_codes_share_one_message() -> None:
    shared = {
        ERROR_MESSAGES[code]
        for code in ("smtp_unreachable", "smtp_timeout", "smtp_tls_failed", "smtp_rejected")
    }
    assert shared == {"The mail server could not send this message."}


def test_error_code_literal_lists_exactly_the_message_codes() -> None:
    assert set(get_args(ErrorCode)) == set(ERROR_MESSAGES)
    assert len(get_args(ErrorCode)) == 12


def test_package_reexports_the_models() -> None:
    assert mailsend.SendRequest is SendRequest
    assert mailsend.SentMail is SentMail
    assert mailsend.AskPostmasterRequest is AskPostmasterRequest
    assert mailsend.ERROR_MESSAGES is ERROR_MESSAGES
    assert mailsend.MAX_ADDRESSES == MAX_ADDRESSES


# --- SendRequest: the valid shapes of 02 §2.3 -------------------------------------------------


@pytest.mark.parametrize(
    "payload",
    [
        _reply(),
        _reply(kind="reply_all"),
        _reply(subject="Re: Hello"),
        _reply(to=[], cc=[], bcc=[]),  # empty lists carry no recipients: absent for D4
        _forward(),
        _forward(cc=["copy@example.com"], bcc=["blind@example.com"], subject="Fwd: Hello"),
        _new(),
        _new(to=_addresses(MAX_ADDRESSES)),  # 20 addresses exactly
        _new(to=_addresses(10), cc=_addresses(10, start=100)),  # 20 across to+cc
        _new(to=_addresses(8), cc=_addresses(6, start=100), bcc=_addresses(6, start=200)),
        _new(text="x" * MAX_TEXT_CHARS),  # 20 000 chars exactly
        _new(subject="s" * MAX_SUBJECT_CHARS),  # 300 chars exactly
    ],
)
def test_valid_send_requests(payload: dict) -> None:
    SendRequest(**payload)


def test_body_text_keeps_its_newlines() -> None:
    request = SendRequest(**_new(text="one\ntwo\r\nthree"))
    assert request.text == "one\ntwo\r\nthree"


# --- SendRequest: the per-kind rules ----------------------------------------------------------


@pytest.mark.parametrize(
    "payload",
    [
        _reply(to=["someone@example.com"]),  # a reply takes no to (D4)
        _reply(cc=["someone@example.com"]),  # ... no cc
        _reply(kind="reply_all", bcc=["someone@example.com"]),  # ... no bcc
        _reply(uid=None),  # a reply names the original: uid required
        _reply(folder=None),  # ... folder required
        _reply(kind="reply_all", uid=None),
        _reply(kind="reply_all", folder=None),
        _forward(to=None),  # a forward needs a to address
        _forward(to=[]),
        _forward(uid=None),  # ... and names the original
        _forward(folder=None),
        _new(to=None),  # a new mail needs a to address
        _new(to=[]),
        _new(subject=None),  # ... and a subject
        _new(subject="   "),  # a blank subject is no subject
        _new(kind="delete"),  # an unknown kind
        _new(uid=0),  # uid below 1
        _new(priority="high"),  # an unknown field
        {"kind": "reply", "uid": 42, "folder": "INBOX"},  # text is required
    ],
)
def test_invalid_send_requests_are_refused(payload: dict) -> None:
    with pytest.raises(ValidationError):
        SendRequest(**payload)


# --- SendRequest: the limits ------------------------------------------------------------------


@pytest.mark.parametrize(
    "payload",
    [
        _new(to=_addresses(MAX_ADDRESSES + 1)),  # 21 addresses in to
        _new(to=_addresses(15), cc=_addresses(6, start=100)),  # 21 across to+cc
        _new(to=_addresses(10), cc=_addresses(10, start=100), bcc=_addresses(1, start=200)),
        _forward(to=_addresses(MAX_ADDRESSES + 1)),
        _new(text="x" * (MAX_TEXT_CHARS + 1)),  # 20 001 chars
        _new(subject="s" * (MAX_SUBJECT_CHARS + 1)),  # 301 chars
    ],
)
def test_limits_are_enforced(payload: dict) -> None:
    with pytest.raises(ValidationError):
        SendRequest(**payload)


def test_twenty_addresses_exactly_are_allowed() -> None:
    request = SendRequest(**_new(to=_addresses(20)))
    assert len(request.to or ()) == 20


def test_twenty_thousand_chars_exactly_are_allowed() -> None:
    request = SendRequest(**_new(text="x" * 20_000))
    assert len(request.text) == 20_000


def test_three_hundred_subject_chars_exactly_are_allowed() -> None:
    request = SendRequest(**_new(subject="s" * 300))
    assert request.subject == "s" * 300


# --- SendRequest: CR/LF never reaches a header (03 §3.6) ---------------------------------------


@pytest.mark.parametrize(
    "payload",
    [
        _new(subject="Hello\r\nBcc: boss@example.com"),
        _new(subject="Hello\nBcc: boss@example.com"),
        _reply(subject="Re: Hi\r\nX-Injected: 1"),
        _new(to=["hugo@example.com\r\nBcc: boss@example.com"]),
        _new(to=["hugo@example.com\n"]),
        _new(cc=["copy@example.com\r"]),
        _new(bcc=["blind@example.com\r\n"]),
        _reply(folder="INBOX\r\nDELETE"),
        _new(folder="Archive\n"),
    ],
)
def test_crlf_is_refused_in_header_bound_fields(payload: dict) -> None:
    with pytest.raises(ValidationError):
        SendRequest(**payload)


# --- Address fields parse to plain addresses (03 §3.2) -----------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("hugo@example.com", "hugo@example.com"),
        ("Display Name <addr@example.com>", "addr@example.com"),
        ("Name<addr@example.com>", "addr@example.com"),
        ('"Doe, John" <john@example.com>', "john@example.com"),
        ("  padded@example.com  ", "padded@example.com"),
    ],
)
def test_addresses_parse_to_plain_addresses(raw: str, expected: str) -> None:
    request = SendRequest(**_new(to=[raw]))
    assert request.to == [expected]


@pytest.mark.parametrize(
    "raw",
    [
        "not an address",
        "MAILER-DAEMON",
        "a@example.com, b@example.com",  # two addresses in one field
        "a@example.com; b@example.com",
        "",
        "   ",
        "@example.com",  # empty local part
        "hugo@",  # empty domain
        "a b@example.com",  # a space inside the address
    ],
)
def test_unparseable_addresses_are_refused(raw: str) -> None:
    with pytest.raises(ValidationError):
        SendRequest(**_new(to=[raw]))


# --- AskPostmasterRequest ----------------------------------------------------------------------


def test_ask_postmaster_defaults_to_no_reply_all() -> None:
    request = AskPostmasterRequest(folder="INBOX", instruction="Tell him I got it")
    assert request.reply_all is False


def test_ask_postmaster_instruction_boundaries() -> None:
    longest = AskPostmasterRequest(folder="INBOX", instruction="x" * MAX_INSTRUCTION_CHARS)
    assert len(longest.instruction) == MAX_INSTRUCTION_CHARS
    multi = AskPostmasterRequest(folder="INBOX", instruction="line one\nline two")
    assert multi.instruction == "line one\nline two"
    with pytest.raises(ValidationError):
        AskPostmasterRequest(folder="INBOX", instruction="x" * (MAX_INSTRUCTION_CHARS + 1))


@pytest.mark.parametrize(
    "payload",
    [
        {"folder": "INBOX"},  # instruction required
        {"instruction": "hi"},  # folder required
        {"folder": "", "instruction": "hi"},  # a blank folder
        {"folder": "IN\r\nBOX", "instruction": "hi"},  # CR/LF in the folder
        {"folder": "INBOX", "instruction": "hi", "to": ["a@example.com"]},  # unknown field
    ],
)
def test_invalid_ask_postmaster_requests_are_refused(payload: dict) -> None:
    with pytest.raises(ValidationError):
        AskPostmasterRequest(**payload)


# --- The read models ---------------------------------------------------------------------------


def test_mail_account_summary() -> None:
    summary = MailAccountSummary(
        id=1, label="Personal", address="hugo@example.com", can_send=True, sent_folder="Sent"
    )
    assert summary.can_send is True
    # Empty sent_folder means "discover it" (02 §2.2), so it stays valid.
    discovering = MailAccountSummary(
        id=2, label="Work", address="hugo@work.example.com", can_send=False, sent_folder=""
    )
    assert discovering.sent_folder == ""


@pytest.mark.parametrize(
    "payload",
    [
        {"id": 1, "label": "Bad\r\nLabel", "address": "a@example.com", "can_send": True},
        {"id": 1, "label": "L", "address": "a@example.com\r\n", "can_send": True},
        {"id": 0, "label": "L", "address": "a@example.com", "can_send": True},
        {"id": 1, "label": "L", "address": "a@example.com", "can_send": True, "secret": "x"},
    ],
)
def test_invalid_mail_account_summaries_are_refused(payload: dict) -> None:
    with pytest.raises(ValidationError):
        MailAccountSummary(**payload)


@pytest.mark.parametrize("special", ["inbox", "sent", "drafts", "trash", "junk", "archive", None])
def test_folder_entry_special_values(special: str | None) -> None:
    entry = FolderEntry(name="INBOX", display="Inbox", special=special)
    assert entry.special == special


def test_folder_entry_refuses_unknown_special_and_crlf() -> None:
    with pytest.raises(ValidationError):
        FolderEntry(name="INBOX", display="Inbox", special="other")
    with pytest.raises(ValidationError):
        FolderEntry(name="Bad\r\nName", display="Inbox")


def test_message_triage_overlay() -> None:
    triage = MessageTriage(item_id=7, decision="important", important=True)
    assert triage.item_id == 7
    with pytest.raises(ValidationError):
        MessageTriage(item_id=0, decision="important")


def test_attachment_entry_bounds() -> None:
    entry = AttachmentEntry(index=0, filename="a.pdf", size=10, content_type="application/pdf")
    assert entry.size == 10
    with pytest.raises(ValidationError):
        AttachmentEntry(index=-1, size=10)
    with pytest.raises(ValidationError):
        AttachmentEntry(index=0, size=-1)


def test_message_summary_parses_from_addr_and_carries_triage() -> None:
    summary = MessageSummary(
        uid=1,
        folder="INBOX",
        date="Mon, 12 Jan 2026 10:00:00 +0100",
        from_name="Hugo",
        from_addr="Hugo <hugo@example.com>",
        to="me@example.com",
        subject="Hello",
        unread=True,
        has_attachments=False,
        triage={"item_id": 7, "decision": "important", "important": True},
    )
    assert summary.from_addr == "hugo@example.com"
    assert summary.triage is not None
    assert summary.triage.item_id == 7


@pytest.mark.parametrize(
    "payload",
    [
        {"uid": 1, "folder": "INBOX", "from_addr": "not an address"},
        {"uid": 1, "folder": "INBOX", "subject": "Hi\r\nBcc: x@example.com"},
        {"uid": 1, "folder": "INBOX", "to": "a@example.com\n"},
        {"uid": 1, "folder": "INBOX", "from_name": "Bad\r\nName"},
        {"uid": 0, "folder": "INBOX"},
        {"uid": 1, "folder": "INBOX", "triage": {"item_id": 7, "decision": "d", "x": 1}},
    ],
)
def test_invalid_message_summaries_are_refused(payload: dict) -> None:
    with pytest.raises(ValidationError):
        MessageSummary(**payload)


def test_message_detail_from_alias_and_plain_addresses() -> None:
    detail = MessageDetail(
        uid=1,
        folder="INBOX",
        uidvalidity=99,
        message_id="<m1@example.com>",
        date="Mon, 12 Jan 2026 10:00:00 +0100",
        **{"from": "Hugo <hugo@example.com>"},
        reply_to="Replies <reply@example.com>",
        to="me@example.com, other@example.com",  # several addresses stay header text
        subject="Hello",
        text="line one\nline two",
        text_truncated=True,
        attachments=[
            {"index": 0, "filename": "photo.jpg", "size": 1234, "content_type": "image/jpeg"}
        ],
        unread=False,
        triage=None,
    )
    assert detail.from_ == "hugo@example.com"
    assert detail.reply_to == "reply@example.com"
    assert detail.to == "me@example.com, other@example.com"
    assert detail.text == "line one\nline two"
    assert detail.attachments[0].filename == "photo.jpg"


def test_message_detail_serialises_from_by_its_alias() -> None:
    detail = MessageDetail(uid=1, folder="INBOX", **{"from": "a@example.com"})
    assert detail.model_dump(by_alias=True)["from"] == "a@example.com"


@pytest.mark.parametrize(
    "payload",
    [
        {"uid": 1, "folder": "INBOX", "from": "not an address"},
        {"uid": 1, "folder": "INBOX", "reply_to": "a@example.com\r\n"},
        {"uid": 1, "folder": "INBOX", "message_id": "<m\r\n@example.com>"},
        {"uid": 1, "folder": "INBOX", "subject": "Hi\nBcc: x@example.com"},
        {"uid": 1, "folder": "INBOX", "attachments": [{"index": 0, "filename": "f\r\n.txt", "size": 1}]},
    ],
)
def test_invalid_message_details_are_refused(payload: dict) -> None:
    with pytest.raises(ValidationError):
        MessageDetail(**payload)


def test_reply_preview_parses_recipients_and_keeps_the_quote() -> None:
    preview = ReplyPreview(
        to=["Hugo <hugo@example.com>"],
        cc=["copy@example.com"],
        subject="Re: Hello",
        quoted="On Mon, Hugo wrote:\n> the original",
    )
    assert preview.to == ["hugo@example.com"]
    assert preview.cc == ["copy@example.com"]
    assert preview.quoted == "On Mon, Hugo wrote:\n> the original"


@pytest.mark.parametrize(
    "payload",
    [
        {"to": ["not an address"]},
        {"cc": ["a@example.com\n"]},
        {"subject": "Re: Hi\r\nBcc: x@example.com"},
    ],
)
def test_invalid_reply_previews_are_refused(payload: dict) -> None:
    with pytest.raises(ValidationError):
        ReplyPreview(**payload)


def test_mail_preferences_signature_boundaries() -> None:
    assert MailPreferences().signature is None
    longest = MailPreferences(signature="x" * MAX_SIGNATURE_CHARS)
    assert len(longest.signature or "") == MAX_SIGNATURE_CHARS
    multi = MailPreferences(signature="Hugo\n+45 12 34 56 78")
    assert multi.signature == "Hugo\n+45 12 34 56 78"
    with pytest.raises(ValidationError):
        MailPreferences(signature="x" * (MAX_SIGNATURE_CHARS + 1))


# --- SentMail ----------------------------------------------------------------------------------


def test_sent_mail_row_round_trip() -> None:
    mail = SentMail(**_sent_row())
    assert mail.id == 1
    assert mail.to_addrs == ["hugo@example.com"]
    assert mail.cc_addrs == ["copy@example.com"]
    assert mail.kind == "reply"
    assert mail.status == "sent"
    assert mail.saved_to_sent is True
    assert mail.created_at is not None


def test_sent_mail_201_answer_shape() -> None:
    # 03 §3.4 step 9 answers with the recipients, subject, text, message_id, saved_to_sent
    # and origin; the row id and created_at exist only once the row is listed.
    mail = SentMail(
        kind="new",
        origin="android",
        composed_by="person",
        to_addrs=["a@example.com"],
        subject="Hi",
        text="body",
        body_chars=4,
        message_id="<m@example.com>",
        status="sent",
        saved_to_sent=True,
    )
    assert mail.id is None
    assert mail.text == "body"
    assert mail.error is None
    assert mail.created_at is None


@pytest.mark.parametrize("code", sorted(ERROR_MESSAGES))
def test_sent_mail_accepts_every_error_code(code: str) -> None:
    mail = SentMail(**_sent_row(status="failed", error=code, saved_to_sent=False))
    assert mail.error == code


@pytest.mark.parametrize(
    "overrides",
    [
        {"error": "the upstream server said no"},  # a fixed code, never upstream text
        {"status": "queued"},
        {"kind": "delete"},
        {"origin": "email"},
        {"composed_by": "model"},
        {"subject": "Hi\r\nBcc: x@example.com"},
        {"message_id": "<m\r\n@example.com>"},
        {"in_reply_to": "<o\r\n@example.com>"},
        {"original_folder": "INBOX\n"},
        {"to_addrs": ["not an address"]},
        {"body_excerpt": "x" * (MAX_EXCERPT_CHARS + 1)},
        {"body_chars": -1},
        {"latency_ms": -1},
        {"created_at": "not-a-date"},
        {"person_key": "hugo"},  # never exposed by the endpoints: an unknown field
    ],
)
def test_invalid_sent_mail_is_refused(overrides: dict) -> None:
    with pytest.raises(ValidationError):
        SentMail(**_sent_row(**overrides))
