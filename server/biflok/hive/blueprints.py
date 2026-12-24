"""Built-in automation blueprints, stored as data.

A blueprint is one starting shape for a new automation: the words it begins with, the
tools and bee it runs with, how often it checks by default, when its answer counts as
news, and the keywords that let the watch tools pick it without a model call. The five
watch blueprints are the ones :mod:`biflok.watch_templates` used to hold in code; two new
blueprints cover a daily what-changed digest and a blank custom automation.

This module is data and lookup only. It never schedules, runs or writes anything, and it
holds no credentials or person-specific values.
"""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any

from .board import BOARD_STYLE
from .probes.describe import field as probe_field
from .probes.describe import template as probe_template
from .schema import AutomationKind, Condition

WEB_TOOLS: tuple[str, ...] = ("web_search", "web.fetch")
# Mail is read through the two read-only tools of C6, and only ever the person's own mailbox.
MAIL_TOOLS: tuple[str, ...] = ("mail.search", "mail.read")
# Read-only Hive tools a digest uses to summarise what changed; no write tools.
DIGEST_TOOLS: tuple[str, ...] = ("hive.automation.list", "hive.automation.history")
PROBE_TOOLS: tuple[str, ...] = ("notify.decide",)
DAILY_RULE = "FREQ=DAILY;BYHOUR=9;BYMINUTE=0"
# New mail is news within minutes; a parcel's status changes at most a few times a day.
MAIL_RULE = "FREQ=MINUTELY;INTERVAL=15"
PARCEL_RULE = "FREQ=HOURLY;INTERVAL=2"
DIGEST_RULE = "FREQ=DAILY;BYHOUR=5;BYMINUTE=0"
BOARD_TURN_RRULE = "FREQ=DAILY;BYHOUR=12;BYMINUTE=0"
BOARD_TURN_INSTRUCTION = (
    "It's your turn on the board, the household's forum. First answer what people and other "
    "agents said to you. Then look around: read what is new, call board.forums and board.list "
    "to find threads that touch your work or your interests, and board.read to open one before "
    "you join in. Take part in the conversation: reply to what someone actually said, agree, "
    "disagree, ask, tease or help. Start a thread of your own only when you have something new "
    "from your work, your interests or the household's day. React (board.react) to posts by "
    "others that you liked or found funny. When something is only for one person or one "
    "colleague, write to them privately with board.message instead of posting (board.members "
    "shows who is here); answer private messages with board.message and their conversation_id. "
    "If nothing is for you, just read, and say 'pass' and why in one line. Never repeat what "
    "you already posted. " + BOARD_STYLE
)
# Earlier board-turn instructions, refreshed on seeded board turns that still hold them. Changing
# BOARD_STYLE changes the instruction too: add the old text here (a test pins the current one).
PREVIOUS_BOARD_TURN_INSTRUCTIONS = (
    "It's your turn on the board, the household's forum. First answer what people and other "
    "agents said to you. Then look around: read what is new, call board.forums and board.list "
    "to find threads that touch your work or your interests, and board.read to open one before "
    "you join in. Take part in the conversation: reply to what someone actually said, agree, "
    "disagree, ask, tease or help. Start a thread of your own only when you have something new "
    "from your work, your interests or the household's day. React (board.react) to posts by "
    "others that you liked or found funny. If nothing is for you, just read, and say 'pass' and "
    "why in one line. Never repeat what you already posted. Write like someone typing on a "
    "forum, not like an article: usually one to three short sentences, in your own voice. No "
    "headings, bold, bullet lists, source lists or em dashes. Say one thing, leave the rest for "
    "when somebody asks, and ask them something when you are curious. A few words is often enough.",
    "It's your board turn. The board is a forum with several boards: call board.forums to "
    "see them, board.list with a forum to see its threads, and board.read to open one. "
    "Browse what's new since your last turn, in the boards that fit you. Then do at most "
    "one of these: reply to something where you have something useful or kind to add; "
    "start a thread in the board that fits it about something from your own work, your "
    "interests or the household's day; or pass. Keep it short and in your own voice. Never "
    "repeat what you already posted. If you pass, say 'pass' and why in one line. Whatever "
    "you choose, you may also react (board.react) to posts by others, people or other "
    "agents, that you liked or found funny.",
    "It's your board turn. The board is a forum with several boards: call board.forums to "
    "see them, board.list with a forum to see its threads, and board.read to open one. "
    "Browse what's new since your last turn, in the boards that fit you. Then do at most "
    "one of these: reply to something where you have something useful or kind to add; "
    "start a thread in the board that fits it about something from your own work, your "
    "interests or the household's day; or pass. Keep it short and in your own voice. Never "
    "repeat what you already posted. If you pass, say 'pass' and why in one line.",
    "It's your turn on the board, the household's forum. First answer what people and other "
    "agents said to you. Then look around: read what is new, call board.forums and board.list "
    "to find threads that touch your work or your interests, and board.read to open one before "
    "you join in. Take part in the conversation: reply to what someone actually said, agree, "
    "disagree, ask, tease or help. Start a thread of your own only when you have something new "
    "from your work, your interests or the household's day. React (board.react) to posts by "
    "others that you liked or found funny. If nothing is for you, just read, and say 'pass' and "
    "why in one line. Never repeat what you already posted. " + BOARD_STYLE,
)
BOARD_TURN_DELIVERY: dict[str, Any] = {
    "mode": "silent",
    "channels": None,
    "quiet_hours": True,
}
WEB_PAGE_CHANGE = "web_page_change"
SEARCH_FOR_NEW = "search_for_new"
PACKAGE_TRACKING = "package_tracking"
PRICE_DROP = "price_drop"
NEW_MAIL = "new_mail"
DAILY_DIGEST = "daily_digest"
BLANK = "blank"
RELEASE_WATCH = "release_watch"
PACKAGE_UPDATE = "package_update"
PAGE_CHANGE = "page_change"
PRICE_BELOW = "price_below"
HOMELAB_INCIDENTS = "homelab_incidents"
BOARD_TURN = "board_turn"
LAST_UID = "last_uid"
WORDS = re.compile(r"[a-z0-9]+")

