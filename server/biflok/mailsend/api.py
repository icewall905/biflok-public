"""The mail client's console routes under ``/admin/api/mail`` (MC-12, 02 §2.3).

``router`` is included in :mod:`biflok.api` next to the mail-triage router. Auth is the
console's own ``User`` dependency (``admin.User``, i.e. ``auth.session_user``), the one the
mail-triage router uses, so the Android app signs in as it does for the rest of
``/admin/api/*``.

Read routes (MC-12)::

    GET /accounts                                  -> [MailAccountSummary]
    GET /accounts/{id}/folders                     -> [FolderEntry]
    GET /accounts/{id}/messages?folder&offset&limit&q&unread
                                                   -> {messages: [MessageSummary], next_offset}
    GET /accounts/{id}/messages/{uid}?folder       -> MessageDetail (JSON key ``from``)
    GET /accounts/{id}/messages/{uid}/reply-preview?folder&all
                                                   -> ReplyPreview
    GET /preferences · PUT /preferences            -> MailPreferences ``{signature}``

Seen toggle and attachments (MC-13)::

    POST /accounts/{id}/messages/{uid}/seen ``{folder, seen}``
                                                   -> ``{unread}`` (``store_seen_flag``)
    GET /accounts/{id}/messages/{uid}/attachments/{index}?folder
                                                   -> the raw file; 413 above 25 MB

Sending, ask Postmaster and the sent list (MC-14)::

    POST /accounts/{id}/send ``SendRequest``        -> 201 SentMail
    POST /accounts/{id}/messages/{uid}/ask-postmaster ``AskPostmasterRequest``
                                                   -> 201 SentMail (with the text sent)
    GET /sent?limit&before_id                      -> [SentMail], newest first, text null

Send and ask are additive routes on this same router and go through
:func:`biflok.mailsend.service.send`; a reply's ``item_id`` is linked when the message has a
triage item of the caller's own profile (the same folder/UIDVALIDITY/uid key as the read
overlay). ``ask-postmaster`` resolves that item's profile (``model_role``,
``max_body_chars``), the person's display name and ``mail_signature``, then asks the MC-08
composer and sends its text with ``composed_by=postmaster``. The composer never sees or
chooses recipients (D4). Both routes answer ``origin=console`` for now: the Android app sends
no client marker yet (lead decision 18). A fixed 03 §3.7 error is
``{"code","message"}`` with the status of :data:`service.HTTP_STATUS`; an account that is not
the caller's enabled imap row is a plain 404 ``"Mail account not found"``; a failed IMAP
read is a plain 400 with :mod:`biflok.mail`'s words.

Rules:

- **D9, ownership.** Every account must be an enabled ``imap`` row of the caller's *own*
  person (the console user's linked person). An admin gets no other person's mailbox. A
  foreign, unknown, disabled or non-imap id answers **404**, the same as one that does not
  exist, so an id cannot be probed.
- **Reading never sets ``\\Seen``.** Every read goes through :class:`biflok.mail.MailClient`,
  which opens the folder read-only (EXAMINE) and fetches with ``BODY.PEEK``. The only writes
  this file makes are the seen toggle's one ``STORE ±FLAGS.SILENT (\\Seen)`` (D6) through
  :meth:`biflok.mail.MailClient.mark_seen`/:meth:`~biflok.mail.MailClient.mark_unseen`, whose
  own helper re-checks the folder's UIDVALIDITY before it writes. A read never writes; the
  send routes' only extra IMAP write is MC-07's one APPEND to Sent (D6), and nothing here
  creates, expunges, moves or copies.
- **Untrusted mail.** One message whose headers do not fit the read models degrades the
  offending field to ``None`` instead of failing a whole list or detail (MC-02's read models
  refuse an unparseable ``from``/``reply_to``). Single-address headers are read from the
  header's undecoded source through :mod:`.recipients`, so an RFC 2047 encoded word can never
  turn into an address. Reply-preview recipients come only from the original's headers (D4).
- Nothing here logs an address, subject or body.

Errors: a mailbox failure (unreachable, refused login, unknown folder…) is a **400** with
:mod:`biflok.mail`'s own words; a message that is gone is a **404** with
``{"code": "original_gone", "message": …}``; a reply with no address to go to is a **422**
with ``{"code": "no_reply_address", "message": …}`` (03 §3.7); search words that are not
plain ASCII are a **422** (the IMAP layer searches in US-ASCII only).

A message that is gone is ``original_gone``; a message that names no attachment at that
index, or whose file cannot be decoded, is a **404** with fixed Biflok words (the same answer
for both, so the index cannot be probed). An attachment that decodes to more than
:data:`MAX_ATTACHMENT_BYTES` is a **413** with fixed words, checked on the bytes actually
decoded before any of them is answered.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from datetime import UTC, datetime
from email import message_from_bytes, policy
from email.message import Message
from typing import Annotated, Any, Literal

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, ValidationError, model_validator
from sqlalchemy import text

from .. import identity, mail
from ..accounts import can_send, smtp_from_address
from ..admin import User
from ..mailcache import store as cache_store
from ..mailtriage.models import computed_decision
from . import compose, recipients, service
from .models import (
    ERROR_MESSAGES,
    AskPostmasterRequest,
    FolderEntry,
    FolderName,
    MailAccountSummary,
    MailCacheSettings,
    MailPreferences,
    MessageDetail,
    MessageSummary,
    MessageTriage,
    ReplyPreview,
    SendRequest,
    SentMail,
)
from .smtp import MailError

LOGGER = logging.getLogger(__name__)

router = APIRouter(prefix="/admin/api/mail", tags=["mail"])

ACCOUNT_NOT_FOUND = "Mail account not found"
NO_PERSON = "This console user is not linked to a person"
ASCII_ONLY = "Search words must be plain letters and digits without accents for now."
SIGNATURE_KEY = "mail_signature"
# How much of a message's text one detail answer carries (characters).
MAX_DETAIL_TEXT = 100_000
MESSAGES_DEFAULT = 50
MESSAGES_MAX = mail.MAX_LIMIT
SENT_DEFAULT = 50
# Android's MailTriageApi.MAX_LIMIT; the sent tab asks for up to this many rows (02 §2.3).
SENT_MAX = 100
# Every mail_sent column a caller may see, except person_key (D9) and the body text itself
# (a listing keeps body_excerpt; text is only on the 201 send/ask answers).
SENT_COLUMNS = (
    "id, account_id, item_id, kind, origin, composed_by, instruction, in_reply_to, "
    "original_uid, original_folder, original_uidvalidity, to_addrs, cc_addrs, bcc_addrs, "
    "subject, body_excerpt, body_chars, message_id, status, error, saved_to_sent, "
    "model_name, latency_ms, created_by, created_at"
)
# The largest attachment one download answers (02 §2.3); above it the answer is a 413.
MAX_ATTACHMENT_BYTES = 25 * 1024 * 1024
# A raw message holding a 25 MB decoded attachment is about 33.3 MB of base64 plus MIME
# framing; this cap lets the whole message be read so the decoded size, not the transfer size,
# decides the 413. A message larger than this is answered 413 without decoding its parts.
MAX_ATTACHMENT_RAW = 40 * 1024 * 1024
# The attachment's name as an ASCII fallback, for a file whose own name cannot be sent.
FALLBACK_FILENAME = "attachment"
# A name an attachment is offered under: no path, no break, and only ASCII-safe characters so
# no header library has to encode it (a name that needs encoding is not offered at all).
FILENAME_UNSAFE = re.compile(r"[^A-Za-z0-9._ -]")
TOO_LARGE = "That attachment is too large to download (over 25 MB)."
ATTACHMENT_NOT_FOUND = "That attachment is not in the mailbox. Reopen the mail and try again."

Folder = Annotated[FolderName | None, Query()]


class MessagesPage(BaseModel):
    """``GET /accounts/{id}/messages`` (02 §2.3): one page, newest first."""

    messages: list[MessageSummary]
    next_offset: int | None = None


class SeenChange(BaseModel):
    """The body of ``POST /accounts/{id}/messages/{uid}/seen`` (02 §2.3)."""

    folder: FolderName
    seen: bool


class SeenState(BaseModel):
    """The answer of the seen toggle: whether the message is still unread."""

    unread: bool


MoveTarget = Literal["inbox", "archive", "trash", "junk"]


class MoveRequest(BaseModel):
    """The body of ``POST /accounts/{id}/messages/{uid}/move``: a folder kind or a folder name."""

    model_config = ConfigDict(extra="forbid")

    folder: FolderName
    to: MoveTarget | None = None
    to_folder: FolderName | None = None

    @model_validator(mode="after")
    def _one_target(self) -> MoveRequest:
        if (self.to is None) == (self.to_folder is None):
            raise ValueError("name exactly one of to and to_folder")
        return self


class DeleteRequest(BaseModel):
    """The body of ``POST /accounts/{id}/messages/{uid}/delete``.

    Without ``permanent`` the message moves to Trash; a message already in Trash, or in a
    mailbox without one, is only deleted for good when ``permanent`` says so (409 otherwise).
    """

    model_config = ConfigDict(extra="forbid")

    folder: FolderName
    permanent: bool = False


class MoveResult(BaseModel):
    """Where the message went: the folder it was moved to, or ``null`` when it was deleted."""

    moved_to: str | None
    deleted: bool = False


class DraftReply(BaseModel):
    """``POST …/draft-reply``: Postmaster's suggested reply text. Nothing is sent."""

    text: str
    model_name: str | None = None
    latency_ms: int | None = None


