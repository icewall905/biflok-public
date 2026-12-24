"""One raw message read into the fields the triage prompt and the item row need (MT-06).

:func:`extract` is the deterministic front of the pipeline (03 §3.3): it parses the bytes
``MailClient.fetch_raw`` returned and answers an :class:`~biflok.mailtriage.models.
ExtractedMail`. The plain part wins when it carries words; otherwise the HTML is read back
as text. Reading the HTML reuses :class:`mail.Words`/``html_to_text`` for the markup, script
and style stripping and then adds what the n8n "Extract Body Text" node did: the link's host
in ``[link: host]`` after its text, block tags as newlines, entities turned into letters, a
latin-1/UTF-8 mojibake repair that is applied only when re-encoding the fixed text gives back
the original bytes (so clean text is never touched), and collapsed whitespace.

Mail is untrusted (06 §6.1). Nothing here logs, and nothing here is a format string or a
URL Biflok builds for itself; the result is plain data that only the delimited email block of
the prompt (MT-09) will carry. ``html`` is kept only so ``images.py`` can look at ``<img>``.
"""

from __future__ import annotations

from datetime import UTC, datetime
from email import message_from_bytes, policy
from email.header import decode_header, make_header
from email.message import Message
from email.utils import getaddresses, parseaddr, parsedate_to_datetime
from html import unescape
from html.parser import HTMLParser
from urllib.parse import urlsplit

from biflok import mail

from .models import ExtractedMail

# 03 §3.3 keeps the distinct hosts at most this many.
MAX_LINK_HOSTS = 20
# The To and Cc addresses kept on the extract; ``recipient_count`` still counts them all.
MAX_RECIPIENTS = 50


def extract(raw: bytes, max_chars: int) -> ExtractedMail:
    """Read one raw message into the fields triage stores, its text clipped to ``max_chars``."""
    if not isinstance(max_chars, int) or isinstance(max_chars, bool) or max_chars < 0:
        raise ValueError("max_chars must be a non-negative whole number")
    message = message_from_bytes(raw or b"", policy=policy.default)
    from_addr, from_name = sender(message)
    reply_to, _ = first_address(message.get("Reply-To"))
    recipients, recipient_count = all_recipients(message)
    # ``parseaddr`` answers nothing for a list of addresses, so the first To address comes
    # from the parsed list when the header holds several.
    to, _ = first_address(message.get("To"))
    if not to:
        listed, _ = all_recipients(message, ("To",))
        to = listed[0] if listed else ""

    plain: str | None = None
    markup: str | None = None
    for part in message.walk():
        if part.is_multipart() or mail.is_attachment(part):
            continue
        kind = part.get_content_type()
        if kind == "text/plain" and plain is None:
            plain = mail.part_text(part)
        elif kind == "text/html" and markup is None:
            markup = mail.part_text(part)

    hosts: list[str] = []
    if plain is not None and plain.strip():
        body_source = "text_plain"
        text = mail.cleaned(repair_mojibake(unescape(plain)))
        # Hosts come from the HTML markup, as n8n did; plain URLs stay as the model's text.
        if markup is not None:
            page = BodyParser()
            page.feed(markup)
            add_hosts(hosts, page.hosts)
    elif markup is not None:
        body_source = "text_html"
        page = BodyParser()
        page.feed(markup)
        words = mail.cleaned(repair_mojibake("".join(page.parts)))
        # HTML that shows no words at all (an image-only mail) has no body of its own.
        body_source = "text_html" if words.strip() else "none"
        text = words
        add_hosts(hosts, page.hosts)
    else:
        body_source = "none"
        text = ""

    return ExtractedMail(
        from_addr=from_addr or None,
        from_name=from_name or None,
        reply_to=reply_to or None,
        to=to or None,
        recipients=recipients,
        recipient_count=recipient_count,
        subject=mail.header_text(message, "Subject")[:998],
        date=sent_date(mail.header_text(message, "Date")),
        message_id=mail.header_text(message, "Message-ID") or None,
        has_attachments=any(
            not part.is_multipart() and mail.is_attachment(part) for part in message.walk()
        ),
        text=text[:max_chars],
        body_source=body_source,
        link_hosts=hosts,
        html=markup,
    )


# --- Headers --------------------------------------------------------------------------------


def decoded_header(message: Message, name: str) -> str:
    """A header as readable words: its RFC 2047 encoded words and folding undone."""
    try:
        value = message.get(name)
    except (UnicodeError, ValueError, TypeError):
        return ""
    return decode_words(value) if value is not None else ""


def sender(message: Message) -> tuple[str, str]:
    """The From header as ``(address, display name)``; the first address when several."""
    address, name = first_address(decoded_header(message, "From"))
    return address, name


