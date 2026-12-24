"""Read one person's mailbox over IMAP: a search for headers, and one message's text.

C6 of the personal-assistant plan. A person who connected a mail account keeps its host,
port, TLS setting, username and folder in a ``person_accounts`` row of kind ``imap`` and
its password — normally an app password — in the encrypted secret beside them, so this
module reads that row, decrypts the secret with the deployment's ``SecretBox`` and speaks
IMAP through the standard library's :mod:`imaplib`. Nothing here writes to the mailbox:
the folder is opened read-only and every fetch asks for a ``BODY.PEEK``, so reading a
message does not mark it seen, and no message is ever moved or deleted.

The mail triage bee has one exception, ``MailClient.mark_seen`` and its companion
``mark_unseen``: a single-UID ``UID STORE ±FLAGS.SILENT (\\Seen)`` on the one message the
bee handled, after re-checking the folder's UIDVALIDITY. Nothing else in this module opens
a folder read-write. The mail client adds the one other write (D6): :func:`append_sent`
saves a message Biflok just sent into the Sent folder with ``APPEND … (\\Seen)``, into a
folder :func:`sent_folder` found in the server's ``LIST`` — a folder is never created.

:class:`MailClient` opens one connection per call in a worker thread, because imaplib
blocks, and gives that connection ten seconds. A person with no mail account, or with one
whose password cannot be read, is told to connect it rather than shown an empty inbox; a
server that refuses the login, is too slow or answers with something unreadable is
reported in words. The password never leaves the login call: no message raised here
repeats it, so neither a log line nor a tool result can carry it.

The two reads answer as dicts ready to be spoken or written as JSON. A search returns the
headers only, newest first: ``{uid, date, from, subject, unread, message_id,
has_attachments}``, with an empty string for a header a message does not carry. The headers
of every hit come back in one batched ``UID FETCH``, not one round trip per message. A
read returns ``{uid, date, from, subject, message_id, text, truncated, attachments}``,
where the text is the message's plain part — or its HTML turned back into words — paged
in four-kilobyte windows, and each attachment is named by ``{filename, size, type}`` but
never read out. A search or a read may name another folder; it is checked against the
server's ``LIST`` before it is opened.
"""

from __future__ import annotations

import asyncio
import base64
import imaplib
import json
import re
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, date, datetime
from email import message_from_bytes, policy
from email.message import Message
from email.parser import BytesHeaderParser
from email.utils import parseaddr, parsedate_to_datetime
from hashlib import sha256
from html.parser import HTMLParser
from typing import Any, NamedTuple

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from .accounts import imap_port
from .settings_store import SecretBox, SecretStorageUnavailable

MISSING = "Connect your mail account first."
UNREADABLE = "Biflok cannot read the stored mail password; connect the mail account again."
REJECTED = "The mail server rejected those credentials."
UNREACHABLE = "Could not reach the mail server."
SLOW = "The mail server did not answer in time."
GARBLED = "The mail server answered with something Biflok could not read."
SEARCH_FAILED = "The mail server could not search the mailbox."
READ_FAILED = "The mail server could not read that message."
NOT_FOUND = "That message is not in the mailbox."
MAILBOX_CHANGED = "The watched mailbox changed while Biflok was checking it. It will check again on the next run."
MAILBOX_CURSOR_UNAVAILABLE = "The mail server did not identify this mailbox's UID sequence."
FLAG_FAILED = "The mail server could not change that message's flags."
DEFAULT_FOLDER = "INBOX"
# A whole-inbox text search on Purelymail takes seven to nine seconds for a year, and the
# server slows under two connections at once, so ten seconds reported real searches as slow.
TIMEOUT = 20
DEFAULT_LIMIT = 20
MAX_LIMIT = 50
# Four kilobytes of cleaned text is what a spoken answer can carry; the rest is dropped.
MAX_TEXT = 4096
HEADERS = ("DATE", "FROM", "TO", "SUBJECT", "MESSAGE-ID")
HEADER_ITEM = f"BODY.PEEK[HEADER.FIELDS ({' '.join(HEADERS)})]"
FETCH_HEADERS = f"(UID FLAGS BODYSTRUCTURE {HEADER_ITEM})"
FETCH_MESSAGE = "(BODY.PEEK[])"
FETCH_CACHE = "(UID FLAGS BODY.PEEK[])"
FETCH_FLAGS = "(FLAGS)"
FETCH_SIZE = "(RFC822.SIZE)"
# The largest raw message the triage bee will hold: above it only the header and the start of
# the body are read (03 §3.3.1), enough for the first text part of nearly any message.
MAX_RAW = 25 * 1024 * 1024
CLIPPED_BODY = 512 * 1024
FETCH_HEADER = "(BODY.PEEK[HEADER])"
FETCH_TEXT_START = f"(BODY.PEEK[TEXT]<0.{CLIPPED_BODY}>)"
UNSEEN_CAP = 200
SEEN = "\\Seen"
MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
FLAGS = re.compile(rb"FLAGS \(([^)]*)\)")
FETCH_START = re.compile(rb"^\d+ \(")
FETCH_UID = re.compile(rb"\bUID (\d+)")
RFC822_SIZE = re.compile(rb"RFC822\.SIZE\s+(\d+)", re.IGNORECASE)
HEADER_LITERAL = re.compile(rb"BODY\[HEADER[^\]]*\]\s*\{\d+\}\s*$", re.IGNORECASE)
# A BODYSTRUCTURE names a file by an attachment disposition or a (file)name parameter.
ATTACHED = re.compile(rb'"attachment"|"filename\*?"|"name\*?"', re.IGNORECASE)
ENCODED_WORD = re.compile(r"=\?[^?]+\?[bBqQ]\?[^?]*\?=")
LIST_LINE = re.compile(rb'^\((?P<flags>[^)]*)\)\s+(?:"(?:[^"\\]|\\.)*"|NIL)\s+(?P<name>.*)$', re.IGNORECASE)
NO_FOLDER = "There is no folder named {folder}. The folders are: {known}."
LIST_FAILED = "The mail server could not list the folders."
SAVE_FAILED = "The mail server could not save the message to the Sent folder."
NOSELECT = "\\noselect"
NONEXISTENT = "\\nonexistent"
# RFC 6154 SPECIAL-USE attributes, lower-cased as list_flags reads them, and the 02 §2.3 kind
# each one is shown as. \All and \Flagged are virtual views, not folders a person files into.
SPECIAL_USE = {
    "\\sent": "sent", "\\drafts": "drafts", "\\trash": "trash",
    "\\junk": "junk", "\\archive": "archive",
}
# A server that names no SPECIAL-USE folder is read by the usual names, in this order; the
# Sent list is 03 §3.5's, word for word. Each kind goes to one folder at most.
FALLBACK_NAMES = {
    "sent": ("Sent", "INBOX.Sent", "Sent Items", "Sent Messages"),
    "drafts": ("Drafts", "INBOX.Drafts"),
    "trash": ("Trash", "INBOX.Trash", "Deleted Items", "Deleted Messages"),
    "junk": ("Junk", "INBOX.Junk", "Spam", "INBOX.Spam", "Junk E-mail"),
    "archive": ("Archive", "INBOX.Archive", "Archives"),
}
INLINE_SPACES = re.compile(r"[ \t\f\v\u00a0]+")
BLANK_LINES = re.compile(r"\n{3,}")


