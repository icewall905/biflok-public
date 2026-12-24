"""Read a parcel's tracking number out of the words an email or a person uses.

C7 of the personal-assistant plan. A shipping email names the carrier somewhere and carries
the number that follows the parcel, and a spoken request carries the number alone. This
module finds one from the other without asking a model: each carrier's numbers have a shape
of their own, so a handful of patterns read them out of a subject line or a body, and the
carrier each number belongs to is decided in one place, :func:`find_tracking`.

Two kinds of number are read. Five carry their carrier in the shape itself — PostNord's
``RR########DK``, UPS's ``1Z`` followed by sixteen letters and digits, DHL's ``JJD`` and
``JVGL`` references, USPS's ``9[1-5]...`` numbers, and DAO's three letters — so they are
matched wherever they appear. The rest are bare digits whose carrier depends on how many
there are: eight and eleven are GLS's, ten is Bring's or DHL's, twelve is FedEx's or Bring's,
fifteen is FedEx's, eighteen is PostNord's, twenty is FedEx's or USPS's, and twenty-one or
twenty-two are USPS's. A bare number never says which carrier has it on its own, so it is
only read when the text names a carrier that uses that length, and a length no carrier uses —
nine digits, thirteen, sixteen — is never read at all. That is what keeps an order number or
a phone number out of the list: an order number is usually a length no carrier uses, and when
it is not, the email names its own carrier beside its own number; a number written after a
country code, as phone numbers are, is skipped too.

Every match is deduplicated by carrier and number and carries the canonical tracking page
for its carrier, and no call here returns more than five. :func:`find_tracking` takes an
optional fallback callable for the numbers a pattern cannot know; it is ``None`` by default
and no model is called here, so a caller that wants one passes it in and the pure function
stays pure.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
import re
from typing import Any
from urllib.parse import quote

from pydantic import BaseModel, ConfigDict

MAX_MATCHES = 5
MAX_NUMBER = 40
# A cheap guard on a hand-typed number: shorter than this is not a tracking number.
MIN_NAMED = 6

CARRIERS: tuple[str, ...] = ("PostNord", "GLS", "DAO", "Bring", "UPS", "DHL", "FedEx", "USPS")

# The page a person is sent to watch one parcel, per carrier, with the number filled in.
TRACKING_URLS: dict[str, str] = {
    "PostNord": "https://www.postnord.dk/track-and-trace/?shipmentId={number}",
    "GLS": "https://gls-group.com/DK/en/online-parcel-tracking/?match={number}",
    "DAO": "https://www.dao.as/da/track?stregkode={number}",
    "Bring": "https://tracking.bring.dk/tracking/cargo/L1/{number}",
    "UPS": "https://www.ups.com/track?loc=en_US&tracknum={number}",
    "DHL": "https://www.dhl.com/dk-en/home/tracking/tracking-express.html?tracking-id={number}",
    "FedEx": "https://www.fedex.com/fedextrack/?trknbr={number}",
    "USPS": "https://tools.usps.com/go/TrackConfirmAction?tLabels={number}",
}

# The names people and shops write for each carrier, as hints and as a typed carrier.
ALIASES: dict[str, str] = {
    "postnord": "PostNord", "post nord": "PostNord", "postnord dk": "PostNord",
    "gls": "GLS", "gls group": "GLS", "gls denmark": "GLS",
    "dao": "DAO", "dao as": "DAO",
    "bring": "Bring", "bring dk": "Bring", "posten": "Bring",
    "ups": "UPS", "united parcel service": "UPS",
    "dhl": "DHL", "dhl express": "DHL",
    "fedex": "FedEx", "fed ex": "FedEx", "federal express": "FedEx",
    "usps": "USPS", "us postal": "USPS", "us postal service": "USPS",
    "united states postal service": "USPS",
}
HINTS: dict[str, tuple[str, ...]] = {
    "PostNord": ("postnord", "post nord"),
    "GLS": ("gls",),
    "DAO": ("dao",),
    "Bring": ("bring", "posten"),
    "UPS": ("ups", "united parcel service"),
    "DHL": ("dhl",),
    "FedEx": ("fedex", "fed ex", "federal express"),
    "USPS": ("usps", "us postal", "united states postal service"),
}

# A number that names its carrier itself, so it needs no hint word beside it.
PREFIXED: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?<![0-9A-Za-z])RR(?:[ -]?[0-9]){8,9}[ -]?DK(?![0-9A-Za-z])", re.IGNORECASE),
     "PostNord"),
    (re.compile(r"(?<![0-9A-Za-z])1Z(?:[ -]?[0-9A-Z]){16}(?![0-9A-Za-z])", re.IGNORECASE), "UPS"),
    (re.compile(r"(?<![0-9A-Za-z])JJD[0-9]{9,}(?![0-9A-Za-z])", re.IGNORECASE), "DHL"),
    (re.compile(r"(?<![0-9A-Za-z])JVGL[0-9]{10,}(?![0-9A-Za-z])", re.IGNORECASE), "DHL"),
    (re.compile(r"(?<![0-9A-Za-z])9[1-5][0-9]{18,20}(?![0-9A-Za-z])"), "USPS"),
    (re.compile(r"(?<![0-9A-Za-z])[A-Z]{3}[0-9]{9,14}(?![0-9A-Za-z])"), "DAO"),
)
# The three letters other carriers put in front of a number, which are never DAO's.
OTHER_PREFIXES = frozenset({"GLS", "UPS", "DHL", "USP", "FED", "BRG", "POS", "RRD"})
BARE = re.compile(r"(?<![0-9A-Za-z])[0-9]{8,22}(?![0-9A-Za-z])")
# A bare number written after a country code is a phone number, whatever its length.
PHONE_PREFIX = re.compile(r"\+\d{0,3}[\s-]?$")

# A bare number's carrier, by its length: the carrier the text must name, and the carrier a
# number of that length belongs to. No bare length is its own, so every one needs a name.
LENGTH_RULES: dict[int, tuple[tuple[str, str], ...]] = {
    8: (("GLS", "GLS"),),
    10: (("Bring", "Bring"), ("DHL", "DHL")),
    11: (("GLS", "GLS"),),
    12: (("Bring", "Bring"), ("FedEx", "FedEx")),
    15: (("FedEx", "FedEx"),),
    18: (("PostNord", "PostNord"),),
    20: (("FedEx", "FedEx"), ("USPS", "USPS")),
    21: (("USPS", "USPS"),),
    22: (("USPS", "USPS"),),
}

Fallback = Callable[[str], Iterable[Any]]


class Match(BaseModel):
    """One tracking number: the carrier that owns it, and where to watch it."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    carrier: str
    number: str
    url: str