def first_address(value: str | None) -> tuple[str, str]:
    """Parse an address header into ``(address, display name)``, empty strings when absent."""
    if not value:
        return "", ""
    try:
        name, address = parseaddr(decode_words(value))
    except (ValueError, TypeError):
        return "", ""
    address = (address or "").strip()
    if not address:
        return "", ""
    return address, decode_words(name)


def all_recipients(message: Message, names: tuple[str, ...] = ("To", "Cc")) -> tuple[list[str], int]:
    """The distinct To and Cc addresses, lower-cased: the first 50, and how many there are.

    A mail blasted to a hundred strangers is a strong fraud signal the first To address alone
    hides, so the prompt gets the count and can check whether the owner is among them.
    """
    values = [decoded_header(message, name) for name in names]
    seen: list[str] = []
    try:
        pairs = getaddresses([value for value in values if value])
    except (ValueError, TypeError):
        return [], 0
    for _, address in pairs:
        address = (address or "").strip().lower()
        if "@" in address and address not in seen:
            seen.append(address)
    return seen[:MAX_RECIPIENTS], len(seen)


def decode_words(value: object) -> str:
    """A header value as readable text: encoded words and folding undone, never raising."""
    text = str(value or "")
    try:
        decoded = str(make_header(decode_header(text))) if "=?" in text else text
    except (UnicodeError, ValueError, TypeError):
        decoded = text
    return " ".join(decoded.split())



def sent_date(value: str) -> datetime | None:
    """The Date header as an aware datetime; ``None`` when missing or unreadable."""
    if not value:
        return None
    try:
        parsed = parsedate_to_datetime(value)
    except (TypeError, ValueError, IndexError, OverflowError):
        return None
    if parsed is None:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed


# --- HTML to text ---------------------------------------------------------------------------


class BodyParser(HTMLParser):
    """HTML read like ``mail.Words`` and with link hosts kept in ``[link: host]``.

    ``data-*`` values are ignored; ``<a href>`` remembers its host until ``</a>``, and the
    block tags of a message become newlines so lines keep the layout the reader sees.
    """

    BREAKS = mail.Words.BREAKS
    SKIP = mail.Words.SKIP

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.hosts: list[str] = []
        self.skipping = 0
        # Stack of open anchors' hosts so a nested or malformed tag still closes right.
        self.anchors: list[str] = []

    def handle_starttag(self, tag: str, attrs) -> None:
        tag = tag.lower()
        if tag in self.SKIP:
            self.skipping += 1
        elif tag in self.BREAKS:
            self.parts.append("\n")
        elif tag == "a":
            host = host_of(dict(attrs).get("href"))
            self.anchors.append(host)

    def handle_startendtag(self, tag: str, attrs) -> None:
        if tag.lower() in self.BREAKS:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag in self.SKIP:
            self.skipping = max(0, self.skipping - 1)
        elif tag in self.BREAKS:
            self.parts.append("\n")
        elif tag == "a" and self.anchors:
            host = self.anchors.pop()
            if host:
                self.parts.append(f" [link: {host}]")
                self.hosts.append(host)

    def handle_data(self, data: str) -> None:
        if not self.skipping:
            self.parts.append(data)


def host_of(href: str | None) -> str:
    """The lower-cased host of an http(s) link, ``""`` for anything else."""
    if not href:
        return ""
    try:
        parts = urlsplit(str(href).strip())
    except ValueError:
        return ""
    if parts.scheme.lower() not in ("http", "https"):
        return ""
    host = parts.hostname
    return host.lower() if host else ""


def add_hosts(into: list[str], found: list[str]) -> None:
    """Append distinct hosts, keeping first-seen order and the cap of 03 §3.3."""
    for host in found:
        if host not in into:
            into.append(host)
        if len(into) >= MAX_LINK_HOSTS:
            return


# --- Mojibake and whitespace ----------------------------------------------------------------


def repair_mojibake(value: str) -> str:
    """Undo text that was UTF-8 read as latin-1 (``Ã¦`` back to ``æ``) only when it is safe.

    The value is re-read as the bytes of its latin-1 form and decoded as UTF-8. The repair
    is used only when encoding the result back to UTF-8 gives exactly those bytes again; any
    failure or mismatch leaves the text exactly as it was, so clean text is never touched.
    """
    if not value:
        return value
    try:
        raw = value.encode("latin-1")
        repaired = raw.decode("utf-8")
    except (UnicodeEncodeError, UnicodeDecodeError):
        return value
    if repaired == value or repaired.encode("utf-8") != raw:
        return value
    return repaired