class NoMailbox(LookupError):
    """There is no usable mail account to read, so the person is told to connect one."""


class MailboxChanged(LookupError):
    """The folder's UIDVALIDITY no longer matches the one the caller relied on.

    Nothing was written when this is raised: the folder was checked before any flag was set.
    """

    def __init__(self, message: str = MAILBOX_CHANGED) -> None:
        super().__init__(message)


class MailAccount(NamedTuple):
    """What a mail connection needs: where the mailbox is, and who is asking."""

    host: str
    port: int
    secure: bool
    username: str
    folder: str
    secret: str


async def account_for(
    engine: AsyncEngine, box: SecretBox | None, person_key: str,
) -> MailAccount:
    """Read the person's enabled mail account and decrypt its secret.

    A person who connected no mail account, or whose row lost its password or its host, is
    told to connect one rather than being handed an empty inbox that looks like no mail.
    """
    async with engine.connect() as connection:
        row = (await connection.execute(text("""
            SELECT config, secret FROM person_accounts
            WHERE person_key = :person_key AND kind = 'imap' AND enabled
            ORDER BY verified_at DESC NULLS LAST, id LIMIT 1
        """), {"person_key": person_key})).mappings().first()
    settings = dict(row["config"] or {}) if row is not None else {}
    host = str(settings.get("host") or "").strip()
    username = str(settings.get("username") or "").strip()
    if row is None or not host or not username or not row["secret"]:
        raise NoMailbox(MISSING)
    if box is None:
        raise LookupError(UNREADABLE)
    try:
        secret = box.decrypt(row["secret"])
    except SecretStorageUnavailable:
        raise LookupError(UNREADABLE) from None
    if not secret:
        raise NoMailbox(MISSING)
    folder = str(settings.get("folder") or "").strip() or DEFAULT_FOLDER
    return MailAccount(host, imap_port(settings), bool(settings.get("ssl", True)), username, folder, secret)


async def account_by_id(
    engine: AsyncEngine, box: SecretBox | None, account_id: int,
) -> MailAccount:
    """Read one named mail account and decrypt its secret, whatever person owns it.

    The account must be an enabled ``imap`` row with a host, a username and a secret; the
    caller has already checked that it belongs to the person it is reading for. A row that is
    missing, of another kind, switched off or without usable settings is reported as an
    account to connect rather than guessed at, and the password never leaves this function.
    """
    async with engine.connect() as connection:
        row = (await connection.execute(text("""
            SELECT config, secret FROM person_accounts
            WHERE id = :id AND kind = 'imap' AND enabled
        """), {"id": account_id})).mappings().first()
    settings = dict(row["config"] or {}) if row is not None else {}
    host = str(settings.get("host") or "").strip()
    username = str(settings.get("username") or "").strip()
    if row is None or not host or not username or not row["secret"]:
        raise NoMailbox(MISSING)
    if box is None:
        raise LookupError(UNREADABLE)
    try:
        secret = box.decrypt(row["secret"])
    except SecretStorageUnavailable:
        raise LookupError(UNREADABLE) from None
    if not secret:
        raise NoMailbox(MISSING)
    folder = str(settings.get("folder") or "").strip() or DEFAULT_FOLDER
    return MailAccount(host, imap_port(settings), bool(settings.get("ssl", True)), username, folder, secret)


def mail_for(
    engine: AsyncEngine, box: SecretBox | None, person_key: str, *, scope: str | None = None,
) -> Callable[[], Awaitable[MailClient | None]]:
    """Bind one person's mailbox, read fresh on every call, for the tools that use it.

    The opener answers ``None`` when the person has no mailbox to read, so the tools can
    say so in words; one that is unreadable for another reason is left to be raised.
    """

    async def open_mailbox() -> MailClient | None:
        try:
            account = await account_for(engine, box, person_key)
        except NoMailbox:
            return None
        return MailClient(account, scope)

    return open_mailbox


class MailboxCursor(NamedTuple):
    scope: str
    last_uid: int


def uid_response(client: Any, code: str) -> int:
    _, values = client.response(code)
    value = values[0] if values else None
    if isinstance(value, bytes) and re.fullmatch(rb"[0-9]{1,10}", value):
        number = int(value)
        if 0 < number < 2**32:
            return number
    raise LookupError(MAILBOX_CURSOR_UNAVAILABLE)