def compact(value: str) -> str:
    """A number as it is stored and compared: upper case, letters and digits only."""
    return re.sub(r"[^0-9A-Za-z]", "", str(value)).upper()


def canonical_carrier(value: str | None) -> str | None:
    """The carrier a typed or spoken name means, or None when it names none of them."""
    if not isinstance(value, str):
        return None
    folded = " ".join(str(value).replace(".", " ").replace("-", " ").split()).casefold()
    if folded in ALIASES:
        return ALIASES[folded]
    for name in CARRIERS:
        if name.casefold() == folded:
            return name
    return None


def tracking_url(carrier: str, number: str) -> str:
    """The page that shows one parcel, or "" for a carrier with no page of its own."""
    template = TRACKING_URLS.get(carrier)
    if template is None:
        return ""
    return template.format(number=quote(compact(number), safe=""))


def hinted(text: str) -> frozenset[str]:
    """The carriers the text names, matched on whole words however it is spelled."""
    folded = text.casefold()
    return frozenset(
        carrier for carrier, phrases in HINTS.items()
        if any(hint_in(folded, phrase) for phrase in phrases)
    )


def hint_in(folded: str, phrase: str) -> bool:
    """Whether a hint word stands on its own: "gls" in "gls pakke", not in "glsnummeret"."""
    return re.search(rf"(?<![a-z0-9]){re.escape(phrase)}(?![a-z0-9])", folded) is not None


def carrier_for(length: int, hints: frozenset[str]) -> str | None:
    """The carrier a bare number of this length belongs to, if the text names that carrier."""
    for hint, carrier in LENGTH_RULES.get(length, ()):
        if hint in hints:
            return carrier
    return None


