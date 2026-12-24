"""The SMTP sender: build the MIME mail, send it, return the exact bytes sent (MC-06).

Implements ``mail-client-plan/03-sending-and-safety.md`` §3.2 and §3.3. The MIME mail is
plain text in UTF-8, built once with :mod:`email.headerregistry` through
:func:`~.recipients.from_header`, so no header value can fold or inject a line. A CR or LF
in any header-bound value raises :class:`~.recipients.HeaderValueError` before any SMTP
connection is opened.

Sending uses stdlib :mod:`smtplib` in ``asyncio.to_thread`` (D2):

- security ``ssl``: ``smtplib.SMTP_SSL`` with :func:`ssl.create_default_context`
  (certificate and hostname verified — never an unverified context);
- security ``starttls``: ``smtplib.SMTP`` then ``starttls()`` with a fresh
  :func:`ssl.create_default_context`.

Both use a 30 s timeout. LOGIN takes the account's ``username`` and its secret; the IMAP
settings are reused (D1). ``send_message`` gets the explicit envelope sender and the explicit
envelope recipients ``to + cc + bcc``. The Bcc header is never put on the message, so it
cannot appear in the bytes, while its addresses are still in the envelope.

Public API::

    MailError(code, message)                # fixed 03 §3.7 code and text, never upstream text
    OutgoingMessage                         # frozen dataclass: the mail to build and send
    build_message(spec) -> EmailMessage     # pure MIME build; validates headers before sending
    async send(config, secret, spec, *, factory=None) -> bytes  # the exact bytes sent

``factory`` is the injectable smtplib module/stand-in for tests; it only needs ``SMTP`` and
``SMTP_SSL``. The default is the stdlib :mod:`smtplib`, and tests pass fakes only — no real
network or SMTP server is ever touched here.

Logs at INFO/WARNING carry counts, codes and timings only: never the secret, an address,
the subject, the body, the server's own text or any exception message. Failures raise
:class:`MailError` carrying only a fixed code and its 03 §3.7 message.
"""

from __future__ import annotations

import asyncio
import logging
import smtplib
import ssl
import time
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email import policy
from email.message import EmailMessage, Message
from email.utils import format_datetime
from typing import Any

from ..accounts import SMTP_TIMEOUT, smtp_port, smtp_security
from .models import ERROR_MESSAGES, ComposedBy, ErrorCode, _plain_address
from .recipients import (
    LINE_BREAKS,
    HeaderValueError,
    from_header,
    new_message_id,
)

logger = logging.getLogger(__name__)

SMTP_TIMEOUT_SECONDS = SMTP_TIMEOUT


class MailError(Exception):
    """A fixed 03 §3.7 error code with its Biflok-written message, never server text."""

    def __init__(self, code: ErrorCode) -> None:
        self.code = code
        self.message = ERROR_MESSAGES[code]
        super().__init__(self.message)


@dataclass(frozen=True)
class OutgoingMessage:
    """The mail Biflok is about to send (03 §3.2): headers, body text and envelope.

    ``to``, ``cc`` and ``bcc`` are plain addresses. ``bcc`` goes into the SMTP envelope
    only and never into a header (03 §3.3). ``message_id`` and ``date`` are generated when
    left as ``None``; ``in_reply_to`` and ``references`` are set only when known.
    ``composed_by == "postmaster"`` adds ``X-Biflok: postmaster``; ``Auto-Submitted`` is
    never set, because a reply the person asked for is a personal reply.
    """

    from_address: str
    to: list[str]
    subject: str
    text: str
    cc: list[str] = field(default_factory=list)
    bcc: list[str] = field(default_factory=list)
    from_name: str | None = None
    message_id: str | None = None
    date: str | None = None
    in_reply_to: str | None = None
    references: str | None = None
    composed_by: ComposedBy = "person"


def _plain(addresses: list[str]) -> list[str]:
    """Normalise the recipient addresses to plain addresses; bad ones raise ValueError."""
    return [_plain_address(address) for address in addresses]


def _check_header(name: str, value: str) -> str:
    """Refuse a CR or LF in a header-bound value before any message is built (03 §3.2)."""
    if any(character in LINE_BREAKS for character in value):
        raise HeaderValueError(f"header {name} must not contain a line break")
    return value


def build_message(spec: OutgoingMessage) -> EmailMessage:
    """Build the plain-text UTF-8 :class:`EmailMessage` from ``spec`` (03 §3.2, §3.3).

    Every header value is validated here — CR/LF raises :class:`HeaderValueError` (or
    ``ValueError`` for a malformed address), before ``send`` opens any connection. The
    message is built with :data:`email.policy.SMTP` (CRLF line endings) so its
    :meth:`EmailMessage.as_bytes` is exactly what ``smtplib`` sends. No Bcc header is
    added; the envelope keeps the Bcc addresses in :func:`send`.
    """
    to = _plain(list(spec.to))
    cc = _plain(list(spec.cc))
    bcc = _plain(list(spec.bcc))
    if not (to or cc or bcc):
        raise ValueError("a mail needs at least one recipient")
    if spec.composed_by not in ("person", "postmaster"):
        raise ValueError("composed_by must be person or postmaster")

    from_value = from_header(spec.from_name, spec.from_address)
    subject = _check_header("Subject", spec.subject)
    date = (
        _check_header("Date", spec.date)
        if spec.date
        else format_datetime(datetime.now(UTC))
    )
    message_id = (
        _check_header("Message-ID", spec.message_id)
        if spec.message_id
        else new_message_id(spec.from_address)
    )
    in_reply_to = _check_header("In-Reply-To", spec.in_reply_to or "")
    references = _check_header("References", spec.references or "")

    message = EmailMessage(policy=policy.SMTP)
    message["From"] = from_value
    if to:
        message["To"] = ", ".join(to)
    if cc:
        message["Cc"] = ", ".join(cc)
    message["Subject"] = subject
    message["Date"] = date
    message["Message-ID"] = message_id
    if in_reply_to:
        message["In-Reply-To"] = in_reply_to
    if references:
        message["References"] = references
    if spec.composed_by == "postmaster":
        message["X-Biflok"] = "postmaster"
    # Plain text only, encoded UTF-8 (D8, 03 §3.2); the body keeps its newlines.
    message.set_content(spec.text, subtype="plain", charset="utf-8")
    return message


