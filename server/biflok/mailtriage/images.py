"""Which pictures in a message may be fetched, and from where (MT-07, 06 §6.3).

This is the pure half of the port of n8n's *Collect Email Images*: :func:`candidates` reads a
message's HTML and lists the pictures worth fetching, and :func:`sanitize` decides whether one
URL is safe to ask for. Nothing here touches the network, the disk or the database; the fetch
itself (timeouts, MIME and size limits, the SSRF guard) is MT-08's part of this module.

A picture is a tracking beacon, not a picture, when its URL carries anything that identifies
the recipient or the message: the recipient's address (plain, URL-encoded, base64, base64url or
just the local part), a JWT or other long mixed-case base64 path segment, or two or more UUIDs.
Known tracker hosts and tracker-like paths are refused too. The query string, fragment and
userinfo of an accepted URL are dropped before it is fetched, so a fetch never carries the
tracking parameters an image URL was built with.

The item stores only ``{n, host, alt}`` per picture and a counter per skip reason
(02 §2.2), so :func:`candidates` returns a :class:`Candidates` list that carries the counters
for every refusal beside the pictures it keeps.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import ipaddress
import re
import socket
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import timedelta
from html import unescape
from html.parser import HTMLParser
from typing import Literal
from urllib.parse import quote, unquote, urljoin, urlsplit

import httpx

# 06 §6.3: at most 6 pictures per message, largest declared first (enforced again at fetch).
MAX_IMAGES = 6
# 06 §6.3: "skip declared <= 3 px and both sides < 80 px" — a declared side of 3 px or less is
# an icon or beacon whatever the other side, and a picture whose width and height are both
# under 80 px is one too.
PX_LIMIT = 3
MIN_SIDE_PX = 80
# A path segment this long, mixed in case and base64-decodable, is an identifier.
BASE64_SEGMENT = 24
# A recipient local part shorter than this is too common to count as identifying.
MIN_LOCAL_PART = 4
# A base64 form shorter than this is too likely to occur in an ordinary file name.
MIN_BASE64 = 8

# 06 §6.3, the fetch half (MT-08): at most 6 pictures, 8 s each, 1.5 KB – 4 MB, four types.
FETCH_MAX_IMAGES = 6
FETCH_TIMEOUT_S = 8.0
MIN_BYTES = 1_536
MAX_BYTES = 4 * 1024 * 1024
# A plain browser user agent: the fetch must look like the reader's mail client and nothing
# else. No cookies and no Referer are ever sent (06 §6.3).
USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)
# The type announced or sniffed, mapped to the type the data: URL carries.
CONTENT_TYPES = {
    "image/png": "image/png",
    "image/apng": "image/png",
    "image/jpeg": "image/jpeg",
    "image/jpg": "image/jpeg",
    "image/pjpeg": "image/jpeg",
    "image/gif": "image/gif",
    "image/webp": "image/webp",
}
# Only http and https are fetched, and a redirect may only go to the same.
WEB_SCHEMES = ("http", "https")

SkipReason = Literal[
    "not_http",
    "cid",
    "tracker_host",
    "tracker_path",
    "recipient",
    "encoded_id",
    "uuid",
    "hidden",
    "tiny",
    "invalid",
    "duplicate",
    "too_many",
    # Fetch-side refusals (MT-08); they land in the item's ``images.skipped`` counters too.
    "private_address",
    "redirect",
    "timeout",
    "fetch_failed",
    "bad_status",
    "mime",
    "too_small",
    "too_large",
]

FetchSkip = Literal[
    "private_address",
    "redirect",
    "timeout",
    "fetch_failed",
    "bad_status",
    "mime",
    "too_small",
    "too_large",
]

# 06 §6.3's tracker hosts, matched as the host itself or any subdomain, plus the hosts that
# serve the same kind of read receipt: Mailchimp, HubSpot, Mandrill, SendGrid, SparkPost.
TRACKER_HOSTS = frozenset(
    {
        "doubleclick.net",
        "google-analytics.com",
        "hubspotlinks.com",
        "list-manage.com",
        "mailgun.org",
        "mailtrack.io",
        "mandrillapp.com",
        "sendgrid.net",
        "sparkpostmail.com",
        "stat.mailchimp.com",
        "tracking.mailchimp.com",
        "t.sidekickopen",
    }
)
# A host that says what it is in its name, e.g. ``email-open.example`` or ``open.tracker.io``.
TRACKER_HOST_PARTS = (
    "doubleclick",
    "mailtrack",
    "emailopen",
    "email-open",
    "tracking.",
    ".tracking",
)
# A path segment named after these is a beacon: ``/track/open.gif``, ``/pixel.gif``, ``/wf/open``.
TRACKER_SEGMENT = re.compile(
    r"(?:track|tracking|trk|open|opens|beacon|pixel)", re.IGNORECASE
)
# A JWT or a JOSE header: ``eyJ...`` base64url and two dots.
JWT_LIKE = re.compile(r"^eyJ[A-Za-z0-9_-]*\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]*$")
UUID = re.compile(
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.IGNORECASE
)
SIZE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*(?:px)?\s*$", re.IGNORECASE)
CSS_URL = re.compile(
    r"""url\(\s*(?:"([^"]*)"|'([^']*)'|([^)'"]*?))\s*\)""", re.IGNORECASE
)
HIDDEN_STYLE = re.compile(r"display\s*:\s*none", re.IGNORECASE)


@dataclass(frozen=True)
class Candidate:
    """An accepted picture: the URL to fetch, its host, its alt text and its declared area."""

    url: str
    host: str
    alt: str = ""
    area: int = 0


class Candidates(list):
    """The pictures to fetch, in order, with a count of every skip reason beside them.

    A plain list of :class:`Candidate` for callers (MT-08 fetches them in this order); the
    ``skipped`` counters go on the item as ``images.skipped`` (02 §2.2).
    """

    def __init__(self, pictures: list[Candidate], skipped: dict[str, int]) -> None:
        super().__init__(pictures)
        # Count per :data:`SkipReason`; a plain dict so the item stores it as JSON.
        self.skipped: dict[str, int] = dict(skipped)


def candidates(html: str | None, recipient: str | None) -> Candidates:
    """The pictures worth fetching, largest declared first, with a count of every skip reason.

    ``<img src>``, ``background=`` attributes and CSS ``url()`` all count. Ranked by declared
    area and capped at :data:`MAX_IMAGES`. A picture declared twice is fetched once. A picture
    styled ``display:none`` — on the ``img`` or ``background`` element, on a wrapping element,
    or inside a ``display:none`` CSS block — is skipped as ``hidden``.
    """
    found: list[tuple[tuple[int, int] | None, int, str, str, bool]] = []
    if html:
        parser = _Images()
        parser.feed(html)
        parser.close()
        found.extend(parser.found)
    accepted: list[Candidate] = []
    seen: set[str] = set()
    skipped: dict[str, int] = {}

    def refuse(reason: str) -> None:
        skipped[reason] = skipped.get(reason, 0) + 1

    for size, _order, url, alt, hidden in found:
        result = sanitize(url, recipient, hidden=hidden)
        if isinstance(result, str):
            refuse(result)
            continue
        clean, host = result
        if clean in seen:
            refuse("duplicate")
            continue
        seen.add(clean)
        # 06 §6.3: a declared icon or beacon is refused before the declared area ranks the rest;
        # a source with no declared size has nothing to refuse on and comes last.
        if size is not None and is_beacon(size):
            refuse("tiny")
            continue
        area = size[0] * size[1] if size is not None else -1
        accepted.append(Candidate(url=clean, host=host, alt=alt, area=area))
    accepted.sort(key=lambda candidate: candidate.area, reverse=True)
    for _ in accepted[MAX_IMAGES:]:
        refuse("too_many")
    return Candidates(accepted[:MAX_IMAGES], skipped)


def sanitize(
    url: str, recipient: str | None = None, *, hidden: bool = False
) -> tuple[str, str] | SkipReason:
    """Whether one image URL may be fetched, and if so the stripped URL and its host.

    The rules are 06 §6.3's, in this order: only ``http``/``https``; no ``cid:`` reference (or a
    ``data:`` one) for a fetch; not a tracker host or path; no form of the recipient in the
    path; no JWT or long mixed-case base64 path segment; fewer than two UUIDs. The query,
    fragment and userinfo are dropped from an accepted URL, whose port (and IPv6 brackets) are
    kept. ``hidden`` refuses a picture styled ``display:none``.
    """
    url = _clean(url)
    if not url:
        return "invalid"
    try:
        parts = urlsplit(url)
        # ``hostname``, ``port`` and ``username`` are parsed lazily and refuse a malformed IPv6
        # bracket or a bad port; the source is untrusted HTML, so a URL urllib cannot parse is
        # refused, never raised.
        hostname = parts.hostname
        _ = parts.port, parts.username, parts.password
    except ValueError:
        return "invalid"
    scheme = parts.scheme.casefold()
    if scheme in ("cid", "data"):
        return "cid"
    if scheme not in ("http", "https") or not hostname:
        return "not_http"
    host = _host(hostname)
    path = unquote(parts.path)
    if _tracker_host(host):
        return "tracker_host"
    if _tracker_path(path):
        return "tracker_path"
    if recipient and _recipient_in(recipient, path):
        return "recipient"
    if _encoded_id(path):
        return "encoded_id"
    if len(UUID.findall(path)) >= 2:
        return "uuid"
    if hidden:
        return "hidden"
    # The authority without userinfo: the host as written (brackets and port kept), lower-cased
    # only in the host name, never rebuilt from the parsed pieces.
    authority = _authority(parts.netloc)
    return f"{scheme}://{authority}{parts.path}", host


def pixel_size(styles: dict[str, str]) -> tuple[int, int] | None:
    """The declared ``(width, height)`` of a picture from its attributes or style.

    A side that is not declared counts as the declared one, so a single ``width=1`` is a 1×1.
    """
    style = styles.get("style", "")
    width = _pixels(styles.get("width"), _css(style, "width"))
    height = _pixels(styles.get("height"), _css(style, "height"))
    if width is None and height is None:
        return None
    width = width if width is not None else height or 0
    height = height if height is not None else width
    return width, height


def is_beacon(size: tuple[int, int]) -> bool:
    """06 §6.3: a declared side <= 3 px, or a width and a height both under 80 px, is an icon."""
    width, height = size
    return (
        width <= PX_LIMIT
        or height <= PX_LIMIT
        or (width < MIN_SIDE_PX and height < MIN_SIDE_PX)
    )


class _Images(HTMLParser):
    """Collects every picture: ``<img src>``, ``background=`` and CSS ``url()``.

    A picture is hidden when it sits inside an element — or inside a ``display:none`` CSS block
    — whose style hides it, or when its own style does. Only real attributes and real style
    rules count: ``data-background=``, comments, scripts and style text outside a rule are not
    sources, and no picture is read out of a ``<script>`` or a comment.
    """

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.found: list[tuple[tuple[int, int] | None, int, str, str, bool]] = []
        self._seen = 0
        # Each open element that hides its content, as (tag, hidden by its style).
        self._open: list[tuple[str, bool]] = []
        # Style text between <style> and </style>, and the CSS rule currently being written.
        self._style: list[str] | None = None
        self._rule: list[str] = []
        self._in_rule = False
        # A CSS comment may span data chunks, so the open state (and a trailing "/") is kept.
        self._in_comment = False
        self._pending_slash = False

    @property
    def _hidden(self) -> bool:
        return any(hidden for _tag, hidden in self._open)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.casefold()
        values = {name.casefold(): value or "" for name, value in attrs}
        hidden = bool(
            HIDDEN_STYLE.search(_normalise(_clean_css(values.get("style", ""))))
        )
        if tag == "style":
            self._style = []
            self._in_comment = False
            self._pending_slash = False
            self._close_rule()
            return
        if tag in _NO_CONTENT:
            return
        if tag not in _VOID:
            self._open.append((tag, hidden))
        inside = hidden or self._hidden
        if tag == "img":
            src = values.get("src")
            if src:
                self._add(pixel_size(values), src, values.get("alt", ""), inside)
        background = values.get("background")
        if background:
            self._add(None, background, "", inside)
        # A CSS url() is read from a style attribute, never from a data-* one, and never from a
        # CSS comment: a comment can name a picture without using it, and can hide the rule.
        for candidate in _css_urls(_clean_css(values.get("style", ""))):
            self._add(None, candidate, "", inside)

    def handle_endtag(self, tag: str) -> None:
        tag = tag.casefold()
        if tag == "style":
            self._close_rule()
            self._style = None
            self._in_comment = False
            self._pending_slash = False
            return
        if tag in _VOID or tag == "img":
            return
        for index in range(len(self._open) - 1, -1, -1):
            if self._open[index][0] == tag:
                del self._open[index:]
                return

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.casefold()
        if tag == "style":
            return
        self.handle_starttag(tag, attrs)
        if tag not in _VOID:
            self.handle_endtag(tag)

    def handle_data(self, data: str) -> None:
        if self._style is not None:
            self._style.append(data)
            self._write_style(data)

    def _write_style(self, data: str) -> None:
        # A CSS comment may span the parser's data chunks; keep the open-comment state across them.
        data = self._strip_comments(data)
        for char in data:
            if not self._in_rule:
                if char == "{":
                    self._in_rule = True
                    self._rule = []
                elif char == "}":
                    self._rule = []
                else:
                    self._rule.append(char)
            elif char == "}":
                self._in_rule = False
                self._end_rule()
            else:
                self._rule.append(char)

    def _strip_comments(self, data: str) -> str:
        out = []
        for char in data:
            if self._in_comment:
                if self._pending_slash and char == "/":
                    self._in_comment = False
                    self._pending_slash = False
                    continue
                self._pending_slash = char == "*"
                continue
            if self._pending_slash:
                self._pending_slash = False
                if char == "*":
                    self._in_comment = True
                    continue
                out.append("/")
            if char == "/":
                self._pending_slash = True
                continue
            out.append(char)
        return "".join(out)

    def _end_rule(self) -> None:
        body = "".join(self._rule)
        self._in_rule = False
        self._rule = []
        hidden = bool(HIDDEN_STYLE.search(body))
        for candidate in _css_urls(body):
            self._add(None, candidate, "", hidden)

    def _close_rule(self) -> None:
        self._rule = []
        self._in_rule = False

    def _add(
        self, size: tuple[int, int] | None, url: str, alt: str, hidden: bool
    ) -> None:
        self._seen += 1
        self.found.append((size, self._seen, url, alt, hidden))


# Elements whose content is text, not markup: a picture written inside one is not a source.
_NO_CONTENT = frozenset({"script"})

_VOID = frozenset(
    {
        "area",
        "base",
        "br",
        "col",
        "embed",
        "hr",
        "img",
        "input",
        "link",
        "meta",
        "source",
        "wbr",
    }
)


def _strip_css_comments(text: str) -> str:
    """A style value with ``/* ... */`` comments removed (they can hide a rule or name a URL)."""
    return re.sub(r"/\*.*?\*/", "", text, flags=re.DOTALL)


def _clean_css(text: str) -> str:
    """A style value with its comments removed and any vertical space they left collapsed."""
    return re.sub(r"\s+", " ", _strip_css_comments(text))


def _normalise(text: str) -> str:
    """A declaration with the space around ``:`` and ``;`` removed, so ``display : none`` matches."""
    return re.sub(r"\s*([:;])\s*", r"\1", text)


def _css_urls(text: str) -> list[str]:
    """Every ``url(...)`` value in a style attribute or a CSS rule body."""
    return [_group(match) for match in CSS_URL.finditer(text)]


def _group(match: re.Match[str]) -> str:
    return next(group for group in match.groups() if group is not None)


def _host(hostname: str) -> str:
    """The host for matching: case-folded, without a trailing FQDN dot, IPv6 brackets removed."""
    return hostname.casefold().rstrip(".")


def _authority(netloc: str) -> str:
    """The URL authority as written, minus any userinfo: ``host``, ``host:port``, ``[v6]:port``."""
    return netloc.rpartition("@")[2]


def _clean(url: str) -> str:
    """The URL as HTML spellings leave it: entity-decoded, trimmed, with stray quotes removed."""
    url = unescape(url).strip().strip("'\"").strip()
    return re.sub(r"[\t\r\n]", "", url)


def _tracker_host(host: str) -> bool:
    # A trailing dot is the same FQDN: ``open.list-manage.com.`` must match ``.list-manage.com``.
    host = host.rstrip(".")
    if host in TRACKER_HOSTS or any(
        host.endswith("." + known) for known in TRACKER_HOSTS
    ):
        return True
    return any(part in host for part in TRACKER_HOST_PARTS)


def _tracker_path(path: str) -> bool:
    return any(TRACKER_SEGMENT.search(segment) for segment in path.split("/"))


def _recipient_in(recipient: str, path: str) -> bool:
    # The plain and URL-encoded forms match case-insensitively; the base64 forms do not, so they
    # are built from the address as written and tried in both cases.
    original = recipient.strip().strip("<>")
    folded = original.casefold()
    if not folded:
        return False
    local, _, _domain = original.partition("@")
    needles = {folded}
    if len(local) >= MIN_LOCAL_PART:
        needles.add(local.casefold())
    # A recipient written into a path is normally URL-encoded, but the path arrives decoded.
    for needle in needles | {quote(needle) for needle in needles}:
        if needle in path.casefold():
            return True
    # The address in base64, with or without padding, in the standard or the URL-safe alphabet.
    # Base64 is case-sensitive, so the address and its casefolded form are tried as written. A
    # local part of :data:`MIN_LOCAL_PART` characters or more is tried on its own too — as
    # written and casefolded, with the short ``MIN_LOCAL_PART`` floor, since a 4-5 character
    # local part encodes to only 6-8 characters and is still an identifier.
    encoded = (original, folded)
    if len(local) >= MIN_LOCAL_PART:
        encoded += (local, local.casefold())
    for needle in encoded:
        if not needle:
            continue
        raw = needle.encode()
        for alphabet in (base64.b64encode(raw), base64.urlsafe_b64encode(raw)):
            text = alphabet.decode("ascii").rstrip("=")
            floor = (
                MIN_LOCAL_PART if needle.casefold() == local.casefold() else MIN_BASE64
            )
            if len(text) >= floor and text in path:
                return True
    return False


def _encoded_id(path: str) -> bool:
    for segment in path.split("/"):
        segment = segment.strip()
        if JWT_LIKE.match(segment):
            return True
        if _base64_id(segment):
            return True
    return False


def _base64_id(segment: str) -> bool:
    """A long, mixed-case, base64-looking segment: an identifier, not a file name."""
    if len(segment) < BASE64_SEGMENT:
        return False
    body = segment.replace("-", "+").replace("_", "/")
    stem, equals, padding = body.partition("=")
    if equals and padding.strip("="):
        return False
    if not re.fullmatch(r"[A-Za-z0-9+/]+", stem):
        return False
    letters = {char for char in stem if char.isalpha()}
    has_lower = any(char.islower() for char in letters)
    has_upper = any(char.isupper() for char in letters)
    if not (has_upper and has_lower):
        return False
    # It must also decode: a readable word does not.
    try:
        base64.b64decode(stem + "=" * (-len(stem) % 4), validate=True)
    except (binascii.Error, ValueError):
        return False
    return True


def _css(style: str, name: str) -> str | None:
    match = re.search(rf"(?:^|;)\s*{name}\s*:\s*([^;]+)", style, re.IGNORECASE)
    return match[1].strip() if match else None


def _pixels(*values: str | None) -> int | None:
    for value in values:
        match = SIZE.match(value or "")
        if match is not None:
            return int(float(match[1]))
    return None


# --- Fetch (MT-08) ------------------------------------------------------------------------


@dataclass(frozen=True)
class ImagePart:
    """One fetched picture for the model: a ``data:`` URL held in memory for this call only.

    ``n`` is the 1-based number the item's summary uses; ``bytes`` is the decoded length, for
    a trace or a test, never for the item.
    """

    n: int
    host: str
    alt: str
    url: str
    mime: str
    bytes: int

    @property
    def content(self) -> dict:
        """The OpenAI content part MT-09 adds to the user message."""
        return {"type": "image_url", "image_url": {"url": self.url}}


Resolver = Callable[[str], Awaitable[Sequence[str]]]


async def default_resolver(host: str) -> list[str]:
    """Every address a host resolves to (the SSRF guard checks each one before the fetch)."""
    infos = await asyncio.get_running_loop().getaddrinfo(
        host, None, type=socket.SOCK_STREAM
    )
    return sorted({info[4][0] for info in infos})


def public_address(address: str) -> bool:
    """Whether one resolved address is a public unicast address, not one on the local side.

    RFC 1918, loopback, link-local, multicast, unspecified and reserved ranges are refused,
    and so is anything that reaches an IPv4 address by another spelling: an IPv4-mapped
    IPv6 address, NAT64 (``64:ff9b::/96``), 6to4 (``2002::/16``) and IPv4-compatible ones.
    ``is_global`` on the current interpreter also refuses the IPv4 shared range that is not
    RFC 1918; every address of the classic private tables is refused explicitly as well.
    """
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            return public_address(str(ip.ipv4_mapped))
        if ip.sixtofour is not None:
            return False
        for network in _NAT64:
            if ip in network:
                # The IPv4 address in the prefix's last 32 bits.
                return public_address(str(ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)))
        if ip.teredo is not None:
            return False
        if int(ip) < 2**32:
            # IPv4-compatible (::a.b.c.d), which is deprecated but still routable on some stacks.
            return False
        return ip.is_global and not any(ip in network for network in _PRIVATE_V6)
    return ip.is_global and not any(ip in network for network in _PRIVATE_V4)


_PRIVATE_V4 = tuple(
    ipaddress.ip_network(network)
    for network in (
        "0.0.0.0/8",
        "10.0.0.0/8",
        "100.64.0.0/10",
        "127.0.0.0/8",
        "169.254.0.0/16",
        "172.16.0.0/12",
        "192.0.0.0/24",
        "192.0.2.0/24",
        "192.168.0.0/16",
        "198.18.0.0/15",
        "198.51.100.0/24",
        "203.0.113.0/24",
        "224.0.0.0/4",
        "240.0.0.0/4",
        "255.255.255.255/32",
    )
)
_PRIVATE_V6 = tuple(
    ipaddress.ip_network(network)
    for network in (
        "::/128",
        "::1/128",
        "::ffff:0:0/96",
        "2001:db8::/32",
        "fc00::/7",
        "fe80::/10",
        "ff00::/8",
    )
)
_NAT64 = (ipaddress.ip_network("64:ff9b::/96"),)


async def fetch_images(
    client: httpx.AsyncClient,
    candidates: Sequence[Candidate],
    *,
    max: int = FETCH_MAX_IMAGES,
    recipient: str | None = None,
    resolve: Resolver | None = None,
    timeout: float = FETCH_TIMEOUT_S,
) -> tuple[list[ImagePart], dict, dict[str, int]]:
    """Fetch the accepted pictures in memory (06 §6.3, MT-08).

    Returns the pictures that came back (in candidate order, as :class:`ImagePart` with a
    base64 ``data:`` URL), the item's ``images`` summary ``{"sent": [{n, host, alt}],
    "skipped": {reason: count}}`` and the skip counters on their own. One picture's failure
    (timeout, refused address, status, type, size) only skips that picture.

    Redirects are never followed by the client (the transport is called directly, so even a
    client configured with ``follow_redirects=True`` cannot follow one): one redirect is
    followed by hand, and only after its target passes the same :func:`sanitize` rules, with
    the same ``recipient``, and address checks as the first URL. ``resolve`` is the DNS lookup
    (default :func:`default_resolver`); every address it returns must be public, and the
    request then connects to that vetted address with the original host as its authority and
    TLS name, so a second lookup cannot redirect it (DNS rebinding). Nothing is written to
    disk or a database, and the summary never carries bytes.
    """
    limit = min(FETCH_MAX_IMAGES, max_items) if (max_items := max) > 0 else 0
    resolver = resolve or default_resolver
    parts: list[ImagePart] = []
    sent: list[dict] = []
    skipped: dict[str, int] = {}

    def refuse(reason: str) -> None:
        skipped[reason] = skipped.get(reason, 0) + 1

    for candidate in list(candidates)[:limit]:
        try:
            result = await asyncio.wait_for(
                _fetch_one(client, candidate, recipient, resolver, timeout), timeout
            )
        except (TimeoutError, httpx.TimeoutException):
            refuse("timeout")
            continue
        except Exception:  # noqa: BLE001 — one picture never fails the whole call
            refuse("fetch_failed")
            continue
        if isinstance(result, str):
            refuse(result)
            continue
        mime, content = result
        n = len(parts) + 1
        parts.append(
            ImagePart(
                n=n,
                host=candidate.host,
                alt=candidate.alt,
                url=f"data:{mime};base64,{base64.b64encode(content).decode('ascii')}",
                mime=mime,
                bytes=len(content),
            )
        )
        sent.append({"n": n, "host": candidate.host, "alt": candidate.alt})

    return parts, {"sent": sent, "skipped": dict(skipped)}, skipped


async def _fetch_one(
    client: httpx.AsyncClient,
    candidate: Candidate,
    recipient: str | None,
    resolve: Resolver,
    timeout: float,
) -> tuple[str, bytes] | FetchSkip:
    """One picture: at most one hand-followed redirect, then the type and size rules."""
    url = candidate.url
    response = await _request(client, url, resolve, timeout)
    if isinstance(response, str):
        return response
    if response.status_code in _REDIRECTS:
        target = urljoin(url, response.headers.get("location", ""))
        await response.aclose()
        stripped = sanitize(target, recipient)
        if not isinstance(stripped, tuple):
            return "redirect"
        url = stripped[0]
        if url == candidate.url:
            return "redirect"
        response = await _request(client, url, resolve, timeout)
        if isinstance(response, str):
            return response
        if 300 <= response.status_code < 400:
            await response.aclose()
            return "redirect"
    try:
        if response.status_code != 200:
            return "bad_status"
        length = response.headers.get("content-length", "").strip()
        # A declared size over the cap is refused before a byte of the body is read.
        if length.isdigit() and int(length) > MAX_BYTES:
            return "too_large"
        declared = (
            response.headers.get("content-type", "").split(";")[0].strip().casefold()
        )
        if declared and declared not in CONTENT_TYPES:
            return "mime"
        content = await _read(response, declared)
        if isinstance(content, str):
            return content
    finally:
        await response.aclose()
    if len(content) < MIN_BYTES:
        return "too_small"
    sniffed = _sniff(content)
    if sniffed is None:
        return "mime"
    return sniffed, content


_REDIRECTS = (301, 302, 303, 307, 308)


async def _read(response: httpx.Response, declared: str) -> bytes | FetchSkip:
    """The body, read as a stream and abandoned the moment it passes :data:`MAX_BYTES`."""
    # ``aiter_bytes`` yields the body in pieces, decoding a compressed one as it arrives; the
    # stream is iterated exactly once, and abandoned (and closed by the caller) past the cap.
    # The whole request is bounded by the caller's deadline.
    stream = response.aiter_bytes()
    # The first piece may carry fewer than four bytes: enough of what arrived is kept for the
    # sniff, and never more than the longest signature.
    head = b""
    chunks: list[bytes] = []
    total = 0
    try:
        async for chunk in stream:
            total += len(chunk)
            if total > MAX_BYTES:
                return "too_large"
            # A response that never named a picture type must say so in its first bytes.
            if not declared:
                if len(head) < _MAX_SIGNATURE:
                    head += chunk[: _MAX_SIGNATURE - len(head)]
                if not _picture_prefix(head):
                    return "mime"
            chunks.append(chunk)
    finally:
        await stream.aclose()
    return b"".join(chunks)


# The bytes that can start a supported picture: enough to tell them apart as they arrive.
_SIGNATURES = (
    b"\x89PNG\r\n\x1a\n",
    b"\xff\xd8\xff",
    b"GIF87a",
    b"GIF89a",
    b"RIFF????WEBP",
)


_MAX_SIGNATURE = max(len(signature) for signature in _SIGNATURES)


def _picture_prefix(head: bytes) -> bool:
    """Whether ``head`` is still the start of a png, jpeg, gif or webp (not an HTML page).

    A ``?`` in a signature matches any byte, for the RIFF length field of a webp file.
    """
    for signature in _SIGNATURES:
        if all(
            expected in (0x3F, actual)
            for expected, actual in zip(signature, head, strict=False)
        ):
            return True
    return False


async def _request(
    client: httpx.AsyncClient, url: str, resolve: Resolver, timeout: float
) -> httpx.Response | FetchSkip:
    """One GET to a vetted address, with the original host kept as authority and TLS name."""
    verdict = await _vetted(url, resolve)
    if isinstance(verdict, str):
        return verdict
    address, headers = verdict
    # Connect to the address that was checked, never let httpx look the name up again: the
    # URL's host is the vetted (bracketed) address, while the Host header and the TLS name
    # stay the real host.
    parts = urlsplit(url)
    dial = _url_host(address)
    if parts.port is not None:
        dial += f":{parts.port}"
    target = f"{parts.scheme.casefold()}://{dial}{parts.path or '/'}"
    if parts.query:
        target += f"?{parts.query}"
    # The Host header's name without its port: ``host``, ``[v6]`` or ``[v6]:port``.
    host = headers["Host"]
    if host.startswith("["):
        host = host.partition("]")[0] + "]"
    else:
        host = host.partition(":")[0]
    request = httpx.Request(
        "GET",
        target,
        headers=headers,
        extensions={
            # The TLS name is the bare host, never the authority with its port.
            "sni_hostname": host.strip("[]"),
            "timeout": _timeouts(timeout),
        },
    )
    # A raw request sent straight through the client's transport: no client auth, headers,
    # cookie jar or redirect handling are merged in, nothing is stored in the shared jar
    # (a Set-Cookie is dropped), and nothing on the shared client is touched across the
    # await, so concurrent fetches on one client keep its auth and cookies intact.
    return await _send(client, request)


async def _send(client: httpx.AsyncClient, request: httpx.Request) -> httpx.Response:
    """Send a request through the client's transport, never through ``client.send``.

    ``client.send`` would merge the shared client's auth and headers, send its cookie jar,
    extract a response's ``Set-Cookie`` into that jar, and follow redirects if configured.
    Calling the transport directly sends the request exactly as built, leaves the shared
    client's auth and cookies alone (including while awaiting), and never redirects.
    """
    start = time.perf_counter()
    transport = client._transport_for_url(request.url)
    response = await transport.handle_async_request(request)
    response.request = request
    response.stream = _BoundStream(response.stream, response=response, start=start)
    response.default_encoding = client._default_encoding
    return response


class _BoundStream(httpx.AsyncByteStream):
    """A response stream bound to its response, recording elapsed time when closed."""

    def __init__(
        self, stream: httpx.AsyncByteStream, response: httpx.Response, start: float
    ) -> None:
        self._stream = stream
        self._response = response
        self._start = start

    async def __aiter__(self):
        async for chunk in self._stream:
            yield chunk

    async def aclose(self) -> None:
        self._response.elapsed = timedelta(
            seconds=time.perf_counter() - self._start
        )
        await self._stream.aclose()


def _url_host(address: str) -> str:
    """An address as a URL host: an IPv6 address is bracketed, an IPv4 one is not."""
    return f"[{address}]" if ":" in address else address


def _timeouts(timeout: float) -> dict:
    """The httpx timeout extension: every phase bounded by the caller's deadline."""
    return {"connect": timeout, "read": timeout, "write": timeout, "pool": timeout}


