"""The SMTP sender (MC-06): MIME build, envelope, TLS, error codes and log hygiene.

Fakes only: a fake smtplib factory records the command sequence, the envelope and the
exact bytes ``send_message`` transmits (mirroring smtplib's own BytesGenerator flatten).
No real network, SMTP server or mailbox is touched.
"""

from __future__ import annotations

import asyncio
import copy
import io
import logging
import smtplib
import ssl
from email import generator, message_from_bytes, policy
from types import SimpleNamespace

import pytest

from biflok.mailsend.models import ERROR_MESSAGES
from biflok.mailsend.recipients import HeaderValueError
from biflok.mailsend.smtp import MailError, OutgoingMessage, build_message, send

SECRET = "app-password-secret"
CONFIG = {"smtp_host": "smtp.example", "username": "me@home.example"}


def make_spec(**overrides) -> OutgoingMessage:
    base = {
        "from_address": "me@home.example",
        "from_name": "Hugo",
        "to": ["bob@example.com"],
        "cc": ["carl@example.com"],
        "bcc": ["hidden@example.com"],
        "subject": "Héj from Biflok",
        "text": "Hej æøå\nandle linje",
        "message_id": "<fixed-1@home.example>",
        "date": "Mon, 21 Dec 2026 04:56:10 +0000",
        "in_reply_to": "<orig@a.example>",
        "references": "<root@a.example> <orig@a.example>",
    }
    base.update(overrides)
    return OutgoingMessage(**base)


def fake_smtplib(calls, *, fail_on=None, error=None, contexts=None, sent=None):
    """A stand-in for smtplib recording connect/login/send_message and the exact data.

    ``send_message`` mirrors smtplib: it copies the message, deletes Bcc, flattens with
    ``BytesGenerator(..., linesep="\\r\\n")`` and records the result. When ``contexts`` is
    given, every SSL context is kept so a test can prove TLS is verified.
    """
    if contexts is None:
        contexts = []
    if sent is None:
        sent = []

    class Connection:
        def __init__(self, kind):
            self.kind = kind

        def ehlo(self):
            calls.append(("ehlo",))
            if fail_on == "ehlo":
                raise error

        def starttls(self, *, context=None):
            calls.append(("starttls", context is not None))
            contexts.append(("starttls", context))
            if fail_on == "starttls":
                raise error

        def login(self, username, secret):
            calls.append(("login", username, secret))
            if fail_on == "login":
                raise error

        def send_message(self, msg, from_addr=None, to_addrs=None):
            calls.append(
                ("send_message", from_addr, list(to_addrs) if to_addrs is not None else None)
            )
            if fail_on == "send_message":
                raise error
            msg_copy = copy.copy(msg)
            del msg_copy["Bcc"]
            del msg_copy["Resent-Bcc"]
            with io.BytesIO() as buffer:
                generator.BytesGenerator(buffer).flatten(msg_copy, linesep="\r\n")
                data = buffer.getvalue()
            sent.append({
                "from": from_addr,
                "to": list(to_addrs),
                "data": data,
                "message": msg,
            })

        def quit(self):
            calls.append(("quit",))

    def connect(kind, host, port=None, timeout=None, context=None):
        calls.append(("connect", kind, host, port, timeout))
        contexts.append((kind, context))
        if fail_on == "connect":
            raise error
        return Connection(kind)

    return SimpleNamespace(
        SMTP=lambda host, port=None, timeout=None, context=None: connect(
            "SMTP", host, port, timeout, context),
        SMTP_SSL=lambda host, port=None, timeout=None, context=None: connect(
            "SMTP_SSL", host, port, timeout, context),
    )


def assert_verified(context):
    """The TLS checks the server's certificate and hostname (03 §3.3)."""
    assert isinstance(context, ssl.SSLContext)
    assert context.verify_mode == ssl.CERT_REQUIRED
    assert context.check_hostname is True


