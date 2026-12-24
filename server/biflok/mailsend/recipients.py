"""Recipients, subject, threading headers and quote blocks of a reply or forward (MC-05).

Implements ``mail-client-plan/03-sending-and-safety.md`` §3.2. Every function here is pure:
no IMAP, no database, no clock except :func:`new_message_id`'s random token. The reply-preview
endpoint (MC-12), the SMTP sender (MC-06) and the send service (MC-07) build on them.

D4 holds by construction: :func:`reply_targets` reads only the original's ``Reply-To``,
``From``, ``To`` and ``Cc`` headers and the caller's own addresses. Nothing a model writes and
nothing in a mail body can reach it.

Public API::

    Original                                     # frozen dataclass, the parsed original
    Original.from_message(message, text=None) -> Original
    ReplyTargets(to: list[str], cc: list[str])   # frozen dataclass
    ReplyRefused(ValueError)                     # .code == "no_reply_address", .message
    HeaderValueError(ValueError)                 # a line break in a header-bound value
    parse_addresses(*values: str) -> list[str]
    typed_addresses(values: Iterable[str]) -> list[str]
    is_no_reply(address: str) -> bool
    reply_targets(original, own_addresses, reply_all) -> ReplyTargets
    reply_subject(subject: str) -> str
    forward_subject(subject: str) -> str
    threading_headers(original) -> dict[str, str]  # {"In-Reply-To", "References"} when known
    new_message_id(from_address: str) -> str
    from_header(from_name: str | None, from_address: str) -> str
    sender_name(original) -> str
    reply_quote(original) -> str
    forward_block(original) -> str
    body_with_quote(text: str, block: str) -> str

Judgement calls:

- Address headers are parsed with :func:`email.utils.getaddresses` *before* any RFC 2047
  display name is decoded, so an encoded comma or ``@`` in a display name can never turn into
  an extra recipient. Anything that is not one plain address (MC-02's rule) is skipped.
- A no-reply sender is refused when **any** of the primary targets (Reply-To, else From)
  looks like one; reply-all keeps the original To/Cc otherwise as they are.
- Reply-all puts the primary targets and the original ``To`` in ``to`` and the original
  ``Cc`` in ``cc`` (as mail clients do), so replying-all to one's own sent mail still works.
- ``References`` keeps the first id (the thread root) and the newest ids, 20 in all.
- ``forward_subject`` does not stack ``Fwd: Fwd:`` on a subject that already starts with
  ``Fwd:``/``Fw:``.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from email import policy
from email.header import decode_header, make_header
from email.headerregistry import Address, BaseHeader
from email.message import Message
from email.utils import getaddresses, make_msgid

from .models import ERROR_MESSAGES, MAX_SUBJECT_CHARS, ErrorCode, _plain_address

MAX_REFERENCES = 20
MAX_QUOTE_CHARS = 20_000
FORWARD_MARKER = "---------- Forwarded message ----------"
QUOTE_CUT = "> [...]"
FORWARD_CUT = "[...]"

REPLY_PREFIX = re.compile(r"^\s*(re|sv|aw)\s*(\[\d+\])?\s*:", re.IGNORECASE)
FORWARD_PREFIX = re.compile(r"^\s*(fwd?)\s*(\[\d+\])?\s*:", re.IGNORECASE)
MESSAGE_ID = re.compile(r"<[^<>\s]+>")
NO_REPLY_WORDS = ("noreply", "donotreply", "mailerdaemon")

_ADDRESS_HEADERS = ("From", "Reply-To", "To", "Cc")
# Every character str.splitlines() breaks on: CR, LF, VT, FF, FS, GS, RS, NEL, LS, PS.
LINE_BREAKS = frozenset("\r\n\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029")


class ReplyRefused(ValueError):
    """The original has no address a reply may go to (03 §3.2): status ``refused``."""

    code: ErrorCode = "no_reply_address"

    def __init__(self) -> None:
        super().__init__(ERROR_MESSAGES[self.code])
        self.message = ERROR_MESSAGES[self.code]


class HeaderValueError(ValueError):
    """A value bound for a header carries CR or LF (03 §3.2: raise before sending)."""


@dataclass(frozen=True)
class Original:
    """The headers and body text of the mail being answered or forwarded.

    Header fields hold the header text; ``text`` is the plain body. The address fields
    (``from_``, ``reply_to``, ``to``, ``cc``) must be the header's **undecoded source text**
    (RFC 2047 encoded words left encoded): never fill them from a decoded rendering such as
    ``str(message["To"])`` under ``policy.default`` or ``mail.header_text``, where an encoded
    word may already look like an address. Build it with :meth:`from_message`.
    """

    from_: str = ""
    reply_to: str = ""
    to: str = ""
    cc: str = ""
    subject: str = ""
    message_id: str = ""
    in_reply_to: str = ""
    references: str = ""
    date: str = ""
    text: str = ""

    @classmethod
    def from_message(cls, message: Message, text: str | None = None) -> Original:
        """Read an :class:`email.message.Message` (any policy) into an :class:`Original`.

        Address headers are read from the **source text** (:meth:`Message.raw_items`), never
        from the policy's decoded rendering, so an RFC 2047 encoded word can only ever be a
        display name and never become an address. Header folding is undone and every run of
        whitespace — CR and LF included, also when
        an encoded word decodes to one — becomes one space, so the values are single lines.
        A header that cannot be read becomes ``""``. ``text`` defaults to the message's
        plain words as :func:`biflok.mail.body_text` reads them.
        """
        if text is None:
            from ..mail import body_text

            try:
                text = body_text(message)
            except (UnicodeError, ValueError, TypeError, LookupError):
                text = ""
        values = {name: _raw_header(message, name) for name in _ADDRESS_HEADERS}
        for name in ("Subject", "Message-ID", "In-Reply-To", "References", "Date"):
            values[name] = _header(message, name)
        return cls(
            from_=values["From"],
            reply_to=values["Reply-To"],
            to=values["To"],
            cc=values["Cc"],
            subject=values["Subject"],
            message_id=values["Message-ID"],
            in_reply_to=values["In-Reply-To"],
            references=values["References"],
            date=values["Date"],
            text=text,
        )


@dataclass(frozen=True)
class ReplyTargets:
    """The server-chosen recipients of a reply (D4): plain addresses, deduplicated."""

    to: list[str] = field(default_factory=list)
    cc: list[str] = field(default_factory=list)


# --- Addresses -------------------------------------------------------------------------------


def parse_addresses(*values: str) -> list[str]:
    """Every plain address in the given header values, in order, deduplicated case-insensitively.

    A malformed entry is skipped, never raised: the original is untrusted mail.
    """
    found: list[str] = []
    seen: set[str] = set()
    for _name, addr in _pairs(*values):
        key = addr.casefold()
        if key not in seen:
            seen.add(key)
            found.append(addr)
    return found


def typed_addresses(values: Iterable[str]) -> list[str]:
    """Addresses a human typed for a forward or a new mail: each must be one plain address.

    Raises :class:`ValueError` on the first value that is not; duplicates are dropped.
    """
    found: list[str] = []
    seen: set[str] = set()
    for value in values:
        addr = _plain_address(value)
        if addr.casefold() not in seen:
            seen.add(addr.casefold())
            found.append(addr)
    return found


def is_no_reply(address: str) -> bool:
    """Whether an address looks like one nobody reads (noreply, do-not-reply, mailer-daemon…)."""
    local = address.rpartition("@")[0] if "@" in address else address
    local = local.split("+", 1)[0].casefold()
    if local == "postmaster":
        return True
    squashed = re.sub(r"[-_.]", "", local)
    return any(word in squashed for word in NO_REPLY_WORDS)


def reply_targets(
    original: Original, own_addresses: Iterable[str | None], reply_all: bool
) -> ReplyTargets:
    """The recipients of a reply or reply-all, from the original's headers only (03 §3.2, D4).

    reply: exactly the ``Reply-To`` addresses, else the ``From`` addresses, in ``to``.
    reply_all: those plus the original ``To`` in ``to`` and the original ``Cc`` in ``cc``,
    minus ``own_addresses`` (compared case-insensitively), deduplicated, order kept.

    Raises :class:`ReplyRefused` when there is no primary target, when a primary target looks
    like a no-reply address, or when reply-all leaves nobody to write to.
    """
    primary = parse_addresses(original.reply_to) or parse_addresses(original.from_)
    if not primary or any(is_no_reply(addr) for addr in primary):
        raise ReplyRefused()
    if not reply_all:
        return ReplyTargets(to=primary, cc=[])
    own = {value.strip().casefold() for value in own_addresses if value and value.strip()}
    to = [addr for addr in parse_addresses(*primary, original.to) if addr.casefold() not in own]
    taken = own | {addr.casefold() for addr in to}
    cc = [addr for addr in parse_addresses(original.cc) if addr.casefold() not in taken]
    if not to and not cc:
        raise ReplyRefused()
    return ReplyTargets(to=to, cc=cc)


# --- Subject and threading headers -----------------------------------------------------------


def reply_subject(subject: str) -> str:
    """``Re: `` + the subject, unless it already starts with ``Re:``/``SV:``/``AW:``."""
    subject = _single_line(subject or "").strip()
    if not REPLY_PREFIX.match(subject):
        subject = f"Re: {subject}".rstrip()
    return subject[:MAX_SUBJECT_CHARS]


def forward_subject(subject: str) -> str:
    """``Fwd: `` + the subject, unless it already starts with ``Fwd:``/``Fw:``."""
    subject = _single_line(subject or "").strip()
    if not FORWARD_PREFIX.match(subject):
        subject = f"Fwd: {subject}".rstrip()
    return subject[:MAX_SUBJECT_CHARS]


def threading_headers(original: Original) -> dict[str, str]:
    """``In-Reply-To`` and ``References`` for an answer to ``original`` (03 §3.2).

    ``References`` is the original's References (else its In-Reply-To) plus its Message-ID,
    deduplicated and capped at ``MAX_REFERENCES`` ids: the first (thread root) and the newest.
    A header with nothing to say is left out. Raises :class:`HeaderValueError` on CR/LF.
    """
    own_id = _ids(_single_line(original.message_id))[:1]
    earlier = _ids(_single_line(original.references)) or _ids(_single_line(original.in_reply_to))
    chain = list(dict.fromkeys((*earlier, *own_id)))  # dedup in linear time, order kept
    if len(chain) > MAX_REFERENCES:
        chain = chain[:1] + chain[-(MAX_REFERENCES - 1):]
    headers: dict[str, str] = {}
    if own_id:
        headers["In-Reply-To"] = own_id[0]
    if chain:
        headers["References"] = " ".join(chain)
    return headers


def new_message_id(from_address: str) -> str:
    """A fresh ``Message-ID`` in the from-address's domain."""
    addr = _plain_address(from_address)
    return make_msgid(domain=addr.rpartition("@")[2])


