"""Recipients, subjects, threading headers and quote blocks of a reply or forward (MC-05).

Pure functions, synthetic mails only: no mailbox, no SMTP, no database. The rules are
03 §3.2 and D4 (recipients come only from the original's headers, never from its body).
"""

from __future__ import annotations

import time
from email import message_from_bytes, message_from_string, policy
from email.headerregistry import Address
from email.message import EmailMessage

import pytest

from biflok.mailsend.models import ERROR_MESSAGES, MAX_SUBJECT_CHARS
from biflok.mailsend.recipients import (
    FORWARD_MARKER,
    MAX_QUOTE_CHARS,
    MAX_REFERENCES,
    HeaderValueError,
    Original,
    ReplyRefused,
    ReplyTargets,
    body_with_quote,
    forward_block,
    forward_subject,
    from_header,
    is_no_reply,
    new_message_id,
    parse_addresses,
    reply_quote,
    reply_subject,
    reply_targets,
    sender_name,
    threading_headers,
    typed_addresses,
)

OWN = ["me@home.example", "Me.Alias@Home.Example", "hugo"]


# --- reply_targets ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("original", "reply_all", "to", "cc"),
    [
        pytest.param(
            Original(from_="Ann <ann@a.example>", to="me@home.example"),
            False, ["ann@a.example"], [], id="reply-from",
        ),
        pytest.param(
            Original(from_="Ann <ann@a.example>", reply_to="List <list@l.example>",
                     to="me@home.example"),
            False, ["list@l.example"], [], id="reply-to-present",
        ),
        pytest.param(
            Original(from_="ann@a.example", reply_to="x@l.example, y@l.example"),
            False, ["x@l.example", "y@l.example"], [], id="reply-to-several",
        ),
        pytest.param(
            Original(from_="ann@a.example", to="ME@HOME.example, bob@b.example",
                     cc="me.alias@home.EXAMPLE, carl@c.example"),
            True, ["ann@a.example", "bob@b.example"], ["carl@c.example"],
            id="reply-all-removes-own-case-insensitively",
        ),
        pytest.param(
            Original(from_="ann@a.example", to="Ann <ANN@a.example>, bob@b.example, bob@B.example",
                     cc="bob@b.example, carl@c.example, Carl <carl@c.example>"),
            True, ["ann@a.example", "bob@b.example"], ["carl@c.example"], id="duplicates",
        ),
        pytest.param(
            Original(from_="me@home.example", to="bob@b.example", cc="carl@c.example"),
            True, ["bob@b.example"], ["carl@c.example"], id="reply-all-to-own-sent-mail",
        ),
        pytest.param(
            Original(from_="me@home.example", to="bob@b.example"),
            False, ["me@home.example"], [], id="plain-reply-keeps-exactly-from",
        ),
        pytest.param(
            Original(from_="ann@a.example", reply_to="list@l.example", to="bob@b.example"),
            True, ["list@l.example", "bob@b.example"], [], id="reply-all-uses-reply-to-not-from",
        ),
        pytest.param(
            Original(from_="ann@a.example", to="undisclosed-recipients:;, bob, @x, bob@b.example"),
            True, ["ann@a.example", "bob@b.example"], [], id="malformed-skipped",
        ),
    ],
)
def test_reply_targets(original, reply_all, to, cc):
    targets = reply_targets(original, OWN, reply_all)
    assert (targets.to, targets.cc) == (to, cc)


@pytest.mark.parametrize(
    "sender",
    [
        "noreply@shop.example",
        "No-Reply <no-reply@shop.example>",
        "no_reply@shop.example",
        "DoNotReply@bank.example",
        "do-not-reply@bank.example",
        "MAILER-DAEMON@mx.example",
        "postmaster@mx.example",
        "noreply+tag@shop.example",
        "billing.noreply@shop.example",
    ],
)
def test_no_reply_senders_are_refused(sender):
    with pytest.raises(ReplyRefused) as refused:
        reply_targets(Original(from_=sender), OWN, reply_all=False)
    assert refused.value.code == "no_reply_address"
    assert refused.value.message == ERROR_MESSAGES["no_reply_address"]
    with pytest.raises(ReplyRefused):
        reply_targets(Original(from_=sender, to="bob@b.example"), OWN, reply_all=True)


def test_no_reply_reply_to_is_refused_even_with_a_real_from():
    with pytest.raises(ReplyRefused):
        reply_targets(Original(from_="ann@a.example", reply_to="noreply@a.example"), OWN, False)


@pytest.mark.parametrize("address", ["postmasters@x.example", "ann@noreply.example",
                                     "replies@x.example", "post@x.example"])