# --- Scope ---------------------------------------------------------------------------------


async def own_person(request: Request, user: dict) -> str:
    """The person the signed-in console user is; an unlinked user owns no mailbox (404)."""
    principal = await identity.console_account(request.app.state, user["username"])
    if principal is None or not principal.person_key:
        raise HTTPException(404, NO_PERSON)
    return principal.person_key


async def _imap_rows(request: Request, person: str) -> list[dict]:
    """Every imap row of the person, switched off ones too (``enabled`` says which)."""
    async with request.app.state.db.connect() as connection:
        rows = await connection.execute(text("""
            SELECT id, label, config, secret, enabled FROM person_accounts
            WHERE person_key = :person AND kind = 'imap'
            ORDER BY id
        """), {"person": person})
        return [dict(row) for row in rows.mappings()]


async def _owned(request: Request, user: dict, account_id: int) -> tuple[str, dict, list[dict]]:
    """The caller's person, the named enabled account row and all their imap rows; else 404 (D9).

    The rows include switched-off accounts: their addresses are still the person's own when a
    reply-all removes them (03 §3.2).
    """
    person = await own_person(request, user)
    rows = await _imap_rows(request, person)
    for row in rows:
        if row["id"] == account_id and row["enabled"]:
            return person, row, rows
    raise HTTPException(404, ACCOUNT_NOT_FOUND)


async def _client(request: Request, account_id: int) -> mail.MailClient:
    box = getattr(request.app.state, "secret_box", None)
    try:
        account = await mail.account_by_id(request.app.state.db, box, account_id)
    except LookupError as error:
        raise HTTPException(400, str(error)) from None
    return mail.MailClient(account)


def _coded(status: int, code: str) -> HTTPException:
    return HTTPException(status, {"code": code, "message": ERROR_MESSAGES[code]})


def _sending_disabled() -> None:
    """D10's global kill switch, checked before this route reads the mailbox or calls a model."""
    if service.disabled():
        raise _coded(service.http_status("send_disabled"), "send_disabled")


async def _deliver(http: Request, **kwargs: Any) -> SentMail:
    """Call :func:`service.send` and map its refusals to the 02 §2.3 HTTP statuses."""
    try:
        return await service.send(
            http.app.state.db, getattr(http.app.state, "secret_box", None),
            smtp_factory=getattr(http.app.state, "smtp_factory", None), **kwargs,
        )
    except service.AccountNotFound:
        raise HTTPException(404, ACCOUNT_NOT_FOUND) from None
    except MailError as error:
        raise _coded(service.http_status(error.code), error.code) from None
    except LookupError as error:
        raise HTTPException(400, str(error)) from None