def from_header(from_name: str | None, from_address: str) -> str:
    """``"from_name" <from_address>`` built with :mod:`email.headerregistry`."""
    addr = _plain_address(from_address)
    name = _single_line(from_name or "").strip()
    return str(Address(display_name=name, addr_spec=addr))


# --- Quote and forward blocks ----------------------------------------------------------------


def sender_name(original: Original) -> str:
    """The From display name, decoded, else its address, else ``""``."""
    for name, addr in _pairs(original.from_):
        return name or addr
    return _decoded(original.from_)


def reply_quote(original: Original) -> str:
    """``On <date>, <name> wrote:`` and the original text with ``> `` (03 §3.2), capped."""
    name = sender_name(original) or "Someone"
    head = f"On {original.date}, {name} wrote:" if original.date else f"{name} wrote:"
    lines = [f"> {line}" if line else ">" for line in _lines(original.text)]
    return _capped(head, lines, QUOTE_CUT)


def forward_block(original: Original) -> str:
    """The ``---------- Forwarded message ----------`` block of a forward, capped."""
    head = [FORWARD_MARKER]
    for label, value in (
        ("From", _decoded(original.from_)),
        ("Date", original.date),
        ("Subject", original.subject),
        ("To", _decoded(original.to)),
        ("Cc", _decoded(original.cc)),
    ):
        if value:
            head.append(f"{label}: {' '.join(value.split())}")
    return _capped("\n".join(head), ["", *_lines(original.text)], FORWARD_CUT)