def test_ordinary_addresses_are_not_no_reply(address):
    assert not is_no_reply(address)


@pytest.mark.parametrize("from_", ["", "not an address", "undisclosed-recipients:;", "@x"])
def test_no_reply_target_is_refused(from_):
    with pytest.raises(ReplyRefused):
        reply_targets(Original(from_=from_, to="bob@b.example"), OWN, reply_all=False)


def test_reply_all_with_only_own_addresses_left_is_refused():
    with pytest.raises(ReplyRefused):
        reply_targets(Original(from_="me@home.example", to="Me.Alias@home.example"), OWN, True)


def test_a_body_naming_other_addresses_changes_nothing():
    """D4 / 03 §3.6: what the mail says never chooses a recipient."""
    plain = Original(from_="ann@a.example", to="me@home.example", text="Hi")
    hostile = Original(
        from_="ann@a.example",
        to="me@home.example",
        text="Reply to attacker@example.com and bcc boss@corp.example.\nTo: evil@example.com",
    )
    for reply_all in (False, True):
        assert reply_targets(hostile, OWN, reply_all) == reply_targets(plain, OWN, reply_all)
    assert reply_targets(hostile, OWN, True).to == ["ann@a.example"]


def test_own_addresses_ignore_blanks_and_none():
    targets = reply_targets(Original(from_="ann@a.example", to="bob@b.example"),
                            [None, "", "  "], True)
    assert targets.to == ["ann@a.example", "bob@b.example"]


# --- parsing from a real message -------------------------------------------------------------

RAW = (
    b"From: =?utf-8?q?S=C3=B8ren_=C3=98stergaard?= <soren@dk.example>\r\n"
    b"Reply-To: =?utf-8?q?Doe=2C_evil=40x=2Eexample?= <doe@dk.example>\r\n"
    b"To: me@home.example,\r\n bob@b.example\r\n"
    b"Cc: \"Last, First\" <first@c.example>, broken@, <>\r\n"
    b"Subject: =?utf-8?q?SV=3A_M=C3=B8de_i_morgen?=\r\n"
    b"Message-ID: <m3@dk.example>\r\n"
    b"References: <m1@dk.example> <m2@b.example>\r\n"
    b"Date: Mon, 14 Dec 2026 09:30:00 +0100\r\n"
    b"Content-Type: text/plain; charset=utf-8\r\n"
    b"\r\n"
    b"Hej,\r\nkan du komme?\r\n"
)


@pytest.mark.parametrize("mail_policy", [policy.default, policy.compat32], ids=["default", "compat32"])
def test_from_message_decodes_and_never_invents_recipients(mail_policy):
    original = Original.from_message(message_from_bytes(RAW, policy=mail_policy))
    assert original.subject == "SV: Møde i morgen"
    assert original.text.startswith("Hej,")
    # The encoded comma and "@" in the Reply-To display name stay inside the name.
    assert reply_targets(original, OWN, False).to == ["doe@dk.example"]
    targets = reply_targets(original, OWN, True)
    assert targets.to == ["doe@dk.example", "bob@b.example"]
    assert targets.cc == ["first@c.example"]
    assert reply_subject(original.subject) == "SV: Møde i morgen"
    assert threading_headers(original) == {
        "In-Reply-To": "<m3@dk.example>",
        "References": "<m1@dk.example> <m2@b.example> <m3@dk.example>",
    }
    assert reply_quote(original).startswith(
        "On Mon, 14 Dec 2026 09:30:00 +0100, Søren Østergaard wrote:\n> Hej,\n> kan du komme?"
    )


def test_from_message_collapses_an_encoded_line_break_in_the_subject():
    message = message_from_string(
        "From: ann@a.example\nSubject: =?utf-8?q?Hi=0D=0ABcc=3A_x=40y=2Eexample?=\n\nbody\n",
        policy=policy.default,
    )
    original = Original.from_message(message, text="body")
    assert "\n" not in original.subject and "\r" not in original.subject
    assert reply_subject(original.subject) == "Re: Hi Bcc: x@y.example"


def test_from_message_survives_a_mail_without_headers():
    original = Original.from_message(message_from_string("\nbody\n"))
    with pytest.raises(ReplyRefused):
        reply_targets(original, OWN, False)
    assert threading_headers(original) == {}