@dataclass(frozen=True)
class MailClient:
    """One mailbox, read read-only through imaplib in a worker thread."""

    account: MailAccount
    expected_scope: str | None = None

    def scope(self, client: Any) -> str:
        host, port, secure, username, folder, _ = self.account
        mailbox = [host.lower(), port, secure, username, folder, uid_response(client, "UIDVALIDITY")]
        return sha256(json.dumps(mailbox).encode()).hexdigest()

    async def cursor(self) -> MailboxCursor:
        return await self.perform(
            lambda client: MailboxCursor(self.scope(client), uid_response(client, "UIDNEXT") - 1),
            SEARCH_FAILED,
        )

    async def search(self, **arguments) -> list[dict]:
        """The headers of the newest messages that match, without their bodies."""
        return (await self.search_page(**arguments))["messages"]

    async def search_page(
        self, *, sender: str | None = None, subject: str | None = None, text: str | None = None,
        to: str | None = None, since: date | None = None, before: date | None = None,
        unread: bool = False, limit: int = DEFAULT_LIMIT, offset: int = 0,
        folder: str | None = None, after_uid: int | None = None, count_only: bool = False,
    ) -> dict:
        """One page of matching headers, ``{total, messages}``, newest first; only the total when counting."""
        criteria = search_criteria(sender=sender, subject=subject, text=text, to=to,
                                   since=since, before=before, unread=unread)
        if after_uid is not None:
            if after_uid >= 2**32 - 1:
                return {"total": 0, "messages": []}
            criteria.extend(["UID", f"{after_uid + 1}:*"])
        return await self.perform(
            lambda client: search_headers(client, criteria, limit, offset=offset, after_uid=after_uid,
                                          count_only=count_only),
            SEARCH_FAILED, folder,
        )

    async def read(self, uid: int, *, offset: int = 0, folder: str | None = None) -> dict:
        """One whole message read as headers and text; its attachments are named, not read."""
        return await self.perform(lambda client: read_message(client, uid, offset=offset), READ_FAILED, folder)

    async def status(self) -> tuple[int, int]:
        """The open folder's ``UIDVALIDITY`` and ``UIDNEXT``, read without changing anything."""
        return await self.perform(
            lambda client: (uid_response(client, "UIDVALIDITY"), uid_response(client, "UIDNEXT")),
            SEARCH_FAILED,
        )

    async def unseen_after(self, uid: int, limit: int = UNSEEN_CAP, oldest: bool = False) -> list[int]:
        """The UNSEEN messages newer than ``uid``, newest first, at most ``limit`` of them.

        The limit is held to 1..200 as the poller's cap requires. IMAP answers a range that
        holds no UID with the highest UID anyway, so the result is filtered again here; a
        mailbox that sends every UID of a wrapped range never returns more than the limit.
        ``oldest`` keeps the lowest UIDs of the range instead (the poller takes mail in the
        order it arrived, so a page never skips the older messages).
        """
        capped = unseen_cap(limit)
        if not isinstance(uid, int) or isinstance(uid, bool) or not 0 <= uid < MAX_UID:
            raise ValueError("The last seen UID must be a whole number between 0 and 2**32 - 2")
        if uid + 1 >= MAX_UID:
            return []

        def search(client: Any) -> list[int]:
            status, data = client.uid("SEARCH", "UID", uid_range(uid), "UNSEEN")
            if status != "OK":
                raise LookupError(SEARCH_FAILED)
            found = [number for number in uids_of(data) if number > uid]
            return found[-capped:] if oldest else found[:capped]

        return await self.perform(search, SEARCH_FAILED)

    async def headers(self, uids: list[int]) -> list[dict]:
        """The headers of the named messages in one batched FETCH, bodies unread."""
        return await self.perform(lambda client: headers_of(client, uids), SEARCH_FAILED)

    async def fetch_raw(self, uid: int, max_bytes: int = MAX_RAW) -> bytes | None:
        """One whole message as received, ``None`` only when it is gone.

        A message larger than ``max_bytes`` comes back as a :class:`ClippedMessage`: its header
        and the first :data:`CLIPPED_BODY` bytes of its body (03 §3.3.1). Every read is a
        ``BODY.PEEK``, so a read never sets ``\\Seen``.
        """
        return await self.perform(lambda client: raw_message(client, uid, max_bytes), READ_FAILED)

    async def flags(self, uid: int) -> set[str] | None:
        """The flags on one message, ``None`` when it is no longer in the mailbox."""
        return await self.perform(lambda client: message_flags(client, uid), READ_FAILED)

    async def mark_seen(self, uid: int, expected_uidvalidity: int) -> None:
        """Set ``\\Seen`` on one message, the only write the triage bee makes to a mailbox.

        The UIDVALIDITY is required: without it the folder cannot be proven unchanged, and a
        flag is never stored on an unproven folder.
        """
        await self._store_seen(uid, expected_uidvalidity, seen=True)

    async def mark_unseen(self, uid: int, expected_uidvalidity: int) -> None:
        """Clear ``\\Seen`` on one message, only when the person asks to read it again."""
        await self._store_seen(uid, expected_uidvalidity, seen=False)

    async def _store_seen(self, uid: int, expected_uidvalidity: int, *, seen: bool) -> None:
        """Open the folder read-write, check its UIDVALIDITY and STORE one message's flag.

        A UIDVALIDITY that is missing or no longer matches raises :class:`MailboxChanged`
        before anything is written. The operation is built here alone, so only this one UID's
        ``\\Seen`` flag can ever be touched.
        """
        await self.perform(
            lambda client: store_seen_flag(client, uid, expected_uidvalidity, seen=seen),
            FLAG_FAILED, readonly=False,
        )

    async def folders(self) -> list[FolderInfo]:
        """Every folder of the mailbox with its SPECIAL-USE kind, from one ``LIST``."""
        return await self.perform(list_folders, LIST_FAILED)

    async def messages(
        self, folder: str | None = None, *, offset: int = 0, limit: int = MAX_LIMIT,
        q: str | None = None, unread: bool = False,
    ) -> dict:
        """One page of a folder's messages, newest first, read with PEEK (:func:`list_messages`)."""
        label = (folder or "").strip() or self.account.folder
        return await self.perform(
            lambda client: list_messages(client, label, offset, limit, q, unread),
            SEARCH_FAILED, folder,
        )

    async def save_sent(self, raw: bytes, configured: str | None = None) -> str | None:
        """APPEND a sent message to the Sent folder (03 §3.5) and name it; ``None`` when there is none.

        The connection opens the account's folder read-only as every read does, then sends
        ``LIST`` and the one ``APPEND``; no folder is ever created.
        """
        def save(client: Any) -> str | None:
            folder = sent_folder(client, configured)
            if folder is not None:
                append_sent(client, folder, raw)
            return folder

        return await self.perform(save, SAVE_FAILED)

    async def perform(
        self, work: Callable[[Any], Any], failure: str, folder: str | None = None,
        *, readonly: bool = True, timeout: float | None = None,
    ):
        """Do one read in a thread, with a deadline, and say any failure in words."""
        wait = TIMEOUT if timeout is None else timeout
        try:
            async with asyncio.timeout(wait):
                return await asyncio.to_thread(
                    self.session, work, folder, readonly=readonly, timeout=wait)
        except TimeoutError:
            raise LookupError(SLOW) from None
        except LookupError:
            raise
        except imaplib.IMAP4.error:
            raise LookupError(failure) from None
        except (OSError, EOFError):
            raise LookupError(UNREACHABLE) from None
        except UnicodeError:
            raise LookupError(GARBLED) from None

    def session(self, work: Callable[[Any], Any], folder: str | None = None, *,
                readonly: bool = True, timeout: float = TIMEOUT):
        """Log in, open the folder read-only, do the one read, and log out whatever happened.

        The account's own folder is opened as saved; any other is first looked up in the
        server's ``LIST``, so a folder the model made up is refused by name. Only the flag
        change opens the folder read-write; everything else stays read-only.
        """
        account = self.account
        connect = imaplib.IMAP4_SSL if account.secure else imaplib.IMAP4
        client = connect(account.host, account.port, timeout=timeout)
        try:
            try:
                client.login(account.username, account.secret)
            except imaplib.IMAP4.error:
                raise LookupError(REJECTED) from None
            name = account.folder
            if folder and folder.strip() and folder.strip() != account.folder:
                name = listed_folder(client, folder.strip())
            status, _ = client.select(mailbox_name(name), readonly=readonly)
            if status != "OK":
                raise LookupError(f"The mail server could not open the folder {name}.")
            if self.expected_scope is not None and (name != account.folder or self.scope(client) != self.expected_scope):
                raise MailboxChanged()
            return work(client)
        finally:
            with suppress(Exception):
                client.logout()


def folder_names(data) -> list[str]:
    """The selectable folders in a LIST answer, as the server spells them (modified UTF-7)."""
    return [name for flags, name in list_entries(data) if NOSELECT not in flags]