# --- Untrusted values into the read models -------------------------------------------------


def _blank_none(value: Any) -> Any:
    """``mail.py`` answers ``""`` for a missing header; the read models want ``None``."""
    if isinstance(value, str) and not value.strip():
        return None
    return value


def _degraded(model: type[BaseModel], data: dict, nullable: tuple[str, ...]) -> BaseModel | None:
    """Validate ``data``; a field of ``nullable`` that does not fit becomes ``None``.

    Mail content is untrusted, so one odd header must not fail a whole list or detail. A row
    that still does not fit after that (a bad uid, say) answers ``None`` and is left out.
    """
    try:
        return model.model_validate(data)
    except ValidationError as error:
        bad = {str(entry["loc"][0]) for entry in error.errors() if entry.get("loc")}
    fixed = dict(data)
    for name in bad & set(nullable):
        fixed[name] = None
    try:
        return model.model_validate(fixed)
    except ValidationError:
        return None


def _first_address(source: str) -> str | None:
    """The first plain address of a header's undecoded source text, or ``None``."""
    found = recipients.parse_addresses(source)
    return found[0] if found else None


# --- Triage overlay ------------------------------------------------------------------------


async def _triage(
    request: Request, person: str, account_id: int, folder: str, uidvalidity: int | None,
    uids: list[int],
) -> dict[int, MessageTriage]:
    """The newest mail-triage item per uid, keyed by (profile account and folder, uidvalidity, uid).

    The folder is part of the key: two folders may share a UIDVALIDITY, and an item of the
    profile's INBOX must not overlay another folder's message with the same uid. INBOX is
    matched whatever its case, as IMAP reads it.
    """
    if uidvalidity is None or not uids:
        return {}
    async with request.app.state.db.connect() as connection:
        rows = (await connection.execute(text("""
            SELECT DISTINCT ON (i.uid) i.id, i.uid, i.state, i.important, i.upgraded
            FROM mail_triage_items i JOIN mail_triage_profiles p ON p.id = i.profile_id
            WHERE p.account_id = :account AND p.person_key = :person
              AND (p.folder = :folder OR (upper(p.folder) = 'INBOX' AND upper(:folder) = 'INBOX'))
              AND i.uidvalidity = :uidvalidity AND i.uid = ANY(:uids)
            ORDER BY i.uid, i.id DESC
        """), {"account": account_id, "person": person, "uidvalidity": uidvalidity,
               "uids": list(uids), "folder": folder})).mappings()
        found: dict[int, MessageTriage] = {}
        for row in rows:
            overlay = _degraded(MessageTriage, {
                "item_id": row["id"], "decision": computed_decision(dict(row)),
                "important": row["important"],
            }, ("important",))
            if overlay is not None:
                found[int(row["uid"])] = overlay
        return found


async def _profile_item(
    request: Request, person: str, account_id: int, folder: str, uidvalidity: int | None,
    uid: int | None,
) -> dict[str, Any] | None:
    """The newest triage item for one message with its profile's compose settings, or None.

    Keyed like :func:`_triage`: profile account and person, folder (INBOX in any case),
    UIDVALIDITY and uid. The send routes use it for ``item_id`` (the replied event), and
    ask-postmaster also reads the profile's ``model_role`` and ``max_body_chars``.
    """
    if uidvalidity is None or uid is None:
        return None
    async with request.app.state.db.connect() as connection:
        row = (await connection.execute(text("""
            SELECT DISTINCT ON (i.uid) i.id AS item_id, p.model_role, p.max_body_chars
            FROM mail_triage_items i JOIN mail_triage_profiles p ON p.id = i.profile_id
            WHERE p.account_id = :account AND p.person_key = :person
              AND (p.folder = :folder OR (upper(p.folder) = 'INBOX' AND upper(:folder) = 'INBOX'))
              AND i.uidvalidity = :uidvalidity AND i.uid = :uid
            ORDER BY i.uid, i.id DESC
        """), {"account": account_id, "person": person, "folder": folder,
               "uidvalidity": uidvalidity, "uid": uid})).mappings().first()
    return dict(row) if row is not None else None


async def _person_mail_profile(
    request: Request, person: str,
) -> tuple[str | None, str | None]:
    """The person's display name and ``mail_signature`` for the composer (03 §3.1)."""
    info = await identity.person_settings(request.app.state, person)
    if info is None:
        return None, None
    signature = info.preferences.get(SIGNATURE_KEY) if isinstance(info.preferences, dict) else None
    return (
        (info.display_name or "").strip() or None,
        signature if isinstance(signature, str) and signature.strip() else None,
    )


# --- Accounts and folders ------------------------------------------------------------------


@router.get("/accounts", response_model=list[MailAccountSummary])
async def list_accounts(request: Request, user: User) -> list[MailAccountSummary]:
    """The caller's own enabled imap accounts; never the secret."""
    person = await own_person(request, user)
    found: list[MailAccountSummary] = []
    for row in await _imap_rows(request, person):
        if not row["enabled"]:
            continue
        config = dict(row["config"] or {})
        address = smtp_from_address(config) or str(config.get("username") or "").strip()
        summary = _degraded(MailAccountSummary, {
            "id": row["id"], "label": row["label"], "address": address,
            "can_send": can_send(config, row["secret"]),
            "sent_folder": _blank_none(config.get("sent_folder")),
        }, ("sent_folder",))
        if summary is not None:
            found.append(summary)
    return found


@router.get("/accounts/{account_id}/folders", response_model=list[FolderEntry])
async def list_folders(request: Request, user: User, account_id: int) -> list[FolderEntry]:
    """The account's selectable folders with their SPECIAL-USE kind, from one ``LIST``."""
    await _owned(request, user, account_id)
    client = await _client(request, account_id)
    try:
        folders = await client.folders()
    except LookupError as error:
        raise HTTPException(400, str(error)) from None
    found: list[FolderEntry] = []
    for folder in folders:
        entry = _degraded(FolderEntry, folder._asdict(), ("special",))
        if entry is not None:
            found.append(entry)
    return found