def test_send_records_envelope_and_returns_the_exact_bytes_sent():
    calls, contexts, sent = [], [], []
    data = asyncio.run(send(
        CONFIG, SECRET, make_spec(),
        factory=fake_smtplib(calls, contexts=contexts, sent=sent),
    ))
    assert len(sent) == 1
    record = sent[0]
    assert record["from"] == "me@home.example"
    assert record["to"] == [
        "bob@example.com", "carl@example.com", "hidden@example.com",
    ]
    assert isinstance(data, bytes)
    assert data == record["data"]
    assert data == record["message"].as_bytes()
    assert data.startswith(b"From: ")
    assert b"\r\n" in data
    assert data.endswith(b"\r\n")

    parsed = message_from_bytes(data, policy=policy.default)
    assert str(parsed["From"]) == "Hugo <me@home.example>"
    assert str(parsed["To"]) == "bob@example.com"
    assert str(parsed["Cc"]) == "carl@example.com"
    assert str(parsed["Subject"]) == "Héj from Biflok"
    assert str(parsed["Date"]) == "Mon, 21 Dec 2026 04:56:10 +0000"
    assert str(parsed["Message-ID"]) == "<fixed-1@home.example>"
    assert str(parsed["In-Reply-To"]) == "<orig@a.example>"
    assert str(parsed["References"]) == "<root@a.example> <orig@a.example>"
    assert parsed["X-Biflok"] is None
    assert parsed.get("Auto-Submitted") is None
    assert parsed["Bcc"] is None
    assert record["message"]["Bcc"] is None
    assert parsed.get_content_type() == "text/plain"
    assert parsed.get_content_charset() == "utf-8"
    assert parsed.get_content().replace("\r\n", "\n") == "Hej æøå\nandle linje\n"

    assert calls[0] == ("connect", "SMTP_SSL", "smtp.example", 465, 30)
    assert calls[1] == ("ehlo",)
    assert calls[2] == ("login", "me@home.example", SECRET)
    assert calls[3][0] == "send_message"
    assert calls[-1] == ("quit",)
    (kind, context) = contexts[0]
    assert kind == "SMTP_SSL"
    assert_verified(context)


def test_bcc_is_in_the_envelope_but_never_in_the_data_or_headers():
    calls, sent = [], []
    data = asyncio.run(send(
        CONFIG, SECRET, make_spec(bcc=["hidden@example.com", "hidden2@example.com"]),
        factory=fake_smtplib(calls, sent=sent),
    ))
    assert sent[0]["to"][-2:] == ["hidden@example.com", "hidden2@example.com"]
    assert b"hidden@example.com" not in data
    assert b"hidden2@example.com" not in data
    assert b"Bcc" not in data
    assert b"bcc" not in data.lower()


def test_starttls_upgrades_with_a_verified_context_before_login():
    calls, contexts, sent = [], [], []
    config = {**CONFIG, "smtp_port": 587, "smtp_security": "starttls"}
    data = asyncio.run(send(
        config, SECRET, make_spec(),
        factory=fake_smtplib(calls, contexts=contexts, sent=sent),
    ))
    assert data == sent[0]["data"]
    assert calls[:4] == [
        ("connect", "SMTP", "smtp.example", 587, 30),
        ("ehlo",),
        ("starttls", True),
        ("login", "me@home.example", SECRET),
    ]
    assert calls[4][0] == "send_message"
    assert calls[-1] == ("quit",)
    assert contexts[0] == ("SMTP", None)
    stage, context = contexts[1]
    assert stage == "starttls"
    assert_verified(context)


def test_starttls_login_happens_after_the_tls_upgrade():
    calls = []
    config = {**CONFIG, "smtp_port": 587, "smtp_security": "starttls"}
    asyncio.run(send(config, SECRET, make_spec(), factory=fake_smtplib(calls)))
    order = [call[0] for call in calls]
    assert order.index("starttls") < order.index("login") < order.index("send_message")


def test_ssl_uses_a_verified_default_context():
    calls, contexts = [], []
    asyncio.run(send(
        {**CONFIG, "smtp_security": "ssl"}, SECRET, make_spec(),
        factory=fake_smtplib(calls, contexts=contexts),
    ))
    stage, context = contexts[0]
    assert stage == "SMTP_SSL"
    assert_verified(context)
    assert not any(call == ("starttls", True) for call in calls)