def list_entries(data) -> list[tuple[frozenset[str], str]]:
    """Every folder in a LIST answer as ``(flags, name)``: flags lower-cased, name as sent.

    A name sent as a quoted string loses its quotes and escapes; one sent as a literal is the
    literal's payload. A line that is not a LIST answer is skipped.
    """
    entries: list[tuple[frozenset[str], str]] = []
    for item in data or []:
        if isinstance(item, tuple):
            # A name sent as a literal: the line ends in {n} and the name is the payload.
            line, literal = bytes(item[0] or b""), bytes(item[1] or b"")
            found = LIST_LINE.match(re.sub(rb"\{\d+\}$", b"", line).rstrip() + b" x")
            if found:
                entries.append((list_flags(found["flags"]), literal.decode("ascii", "replace")))
            continue
        if not item:
            continue
        found = LIST_LINE.match(bytes(item).strip())
        if found is None:
            continue
        name = found["name"].strip()
        if name.startswith(b'"') and name.endswith(b'"') and len(name) >= 2:
            name = re.sub(rb"\\(.)", rb"\1", name[1:-1])
        entries.append((list_flags(found["flags"]), name.decode("ascii", "replace")))
    return entries


def list_flags(flags: bytes) -> frozenset[str]:
    """The name attributes of one LIST line, lower-cased: ``\\noselect``, ``\\sent`` and so on."""
    return frozenset(flag.casefold() for flag in flags.decode("ascii", "replace").split())


def utf7_decoded(name: str) -> str:
    """A folder name read back from IMAP's modified UTF-7, so "Sendt &AOY-" reads "Sendt æ"."""
    def run(found: re.Match) -> str:
        chunk = found[1]
        if not chunk:
            return "&"
        padded = chunk.replace(",", "/") + "=" * (-len(chunk) % 4)
        try:
            return base64.b64decode(padded).decode("utf-16-be")
        except (ValueError, UnicodeError):
            return found[0]
    return re.sub(r"&([A-Za-z0-9+,]*)-", run, name)


def listed_folder(client: Any, wanted: str) -> str:
    """The server's own name for a folder the person named, or a refusal that lists them all."""
    status, data = client.list()
    if status != "OK":
        raise LookupError(SEARCH_FAILED)
    names = folder_names(data)
    for name in names:
        if wanted in (name, utf7_decoded(name)):
            return name
    folded = wanted.casefold()
    for name in names:
        if folded in (name.casefold(), utf7_decoded(name).casefold()):
            return name
    known = ", ".join(utf7_decoded(name) for name in names) or "none"
    raise LookupError(NO_FOLDER.format(folder=wanted, known=known))


def mailbox_name(name: str) -> str:
    """A folder name as SELECT reads it: quoted when it holds a space or a quote."""
    if re.fullmatch(r"[^\s\"\\(){}%*]+", name):
        return name
    return '"' + name.replace("\\", "\\\\").replace('"', '\\"') + '"'


def search_criteria(
    *, sender: str | None = None, subject: str | None = None, text: str | None = None,
    to: str | None = None, since: date | None = None, before: date | None = None,
    unread: bool = False,
) -> list[str]:
    """The IMAP search keys the arguments ask for, in the order a server reads them."""
    criteria: list[str] = []
    if sender and sender.strip():
        criteria.extend(["FROM", quoted(sender)])
    if to and to.strip():
        criteria.extend(["TO", quoted(to)])
    if subject and subject.strip():
        criteria.extend(["SUBJECT", quoted(subject)])
    if text and text.strip():
        criteria.extend(["TEXT", quoted(text)])
    if since is not None:
        criteria.extend(["SINCE", imap_date(since)])
    if before is not None:
        criteria.extend(["BEFORE", imap_date(before)])
    if unread:
        criteria.append("UNSEEN")
    return criteria


def quoted(value: str) -> str:
    """A search word as an IMAP quoted string, without the quotes it cannot carry."""
    words = " ".join(value.replace('"', " ").replace("\\", " ").split())
    return f'"{words}"'


def imap_date(day: date) -> str:
    """A day the way an IMAP ``SINCE`` reads it, whatever the machine's locale is."""
    return f"{day.day:02d}-{MONTHS[day.month - 1]}-{day.year}"


def clamped(limit: int | None) -> int:
    """How many messages one search may return: twenty unless asked, fifty at most."""
    if not isinstance(limit, int) or isinstance(limit, bool):
        return DEFAULT_LIMIT
    return max(1, min(limit, MAX_LIMIT))


MAX_UID = 2**32 - 1


def positive_uid(uid: Any) -> bool:
    """Whether a value names a message: a whole number that is not a bool and is positive."""
    return isinstance(uid, int) and not isinstance(uid, bool) and 0 < uid < MAX_UID


def unseen_cap(limit: Any) -> int:
    """How many UNSEEN UIDs one poll may take: 200 unless asked, never more, never below one."""
    if not isinstance(limit, int) or isinstance(limit, bool):
        return UNSEEN_CAP
    return max(1, min(limit, UNSEEN_CAP))


def cache_uids(client: Any, since: date) -> tuple[int | None, list[int]]:
    """The folder's UIDVALIDITY and the positive UIDs of messages dated since ``since``.

    The folder must already be open read-only. A folder whose server names no UIDVALIDITY
    answers ``(None, [])`` so the caller skips it; a refused SEARCH raises
    :class:`LookupError` with :data:`SEARCH_FAILED`. UIDs come newest first, de-duplicated.
    """
    try:
        uidvalidity: int | None = uid_response(client, "UIDVALIDITY")
    except LookupError:
        return None, []
    status, data = client.uid("SEARCH", "SINCE", imap_date(since))
    if status != "OK":
        raise LookupError(SEARCH_FAILED)
    uids = sorted({uid for uid in uids_of(data) if positive_uid(uid)}, reverse=True)
    return uidvalidity, uids