# --- Messages ------------------------------------------------------------------------------


@router.get("/accounts/{account_id}/messages", response_model=MessagesPage)
async def list_messages(
    request: Request, user: User, account_id: int,
    folder: Folder = None,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=MESSAGES_MAX)] = MESSAGES_DEFAULT,
    q: Annotated[str | None, Query(max_length=200)] = None,
    unread: bool = False,
) -> MessagesPage:
    """One page of a folder's messages, newest first, read with PEEK (never marks read)."""
    person, _, _ = await _owned(request, user, account_id)
    if q is not None and not q.isascii():
        raise HTTPException(422, ASCII_ONLY)
    client = await _client(request, account_id)
    try:
        page = await client.messages(folder, offset=offset, limit=limit, q=q, unread=unread)
    except LookupError as error:
        raise HTTPException(400, str(error)) from None
    rows = page.get("messages") or []
    label = (folder or "").strip() or client.account.folder
    overlay = await _triage(request, person, account_id, label, page.get("uidvalidity"),
                            [row["uid"] for row in rows if isinstance(row.get("uid"), int)])
    messages: list[MessageSummary] = []
    for row in rows:
        data = {key: _blank_none(value) for key, value in row.items()}
        data["triage"] = overlay.get(row.get("uid"))
        summary = _degraded(MessageSummary, data, ("date", "from_name", "from_addr", "to", "subject"))
        if summary is not None:
            messages.append(summary)
    return MessagesPage(messages=messages, next_offset=page.get("next_offset"))


@router.get("/accounts/{account_id}/messages/cached", response_model=MessagesPage)
async def list_cached_messages(
    request: Request, user: User, account_id: int,
    folder: Folder = None,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=MESSAGES_MAX)] = MESSAGES_DEFAULT,
    q: Annotated[str | None, Query(max_length=200)] = None,
    unread: bool = False,
) -> MessagesPage:
    """One page of the local cache's messages, newest first, with no IMAP call at all.

    Same bounds as ``GET /accounts/{id}/messages`` and the same ``MessageSummary`` shape; the
    query matches the sender name/address, To text, subject and cached body words word by
    word (every whitespace-separated term, case-insensitively). Ownership is D9: a foreign,
    disabled, unknown or unlinked account is a 404. The triage overlay is joined from the
    triage items by folder, UIDVALIDITY and UID, exactly as on the live list.
    """
    person, row, _ = await _owned(request, user, account_id)
    if q is not None and not q.isascii():
        raise HTTPException(422, ASCII_ONLY)
    config = dict(row.get("config") or {})
    label = (
        (folder or "").strip()
        or str(config.get("folder") or "").strip()
        or mail.DEFAULT_FOLDER
    )
    rows, has_more = await cache_store.search_cached_messages(
        request.app.state.db, account_id, label, q, unread, offset, limit,
    )
    groups: dict[int, list[int]] = {}
    for row_data in rows:
        validity = row_data.get("uidvalidity")
        uid = row_data.get("uid")
        if isinstance(validity, int) and not isinstance(validity, bool) and isinstance(uid, int):
            groups.setdefault(validity, []).append(uid)
    overlays: dict[tuple[int, int], MessageTriage] = {}
    for validity, uids in groups.items():
        found = await _triage(request, person, account_id, label, validity, uids)
        for uid, overlay in found.items():
            overlays[(validity, uid)] = overlay
    messages: list[MessageSummary] = []
    for row_data in rows:
        validity = row_data.get("uidvalidity")
        uid = row_data.get("uid")
        overlay = overlays.get((validity, uid)) if isinstance(validity, int) else None
        data = {
            "uid": uid,
            "folder": label,
            "date": _blank_none(row_data.get("date_text")),
            "from_name": _blank_none(row_data.get("from_name")),
            "from_addr": _blank_none(row_data.get("from_addr")),
            "to": _blank_none(row_data.get("to_text")),
            "subject": _blank_none(row_data.get("subject")),
            "unread": bool(row_data.get("unread")),
            "has_attachments": bool(row_data.get("has_attachments")),
            "triage": overlay,
        }
        summary = _degraded(
            MessageSummary, data, ("date", "from_name", "from_addr", "to", "subject"),
        )
        if summary is not None:
            messages.append(summary)
    next_offset = offset + len(rows) if has_more else None
    return MessagesPage(messages=messages, next_offset=next_offset)


def _read_raw(
    client: Any, uid: int, max_bytes: int = mail.MAX_RAW,
) -> tuple[bytes | None, set[str] | None, int | None]:
    """In the session: the whole message (``BODY.PEEK[]``), its flags and the UIDVALIDITY."""
    raw = mail.raw_message(client, uid, max_bytes)
    if raw is None:
        return None, None, None
    flags = mail.message_flags(client, uid)
    try:
        uidvalidity: int | None = mail.uid_response(client, "UIDVALIDITY")
    except LookupError:
        uidvalidity = None
    return raw, flags, uidvalidity


async def _original(
    request: Request, account_id: int, uid: int, folder: str | None,
    *, max_bytes: int = mail.MAX_RAW,
) -> tuple[Message, bool, set[str] | None, int | None, str]:
    """Read one message read-only; 404 ``original_gone`` when the mailbox no longer holds it."""
    if not mail.positive_uid(uid):
        raise _coded(404, "original_gone")
    client = await _client(request, account_id)
    try:
        raw, flags, uidvalidity = await client.perform(
            lambda session: _read_raw(session, uid, max_bytes), mail.READ_FAILED, folder)
    except LookupError as error:
        raise HTTPException(400, str(error)) from None
    if not raw:
        raise _coded(404, "original_gone")
    message = await asyncio.to_thread(message_from_bytes, raw, policy=policy.default)
    label = (folder or "").strip() or client.account.folder
    return message, isinstance(raw, mail.ClippedMessage), flags, uidvalidity, label