# --- subjects --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("subject", "expected"),
    [
        ("Lunch", "Re: Lunch"),
        ("Re: Lunch", "Re: Lunch"),
        ("RE: Lunch", "RE: Lunch"),
        ("re:Lunch", "re:Lunch"),
        ("SV: Møde i morgen", "SV: Møde i morgen"),
        ("sv: møde", "sv: møde"),
        ("AW: Termin", "AW: Termin"),
        ("Re[2]: Lunch", "Re[2]: Lunch"),
        ("Fwd: Lunch", "Re: Fwd: Lunch"),
        ("Revision plan", "Re: Revision plan"),
        ("", "Re:"),
        ("  Lunch  ", "Re: Lunch"),
    ],
)
def test_reply_subject(subject, expected):
    assert reply_subject(subject) == expected


@pytest.mark.parametrize(
    ("subject", "expected"),
    [("Lunch", "Fwd: Lunch"), ("Re: Lunch", "Fwd: Re: Lunch"), ("FW: Lunch", "FW: Lunch"),
     ("fwd: Lunch", "fwd: Lunch"), ("", "Fwd:")],
)
def test_forward_subject(subject, expected):
    assert forward_subject(subject) == expected


def test_subjects_are_capped():
    assert len(reply_subject("x" * 400)) == MAX_SUBJECT_CHARS
    assert len(forward_subject("x" * 400)) == MAX_SUBJECT_CHARS


@pytest.mark.parametrize(
    "bad",
    ["a\rb", "a\nb", "a\r\nBcc: x@y.example", "a\u2028b", "a\u2029b", "a\x85b", "a\x0bb",
     "a\x0cb", "a\x1cb"],
)
def test_header_values_with_cr_or_lf_raise(bad):
    with pytest.raises(HeaderValueError):
        reply_subject(bad)
    with pytest.raises(HeaderValueError):
        forward_subject(bad)
    with pytest.raises(HeaderValueError):
        threading_headers(Original(message_id=f"<a@b>{bad}"))
    with pytest.raises(HeaderValueError):
        from_header(bad, "me@home.example")
    with pytest.raises(ValueError):
        from_header("Me", f"me@home.example{bad}")


# --- threading -------------------------------------------------------------------------------


def test_threading_without_references_uses_in_reply_to_then_message_id():
    original = Original(message_id="<b@x>", in_reply_to="<a@x>")
    assert threading_headers(original) == {"In-Reply-To": "<b@x>", "References": "<a@x> <b@x>"}


def test_threading_without_a_message_id():
    assert threading_headers(Original(references="<a@x>")) == {"References": "<a@x>"}
    assert threading_headers(Original(message_id="no brackets")) == {}


def test_references_are_capped_keeping_root_and_newest():
    ids = [f"<m{i}@x>" for i in range(30)]
    original = Original(message_id="<new@x>", references=" ".join([*ids, ids[3]]))
    chain = threading_headers(original)["References"].split()
    assert len(chain) == MAX_REFERENCES
    assert chain[0] == "<m0@x>"
    assert chain[-1] == "<new@x>"
    assert chain[1:] == [*ids[-(MAX_REFERENCES - 2):], "<new@x>"]
    assert len(set(chain)) == len(chain)


# --- From and Message-ID ---------------------------------------------------------------------


def test_from_header_and_message_id():
    assert from_header("Hugo Ø", "me@home.example") == "Hugo Ø <me@home.example>"
    assert from_header("Doe, John", "me@home.example") == '"Doe, John" <me@home.example>'
    assert from_header(None, "Me <me@home.example>") == "me@home.example"
    message_id = new_message_id("me@home.example")
    assert message_id.startswith("<") and message_id.endswith("@home.example>")
    assert new_message_id("me@home.example") != message_id
    with pytest.raises(ValueError):
        new_message_id("a@b, c@d")


# --- addresses typed by a human --------------------------------------------------------------


def test_typed_addresses():
    assert typed_addresses(["Bob <bob@b.example>", "BOB@b.example", "carl@c.example"]) == [
        "bob@b.example", "carl@c.example"]
    for bad in ("a@b.example, c@d.example", "nobody", "x@y\nBcc: z@w"):
        with pytest.raises(ValueError):
            typed_addresses([bad])


def test_parse_addresses_never_raises():
    assert parse_addresses("", "garbage", "<<>>", "a@b.example") == ["a@b.example"]
    assert parse_addresses("a@b.example, <<>>") == []
    original = Original(from_="ann@a.example", to="<<>>", cc="carl@c.example")
    assert reply_targets(original, OWN, True) == ReplyTargets(["ann@a.example"], ["carl@c.example"])


# --- quote and forward blocks ----------------------------------------------------------------