def cache_entries(
    client: Any, uids: list[int], *, max_text: int = 100_000,
) -> list[dict]:
    """The cache rows of the named messages, read with PEEK and never with attachments.

    The folder must already be open read-only. Each message is one ``BODY.PEEK[]`` fetch
    that carries its flags too; a message that is gone (or cannot be parsed) is skipped
    without failing the batch, while an IMAP failure still propagates. ``body_text`` carries
    only the cleaned words of the message's text part, truncated to ``max_text`` characters;
    attachment payloads and names are never stored. The sender split follows
    :func:`summary_of` (D17).
    """
    entries: list[dict] = []
    for uid in uids:
        if not positive_uid(uid):
            continue
        status, data = client.uid("FETCH", str(uid), FETCH_CACHE)
        if status != "OK":
            raise LookupError(READ_FAILED)
        metadata, raw = fetch_parts(data)
        if not raw:
            continue
        if len(raw) > MAX_RAW:
            head, _, body = raw.partition(b"\r\n\r\n")
            raw = head + b"\r\n\r\n" + body[:CLIPPED_BODY]
        found_flags = FLAGS.search(bytes(metadata or b""))
        if found_flags is None:
            flags = message_flags(client, uid)
            if flags is None:
                continue
        else:
            flags = {
                flag.strip().casefold()
                for flag in found_flags[1].decode("latin-1").split()
            }
        try:
            message = message_from_bytes(raw, policy=policy.default)
            date_text = _cache_text(header_text(message, "Date"))
            has_attachments = any(
                not part.is_multipart() and is_attachment(part)
                for part in message.walk()
            )
            header = {
                "uid": uid,
                "date": date_text,
                "from": header_text(message, "From"),
                "to": header_text(message, "To"),
                "subject": header_text(message, "Subject"),
                "unread": SEEN.casefold() not in flags,
                "message_id": header_text(message, "Message-ID"),
                "has_attachments": has_attachments,
                "_from_raw": _raw_header(message, "From"),
            }
            summary = summary_of(header, "")
            words = _cache_text(cleaned(body_text(message)))
            if isinstance(max_text, int) and not isinstance(max_text, bool) and max_text >= 0:
                words = words[:max_text]
            entries.append({
                "uid": uid,
                "message_id": _cache_text(header["message_id"]),
                "date_text": date_text,
                "sent_at": _cache_sent_at(date_text),
                "from_name": _cache_text(summary["from_name"]),
                "from_addr": _cache_optional_text(summary["from_addr"]),
                "to_text": _cache_text(summary["to"]),
                "subject": _cache_text(summary["subject"]),
                "body_text": words,
                "has_attachments": bool(summary["has_attachments"]),
                "unread": bool(summary["unread"]),
            })
        except Exception:  # noqa: BLE001, S112 - one unreadable message never fails the batch
            continue
    return entries


def _cache_text(value: Any) -> str:
    """Cache-stored text without NUL, which PostgreSQL text columns refuse."""
    text = value if isinstance(value, str) else ("" if value is None else str(value))
    return text.replace("\x00", "")


def _cache_optional_text(value: Any) -> str | None:
    """An optional cache text field, kept ``None`` when absent."""
    return None if value is None else _cache_text(value)


def _cache_sent_at(date_text: str) -> datetime | None:
    """A Date header parsed as an aware UTC datetime, or ``None`` when it cannot be parsed."""
    if not date_text:
        return None
    try:
        parsed = parsedate_to_datetime(date_text)
    except (TypeError, ValueError, IndexError, OverflowError):
        return None
    if parsed is None:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def uid_range(uid: int) -> str:
    """The UID sequence that starts just after ``uid``; a SEARCH never reads it as reversed.

    A UID outside the mailbox's range is refused rather than turned into a range that would
    mean "all" or would wrap; callers that know nothing is newer ask for no range at all.
    """
    if not isinstance(uid, int) or isinstance(uid, bool) or not 0 <= uid < MAX_UID:
        raise ValueError("A UID must be a whole number between 0 and 2**32 - 2")
    if uid + 1 >= MAX_UID:
        return f"{MAX_UID}:{MAX_UID}"
    return f"{uid + 1}:*"


class ClippedMessage(bytes):
    """A message above the size cap: its header and the start of its body, not the whole."""


def raw_message(client: Any, uid: int, max_bytes: int = MAX_RAW) -> bytes | None:
    """One whole message fetched with ``BODY.PEEK[]``, ``None`` only when it is gone.

    A server that answers how large the message is lets an oversized one be read as its header
    and the start of its body (:func:`clipped_message`) without fetching the rest; one that was
    read to the end and passed the cap is clipped the same way.
    """
    size = message_size(client, uid)
    if size is not None and size > max_bytes:
        return clipped_message(client, uid)
    status, data = client.uid("FETCH", str(uid), FETCH_MESSAGE)
    if status != "OK":
        raise LookupError(READ_FAILED)
    _, raw = fetch_parts(data)
    if not raw:
        return None
    if len(raw) > max_bytes:
        head, _, body = raw.partition(b"\r\n\r\n")
        return ClippedMessage(head + b"\r\n\r\n" + body[:CLIPPED_BODY])
    return raw


def clipped_message(client: Any, uid: int) -> ClippedMessage | None:
    """An oversized message's header and first body bytes, ``None`` when it is gone.

    Two ``BODY.PEEK`` reads: ``[HEADER]`` and ``[TEXT]<0.CLIPPED_BODY>``. The start of the
    body holds the first text part of a MIME message, which is what classification needs.
    """
    status, data = client.uid("FETCH", str(uid), FETCH_HEADER)
    if status != "OK":
        raise LookupError(READ_FAILED)
    _, head = fetch_parts(data)
    if not head:
        return None
    status, data = client.uid("FETCH", str(uid), FETCH_TEXT_START)
    if status != "OK":
        raise LookupError(READ_FAILED)
    _, body = fetch_parts(data)
    head = head.rstrip(b"\r\n") + b"\r\n\r\n"
    return ClippedMessage(head + body[:CLIPPED_BODY])


def message_size(client: Any, uid: int) -> int | None:
    """How many bytes a message's body is, asked of ``RFC822.SIZE`` without fetching the body."""
    status, data = client.uid("FETCH", str(uid), FETCH_SIZE)
    if status != "OK":
        raise LookupError(READ_FAILED)
    for item in data or []:
        chunk = item[0] if isinstance(item, tuple) else item
        if isinstance(chunk, str):
            chunk = chunk.encode("latin-1")
        found = RFC822_SIZE.search(bytes(chunk or b""))
        if found:
            return int(found[1])
    return None


def message_flags(client: Any, uid: int) -> set[str] | None:
    """One message's flags, lower-cased, or ``None`` when the mailbox no longer holds it."""
    status, data = client.uid("FETCH", str(uid), FETCH_FLAGS)
    if status != "OK":
        raise LookupError(READ_FAILED)
    for item in data or []:
        chunk = item[0] if isinstance(item, tuple) else item
        if isinstance(chunk, str):
            chunk = chunk.encode("latin-1")
        chunk = bytes(chunk or b"")
        # Only a record that names the UID asked for is that message; an empty FLAGS () is
        # a real answer, a message the mailbox has expunged is not.
        if not re.search(rb"UID " + str(int(uid)).encode() + rb"(?!\d)", chunk):
            continue
        found = FLAGS.search(chunk)
        if found is None:
            continue
        return {flag.strip().casefold() for flag in found[1].decode("latin-1").split()}
    return None


def store_seen_flag(client: Any, uid: Any, expected_uidvalidity: Any, *, seen: bool) -> None:
    """Re-check the folder's UIDVALIDITY, then STORE ``\\Seen`` on or off for one UID.

    The operation is fixed here to ``+FLAGS.SILENT (\\Seen)`` or ``-FLAGS.SILENT (\\Seen)``;
    a missing or mismatched UIDVALIDITY, or a UID that is not a positive whole number, raises
    :class:`MailboxChanged` before the server is sent anything.
    """
    if not positive_uid(uid) or not isinstance(expected_uidvalidity, int) \
            or isinstance(expected_uidvalidity, bool) or expected_uidvalidity <= 0:
        raise MailboxChanged()
    try:
        current = uid_response(client, "UIDVALIDITY")
    except LookupError:
        raise MailboxChanged() from None
    if current != expected_uidvalidity:
        raise MailboxChanged()
    operation = f"{'+' if seen else '-'}FLAGS.SILENT ({SEEN})"
    status, _ = client.uid("STORE", str(uid), operation)
    if status != "OK":
        raise LookupError(FLAG_FAILED)