def _text_of(message: Message) -> str:
    try:
        return mail.cleaned(mail.body_text(message))
    except (UnicodeError, ValueError, TypeError, LookupError):
        return ""


# --- Files of a message --------------------------------------------------------------------


def _files_of(message: Message) -> list[Message]:
    """The message's attachment parts, in the order :func:`biflok.mail.attachments_of` lists them.

    An index names the same file on the detail (which lists them with
    :func:`biflok.mail.attachments_of`) and on the download, because both walk the message the
    same way: depth-first, files only, never a multipart or a body part.
    """
    return [part for part in message.walk()
            if not part.is_multipart() and mail.is_attachment(part)]


def _offered(name: str | None) -> str:
    """The plain-ASCII name a download is offered under, or :data:`FALLBACK_FILENAME`.

    Only letters, digits, ``.``, ``_``, ``-`` and spaces survive; a path separator, a quote, a
    control character or a non-ASCII letter is replaced or drops the name to the fallback, so
    the ``Content-Disposition`` header is always built from a fixed, safe shape.
    """
    clean = FILENAME_UNSAFE.sub("_", name or "").strip(" .")
    return clean[:120] or FALLBACK_FILENAME


def _content_disposition(name: str | None) -> str:
    """``attachment; filename="…"`` built only from ASCII-safe characters, never a break."""
    return f'attachment; filename="{_offered(name)}"'


def _attachment(part: Message) -> bytes | None:
    """One file's decoded bytes, ``None`` when they cannot be decoded at all."""
    try:
        payload = part.get_payload(decode=True)
    except (UnicodeError, ValueError, TypeError, LookupError):
        return None
    return payload if isinstance(payload, bytes) else None


def _filename_of(part: Message) -> str | None:
    """One file's name as listed, or ``None`` when its header cannot be read."""
    try:
        name = part.get_filename() or ""
    except (UnicodeError, ValueError, TypeError):
        return None
    name = " ".join(str(name).split())
    return name or None


@router.get("/accounts/{account_id}/messages/{uid}", response_model=MessageDetail)
async def get_message(
    request: Request, user: User, account_id: int, uid: int, folder: Folder = None,
) -> MessageDetail:
    """One message: headers, text and attachments. Reading does **not** mark it read (PEEK)."""
    person, _, _ = await _owned(request, user, account_id)
    message, clipped, flags, uidvalidity, label = await _original(request, account_id, uid, folder)
    words = await asyncio.to_thread(_text_of, message)
    original = recipients.Original.from_message(message, text=words)
    body = words[:MAX_DETAIL_TEXT]
    try:
        files = mail.attachments_of(message)
    except (UnicodeError, ValueError, TypeError, LookupError):
        files = []
    attachments = [
        {"index": index, "filename": _blank_none(entry.get("filename")),
         "size": entry.get("size") or 0, "content_type": _blank_none(entry.get("type"))}
        for index, entry in enumerate(files)
    ]
    overlay = await _triage(request, person, account_id, label, uidvalidity, [uid])
    data = {
        "uid": uid, "folder": label, "uidvalidity": uidvalidity,
        "message_id": _blank_none(mail.header_text(message, "Message-ID")),
        "date": _blank_none(mail.header_text(message, "Date")),
        "from": _first_address(original.from_),
        "reply_to": _first_address(original.reply_to),
        "to": _blank_none(mail.header_text(message, "To")),
        "cc": _blank_none(mail.header_text(message, "Cc")),
        "subject": _blank_none(mail.header_text(message, "Subject")),
        "text": body,
        "text_truncated": clipped or len(words) > len(body),
        "attachments": attachments,
        "unread": flags is not None and "\\seen" not in flags,
        "triage": overlay.get(uid),
    }
    detail = _degraded(MessageDetail, data, (
        "uidvalidity", "message_id", "date", "from", "reply_to", "to", "cc", "subject"))
    if detail is None:
        # Only an attachment entry can still be at fault: answer the message without them.
        detail = _degraded(MessageDetail, {**data, "attachments": []}, (
            "uidvalidity", "message_id", "date", "from", "reply_to", "to", "cc", "subject"))
    if detail is None:  # pragma: no cover - uid and folder were checked above
        raise HTTPException(400, mail.READ_FAILED)
    return detail


def _unread(flags: set[str] | None) -> bool:
    """Whether a message is still unread; a mailbox that gave no flags does not say it is."""
    return flags is not None and mail.SEEN.casefold() not in flags


@router.post("/accounts/{account_id}/messages/{uid}/seen", response_model=SeenState)
async def set_seen(
    request: Request, user: User, account_id: int, uid: int, data: SeenChange,
) -> SeenState:
    """Mark one message read or unread (02 §2.3), the one IMAP write the client makes (D6).

    The folder is read first with PEEK, so a message that is gone is a 404 ``original_gone``
    before anything is written, and that read also gives the UIDVALIDITY the flag change needs.
    :meth:`biflok.mail.MailClient.mark_seen`/:meth:`~biflok.mail.MailClient.mark_unseen` then
    open the folder read-write and send exactly one ``STORE ±FLAGS.SILENT (\\Seen)`` through
    :func:`biflok.mail.store_seen_flag`, which re-checks the UIDVALIDITY: a folder that changed
    in between answers 400 and is left alone. The answer says whether the message is unread.
    """
    await _owned(request, user, account_id)
    _, _, _, uidvalidity, _ = await _original(request, account_id, uid, data.folder)
    if uidvalidity is None:  # pragma: no cover - _original only leaves it out for a missing UID
        raise HTTPException(400, mail.MAILBOX_CHANGED)
    client = await _client(request, account_id)
    try:
        # The STORE and the flags answer happen in one session on the folder that was named.
        flags = await client.perform(
            lambda session: _change_seen(session, uid, uidvalidity, data.seen),
            mail.FLAG_FAILED, data.folder, readonly=False,
        )
    except LookupError as error:
        raise HTTPException(400, str(error)) from None
    unread = _unread(flags)
    try:
        await cache_store.update_cached_unread(
            request.app.state.db, account_id, data.folder, uid, unread,
        )
    except Exception as error:  # noqa: BLE001 - the cache never fails the seen toggle
        LOGGER.warning("Mail cache could not update a message's unread flag", extra={
            "account_id": account_id, "kind": type(error).__name__})
    return SeenState(unread=unread)