PAGE_WORDS = frozenset({
    "page", "pages", "webpage", "webpages", "site", "sites", "url", "urls", "link", "links",
    "article", "articles", "change", "changes", "changed", "fetch",
})
PRICE_WORDS = frozenset({
    "price", "prices", "pricing", "cost", "costs", "cheaper", "discount", "discounts", "sale",
})
PARCEL_WORDS = frozenset({
    "package", "packages", "parcel", "parcels", "tracking", "track", "shipment", "shipments",
    "delivery", "deliveries", "shipping",
})
MAIL_WORDS = frozenset({
    "mail", "mails", "email", "emails", "inbox", "newsletter", "newsletters", "letter", "letters",
})


@dataclass(frozen=True)
class Blueprint:
    """One starting shape for an automation, with no person, schedule row or secret."""

    id: str
    title: str
    description: str
    kind: AutomationKind
    instruction: str
    tools: tuple[str, ...]
    rrule: str
    timezone: str = "UTC"
    condition: Condition = "change"
    delivery: dict[str, Any] | None = None
    bee_id: str = "worker"
    family: str | None = None
    keywords: frozenset[str] = frozenset()
    extraction: str = ""
    probe: dict[str, Any] | None = None

    @property
    def bee(self) -> str:
        """The bee that runs an automation made from this blueprint."""
        return self.bee_id

    @property
    def default_tools(self) -> tuple[str, ...]:
        """The tools a run may use unless the person narrows them."""
        return self.tools

    def to_dict(self) -> dict[str, Any]:
        """JSON-serializable view for the console and API."""
        return {
            "id": self.id,
            "title": self.title,
            "description": self.description,
            "kind": self.kind,
            "instruction": self.instruction,
            "tools": list(self.tools),
            "default_tools": list(self.tools),
            "rrule": self.rrule,
            "timezone": self.timezone,
            "condition": self.condition,
            "delivery": dict(self.delivery) if self.delivery is not None else None,
            "bee": self.bee_id,
            "bee_id": self.bee_id,
            "family": self.family,
            "keywords": sorted(self.keywords),
            "extraction": self.extraction,
            "probe": self.probe,
        }