async def _vetted(
    url: str, resolve: Resolver
) -> tuple[str, dict[str, str]] | FetchSkip:
    """The address to connect to for one URL, and the headers that keep the real host.

    The scheme and host must be http(s), with no userinfo, and every address a name resolves
    to must be public: a name that resolves to nothing, or to one public and one private
    address, is refused. The fetch then connects to that vetted address and keeps the real
    host in the ``Host`` header and the TLS name, so httpx never looks the name up again and
    a second, different answer (DNS rebinding) cannot redirect it. The request carries a
    plain browser user agent and an ``Accept`` for pictures — and nothing else: no cookie, no
    Referer, no authorization.
    """
    try:
        parts = urlsplit(url)
        host = parts.hostname
        port = parts.port
    except ValueError:
        return "fetch_failed"
    scheme = parts.scheme.casefold()
    if scheme not in WEB_SCHEMES or not host:
        return "fetch_failed"
    if parts.username is not None or parts.password is not None:
        return "fetch_failed"
    host = _host(host)
    try:
        ipaddress.ip_address(host)
    except ValueError:
        try:
            addresses = [str(address) for address in await resolve(host)]
        except Exception:  # noqa: BLE001 — a resolver failure skips this picture
            return "fetch_failed"
        if not addresses:
            return "fetch_failed"
        if not all(public_address(address) for address in addresses):
            return "private_address"
        address = addresses[0]
    else:
        if not public_address(host):
            return "private_address"
        address = host
    named = _url_host(host)
    authority = named if port is None else f"{named}:{port}"
    return address, {
        "Host": authority,
        "User-Agent": USER_AGENT,
        "Accept": "image/*",
    }


def _sniff(content: bytes) -> str | None:
    """The picture type the first bytes say, or None when they are not a png/jpeg/gif/webp."""
    if content.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if content.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if content.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if content[:4] == b"RIFF" and content[8:12] == b"WEBP":
        return "image/webp"
    return None
