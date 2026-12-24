"""The one send path for mail Biflok sends (MC-07, 03 §3.4 steps 1–9).

Callers (MC-14's endpoints and MC-09's ``mail.reply`` tool) build a validated
:class:`~.models.SendRequest` and pass the text to send (already written by the person or
by the composer of MC-08) with ``composed_by``. The service never calls the composer::

    await service.send(
        engine, box, person_key=…, account_id=…, request=…, origin="console",
        composed_by="person", text="…", created_by="user", item_id=None,
    ) -> SentMail

Order of the steps (03 §3.4):

1. ``BIFLOK_MAIL_SEND_DISABLED`` set (non-empty) → :class:`~.smtp.MailError` ``send_disabled``.
2. The account must be the person's own enabled imap account (D9) else
   :class:`AccountNotFound` (callers answer 404); it must have SMTP configured
   (``can_send`` and a From address) else ``smtp_not_configured``.
3. Rate limit from ``mail_sent`` rows with ``status = 'sent'`` in the rolling hour and day
   (D10: 20/hour, 100/day per person) → ``rate_limited``; failed/refused rows do not count.
4. Load the original over IMAP with PEEK when the kind has one (reply, reply_all, forward);
   a triage ``item_id`` (of the same person) must still have the folder's UIDVALIDITY, else
   ``original_gone``.
5. Build recipients, subject, threading and quote from the precomposed text via
   :mod:`.recipients`; reply/reply_all recipients come only from the original's Reply-To/
   From/To/Cc (D4) minus every own imap address, disabled accounts included. A refused
   reply writes a ``refused`` row with ``no_reply_address`` and raises.
6. Send over SMTP via :func:`.smtp.send` with the account config and decrypted secret. Any
   failure writes a ``failed`` row with its fixed code and raises :class:`~.smtp.MailError`;
   nothing is appended to Sent. A plain ``ValueError`` from MIME/header building maps to
   ``smtp_rejected``.
7. APPEND the exact bytes sent to the Sent folder with ``(\\Seen)`` via
   :meth:`biflok.mail.MailClient.save_sent`. A failure (or no Sent folder) never fails the
   send: ``saved_to_sent=false`` and a warning log with no content. A configured folder the
   server does not list is ``None`` — no fallback (lead decision 16).
8. Insert the ``sent`` row; with ``item_id`` add the item's ``replied`` event and change
   nothing else on the item. The row and event share one transaction.
9. Return :class:`~.models.SentMail` with the final body text, message id, ``saved_to_sent``
   and ``origin``.

One send runs at a time per account, through an ``asyncio.Lock`` keyed by the account id,
so two callers cannot both pass the rate limit in the same window. D6 holds: the only IMAP
writes used here are the existing seen STORE paths and this APPEND to Sent; nothing creates,
expunges, moves, copies or deletes a mailbox item.

What callers catch:

- :class:`~.smtp.MailError` for every fixed 03 §3.7 code (``.code``, ``.message``);
  :func:`http_status` suggests the HTTP status (the 02 §2.3 ones: ``send_disabled`` and
  ``smtp_not_configured`` → 503, ``rate_limited`` → 409, ``no_reply_address`` → 422,
  ``original_gone`` → 404; transport/compose failures → 502/503 as noted there).
- :class:`AccountNotFound` (a ``LookupError``) for D9's 404 ("Mail account not found").
- A ``LookupError`` from :class:`biflok.mail.MailClient` for an IMAP failure (unreachable,
  refused login, unreadable message) is left to propagate, like the read API's 400 path.
- ``ValueError`` from :class:`~.models.SendRequest` is the caller's own validation error.

Logs at INFO/WARNING carry account ids, counts, fixed codes, booleans and timings only:
never an address, subject, body, instruction, secret or upstream SMTP text.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from email import message_from_bytes, policy
from typing import Any

from sqlalchemy.ext.asyncio import AsyncEngine

from .. import mail
from ..accounts import can_send, smtp_from_address
from ..env_aliases import resolve_setting
from ..settings_store import SecretBox
from . import recipients, smtp, store
from .models import (
    MAX_EXCERPT_CHARS,
    ComposedBy,
    ErrorCode,
    SendOrigin,
    SendRequest,
    SentMail,
)
from .recipients import Original
from .smtp import MailError, OutgoingMessage

LOGGER = logging.getLogger(__name__)

# D10: sending limits in code and the global kill switch.
DISABLED_SETTING = "MAIL_SEND_DISABLED"
RATE_LIMIT_HOUR = 20
RATE_LIMIT_DAY = 100
ACCOUNT_NOT_FOUND = "Mail account not found"

# Suggested HTTP statuses for the fixed 03 §3.7 codes (02 §2.3 sets 503/409/422/503;
# original_gone follows the read API's 404; SMTP transport failures are upstream 502).
HTTP_STATUS: dict[str, int] = {
    "send_disabled": 503,
    "smtp_not_configured": 503,
    "rate_limited": 409,
    "no_reply_address": 422,
    "compose_failed": 503,
    "original_gone": 404,
    "smtp_auth_failed": 502,
    "smtp_refused_recipient": 502,
    "smtp_unreachable": 502,
    "smtp_timeout": 502,
    "smtp_tls_failed": 502,
    "smtp_rejected": 502,
}

# One lock per account id; a lock with no waiter is loop-agnostic, so the table may live
# for the process (tests call asyncio.run repeatedly).
_LOCKS: dict[int, asyncio.Lock] = {}


class AccountNotFound(LookupError):
    """The account is not an enabled imap account of the person (D9); callers answer 404."""

    def __init__(self) -> None:
        super().__init__(ACCOUNT_NOT_FOUND)


@dataclass(frozen=True)
class BuiltMail:
    """Everything step 5 derives before the MIME build: recipients, headers and body."""

    to: list[str]
    cc: list[str]
    bcc: list[str]
    subject: str
    text: str
    # The original's Message-ID for the mail_sent row, and the threading headers sent.
    in_reply_to: str | None = None
    thread_in_reply_to: str | None = None
    references: str | None = None


def http_status(code: str) -> int:
    """The suggested HTTP status for one fixed 03 §3.7 code (MC-14 decides the route)."""
    return HTTP_STATUS.get(code, 500)


def disabled(environ: Mapping[str, str] | None = None) -> bool:
    """Whether ``BIFLOK_MAIL_SEND_DISABLED`` switches sending off on this server."""
    source = os.environ if environ is None else environ
    value = resolve_setting(source, DISABLED_SETTING, "") or ""
    return bool(value.strip())


def _account_lock(account_id: int) -> asyncio.Lock:
    lock = _LOCKS.get(account_id)
    if lock is None:
        lock = _LOCKS[account_id] = asyncio.Lock()
    return lock


def _elapsed_ms(started: float) -> int:
    return int((time.monotonic() - started) * 1000)


# --- Pure helpers ---------------------------------------------------------------------------


def _message_id_of(original: Original | None) -> str | None:
    if original is None:
        return None
    value = (original.message_id or "").strip()
    return value or None


def build_mail(
    request: SendRequest, original: Original | None, own_addresses: Iterable[str],
    body_text: str,
) -> BuiltMail:
    """Step 5: recipients, subject, quote and threading from the precomposed text and original.

    reply/reply_all take only the original's Reply-To/From/To/Cc minus ``own_addresses`` (D4);
    forward/new take the typed recipients. Raises :class:`~.recipients.ReplyRefused` when a
    reply has no usable target and :class:`~.recipients.HeaderValueError` on a line break in
    a header-bound value.
    """
    kind = request.kind
    if kind in ("reply", "reply_all"):
        if original is None:
            raise ValueError("a reply needs its original")
        targets = recipients.reply_targets(original, own_addresses, kind == "reply_all")
        subject = (
            request.subject
            if request.subject is not None and request.subject.strip()
            else recipients.reply_subject(original.subject)
        )
        body = recipients.body_with_quote(body_text, recipients.reply_quote(original))
        headers = recipients.threading_headers(original)
        return BuiltMail(
            to=list(targets.to), cc=list(targets.cc), bcc=[], subject=subject, text=body,
            in_reply_to=_message_id_of(original),
            thread_in_reply_to=headers.get("In-Reply-To"),
            references=headers.get("References"),
        )
    if kind == "forward":
        if original is None:
            raise ValueError("a forward needs its original")
        subject = (
            request.subject
            if request.subject is not None and request.subject.strip()
            else recipients.forward_subject(original.subject)
        )
        body = recipients.body_with_quote(body_text, recipients.forward_block(original))
        return BuiltMail(
            to=recipients.typed_addresses(request.to or []),
            cc=recipients.typed_addresses(request.cc or []),
            bcc=recipients.typed_addresses(request.bcc or []),
            subject=subject, text=body, in_reply_to=_message_id_of(original),
        )
    return BuiltMail(
        to=recipients.typed_addresses(request.to or []),
        cc=recipients.typed_addresses(request.cc or []),
        bcc=recipients.typed_addresses(request.bcc or []),
        subject=request.subject or "", text=body_text,
    )


def _fallback_subject(request: SendRequest, original: Original | None) -> str:
    """A subject safe to store on a refused/failed row, never raising."""
    if request.subject is not None and request.subject.strip():
        return request.subject
    if original is None:
        return ""
    try:
        if request.kind == "forward":
            return recipients.forward_subject(original.subject)
        return recipients.reply_subject(original.subject)
    except recipients.HeaderValueError:
        return original.subject


def _configured_sent(config: dict) -> str | None:
    value = config.get("sent_folder")
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _fetch_original(client: Any, uid: int) -> tuple[bytes | None, int | None]:
    """In one read-only IMAP session: the whole message (PEEK) and the folder's UIDVALIDITY."""
    raw = mail.raw_message(client, uid, mail.MAX_RAW)
    if raw is None:
        return None, None
    try:
        uidvalidity: int | None = mail.uid_response(client, "UIDVALIDITY")
    except LookupError:
        uidvalidity = None
    return raw, uidvalidity