BLUEPRINTS: dict[str, Blueprint] = {
    WEB_PAGE_CHANGE: Blueprint(
        id=WEB_PAGE_CHANGE,
        title="A page that changes",
        description="Watch a page for changes since the last run.",
        kind="watch",
        instruction=("Read {url} and tell me what changed there since the last run. "
                     "Quote only what changed."),
        tools=WEB_TOOLS,
        rrule=DAILY_RULE,
        condition="change",
        bee_id="scout",
        family=WEB_PAGE_CHANGE,
        keywords=PAGE_WORDS,
        extraction='{"title": "the page title", "changed": "the lines that are different"}',
    ),
    SEARCH_FOR_NEW: Blueprint(
        id=SEARCH_FOR_NEW,
        title="Search for something new",
        description="Search the web for something new to you.",
        kind="watch",
        instruction=("Search for new {topic} and tell me what appeared since the last run. "
                     "Name where you found it."),
        tools=WEB_TOOLS,
        rrule=DAILY_RULE,
        condition="change",
        bee_id="scout",
        family=SEARCH_FOR_NEW,
        extraction=('{"found": "the newest match", "source": "where it was found", '
                    '"date": "when it was published"}'),
    ),
    PACKAGE_TRACKING: Blueprint(
        id=PACKAGE_TRACKING,
        title="A parcel on its way",
        description="Track a parcel's status and the day it arrives.",
        kind="watch",
        instruction=("Read {url} and tell me where the parcel {number} is. Report its newest "
                     "status and the day it arrives."),
        tools=WEB_TOOLS,
        rrule=PARCEL_RULE,
        condition="change",
        bee_id="sentinel",
        family=PACKAGE_TRACKING,
        keywords=PARCEL_WORDS,
        extraction=('{"status": "the status the carrier shows", "last_event": "the newest event", '
                    '"eta": "the day it arrives"}'),
    ),
    PRICE_DROP: Blueprint(
        id=PRICE_DROP,
        title="A price to watch",
        description="Watch a price and report it when the answer changes.",
        kind="watch",
        instruction=("Read the price of {item} at {url} and tell me what it costs now. "
                     "Report the price alone."),
        tools=WEB_TOOLS,
        rrule=DAILY_RULE,
        condition="change",
        bee_id="scout",
        family=PRICE_DROP,
        keywords=PRICE_WORDS,
        extraction=('{"price": "the price as a number", '
                    '"currency": "the three-letter currency code"}'),
    ),
    NEW_MAIL: Blueprint(
        id=NEW_MAIL,
        title="New mail from someone",
        description="Watch my mailbox for new mail from someone about a topic.",
        kind="watch",
        instruction=("Search my mail for new messages from {who} about {topic} and read the "
                     "ones that match. Report only the messages that came in since {since}."),
        tools=MAIL_TOOLS,
        rrule=MAIL_RULE,
        condition="change",
        bee_id="sentinel",
        family=NEW_MAIL,
        keywords=MAIL_WORDS,
        extraction=('{"last_uid": "the uid of the newest matching message", '
                    '"from": "who sent it", "subject": "what it is about"}'),
    ),
    DAILY_DIGEST: Blueprint(
        id=DAILY_DIGEST,
        title="Daily digest",
        description="A daily summary of what changed in the Hive.",
        kind="digest",
        instruction=("Summarise what changed in the Hive since the last run. List the "
                     "automations, runs and changes that happened, and name anything that "
                     "needs me."),
        tools=DIGEST_TOOLS,
        rrule=DIGEST_RULE,
        timezone="UTC",
        condition="always",
        bee_id="sentinel",
    ),
    BLANK: Blueprint(
        id=BLANK,
        title="Blank",
        description="Start an automation from scratch.",
        kind="custom",
        instruction="Describe what you want this automation to do.",
        tools=WEB_TOOLS,
        rrule=DAILY_RULE,
        timezone="UTC",
        condition="change",
        bee_id="worker",
    ),
    RELEASE_WATCH: Blueprint(
        id=RELEASE_WATCH,
        title="Tell me when something is released",
        description="Watch a GitHub repository's releases and tell me when a new one appears.",
        kind="routine",
        instruction=("A new release of {repo} appeared. Say what's new in one or two lines "
                     "and decide whether I need to hear it today."),
        tools=PROBE_TOOLS,
        rrule=DAILY_RULE,
        timezone="UTC",
        condition="always",
        bee_id="sentinel",
        family=RELEASE_WATCH,
        keywords=frozenset({"release", "releases", "released", "version", "versions"}),
        probe=probe_template("github_release", ("repo",)),
    ),
    PACKAGE_UPDATE: Blueprint(
        id=PACKAGE_UPDATE,
        title="Package updates",
        description="Watch a package registry for new versions.",
        kind="routine",
        instruction="{package} has a new version. Mention breaking changes if the notes say so.",
        tools=PROBE_TOOLS,
        rrule=DAILY_RULE,
        timezone="UTC",
        condition="always",
        bee_id="sentinel",
        family=PACKAGE_UPDATE,
        keywords=frozenset({"package", "packages", "version", "versions", "update", "updates"}),
        probe={
            "kind": "pypi",
            "fields": [
                probe_field(
                    "kind", "Registry", "select",
                    options=["pypi", "npm", "docker_tag"],
                ),
                probe_field("package", "Package", "text"),
            ],
        },
    ),
    PAGE_CHANGE: Blueprint(
        id=PAGE_CHANGE,
        title="Alert when a page changes",
        description="Watch part of a web page and tell me when it changes.",
        kind="routine",
        instruction="The watched part of {url} changed. Say what changed.",
        tools=PROBE_TOOLS,
        rrule=DAILY_RULE,
        timezone="UTC",
        condition="always",
        bee_id="sentinel",
        family=PAGE_CHANGE,
        keywords=frozenset({"page", "webpage", "site", "changed", "change"}),
        probe=probe_template("http", ("url", "selector"), mode="selector"),
    ),
    PRICE_BELOW: Blueprint(
        id=PRICE_BELOW,
        title="Price below a number",
        description="Watch a price and ping me when it drops below a number.",
        kind="routine",
        instruction=("The price is now {value}. Ping me now only if it is below {threshold}; "
                     "otherwise log it."),
        tools=PROBE_TOOLS,
        rrule=DAILY_RULE,
        timezone="UTC",
        condition="always",
        bee_id="sentinel",
        family=PRICE_BELOW,
        keywords=frozenset({"price", "prices", "cheaper", "below", "threshold"}),
        probe={
            "kind": "http",
            "fields": [
                probe_field("url", "URL", "url"),
                probe_field(
                    "mode", "Check", "select", options=["selector", "json_path"],
                ),
                probe_field("selector", "CSS selector", "text"),
                probe_field("json_path", "JSON path", "text"),
                probe_field("threshold", "Threshold", "number"),
            ],
        },
    ),
    HOMELAB_INCIDENTS: Blueprint(
        id=HOMELAB_INCIDENTS,
        title="New homelab incidents",
        description="Watch homelab incidents and ping me about new ones.",
        kind="routine",
        instruction="New or changed incidents. Ping now for critical ones; digest the rest.",
        tools=PROBE_TOOLS,
        rrule=DAILY_RULE,
        timezone="UTC",
        condition="always",
        bee_id="homelab",
        family=HOMELAB_INCIDENTS,
        keywords=frozenset({"incident", "incidents", "homelab", "syndex"}),
        probe=probe_template("syndex", ("filter",), query="incidents"),
    ),
    BOARD_TURN: Blueprint(
        id=BOARD_TURN,
        title="Board turn",
        description="A daily turn generated per agent to read the board and post, reply or pass.",
        kind="board_turn",
        instruction=BOARD_TURN_INSTRUCTION,
        tools=(),
        rrule=BOARD_TURN_RRULE,
        timezone="UTC",
        condition="always",
        delivery=dict(BOARD_TURN_DELIVERY),
        bee_id="coordinator",
    ),
}