MOVE_FAILED = "The mail server could not move that message."
DELETE_FAILED = "The mail server could not delete that message."
DELETED = "\\Deleted"


def _checked_folder(client: Any, uid: Any, expected_uidvalidity: Any) -> None:
    """Refuse a write on a folder whose UIDVALIDITY moved, or a UID that is not one number."""
    if not positive_uid(uid) or not isinstance(expected_uidvalidity, int) \
            or isinstance(expected_uidvalidity, bool) or expected_uidvalidity <= 0:
        raise MailboxChanged()
    try:
        current = uid_response(client, "UIDVALIDITY")
    except LookupError:
        raise MailboxChanged() from None
    if current != expected_uidvalidity:
        raise MailboxChanged()


def _capabilities(client: Any) -> set[str]:
    return {str(value).upper() for value in (getattr(client, "capabilities", None) or ())}


def _expunge_one(client: Any, uid: int, failure: str) -> None:
    """Expunge one ``\\Deleted`` UID: ``UID EXPUNGE`` with UIDPLUS, plain EXPUNGE otherwise."""
    if "UIDPLUS" in _capabilities(client):
        status, _ = client.uid("EXPUNGE", str(uid))
    else:
        status, _ = client.expunge()
    if status != "OK":
        raise LookupError(failure)


def move_message(client: Any, uid: Any, expected_uidvalidity: Any, target: str) -> None:
    """Move one UID out of the open (read-write) folder into ``target``, a LISTed server name.

    ``UID MOVE`` (RFC 6851) when the server offers it; else ``UID COPY``, ``\\Deleted`` and
    the expunge of that UID. Nothing is created; a target the server does not list is refused.
    """
    _checked_folder(client, uid, expected_uidvalidity)
    if "MOVE" in _capabilities(client):
        status, _ = client.uid("MOVE", str(uid), mailbox_name(target))
        if status != "OK":
            raise LookupError(MOVE_FAILED)
        return
    status, _ = client.uid("COPY", str(uid), mailbox_name(target))
    if status != "OK":
        raise LookupError(MOVE_FAILED)
    status, _ = client.uid("STORE", str(uid), f"+FLAGS.SILENT ({DELETED})")
    if status != "OK":
        raise LookupError(MOVE_FAILED)
    _expunge_one(client, int(uid), MOVE_FAILED)


def delete_message(client: Any, uid: Any, expected_uidvalidity: Any) -> None:
    """Delete one UID for good from the open (read-write) folder: ``\\Deleted`` and expunge."""
    _checked_folder(client, uid, expected_uidvalidity)
    status, _ = client.uid("STORE", str(uid), f"+FLAGS.SILENT ({DELETED})")
    if status != "OK":
        raise LookupError(DELETE_FAILED)
    _expunge_one(client, int(uid), DELETE_FAILED)


class FolderInfo(NamedTuple):
    """One selectable folder: the server's name, the name a person reads, and its SPECIAL-USE kind.

    ``name`` is spelled as the server sent it (modified UTF-7) and is what a later SELECT or
    APPEND must be given; ``display`` is that name decoded. ``special`` is one of ``inbox``,
    ``sent``, ``drafts``, ``trash``, ``junk``, ``archive`` or ``None`` (02 §2.3 ``FolderEntry``).
    """

    name: str
    display: str
    special: str | None


def listed(client: Any) -> list[tuple[frozenset[str], str]]:
    """The server's ``LIST "" *`` answer as ``(flags, name)``; a refusal is said in words."""
    status, data = client.list()
    if status != "OK":
        raise LookupError(LIST_FAILED)
    return list_entries(data)


def list_folders(client: Any) -> list[FolderInfo]:
    """Every folder a person can open, in the server's order, each marked with its kind.

    INBOX is ``inbox`` whatever its case. A folder carrying an RFC 6154 SPECIAL-USE attribute
    (``\\Sent``, ``\\Drafts``, ``\\Trash``, ``\\Junk``, ``\\Archive``) gets that kind; a kind no
    folder carries is given to the first folder whose name is one of :data:`FALLBACK_NAMES`.
    Each kind marks one folder at most. ``\\Noselect`` and ``\\NonExistent`` folders are left
    out. Only ``LIST`` is sent: nothing is selected, created or changed.
    """
    entries = [(flags, name) for flags, name in listed(client)
               if NOSELECT not in flags and NONEXISTENT not in flags]
    kinds: dict[str, str] = {}
    for flags, name in entries:
        if name.casefold() == "inbox":
            kinds.setdefault(name, "inbox")
            continue
        for flag in sorted(flags):
            special = SPECIAL_USE.get(flag)
            if special and special not in kinds.values() and name not in kinds:
                kinds[name] = special
    for special, candidates in FALLBACK_NAMES.items():
        if special in kinds.values():
            continue
        found = named_folder([name for _, name in entries if name not in kinds], candidates)
        if found is not None:
            kinds[found] = special
    return [FolderInfo(name, utf7_decoded(name), kinds.get(name)) for _, name in entries]


def named_folder(names: list[str], candidates: tuple[str, ...]) -> str | None:
    """The first of ``candidates`` the folder list holds, matched exactly and then by case."""
    for candidate in candidates:
        for name in names:
            if candidate in (name, utf7_decoded(name)):
                return name
        folded = candidate.casefold()
        for name in names:
            if folded in (name.casefold(), utf7_decoded(name).casefold()):
                return name
    return None


def sent_folder(client: Any, configured: str | None) -> str | None:
    """Where a sent message is saved, as the server spells it, or ``None`` to skip saving (03 §3.5).

    The account's ``sent_folder`` setting wins when it is set: it is looked up in the server's
    ``LIST`` (by its server name or its decoded name, then by case), and a setting the server
    does not list answers ``None`` rather than falling back to another folder. Without a
    setting, the folder with the SPECIAL-USE ``\\Sent`` attribute is used, else the first of
    ``Sent``, ``INBOX.Sent``, ``Sent Items``, ``Sent Messages`` that exists. A folder is never
    created; only ``LIST`` is sent.
    """
    entries = [(flags, name) for flags, name in listed(client)
               if NOSELECT not in flags and NONEXISTENT not in flags]
    names = [name for _, name in entries]
    wanted = (configured or "").strip()
    if wanted:
        return named_folder(names, (wanted,))
    for flags, name in entries:
        if "\\sent" in flags:
            return name
    return named_folder(names, FALLBACK_NAMES["sent"])