async def _load_original(
    client: mail.MailClient, uid: int, folder: str,
) -> tuple[bytes | None, int | None]:
    return await client.perform(
        lambda session: _fetch_original(session, uid), mail.READ_FAILED, folder)


def _parse_original(raw: bytes) -> Original:
    """Parse the raw message and build :class:`Original` only via ``from_message`` (D17)."""
    message = message_from_bytes(raw, policy=policy.default)
    try:
        words = mail.cleaned(mail.body_text(message))
    except (UnicodeError, ValueError, TypeError, LookupError):
        words = ""
    return Original.from_message(message, text=words)


def _row_values(
    *,
    person_key: str,
    account_id: int,
    item_id: int | None,
    kind: str,
    origin: str,
    composed_by: str,
    instruction: str | None,
    in_reply_to: str | None,
    original_uid: int | None,
    original_folder: str | None,
    original_uidvalidity: int | None,
    to_addrs: Iterable[str],
    cc_addrs: Iterable[str],
    bcc_addrs: Iterable[str],
    subject: str,
    body: str,
    message_id: str,
    status: str,
    error: str | None,
    saved_to_sent: bool,
    model_name: str | None,
    latency_ms: int | None,
    created_by: str | None,
) -> dict[str, Any]:
    return {
        "person_key": person_key,
        "account_id": account_id,
        "item_id": item_id,
        "kind": kind,
        "origin": origin,
        "composed_by": composed_by,
        "instruction": instruction,
        "in_reply_to": in_reply_to,
        "original_uid": original_uid,
        "original_folder": original_folder,
        "original_uidvalidity": original_uidvalidity,
        "to_addrs": list(to_addrs),
        "cc_addrs": list(cc_addrs),
        "bcc_addrs": list(bcc_addrs),
        "subject": subject,
        "body_excerpt": body[:MAX_EXCERPT_CHARS],
        "body_chars": len(body),
        "message_id": message_id,
        "status": status,
        "error": error,
        "saved_to_sent": saved_to_sent,
        "model_name": model_name,
        "latency_ms": latency_ms,
        "created_by": created_by,
    }