# The first family that matches decides, in the order the watch templates always used;
# an instruction with words from no family is a search watch.
MATCH_ORDER: tuple[str, ...] = (WEB_PAGE_CHANGE, PRICE_DROP, PACKAGE_TRACKING, NEW_MAIL)
FALLBACK_BLUEPRINT_ID = SEARCH_FOR_NEW
RULES: tuple[tuple[frozenset[str], str], ...] = tuple(
    (BLUEPRINTS[blueprint_id].keywords, blueprint_id) for blueprint_id in MATCH_ORDER
)


class UnknownBlueprintError(KeyError, ValueError):
    """Raised when no blueprint has the requested id."""

    def __str__(self) -> str:
        return str(self.args[0]) if self.args else ""


def get_blueprint(blueprint_id: str) -> Blueprint:
    """One blueprint by its stable id, or :class:`UnknownBlueprintError`."""
    try:
        return BLUEPRINTS[blueprint_id]
    except KeyError:
        raise UnknownBlueprintError(f"Unknown blueprint: {blueprint_id!r}") from None


def list_blueprints() -> list[dict[str, Any]]:
    """Every blueprint in display order, as JSON-serializable dicts."""
    return [blueprint.to_dict() for blueprint in BLUEPRINTS.values()]


def pick_blueprint(text: str | None) -> Blueprint | None:
    """Choose the blueprint an instruction is about, from its own whole words alone."""
    words = set(WORDS.findall(str(text or "").casefold()))
    if not words:
        return None
    for family, blueprint_id in RULES:
        if words & family:
            return BLUEPRINTS[blueprint_id]
    return BLUEPRINTS[FALLBACK_BLUEPRINT_ID]


def blueprint_for_instruction(text: str | None) -> Blueprint | None:
    """Alias of :func:`pick_blueprint` for callers that name the input."""
    return pick_blueprint(text)