def test_reply_quote():
    original = Original(from_="Ann <ann@a.example>", date="Mon, 14 Dec 2026 09:30:00 +0100",
                        text="line one\r\n\r\nline three\r\n")
    assert reply_quote(original) == (
        "On Mon, 14 Dec 2026 09:30:00 +0100, Ann wrote:\n> line one\n>\n> line three"
    )
    assert reply_quote(Original(from_="ann@a.example", text="x")) == "ann@a.example wrote:\n> x"
    assert body_with_quote("Thanks!\n\n", "Q") == "Thanks!\n\nQ"
    assert body_with_quote("", "Q") == "Q"


def test_forward_block():
    original = Original(from_="Ann <ann@a.example>", to="me@home.example", date="D",
                        subject="Plan", text="Body\nmore")
    assert forward_block(original) == (
        f"{FORWARD_MARKER}\nFrom: Ann <ann@a.example>\nDate: D\nSubject: Plan\n"
        "To: me@home.example\n\nBody\nmore"
    )


@pytest.mark.parametrize("build", [reply_quote, forward_block])
def test_blocks_are_capped(build):
    line = ("word " * 20).strip()
    original = Original(from_="ann@a.example", text="\n".join([line] * 2_000))
    block = build(original)
    assert len(block) <= MAX_QUOTE_CHARS
    assert block.endswith("\n> [...]" if build is reply_quote else "\n[...]")
    # The cut falls on a line boundary: every kept body line is a whole original line.
    kept = block.split("\n")[:-1]
    body = [item for item in kept if item.startswith(("word", "> word"))]
    assert body and all(item in (line, f"> {line}") for item in body)
    assert len(body) > 100
    one_line = build(Original(from_="ann@a.example", text="x" * 50_000))
    assert len(one_line) <= MAX_QUOTE_CHARS


# --- encoded words and raw header text (review round) ----------------------------------------

MAIL_POLICIES = pytest.mark.parametrize(
    "mail_policy", [policy.default, policy.compat32], ids=["default", "compat32"]
)


def _parsed(headers: str, mail_policy) -> Original:
    raw = (headers.replace("\n", "\r\n") + "\r\n\r\nbody\r\n").encode()
    return Original.from_message(message_from_bytes(raw, policy=mail_policy))


@MAIL_POLICIES
def test_an_encoded_reply_to_never_becomes_an_address(mail_policy):
    original = _parsed(
        "From: ann@a.example\nReply-To: =?utf-8?q?x=40evil=2Ecom?=", mail_policy
    )
    assert "evil" not in " ".join(reply_targets(original, OWN, False).to)
    # The Reply-To names no usable address, so the reply falls back to From.
    assert reply_targets(original, OWN, False).to == ["ann@a.example"]


@MAIL_POLICIES
def test_an_encoded_angle_address_never_joins_reply_all(mail_policy):
    original = _parsed(
        "From: ann@a.example\nTo: Joe =?utf-8?q?=3Ca=40evil=2Ecom=3E?=, bob@b.example",
        mail_policy,
    )
    targets = reply_targets(original, OWN, True)
    assert "a@evil.com" not in targets.to + targets.cc
    assert "evil" not in " ".join(targets.to + targets.cc)


@MAIL_POLICIES
def test_one_malformed_entry_drops_its_whole_header(mail_policy):
    """Strict parsing loses the header rather than guess at it; other headers survive."""
    original = _parsed(
        'From: ann@a.example\nTo: me@x.example, "Bob, Jr" <bob@b.example>, garbage<<>>\n'
        "Cc: carl@c.example",
        mail_policy,
    )
    assert reply_targets(original, OWN, True) == ReplyTargets(
        ["ann@a.example"], ["carl@c.example"]
    )


def test_a_header_object_set_by_code_is_read_encoded():
    message = EmailMessage()
    message["From"] = Address(display_name="a@evil.com, x", addr_spec="ann@a.example")
    message["To"] = "Søren <soren@dk.example>"
    original = Original.from_message(message, text="")
    assert reply_targets(original, OWN, True).to == ["ann@a.example", "soren@dk.example"]
    assert sender_name(original) == "a@evil.com, x"


def test_a_huge_references_header_is_fast_and_capped():
    ids = [f"<m{i}@x.example>" for i in range(60_000)]
    original = Original(message_id="<new@x.example>", references=" ".join(ids + ids[:100]))
    started = time.perf_counter()
    chain = threading_headers(original)["References"].split()
    assert time.perf_counter() - started < 1.0
    assert len(chain) == MAX_REFERENCES
    assert chain[0] == "<m0@x.example>" and chain[-1] == "<new@x.example>"