# --- The service ----------------------------------------------------------------------------


async def send(
    engine: AsyncEngine,
    box: SecretBox | None,
    *,
    person_key: str,
    account_id: int,
    request: SendRequest,
    origin: SendOrigin,
    composed_by: ComposedBy = "person",
    created_by: str | None = None,
    item_id: int | None = None,
    instruction: str | None = None,
    text: str | None = None,
    model_name: str | None = None,
    latency_ms: int | None = None,
    smtp_factory: Any = None,
    environ: Mapping[str, str] | None = None,
) -> SentMail:
    """Send one mail for ``person_key`` from their own account (03 §3.4 steps 1–9).

    ``request`` is the validated :class:`~.models.SendRequest` (kind, original, typed
    recipients, optional subject); ``text`` overrides ``request.text`` when a caller carries
    the precomposed body separately. ``composed_by`` is ``person`` or ``postmaster``;
    ``instruction`` is stored only for a Postmaster reply. ``origin`` is the closed set of
    02 §2.1; ``item_id`` links the row and its ``replied`` event to a triage item.
    """
    started = time.monotonic()
    kind = request.kind
    body_input = request.text if text is None else text
    stored_instruction = instruction if composed_by == "postmaster" else None

    # Step 1: the global kill switch, before anything else is read or dialled.
    if disabled(environ):
        LOGGER.info(
            "mail send refused: account_id=%d kind=%s code=send_disabled duration_ms=%d",
            account_id, kind, _elapsed_ms(started),
        )
        raise MailError("send_disabled")

    # Step 2: the account is the person's own enabled imap account with SMTP (D9).
    row = await store.owned_account(engine, person_key, account_id)
    if row is None:
        LOGGER.info(
            "mail send refused: account_id=%d kind=%s code=account_not_found",
            account_id, kind,
        )
        raise AccountNotFound()
    config = dict(row["config"] or {})
    if not can_send(config, row["secret"]):
        LOGGER.info(
            "mail send refused: account_id=%d kind=%s code=smtp_not_configured",
            account_id, kind,
        )
        raise MailError("smtp_not_configured")
    from_address = smtp_from_address(config)
    if not from_address:
        LOGGER.info(
            "mail send refused: account_id=%d kind=%s code=smtp_not_configured",
            account_id, kind,
        )
        raise MailError("smtp_not_configured")
    from_name = config.get("from_name")
    if not isinstance(from_name, str) or not from_name.strip():
        from_name = None

    async with _account_lock(account_id):
        # Step 3: D10's rolling-window rate limit over sent rows only.
        hour, day = await store.rate_counts(engine, person_key, datetime.now(UTC))
        if hour >= RATE_LIMIT_HOUR or day >= RATE_LIMIT_DAY:
            LOGGER.info(
                "mail send refused: account_id=%d kind=%s code=rate_limited "
                "hour=%d day=%d duration_ms=%d",
                account_id, kind, hour, day, _elapsed_ms(started),
            )
            raise MailError("rate_limited")

        try:
            account = await mail.account_by_id(engine, box, account_id)
        except LookupError:
            LOGGER.info(
                "mail send refused: account_id=%d kind=%s code=smtp_not_configured",
                account_id, kind,
            )
            raise MailError("smtp_not_configured") from None
        client = mail.MailClient(account)

        # Step 4: the triage item (if any) and the original message over IMAP with PEEK.
        folder_label = (request.folder or "").strip() or account.folder
        needs_original = kind in ("reply", "reply_all", "forward")
        item: dict[str, Any] | None = None
        if item_id is not None:
            item = await store.item_source(engine, item_id, person_key)
            expected_folder = str(item.get("folder") or "").strip() if item else ""
            same_folder = (
                bool(item) and (
                    expected_folder == folder_label
                    or (expected_folder.upper() == "INBOX" and folder_label.upper() == "INBOX")
                )
            )
            if (
                item is None
                or not needs_original
                or request.uid is None
                or int(item.get("uid") or 0) != int(request.uid)
                or int(item.get("account_id") or 0) != int(account_id)
                or not same_folder
            ):
                # The item must be for the very message being answered (D9/03 §3.4 step 4).
                LOGGER.info(
                    "mail send refused: account_id=%d kind=%s code=original_gone",
                    account_id, kind,
                )
                raise MailError("original_gone")
        original: Original | None = None
        uidvalidity: int | None = None
        if needs_original and request.uid is not None:
            raw, uidvalidity = await _load_original(client, request.uid, folder_label)
            if raw is None:
                LOGGER.info(
                    "mail send refused: account_id=%d kind=%s code=original_gone",
                    account_id, kind,
                )
                raise MailError("original_gone")
            if item_id is not None:
                expected = item.get("uidvalidity") if item is not None else None
                if (
                    uidvalidity is None
                    or expected is None
                    or int(uidvalidity) != int(expected)
                ):
                    LOGGER.info(
                        "mail send refused: account_id=%d item_id=%d code=original_gone",
                        account_id, item_id,
                    )
                    raise MailError("original_gone")
            original = await asyncio.to_thread(_parse_original, raw)

        original_uid = request.uid if needs_original else None
        original_folder = folder_label if needs_original else None
        original_uidvalidity = uidvalidity if needs_original else None

        # Step 5: recipients, subject, threading/quote and the precomposed text.
        own: list[str] = []
        if kind in ("reply", "reply_all"):
            own = await store.own_addresses(engine, person_key)
        message_id = recipients.new_message_id(from_address)
        try:
            built = build_mail(request, original, own, body_input)
        except recipients.ReplyRefused:
            subject = _fallback_subject(request, original)
            await store.record_unsent(engine, _row_values(
                person_key=person_key, account_id=account_id, item_id=item_id,
                kind=kind, origin=origin, composed_by=composed_by,
                instruction=stored_instruction, in_reply_to=_message_id_of(original),
                original_uid=original_uid, original_folder=original_folder,
                original_uidvalidity=original_uidvalidity,
                to_addrs=[], cc_addrs=[], bcc_addrs=[], subject=subject,
                body=body_input, message_id=message_id, status="refused",
                error="no_reply_address", saved_to_sent=False, model_name=model_name,
                latency_ms=latency_ms, created_by=created_by,
            ))
            LOGGER.info(
                "mail send refused: account_id=%d kind=%s code=no_reply_address "
                "duration_ms=%d",
                account_id, kind, _elapsed_ms(started),
            )
            raise MailError("no_reply_address") from None
        except ValueError:
            # A line break or malformed value in a header-bound field (03 §3.2): the
            # EmailMessage would refuse it before any SMTP connection. Map to a fixed code.
            code: ErrorCode = "smtp_rejected"
            subject = _fallback_subject(request, original)
            await store.record_unsent(engine, _row_values(
                person_key=person_key, account_id=account_id, item_id=item_id,
                kind=kind, origin=origin, composed_by=composed_by,
                instruction=stored_instruction, in_reply_to=_message_id_of(original),
                original_uid=original_uid, original_folder=original_folder,
                original_uidvalidity=original_uidvalidity,
                to_addrs=[], cc_addrs=[], bcc_addrs=[], subject=subject,
                body=body_input, message_id=message_id,
                status="failed", error=code, saved_to_sent=False, model_name=model_name,
                latency_ms=latency_ms, created_by=created_by,
            ))
            LOGGER.warning(
                "mail send failed: account_id=%d kind=%s code=%s duration_ms=%d",
                account_id, kind, code, _elapsed_ms(started),
            )
            raise MailError(code) from None

        outgoing = OutgoingMessage(
            from_address=from_address,
            from_name=from_name,
            to=built.to,
            cc=built.cc,
            bcc=built.bcc,
            subject=built.subject,
            text=built.text,
            message_id=message_id,
            in_reply_to=built.thread_in_reply_to,
            references=built.references,
            composed_by=composed_by,
        )

        # Step 6: SMTP send. On failure: a failed row with the fixed code, no APPEND.
        try:
            raw_sent = await smtp.send(
                config, account.secret, outgoing, factory=smtp_factory,
            )
        except MailError as error:
            code = error.code
            await store.record_unsent(engine, _row_values(
                person_key=person_key, account_id=account_id, item_id=item_id,
                kind=kind, origin=origin, composed_by=composed_by,
                instruction=stored_instruction, in_reply_to=built.in_reply_to,
                original_uid=original_uid, original_folder=original_folder,
                original_uidvalidity=original_uidvalidity,
                to_addrs=built.to, cc_addrs=built.cc, bcc_addrs=built.bcc,
                subject=built.subject, body=built.text, message_id=message_id,
                status="failed", error=code, saved_to_sent=False, model_name=model_name,
                latency_ms=latency_ms, created_by=created_by,
            ))
            LOGGER.warning(
                "mail send failed: account_id=%d kind=%s code=%s duration_ms=%d",
                account_id, kind, code, _elapsed_ms(started),
            )
            raise
        except ValueError:
            # A plain ValueError from EmailMessage/header setting (lead decision 16).
            code = "smtp_rejected"
            await store.record_unsent(engine, _row_values(
                person_key=person_key, account_id=account_id, item_id=item_id,
                kind=kind, origin=origin, composed_by=composed_by,
                instruction=stored_instruction, in_reply_to=built.in_reply_to,
                original_uid=original_uid, original_folder=original_folder,
                original_uidvalidity=original_uidvalidity,
                to_addrs=built.to, cc_addrs=built.cc, bcc_addrs=built.bcc,
                subject=built.subject, body=built.text, message_id=message_id,
                status="failed", error=code, saved_to_sent=False, model_name=model_name,
                latency_ms=latency_ms, created_by=created_by,
            ))
            LOGGER.warning(
                "mail send failed: account_id=%d kind=%s code=%s duration_ms=%d",
                account_id, kind, code, _elapsed_ms(started),
            )
            raise MailError(code) from None

        # Step 7: APPEND the exact bytes sent to Sent with (\Seen). Failure never fails the
        # send; a configured folder the server does not list is None (no fallback, D16).
        saved_to_sent = False
        try:
            saved = await client.save_sent(raw_sent, _configured_sent(config))
            saved_to_sent = saved is not None
        except (LookupError, ValueError):
            LOGGER.warning(
                "mail send append failed: account_id=%d kind=%s code=save_failed "
                "duration_ms=%d",
                account_id, kind, _elapsed_ms(started),
            )

        # Step 8: the sent row and, for a triage item, its replied event.
        values = _row_values(
            person_key=person_key, account_id=account_id, item_id=item_id,
            kind=kind, origin=origin, composed_by=composed_by,
            instruction=stored_instruction, in_reply_to=built.in_reply_to,
            original_uid=original_uid, original_folder=original_folder,
            original_uidvalidity=original_uidvalidity,
            to_addrs=built.to, cc_addrs=built.cc, bcc_addrs=built.bcc,
            subject=built.subject, body=built.text, message_id=message_id,
            status="sent", error=None, saved_to_sent=saved_to_sent,
            model_name=model_name, latency_ms=latency_ms, created_by=created_by,
        )
        sent_id, created_at = await store.record_sent(engine, values)
        LOGGER.info(
            "mail sent: account_id=%d kind=%s origin=%s saved_to_sent=%s duration_ms=%d",
            account_id, kind, origin, saved_to_sent, _elapsed_ms(started),
        )

        # Step 9: the answer for the caller.
        return SentMail(
            id=sent_id,
            account_id=account_id,
            item_id=item_id,
            kind=kind,
            origin=origin,
            composed_by=composed_by,
            instruction=stored_instruction,
            in_reply_to=built.in_reply_to,
            original_uid=original_uid,
            original_folder=original_folder,
            original_uidvalidity=original_uidvalidity,
            to_addrs=built.to,
            cc_addrs=built.cc,
            bcc_addrs=built.bcc,
            subject=built.subject,
            text=built.text,
            body_excerpt=built.text[:MAX_EXCERPT_CHARS],
            body_chars=len(built.text),
            message_id=message_id,
            status="sent",
            error=None,
            saved_to_sent=saved_to_sent,
            model_name=model_name,
            latency_ms=latency_ms,
            created_by=created_by,
            created_at=created_at,
        )


__all__ = [
    "ACCOUNT_NOT_FOUND",
    "DISABLED_SETTING",
    "HTTP_STATUS",
    "RATE_LIMIT_DAY",
    "RATE_LIMIT_HOUR",
    "AccountNotFound",
    "BuiltMail",
    "build_mail",
    "disabled",
    "http_status",
    "send",
]