@pytest.mark.parametrize(
    ("stage", "error", "code", "security"),
    [
        pytest.param(
            "connect", OSError("no route fixture-text"), "smtp_unreachable", "ssl",
            id="connect-oserror",
        ),
        pytest.param(
            "connect", TimeoutError("connect timed out fixture-text"), "smtp_timeout", "ssl",
            id="connect-timeout",
        ),
        pytest.param(
            "starttls", ssl.SSLError("certificate verify failed fixture-text"),
            "smtp_tls_failed", "starttls", id="starttls-sslerror",
        ),
        pytest.param(
            "starttls", smtplib.SMTPNotSupportedError("fixture-text starttls unsupported"),
            "smtp_tls_failed", "starttls", id="starttls-not-supported",
        ),
        pytest.param(
            "login",
            smtplib.SMTPAuthenticationError(
                535, f"fixture-text bad login {SECRET}".encode()
            ),
            "smtp_auth_failed", "ssl", id="login-auth-failed",
        ),
        pytest.param(
            "send_message",
            smtplib.SMTPRecipientsRefused(
                {"bob@example.com": (550, b"no such user fixture-text")}
            ),
            "smtp_refused_recipient", "ssl", id="recipients-refused",
        ),
        pytest.param(
            "send_message", smtplib.SMTPDataError(554, b"rejected fixture-text"),
            "smtp_rejected", "ssl", id="data-rejected",
        ),
        pytest.param(
            "ehlo", smtplib.SMTPHeloError(500, b"helo refused fixture-text"),
            "smtp_rejected", "ssl", id="helo-rejected",
        ),
        pytest.param(
            "send_message", smtplib.SMTPServerDisconnected("gone fixture-text"),
            "smtp_unreachable", "ssl", id="server-disconnected",
        ),
        pytest.param(
            "send_message", TimeoutError("send timed out fixture-text"),
            "smtp_timeout", "ssl", id="send-timeout",
        ),
    ],
)
def test_each_error_class_maps_to_its_fixed_code(stage, error, code, security):
    calls = []
    config = {**CONFIG, "smtp_security": security}
    with pytest.raises(MailError) as caught:
        asyncio.run(send(
            config, SECRET, make_spec(),
            factory=fake_smtplib(calls, fail_on=stage, error=error),
        ))
    failure = caught.value
    assert failure.code == code
    assert failure.message == ERROR_MESSAGES[code]
    assert str(failure) == ERROR_MESSAGES[code]
    # Never the server's text, the secret or an address in the error.
    for forbidden in ("fixture-text", SECRET, "bob@example.com"):
        assert forbidden not in str(failure)
        assert forbidden not in failure.message
        assert forbidden not in repr(failure.args)
    if stage == "connect":
        assert calls == [("connect", "SMTP_SSL", "smtp.example", 465, 30)]
    else:
        assert calls[-1] == ("quit",)


def test_no_secret_body_addresses_or_subject_reaches_any_log_record(caplog):
    caplog.set_level(logging.DEBUG)
    calls, sent = [], []
    asyncio.run(send(
        CONFIG, SECRET, make_spec(),
        factory=fake_smtplib(calls, sent=sent),
    ))
    auth_error = smtplib.SMTPAuthenticationError(
        535, f"fixture server text echoes {SECRET}".encode()
    )
    with pytest.raises(MailError):
        asyncio.run(send(
            CONFIG, SECRET, make_spec(),
            factory=fake_smtplib([], fail_on="login", error=auth_error),
        ))

    logged = caplog.text
    for forbidden in (
        SECRET,
        "Hej æøå",
        "andle linje",
        "bob@example.com",
        "carl@example.com",
        "hidden@example.com",
        "me@home.example",
        "Héj from Biflok",
        "fixture server text echoes",
        "fixed-1@home.example",
    ):
        assert forbidden not in logged
    # The logs that do exist carry only counts, codes and timings.
    assert "mail smtp sent: recipients=3" in logged
    assert "mail smtp failed: code=smtp_auth_failed recipients=3" in logged
    smtp_records = [r for r in caplog.records if r.name == "biflok.mailsend.smtp"]
    assert len(smtp_records) == 2
    levels = {record.levelno for record in smtp_records}
    assert logging.INFO in levels
    assert logging.WARNING in levels