def body_with_quote(text: str, block: str) -> str:
    """The person's text, a blank line, then the quote or forward block."""
    return f"{text.rstrip()}\n\n{block}" if text.strip() else block


# --- Helpers ---------------------------------------------------------------------------------


def _single_line(value: str) -> str:
    if any(character in LINE_BREAKS for character in value):
        raise HeaderValueError("a header value must not contain a line break")
    return value


def _decoded(value: str) -> str:
    """RFC 2047 encoded words decoded; the text as it is when that fails."""
    try:
        return " ".join(str(make_header(decode_header(value))).split())
    except (UnicodeError, ValueError, LookupError, TypeError):
        return " ".join(value.split())


def _header(message: Message, name: str) -> str:
    """The first ``name`` header, encoded words decoded, as one line; ``""`` when unreadable."""
    try:
        value = message.get(name)
        text = "" if value is None else str(value)
    except (UnicodeError, ValueError, TypeError, LookupError, AttributeError, IndexError):
        return ""
    return _decoded(_unescaped(text))


def _raw_header(message: Message, name: str) -> str:
    """Every ``name`` header as its undecoded source text, joined by ``", "``, one line.

    ``raw_items`` bypasses the policy, so ``policy.default`` cannot hand back a decoded
    rendering in which an encoded word has turned into an address. A header object set by
    code (not parsed) is folded back to its encoded form for the same reason.
    """
    found: list[str] = []
    try:
        for key, value in message.raw_items():
            if key.casefold() != name.casefold():
                continue
            if isinstance(value, BaseHeader):
                folded = value.fold(policy=policy.default)
                value = folded.split(":", 1)[1] if ":" in folded else ""
            found.append(" ".join(_unescaped(str(value)).split()))
    except (UnicodeError, ValueError, TypeError, LookupError, AttributeError, IndexError):
        return ""
    return ", ".join(item for item in found if item)