def _change_seen(client: Any, uid: int, uidvalidity: int, seen: bool) -> set[str] | None:
    """One STORE of ``\\Seen`` through :func:`biflok.mail.store_seen_flag`, then the flags."""
    mail.store_seen_flag(client, uid, uidvalidity, seen=seen)
    return mail.message_flags(client, uid)


def _move_target(client: Any, source: str, wanted: MoveRequest) -> str:
    """The server name of the folder a move goes to, from the one LIST the session sends."""
    folders = mail.list_folders(client)
    if wanted.to is not None:
        found = next((entry.name for entry in folders if entry.special == wanted.to), None)
        if found is None:
            raise _NoFolder(wanted.to)
    else:
        found = mail.listed_folder(client, wanted.to_folder or "")
    if found == source or (found.casefold() == "inbox" and source.casefold() == "inbox"):
        raise _SameFolder()
    return found


class _NoFolder(LookupError):
    """The mailbox has no folder of the kind a move asked for."""

    def __init__(self, kind: str) -> None:
        super().__init__(kind)
        self.kind = kind


class _SameFolder(LookupError):
    """The message is already in the folder a move asked for."""


NO_FOLDER_WORDS = {
    "inbox": "This mailbox has no Inbox folder.",
    "archive": "This mailbox has no Archive folder. Create one in your mail provider first.",
    "trash": "This mailbox has no Trash folder.",
    "junk": "This mailbox has no Junk folder.",
}


async def _forget_cached(request: Request, account_id: int, folder: str, uid: int) -> None:
    try:
        await cache_store.delete_cached_message(request.app.state.db, account_id, folder, uid)
    except Exception as error:  # noqa: BLE001 - the cache never fails a move or delete
        LOGGER.warning("Mail cache could not drop a moved message", extra={
            "account_id": account_id, "kind": type(error).__name__})


async def _write_session(request: Request, account_id: int, folder: str, work, failure: str):
    client = await _client(request, account_id)
    try:
        return await client.perform(work, failure, folder, readonly=False)
    except _NoFolder as error:
        raise HTTPException(409, {"code": "no_folder", "message": NO_FOLDER_WORDS[error.kind]}) from None
    except _NeedsPermanent:
        raise HTTPException(409, {"code": "confirm_permanent",
                                  "message": "This deletes the message for good."}) from None
    except _SameFolder:
        raise HTTPException(409, {"code": "same_folder",
                                  "message": "The message is already in that folder."}) from None
    except LookupError as error:
        raise HTTPException(400, str(error)) from None


@router.post("/accounts/{account_id}/messages/{uid}/move", response_model=MoveResult)
async def move_message(
    request: Request, user: User, account_id: int, uid: int, data: MoveRequest,
) -> MoveResult:
    """Move one message to Inbox, Archive, Junk, Trash or a named folder.

    The original is read with PEEK first (404 ``original_gone``) for its UIDVALIDITY; the
    source folder is then opened read-write and :func:`biflok.mail.move_message` re-checks it
    before the one ``UID MOVE`` (or COPY + ``\\Deleted`` + expunge). No folder is created:
    a missing kind is a 409 ``no_folder``.
    """
    await _owned(request, user, account_id)
    _, _, _, uidvalidity, label = await _original(request, account_id, uid, data.folder)

    def work(session: Any) -> str:
        target = _move_target(session, label, data)
        mail.move_message(session, uid, uidvalidity, target)
        return target

    target = await _write_session(request, account_id, data.folder, work, mail.MOVE_FAILED)
    await _forget_cached(request, account_id, label, uid)
    return MoveResult(moved_to=mail.utf7_decoded(target))


@router.post("/accounts/{account_id}/messages/{uid}/delete", response_model=MoveResult)
async def delete_message(
    request: Request, user: User, account_id: int, uid: int, data: DeleteRequest,
) -> MoveResult:
    """Move one message to Trash, or delete it for good when asked (``permanent``).

    A message already in Trash, or in a mailbox with no Trash, needs ``permanent``: without it
    the answer is a 409 ``confirm_permanent`` and nothing is written.
    """
    await _owned(request, user, account_id)
    _, _, _, uidvalidity, label = await _original(request, account_id, uid, data.folder)

    def work(session: Any) -> str | None:
        if not data.permanent:
            trash = next((entry.name for entry in mail.list_folders(session)
                          if entry.special == "trash"), None)
            if trash is not None and trash != label:
                mail.move_message(session, uid, uidvalidity, trash)
                return trash
            raise _NeedsPermanent()
        mail.delete_message(session, uid, uidvalidity)
        return None

    target = await _write_session(request, account_id, data.folder, work, mail.DELETE_FAILED)
    await _forget_cached(request, account_id, label, uid)
    if target is None:
        return MoveResult(moved_to=None, deleted=True)
    return MoveResult(moved_to=mail.utf7_decoded(target))


class _NeedsPermanent(LookupError):
    """A delete that can only be permanent, asked without ``permanent``."""