@pytest.mark.parametrize(
    ("field_name", "value"),
    [
        ("subject", "Re: hej\r\nBcc: evil@example.com"),
        ("subject", "Re: hej\nBcc: evil@example.com"),
        ("from_name", "Hugo\nX-Injected: yes"),
        ("from_name", "Hugo\rX-Injected: yes"),
        ("in_reply_to", "<a@b.example>\rX-Injected: yes"),
        ("references", "<a@b.example>\n<evil@example.com>"),
        ("message_id", "<id@b.example>\n"),
        ("date", "Mon,\r\n 21 Dec 2026 00:00:00 +0000"),
    ],
)
def test_cr_or_lf_in_a_header_value_is_refused_before_any_smtp_connection(
    field_name, value,
):
    calls, sent = [], []
    with pytest.raises(HeaderValueError):
        asyncio.run(send(
            CONFIG, SECRET, make_spec(**{field_name: value}),
            factory=fake_smtplib(calls, sent=sent),
        ))
    assert calls == []
    assert sent == []


@pytest.mark.parametrize("field_name", ["to", "cc", "bcc"])
@pytest.mark.parametrize(
    "bad_value",
    [
        "a@b.example\r\nBcc: evil@example.com",
        "a@b.example\nBcc: evil@example.com",
        "a@b.example\rX: y",
    ],
)
def test_cr_or_lf_in_a_recipient_is_refused_before_any_smtp_connection(
    field_name, bad_value,
):
    calls, sent = [], []
    with pytest.raises(ValueError):
        asyncio.run(send(
            CONFIG, SECRET, make_spec(**{field_name: [bad_value]}),
            factory=fake_smtplib(calls, sent=sent),
        ))
    assert calls == []
    assert sent == []


@pytest.mark.parametrize(
    ("composed_by", "posted"),
    [("person", False), ("postmaster", True)],
)
def test_x_biflok_postmaster_only_when_composed_by_postmaster_and_no_auto_submitted(
    composed_by, posted,
):
    calls, sent = [], []
    data = asyncio.run(send(
        CONFIG, SECRET, make_spec(composed_by=composed_by),
        factory=fake_smtplib(calls, sent=sent),
    ))
    parsed = message_from_bytes(data, policy=policy.default)
    if posted:
        assert str(parsed["X-Biflok"]) == "postmaster"
        assert b"X-Biflok: postmaster" in data
    else:
        assert parsed["X-Biflok"] is None
        assert b"X-Biflok" not in data
    assert parsed.get("Auto-Submitted") is None
    assert b"Auto-Submitted" not in data


def test_build_message_generates_message_id_and_date_and_plain_from_without_a_name():
    message = build_message(make_spec(
        from_name=None,
        message_id=None,
        date=None,
        cc=[],
        bcc=[],
        in_reply_to=None,
        references=None,
    ))
    assert str(message["From"]) == "me@home.example"
    assert str(message["To"]) == "bob@example.com"
    assert message["Cc"] is None
    assert message["Bcc"] is None
    assert message["In-Reply-To"] is None
    assert message["References"] is None
    assert message["X-Biflok"] is None
    assert message["Auto-Submitted"] is None
    message_id = str(message["Message-ID"])
    assert message_id.startswith("<") and message_id.endswith("@home.example>")
    assert str(message["Date"]).endswith("+0000")
    assert message.get_content_type() == "text/plain"
    assert message.get_content_charset() == "utf-8"


@pytest.mark.parametrize(
    ("config", "secret"),
    [
        ({}, SECRET),
        ({"smtp_host": "smtp.example"}, SECRET),
        ({"smtp_host": "smtp.example", "username": "me"}, ""),
        ({"smtp_host": "smtp.example", "username": "me"}, "   "),
    ],
)
def test_missing_smtp_configuration_or_secret_raises_smtp_not_configured(config, secret):
    calls = []
    with pytest.raises(MailError) as caught:
        asyncio.run(send(
            config, secret, make_spec(), factory=fake_smtplib(calls),
        ))
    assert caught.value.code == "smtp_not_configured"
    assert caught.value.message == ERROR_MESSAGES["smtp_not_configured"]
    assert calls == []