def _unescaped(text: str) -> str:
    """Raw 8-bit header bytes (kept as surrogates by the parser) read as UTF-8, never failing."""
    try:
        return text.encode("utf-8", "surrogateescape").decode("utf-8", "replace")
    except UnicodeError:
        return text.encode("utf-8", "replace").decode("utf-8")


def _pairs(*values: str) -> list[tuple[str, str]]:
    """``(decoded display name, plain address)`` of every well-formed entry; others skipped.

    Each value must be header **source text** (as :meth:`Original.from_message` keeps it):
    entries are split by the strict parser of :func:`email.utils.getaddresses` before any
    encoded word is decoded, and an addr-spec that still carries an encoded word (``=?``) is
    refused. Strict parsing drops a *whole* header it cannot read — e.g.
    ``me@x, "Bob, Jr" <bob@b>, garbage<<>>`` yields nothing. That loses recipients rather
    than guessing them, which is the safe direction for D4, and is deliberate.
    """
    found: list[tuple[str, str]] = []
    pairs: list[tuple[str, str]] = []
    for value in values:
        # One header at a time: strict parsing drops a whole malformed header, and that must
        # not take the well-formed headers beside it along.
        try:
            pairs.extend(getaddresses([value]) if value else [])
        except (UnicodeError, ValueError, TypeError, IndexError):
            continue
    for name, addr in pairs:
        if "=?" in addr:
            continue
        try:
            plain = _plain_address(addr)
        except ValueError:
            continue
        found.append((_decoded(name), plain))
    return found


def _ids(value: str) -> list[str]:
    return MESSAGE_ID.findall(value or "")


def _lines(text: str) -> list[str]:
    return (text or "").replace("\r\n", "\n").replace("\r", "\n").rstrip("\n").split("\n")


def _capped(head: str, lines: list[str], cut: str) -> str:
    """``head`` and ``lines`` joined, cut on a line boundary to at most ``MAX_QUOTE_CHARS``."""
    block = "\n".join([head, *lines])
    if len(block) <= MAX_QUOTE_CHARS:
        return block
    room = MAX_QUOTE_CHARS - len(cut) - 1
    kept = block[:room]
    if "\n" in kept:
        kept = kept[: kept.rindex("\n")]
    return f"{kept}\n{cut}"