def message_query(q: str | None, unread: bool = False) -> list[str]:
    """The SEARCH keys of a mailbox list: ``q`` in From, Subject or To, and UNSEEN when asked.

    The words are matched against headers only — a body search (``TEXT``) is far slower on
    real servers — and pass through :func:`quoted`, so they cannot add search keys of their own.
    """
    criteria: list[str] = []
    if q and q.strip():
        words = quoted(q)
        criteria.extend(["OR", "FROM", words, "OR", "SUBJECT", words, "TO", words])
    if unread:
        criteria.append("UNSEEN")
    return criteria


def list_messages(
    client: Any, folder: str, offset: int = 0, limit: int = MAX_LIMIT, q: str | None = None,
    unread: bool = False,
) -> dict:
    """One page of the open folder's messages, newest first, for the mail client (02 §2.3).

    The folder must already be open read-only (as :meth:`MailClient.session` opens it);
    ``folder`` is the name each row is labelled with. Built on :func:`search_headers`, so it
    sends one ``UID SEARCH`` and one batched ``BODY.PEEK`` header ``FETCH`` and never sets
    ``\\Seen``. Answers ``{messages, next_offset, total, uidvalidity}``: each message is
    ``{uid, folder, date, from_name, from_addr, to, subject, unread, has_attachments}``,
    ``next_offset`` is where the next page starts or ``None`` on the last page, and
    ``uidvalidity`` is the folder's, or ``None`` when the server did not say.
    """
    start = offset if isinstance(offset, int) and not isinstance(offset, bool) and offset > 0 else 0
    size = clamped(limit)
    found = search_headers(client, message_query(q, unread), size, offset=start, with_raw=True)
    following = start + size
    try:
        uidvalidity: int | None = uid_response(client, "UIDVALIDITY")
    except LookupError:
        uidvalidity = None
    return {
        "messages": [summary_of(header, folder) for header in found["messages"]],
        "next_offset": following if following < found["total"] else None,
        "total": found["total"],
        "uidvalidity": uidvalidity,
    }


def summary_of(header: dict, folder: str) -> dict:
    """One :func:`headers_of` row as a mail-client list row, the sender split in name and address.

    Decision 17: an RFC 2047 encoded-word From never supplies the list's ``from_addr`` when
    the raw header does not itself name a plain address — ``from_addr`` is ``None`` (the
    decoded display name stays intact in ``from_name``). Sending uses raw header text.
    """
    name, address = parseaddr(header.get("from") or "")
    from_addr: str | None = address.strip() if "@" in address else ""
    raw = header.get("_from_raw")
    if isinstance(raw, str) and ENCODED_WORD.search(raw):
        _, raw_address = parseaddr(raw)
        if "@" not in raw_address:
            from_addr = None
    return {
        "uid": header["uid"],
        "folder": folder,
        "date": header.get("date") or "",
        "from_name": " ".join(name.split()),
        "from_addr": from_addr,
        "to": header.get("to") or "",
        "subject": header.get("subject") or "",
        "unread": bool(header.get("unread")),
        "has_attachments": bool(header.get("has_attachments")),
    }


def append_sent(client: Any, folder: Any, raw: Any, when: datetime | None = None) -> None:
    """Save one message Biflok just sent into the Sent folder: the only APPEND this module makes.

    Exactly one command is sent, ``APPEND <folder> (\\Seen) <date> {literal}``, with the
    folder as :func:`sent_folder` named it (quoted when it must be) and the date ``when`` or
    now. Nothing is selected, created, copied or expunged (D6). A folder that is not a
    single-line name, or a message that is not non-empty bytes, is refused before the server is
    sent anything; a server that refuses the APPEND is said in words.
    """
    if not isinstance(folder, str) or not folder.strip() or "\r" in folder or "\n" in folder:
        raise ValueError("The Sent folder must be a single-line folder name")
    if not isinstance(raw, bytes) or not raw:
        raise ValueError("The message to save must be non-empty bytes")
    moment = when if when is not None else datetime.now(UTC)
    status, _ = client.append(mailbox_name(folder), f"({SEEN})", moment, raw)
    if status != "OK":
        raise LookupError(SAVE_FAILED)


def uids_of(data) -> list[int]:
    """The UIDs in a SEARCH answer, newest first: a mailbox hands its UIDs out in order."""
    found: set[int] = set()
    for chunk in data or []:
        if isinstance(chunk, str):
            chunk = chunk.encode("ascii", "ignore")
        for token in bytes(chunk or b"").split():
            if token.isdigit():
                found.add(int(token))
    return sorted(found, reverse=True)


def fetch_parts(data) -> tuple[bytes, bytes]:
    """The metadata line and the payload of a one-message FETCH answer."""
    for item in data or []:
        if isinstance(item, tuple) and len(item) == 2:
            metadata, payload = item
            return bytes(metadata or b""), bytes(payload or b"")
    return b"", b""


def search_headers(
    client: Any, criteria: list[str], limit: int, *, offset: int = 0, after_uid: int | None = None,
    count_only: bool = False, with_raw: bool = False,
) -> dict:
    """Search the open folder and fetch one page of headers in a single batched FETCH.

    """
    status, data = client.uid("SEARCH", *(criteria or ["ALL"]))
    if status != "OK":
        raise LookupError(SEARCH_FAILED)
    # IMAP treats a reversed sequence range as inclusive, so also filter the result.
    uids = [uid for uid in uids_of(data) if after_uid is None or uid > after_uid]
    if count_only:
        # A count is the SEARCH answer's length: no headers are fetched at all.
        return {"total": len(uids), "messages": []}
    start = max(0, offset if isinstance(offset, int) and not isinstance(offset, bool) else 0)
    size = clamped(limit)
    page = uids[start:start + size]
    return {"total": len(uids), "messages": headers_of(client, page, with_raw=with_raw)}


def _raw_header(message: Message, name: str) -> str:
    """One header as its source text before decoding (empty when it cannot be read)."""
    try:
        for key, value in message.raw_items():
            if key.lower() == name.lower():
                return str(value)
    except (UnicodeError, ValueError, TypeError):
        pass
    return ""


def headers_of(client: Any, uids: list[int], *, with_raw: bool = False) -> list[dict]:
    """The headers of several messages in one FETCH, in the order asked, bodies unread."""
    if not uids:
        return []
    status, data = client.uid("FETCH", ",".join(str(uid) for uid in uids), FETCH_HEADERS)
    if status != "OK":
        raise LookupError(SEARCH_FAILED)
    found: dict[int, dict] = {}
    for metadata, block in fetch_records(data):
        number = FETCH_UID.search(metadata)
        if number is None:
            continue
        uid = int(number[1])
        message = BytesHeaderParser(policy=policy.default).parsebytes(block)
        found[uid] = {
            "uid": uid,
            "date": header_text(message, "Date"),
            "from": header_text(message, "From"),
            "to": header_text(message, "To"),
            "subject": header_text(message, "Subject"),
            "unread": unread_from(metadata),
            "message_id": header_text(message, "Message-ID"),
            "has_attachments": ATTACHED.search(metadata) is not None,
        }
        if with_raw:
            found[uid]["_from_raw"] = _raw_header(message, "From")
    # A message expunged between the SEARCH and the FETCH is simply left out.
    return [found[uid] for uid in uids if uid in found]