def serialize(message: EmailMessage) -> bytes:
    """The exact bytes ``smtplib.SMTP.send_message`` transmits for ``message``.

    ``message`` is built with :data:`email.policy.SMTP` (CRLF line endings) and carries no
    Bcc header, so :meth:`EmailMessage.as_bytes` matches smtplib's own
    ``BytesGenerator(...).flatten(message, linesep="\\r\\n")`` byte for byte.
    """
    return message.as_bytes()


def _deliver(
    factory: Any,
    config: dict,
    secret: str,
    from_address: str,
    message: Message,
    envelope: list[str],
) -> None:
    """Connect, secure, LOGIN and ``send_message``; blocking, so it runs in a thread."""
    host = str(config.get("smtp_host") or "").strip()
    username = config["username"]
    port = smtp_port(config)
    security = smtp_security(config)

    if security == "starttls":
        client = factory.SMTP(host, port, timeout=SMTP_TIMEOUT_SECONDS)
    else:
        client = factory.SMTP_SSL(
            host, port, timeout=SMTP_TIMEOUT_SECONDS,
            context=ssl.create_default_context(),
        )
    try:
        client.ehlo()
        if security == "starttls":
            client.starttls(context=ssl.create_default_context())
        client.login(username, secret)
        # Explicit envelope: sender and to + cc + bcc. Bcc is never a header.
        client.send_message(
            message,
            from_addr=from_address,
            to_addrs=envelope,
        )
    finally:
        with suppress(Exception):
            client.quit()


async def send(
    config: dict,
    secret: str,
    spec: OutgoingMessage,
    *,
    factory: Any = None,
) -> bytes:
    """Send ``spec`` over SMTP and return the exact bytes sent (03 §3.3).

    ``config`` is the account config (``smtp_host``, ``smtp_port``, ``smtp_security``,
    ``username``); ``secret`` is the account's stored secret. ``factory`` is the injectable
    smtplib stand-in for tests (defaults to the stdlib :mod:`smtplib`).

    Raises :class:`HeaderValueError` or ``ValueError`` for an invalid header/address
    before any connection, and :class:`MailError` with one of the six fixed 03 §3.3 codes
    for a transport failure. Never logs or returns server text, the secret, addresses,
    the subject or the body.
    """
    message = build_message(spec)
    from_address = _plain_address(spec.from_address)
    envelope = [
        *_plain(list(spec.to)),
        *_plain(list(spec.cc)),
        *_plain(list(spec.bcc)),
    ]
    host = config.get("smtp_host")
    username = config.get("username")
    if (
        not isinstance(host, str)
        or not host.strip()
        or not isinstance(username, str)
        or not username.strip()
        or not isinstance(secret, str)
        or not secret.strip()
    ):
        raise MailError("smtp_not_configured")

    data = serialize(message)
    transport = smtplib if factory is None else factory
    started = time.monotonic()
    try:
        async with asyncio.timeout(SMTP_TIMEOUT_SECONDS):
            await asyncio.to_thread(
                _deliver, transport, config, secret, from_address, message, envelope
            )
    except TimeoutError:
        _log_failure("smtp_timeout", envelope, data, started)
        raise MailError("smtp_timeout") from None
    except smtplib.SMTPAuthenticationError:
        _log_failure("smtp_auth_failed", envelope, data, started)
        raise MailError("smtp_auth_failed") from None
    except smtplib.SMTPRecipientsRefused:
        _log_failure("smtp_refused_recipient", envelope, data, started)
        raise MailError("smtp_refused_recipient") from None
    except ssl.SSLError:
        _log_failure("smtp_tls_failed", envelope, data, started)
        raise MailError("smtp_tls_failed") from None
    except smtplib.SMTPNotSupportedError:
        code: ErrorCode = (
            "smtp_tls_failed" if smtp_security(config) == "starttls" else "smtp_rejected"
        )
        _log_failure(code, envelope, data, started)
        raise MailError(code) from None
    except (smtplib.SMTPConnectError, smtplib.SMTPServerDisconnected):
        _log_failure("smtp_unreachable", envelope, data, started)
        raise MailError("smtp_unreachable") from None
    except smtplib.SMTPException:
        _log_failure("smtp_rejected", envelope, data, started)
        raise MailError("smtp_rejected") from None
    except (OSError, EOFError, UnicodeError):
        # smtplib exceptions are OSError subclasses, so the plain OSError answers come
        # last: everything more specific above has already had its say.
        _log_failure("smtp_unreachable", envelope, data, started)
        raise MailError("smtp_unreachable") from None

    logger.info(
        "mail smtp sent: recipients=%d bytes=%d duration_ms=%d",
        len(envelope), len(data), _elapsed_ms(started),
    )
    return data


def _elapsed_ms(started: float) -> int:
    return int((time.monotonic() - started) * 1000)


def _log_failure(code: ErrorCode, envelope: list[str], data: bytes, started: float) -> None:
    """Fixed-code log line: counts, a code and a timing only — never content or upstream text."""
    logger.warning(
        "mail smtp failed: code=%s recipients=%d bytes=%d duration_ms=%d",
        code, len(envelope), len(data), _elapsed_ms(started),
    )