def find_tracking(
    text: str | None, llm: Fallback | None = None, limit: int = MAX_MATCHES,
) -> list[Match]:
    """Every tracking number in the text, in the order it appears, five at most.

    ``llm`` is an optional fallback for a number no pattern knows. It is only asked when the
    patterns found nothing, it is given the text, and it answers with mappings or pairs of a
    carrier and a number; anything else it answers is dropped. No model is called here, so a
    caller that wants one passes it in and the function stays a pure read of the words.
    """
    body = text if isinstance(text, str) else ""
    found = regex_matches(body)
    if not found and llm is not None:
        found = fallback_matches(body, llm)
    unique: dict[tuple[str, str], Match] = {}
    for match in found:
        unique.setdefault((match.carrier, match.number), match)
    return list(unique.values())[:clamped(limit)]


def clamped(limit: int) -> int:
    """A page of matches is at most five, whatever a caller asks for."""
    if not isinstance(limit, int) or isinstance(limit, bool):
        return MAX_MATCHES
    return max(1, min(limit, MAX_MATCHES))


def regex_matches(text: str) -> list[Match]:
    """Every match the patterns find, in the order the numbers appear in the text."""
    hints = hinted(text)
    placed: list[tuple[int, Match]] = []
    taken: list[tuple[int, int]] = []
    for pattern, carrier in PREFIXED:
        for hit in pattern.finditer(text):
            if overlaps(hit.span(), taken):
                continue
            number = compact(hit.group(0))
            if carrier == "DAO" and number[:3] in OTHER_PREFIXES:
                continue
            if not usable(number):
                continue
            taken.append(hit.span())
            placed.append((hit.start(), Match(carrier=carrier, number=number,
                                              url=tracking_url(carrier, number))))
    for hit in BARE.finditer(text):
        if overlaps(hit.span(), taken) or phone_number(text, hit):
            continue
        carrier = carrier_for(len(hit.group(0)), hints)
        if carrier is None:
            continue
        number = compact(hit.group(0))
        if not usable(number):
            continue
        placed.append((hit.start(), Match(carrier=carrier, number=number,
                                          url=tracking_url(carrier, number))))
    return [match for _, match in sorted(placed, key=lambda pair: pair[0])]


def overlaps(span: tuple[int, int], taken: list[tuple[int, int]]) -> bool:
    """Whether one span was already read as part of another number."""
    return any(start < span[1] and span[0] < end for start, end in taken)


def phone_number(text: str, hit: re.Match[str]) -> bool:
    """Whether a bare number is written as a phone number, after a country code such as +45."""
    return PHONE_PREFIX.search(text[:hit.start()]) is not None


def usable(number: str) -> bool:
    """Whether a matched number is worth reporting: it has letters or digits, and not too many."""
    return MIN_NAMED <= len(number) <= MAX_NUMBER


def fallback_matches(text: str, llm: Fallback) -> list[Match]:
    """What an optional fallback callable makes of the text, keeping only what is well formed.

    A fallback that raises is treated as one that found nothing, because a broken guess must
    not turn a search for a parcel into an error.
    """
    try:
        answer = llm(text)
    except Exception:
        return []
    found = []
    for item in answer or ():
        carrier, number = fields_of(item)
        named = canonical_carrier(carrier)
        number = compact(number or "")
        if named is None or not usable(number):
            continue
        found.append(Match(carrier=named, number=number, url=tracking_url(named, number)))
    return found


def fields_of(item: Any) -> tuple[str | None, str | None]:
    """The carrier and number in one fallback answer, as a mapping or as a pair."""
    if isinstance(item, Mapping):
        carrier, number = item.get("carrier"), item.get("number")
    elif isinstance(item, (tuple, list)) and len(item) >= 2:
        carrier, number = item[0], item[1]
    else:
        return None, None
    return (carrier if isinstance(carrier, str) else None,
            number if isinstance(number, str) else None)


def match_number(number: str | None, carrier: str | None = None) -> Match | None:
    """The one match for a number a person named by hand, or None when it names no carrier.

    A carrier they named decides a length two carriers share, and stands in for a number no
    pattern knows — a person reading a reference off a label knows better than a pattern does.
    """
    named = canonical_carrier(carrier)
    wanted = compact(number or "")
    body = f"{carrier} {number}" if named is not None else (number or "")
    for match in find_tracking(body):
        if match.number == wanted:
            return match
    if named is None or not usable(wanted):
        return None
    return Match(carrier=named, number=wanted, url=tracking_url(named, wanted))