def fetch_records(data) -> list[tuple[bytes, bytes]]:
    """Split a multi-message FETCH answer into ``(metadata, header block)`` per message.

    imaplib hands back a tuple for every literal and bare bytes for the text between them,
    and a server may put FLAGS or BODYSTRUCTURE after the header literal, so the text that
    follows a literal is still the same message's metadata until the next ``n (`` opens.
    """
    records: list[list[bytes]] = []
    for item in data or []:
        if isinstance(item, tuple) and len(item) == 2:
            metadata, payload = bytes(item[0] or b""), bytes(item[1] or b"")
            if FETCH_START.match(metadata) or not records:
                records.append([b"", b""])
            record = records[-1]
            if HEADER_LITERAL.search(metadata):
                record[0] += metadata
                record[1] = payload
            else:
                record[0] += metadata + payload
        elif item:
            chunk = item.encode("latin-1") if isinstance(item, str) else bytes(item)
            if FETCH_START.match(chunk) or not records:
                records.append([b"", b""])
            records[-1][0] += chunk
    return [(metadata, block) for metadata, block in records]


def header_text(message: Message, name: str) -> str:
    """One header as the words it carries, with its folding and its encoding undone."""
    try:
        value = message.get(name)
        words = "" if value is None else str(value)
    except (UnicodeError, ValueError, TypeError):
        return ""
    return " ".join(words.split())


def unread_from(metadata: bytes) -> bool:
    """Whether a message is still unseen, read from the FLAGS its fetch answered with."""
    found = FLAGS.search(metadata or b"")
    if found is None:
        return False
    flags = {flag.strip().casefold() for flag in found[1].decode("latin-1").split()}
    return "\\seen" not in flags


def read_message(client: Any, uid: int, *, offset: int = 0) -> dict:
    """Fetch one whole message and read its headers, one page of its words, and its files."""
    status, data = client.uid("FETCH", str(uid), FETCH_MESSAGE)
    if status != "OK":
        raise LookupError(READ_FAILED)
    _, raw = fetch_parts(data)
    if not raw:
        raise LookupError(NOT_FOUND)
    message = message_from_bytes(raw, policy=policy.default)
    words = cleaned(body_text(message))
    body, following = window(words, offset)
    read = {
        "uid": uid,
        "date": header_text(message, "Date"),
        "from": header_text(message, "From"),
        "subject": header_text(message, "Subject"),
        "message_id": header_text(message, "Message-ID"),
        "text": body,
        "truncated": following is not None,
        "attachments": attachments_of(message),
    }
    if offset:
        read["offset"] = offset
    if following is not None:
        read["next_offset"] = following
        read["length"] = len(words.encode("utf-8"))
    return read


def attachments_of(message: Message) -> list[dict]:
    """Each file a message carries, by name, decoded size in bytes and type; never its content."""
    found: list[dict] = []
    for part in message.walk():
        if part.is_multipart() or not is_attachment(part):
            continue
        try:
            payload = part.get_payload(decode=True)
        except (ValueError, TypeError):
            payload = None
        try:
            filename = part.get_filename() or ""
        except (UnicodeError, ValueError, TypeError):
            filename = ""
        found.append({
            "filename": " ".join(str(filename).split()),
            "size": len(payload) if isinstance(payload, bytes) else 0,
            "type": part.get_content_type(),
        })
    return found


def body_text(message: Message) -> str:
    """The words of a message: its plain part, or its HTML read back as words.

    An attachment is never read, and a message that carries only files has no words at all.
    """
    plain: str | None = None
    markup: str | None = None
    for part in message.walk():
        if part.is_multipart() or is_attachment(part):
            continue
        kind = part.get_content_type()
        if kind == "text/plain" and plain is None:
            plain = part_text(part)
        elif kind == "text/html" and markup is None:
            markup = part_text(part)
    if plain is not None and plain.strip():
        return plain
    if markup is not None:
        return html_to_text(markup)
    return plain or ""


def is_attachment(part: Message) -> bool:
    """Whether a part is a file the person did not ask for; those are never read."""
    return part.get_content_disposition() == "attachment" or part.get_filename() is not None


def part_text(part: Message) -> str:
    """One part's text, decoded with its own charset and never failing on a bad byte."""
    payload = part.get_payload(decode=True)
    if payload is None:
        value = part.get_payload()
        return value if isinstance(value, str) else ""
    charset = part.get_content_charset() or "utf-8"
    try:
        return payload.decode(charset, errors="replace")
    except (LookupError, TypeError, ValueError):
        return payload.decode("utf-8", errors="replace")


class Words(HTMLParser):
    """Collect the words of an HTML document, leaving its markup and its scripts behind."""

    BREAKS = frozenset({
        "br", "p", "div", "li", "tr", "td", "th", "h1", "h2", "h3", "h4", "h5", "h6",
        "blockquote", "table", "ul", "ol", "hr",
    })
    SKIP = frozenset({"script", "style", "head", "title"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.skipping = 0

    def handle_starttag(self, tag: str, attrs) -> None:
        if tag in self.SKIP:
            self.skipping += 1
        elif tag in self.BREAKS:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in self.SKIP:
            self.skipping = max(0, self.skipping - 1)
        elif tag in self.BREAKS:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self.skipping:
            self.parts.append(data)


def html_to_text(markup: str) -> str:
    """An HTML body read back as the words it shows, with entities turned into letters."""
    parser = Words()
    try:
        parser.feed(markup)
        parser.close()
    except (ValueError, AssertionError):
        return markup
    return "".join(parser.parts)


def cleaned(value: str) -> str:
    """Text tidied for reading: even line endings, no trailing spaces, no blank runs."""
    lines = [INLINE_SPACES.sub(" ", line).strip()
             for line in value.replace("\r\n", "\n").replace("\r", "\n").split("\n")]
    return BLANK_LINES.sub("\n\n", "\n".join(lines)).strip()


def clip(value: str, limit: int = MAX_TEXT) -> tuple[str, bool]:
    """Cut one message's text to the four kilobytes an answer can carry."""
    text, following = window(value, 0, limit)
    return text, following is not None


def window(value: str, offset: int = 0, limit: int = MAX_TEXT) -> tuple[str, int | None]:
    """One page of a text, ``limit`` UTF-8 bytes from ``offset``, and where the next starts.

    Both ends are moved to a character boundary, so a page never splits a letter and the
    next page starts exactly where this one stopped. ``None`` means nothing is left.
    """
    encoded = value.encode("utf-8")
    start = max(0, min(offset, len(encoded)))
    while start < len(encoded) and encoded[start] & 0xC0 == 0x80:
        start += 1
    end = start + limit
    if end >= len(encoded):
        return encoded[start:].decode("utf-8", errors="ignore"), None
    while end > start and encoded[end] & 0xC0 == 0x80:
        end -= 1
    return encoded[start:end].decode("utf-8", errors="ignore"), end