@router.get("/accounts/{account_id}/messages/{uid}/attachments/{index}")
async def download_attachment(
    request: Request, user: User, account_id: int, uid: int, index: int, folder: Folder = None,
) -> Response:
    """One attachment's bytes (02 §2.3), read with PEEK so the message is never marked read.

    The message is read whole from IMAP and the file is picked from it in the order the detail
    lists the files (:func:`biflok.mail.attachments_of`), so an index means the same file
    everywhere. The answer carries ``Content-Disposition: attachment``, ``Content-Type:
    application/octet-stream`` and ``X-Content-Type-Options: nosniff``; 413 when the file
    decodes to more than :data:`MAX_ATTACHMENT_BYTES`. An index the message does not have is a
    404 with fixed Biflok words — the same answer as a file that cannot be decoded — never
    the exception's words (see the module docstring).
    """
    await _owned(request, user, account_id)
    message, clipped, _, _, _ = await _original(
        request, account_id, uid, folder, max_bytes=MAX_ATTACHMENT_RAW)
    if clipped:
        # An oversized message cannot be decoded safely; the file could be truncated.
        raise HTTPException(413, TOO_LARGE)
    try:
        files = await asyncio.to_thread(_files_of, message)
    except (UnicodeError, ValueError, TypeError, LookupError):
        raise HTTPException(404, ATTACHMENT_NOT_FOUND) from None
    if not 0 <= index < len(files):
        raise HTTPException(404, ATTACHMENT_NOT_FOUND)
    payload = await asyncio.to_thread(_attachment, files[index])
    if payload is None:
        raise HTTPException(404, ATTACHMENT_NOT_FOUND)
    # The cap is checked on the bytes actually decoded, never on a declared size a sender
    # could lie about, and always before any of them is answered.
    if len(payload) > MAX_ATTACHMENT_BYTES:
        raise HTTPException(413, TOO_LARGE)
    name = await asyncio.to_thread(_filename_of, files[index])
    return Response(
        content=payload,
        media_type="application/octet-stream",
        headers={
            "Content-Disposition": await asyncio.to_thread(_content_disposition, name),
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get("/accounts/{account_id}/messages/{uid}/reply-preview", response_model=ReplyPreview)
async def reply_preview(
    request: Request, user: User, account_id: int, uid: int, folder: Folder = None,
    reply_all: Annotated[bool, Query(alias="all")] = False,
) -> ReplyPreview:
    """The server-chosen recipients, subject and quote of a reply (D4, 03 §3.2).

    The recipients come only from the original's Reply-To/From/To/Cc headers, read from their
    undecoded source; reply-all removes every address of the caller's own imap accounts.
    """
    _, _, rows = await _owned(request, user, account_id)
    message, _, _, _, _ = await _original(request, account_id, uid, folder)
    words = await asyncio.to_thread(_text_of, message)
    original = recipients.Original.from_message(message, text=words)
    own: list[str | None] = []
    for row in rows:
        config = dict(row["config"] or {})
        own.extend([smtp_from_address(config), str(config.get("username") or "")])
    try:
        targets = recipients.reply_targets(original, own, reply_all)
    except recipients.ReplyRefused:
        raise _coded(422, "no_reply_address") from None
    try:
        subject: str | None = recipients.reply_subject(original.subject)
    except recipients.HeaderValueError:
        subject = None
    data = {"to": targets.to, "cc": targets.cc, "subject": subject,
            "quoted": recipients.reply_quote(original)}
    preview = _degraded(ReplyPreview, data, ("subject", "quoted"))
    if preview is None:  # pragma: no cover - reply_targets answers plain addresses only
        raise _coded(422, "no_reply_address")
    return preview


# --- Preferences ---------------------------------------------------------------------------


@router.get("/preferences", response_model=MailPreferences)
async def get_preferences(request: Request, user: User) -> MailPreferences:
    """The caller's mail signature (``person_preferences.mail_signature``, 02 §2.2)."""
    person = await own_person(request, user)
    async with request.app.state.db.connect() as connection:
        value = await connection.scalar(text("""
            SELECT value FROM person_preferences WHERE person_key = :person AND key = :key
        """), {"person": person, "key": SIGNATURE_KEY})
    signature = value if isinstance(value, str) else None
    return _degraded(MailPreferences, {"signature": signature}, ("signature",)) or MailPreferences()


@router.get("/cache", response_model=MailCacheSettings)
async def get_cache_settings(request: Request, user: User) -> MailCacheSettings:
    """The caller's cache window in months (3, 6, 12 or 24; default 12)."""
    person = await own_person(request, user)
    months = await cache_store.get_cache_months(request.app.state.db, person)
    return MailCacheSettings(months=months)


@router.put("/cache", response_model=MailCacheSettings)
async def put_cache_settings(
    request: Request, user: User, data: MailCacheSettings,
) -> MailCacheSettings:
    """Save the caller's cache window and immediately prune cached rows older than it."""
    person = await own_person(request, user)
    months = await cache_store.set_cache_months(request.app.state.db, person, data.months)
    cutoff = cache_store.months_cutoff(datetime.now(UTC), months)
    await cache_store.prune_person_cache(request.app.state.db, person, cutoff)
    return MailCacheSettings(months=months)


@router.put("/preferences", response_model=MailPreferences)
async def put_preferences(request: Request, user: User, data: MailPreferences) -> MailPreferences:
    """Save the caller's signature (at most 500 characters); blank or ``null`` removes it."""
    person = await own_person(request, user)
    signature = data.signature if data.signature and data.signature.strip() else None
    async with request.app.state.db.begin() as connection:
        if signature is None:
            await connection.execute(text("""
                DELETE FROM person_preferences WHERE person_key = :person AND key = :key
            """), {"person": person, "key": SIGNATURE_KEY})
        else:
            await connection.execute(text("""
                INSERT INTO person_preferences (person_key, key, value, source, confidence)
                VALUES (:person, :key, CAST(:value AS jsonb), 'explicit', 1)
                ON CONFLICT (person_key, key) DO UPDATE SET value = excluded.value,
                    source = 'explicit', confidence = 1, source_turn_id = NULL,
                    updated_at = clock_timestamp()
            """), {"person": person, "key": SIGNATURE_KEY, "value": json.dumps(signature)})
    return MailPreferences(signature=signature)


# --- Sending, ask Postmaster and sent list (MC-14) -----------------------------------------


@router.post("/accounts/{account_id}/send", response_model=SentMail, status_code=201)
async def send_mail(
    request: Request, user: User, account_id: int, data: SendRequest,
) -> SentMail:
    """Send the mail the person wrote (02 §2.3, 03 §3.4); 201 with the saved row.

    D9 owns the account through :func:`_owned`. A reply/reply_all/forward reads the
    original with PEEK to find its UIDVALIDITY and triage item, so a triaged reply links
    the item and gets its ``replied`` event; the service chooses reply recipients from the
    original's headers (D4) and refuses a typed ``to``/``cc``/``bcc`` on a reply at the
    model boundary (422). Other kinds take only the typed recipients.
    """
    person, _, _ = await _owned(request, user, account_id)
    _sending_disabled()
    item_id: int | None = None
    if data.kind in ("reply", "reply_all"):
        _, _, _, uidvalidity, label = await _original(
            request, account_id, data.uid if data.uid is not None else 0, data.folder)
        found = await _profile_item(
            request, person, account_id, label, uidvalidity, data.uid)
        item_id = int(found["item_id"]) if found is not None else None
    return await _deliver(
        request, person_key=person, account_id=account_id, request=data,
        origin="console", composed_by="person",
        created_by=user["username"], item_id=item_id,
    )


async def _compose_for(
    request: Request, person: str, account_id: int, uid: int, data: AskPostmasterRequest,
) -> tuple[compose.ComposeResult, int | None]:
    """Postmaster writes a reply to one message from the person's instruction; nothing is sent."""
    message, _, _, uidvalidity, label = await _original(
        request, account_id, uid, data.folder)
    found = await _profile_item(request, person, account_id, label, uidvalidity, uid)
    if found is None:
        item_id: int | None = None
        triaged = False
        model_role, max_body_chars = "primary", None
    else:
        item_id = int(found["item_id"])
        triaged = True
        model_role = str(found.get("model_role") or "primary")
        raw_clip = found.get("max_body_chars")
        max_body_chars = (
            int(raw_clip) if isinstance(raw_clip, int) and not isinstance(raw_clip, bool)
            else None
        )
    words = await asyncio.to_thread(_text_of, message)
    original = recipients.Original.from_message(message, text=words)
    clip = max_body_chars if max_body_chars is not None else compose.DEFAULT_MAX_BODY_CHARS
    display_name, signature = await _person_mail_profile(request, person)
    compose_input = compose.ComposeInput(
        original=compose.ComposeOriginal(
            from_name=recipients.sender_name(original) or None,
            from_addr=_first_address(original.from_),
            date=_blank_none(original.date),
            subject=original.subject,
            text=words[:clip],
        ),
        instruction=data.instruction,
        display_name=display_name,
        signature=signature,
        reply_all=data.reply_all,
        triaged=triaged,
        profile_model_role=model_role,
        max_body_chars=max_body_chars,
    )
    try:
        composed = await compose.compose_reply(request.app.state, compose_input)
    except compose.ComposeError:
        raise _coded(service.http_status("compose_failed"), "compose_failed") from None
    return composed, item_id


@router.post(
    "/accounts/{account_id}/messages/{uid}/draft-reply", response_model=DraftReply,
)
async def draft_reply(
    request: Request, user: User, account_id: int, uid: int, data: AskPostmasterRequest,
) -> DraftReply:
    """Postmaster writes a suggested reply the person reviews and edits; nothing is sent.

    Same composition as :func:`ask_postmaster` (identity, signature, triage profile role),
    but the text comes back for the compose form; sending is the person's own ``/send``.
    """
    person, _, _ = await _owned(request, user, account_id)
    composed, _ = await _compose_for(request, person, account_id, uid, data)
    return DraftReply(text=composed.text, model_name=composed.model_name,
                      latency_ms=composed.latency_ms)


@router.post(
    "/accounts/{account_id}/messages/{uid}/ask-postmaster",
    response_model=SentMail, status_code=201,
)
async def ask_postmaster(
    request: Request, user: User, account_id: int, uid: int, data: AskPostmasterRequest,
) -> SentMail:
    """Postmaster writes and sends one reply (02 §2.3, 03 §3.1, D3/D4).

    Order: ownership (D9), kill switch, PEEK the original (404 ``original_gone``), resolve
    the caller's triage item/profile if any (``model_role``/``max_body_chars``), read the
    person's display name and ``mail_signature``, compose with MC-08 (``ComposeError`` ->
    503 ``compose_failed`` and nothing sent), then send its text through MC-07 with
    ``composed_by=postmaster``. The composer never sees recipients; the service chooses
    them from the original's Reply-To/From/To/Cc (D4).
    """
    person, _, _ = await _owned(request, user, account_id)
    _sending_disabled()
    composed, item_id = await _compose_for(request, person, account_id, uid, data)
    send_request = SendRequest(
        kind="reply_all" if data.reply_all else "reply",
        folder=data.folder,
        uid=uid,
        text=composed.text,
    )
    return await _deliver(
        request, person_key=person, account_id=account_id, request=send_request,
        origin="console", composed_by="postmaster",
        created_by=user["username"], item_id=item_id,
        instruction=data.instruction, text=composed.text,
        model_name=composed.model_name, latency_ms=composed.latency_ms,
    )


@router.get("/sent", response_model=list[SentMail])
async def list_sent(
    request: Request, user: User,
    limit: Annotated[int, Query(ge=1, le=SENT_MAX)] = SENT_DEFAULT,
    before_id: Annotated[int | None, Query(ge=1)] = None,
) -> list[SentMail]:
    """The caller's own sent rows, newest first (D9), without the body text.

    ``before_id`` keysets on ``id < before_id``; ``limit`` is 1..100 and defaults to 50, the
    Android client's own bound. ``body_excerpt`` and ``instruction`` are kept as 04 §4.4
    shows; ``text`` is ``None`` on a listing (it is only carried by the 201 answers).
    """
    person = await own_person(request, user)
    params: dict[str, Any] = {"person": person, "limit": limit}
    condition = ""
    if before_id is not None:
        params["before_id"] = before_id
        condition = " AND id < :before_id"
    async with request.app.state.db.connect() as connection:
        rows = await connection.execute(text(f"""
            SELECT {SENT_COLUMNS} FROM mail_sent
            WHERE person_key = :person{condition}
            ORDER BY id DESC LIMIT :limit
        """), params)
        found = [dict(row) for row in rows.mappings()]
    return [SentMail.model_validate(row) for row in found]
