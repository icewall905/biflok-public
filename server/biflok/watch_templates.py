"""The built-in shapes a standing task takes, and the words that pick one.

B6 of the personal-assistant plan. A template is one kind of thing a person asks Biflok to
keep an eye on — a page that changes, something new to search for, a parcel on its way, a
price, or new mail — written out as an instruction scaffold, the tools a run of it may use,
how often it checks by default, when its answer counts as news, and the facts a run should
pull out of what it read.

The templates are read from the blueprint data in :mod:`biflok.hive.blueprints`, so the console
can list them without a table of its own and the watch tools can pick one from the
instruction a person spoke without a second model call. Picking is deterministic: whole words decide the family, and the order of the rules
decides which family wins when an instruction carries words from two of them, so a person
who says "watch the price on that page" gets the page family, which is what a run of it has
to read. An instruction that matches no word at all is a search watch, which is what every
watch that names no template has always been.

A mail watch is the one family whose runs look at what has already happened: :func:`mail_window`
turns the day of the last run and the newest uid already reported into the words a run is
given, so nothing it has spoken of before can be spoken of again. Nothing here schedules
anything; the worker's own tick is still what fires a watch.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from .hive.blueprints import (
    BLUEPRINTS,
    DAILY_RULE,
    LAST_UID,
    MAIL_RULE,
    MAIL_TOOLS,
    MAIL_WORDS,
    NEW_MAIL,
    PACKAGE_TRACKING,
    PAGE_WORDS,
    PARCEL_RULE,
    PARCEL_WORDS,
    PRICE_DROP,
    PRICE_WORDS,
    RULES,
    SEARCH_FOR_NEW,
    WEB_PAGE_CHANGE,
    WEB_TOOLS,
    WORDS,
    Blueprint,
    blueprint_for_instruction,
    get_blueprint,
    list_blueprints,
    pick_blueprint,
)
from .watches import WatchCondition


@dataclass(frozen=True)
class WatchTemplate:
    """One kind of standing task: what to say, what to use, how often, and what to pull out.

    ``instruction`` is a scaffold rather than a whole instruction: whoever creates the watch
    fills the ``{url}``, ``{topic}``, ``{number}``, ``{item}``, ``{who}`` and ``{since}``
    placeholders with the person's own details. ``extraction`` is the shape a run should put
    its ``key_facts`` in, which is what the worker hashes to see whether the answer changed.
    """

    key: str
    title: str
    instruction: str
    tools: tuple[str, ...]
    repeat: str
    condition: WatchCondition
    extraction: str


def _from_blueprint(blueprint: Blueprint) -> WatchTemplate:
    """Read a watch blueprint in the shape the existing watch code expects."""
    return WatchTemplate(
        key=blueprint.id,
        title=blueprint.title,
        instruction=blueprint.instruction,
        tools=blueprint.tools,
        repeat=blueprint.rrule,
        condition=blueprint.condition,
        extraction=blueprint.extraction,
    )


TEMPLATES: tuple[WatchTemplate, ...] = tuple(
    _from_blueprint(blueprint)
    for blueprint in BLUEPRINTS.values()
    if blueprint.kind == "watch"
)
TEMPLATES_BY_KEY: dict[str, WatchTemplate] = {template.key: template for template in TEMPLATES}


def list_templates() -> list[WatchTemplate]:
    """Every built-in template, in the order the console shows them."""
    return list(TEMPLATES)


def pick(instruction: str) -> WatchTemplate | None:
    """Choose the template an instruction is about, from its own words alone.

    A rule is matched on whole words, so "emails" is a mail watch and "mailbox" is not, and
    the first family that matches decides. There is no template only when there is no
    instruction at all; anything else the five do not name is a search, which is the watch
    every watch was before the templates existed.
    """
    blueprint = pick_blueprint(instruction)
    if blueprint is None:
        return None
    return TEMPLATES_BY_KEY[blueprint.id]


def default_tools(template: WatchTemplate | None) -> tuple[str, ...]:
    """The tools a watch made from a template may use, or the search pair for no template."""
    return template.tools if template is not None else WEB_TOOLS


def default_rule(template: WatchTemplate | None) -> str:
    """How often a watch checks when the person named no schedule of their own."""
    return template.repeat if template is not None else DAILY_RULE


def default_condition(template: WatchTemplate | None) -> WatchCondition:
    """When a run of the template singles out news: when the answer changed, as all five say."""
    return template.condition if template is not None else "change"


def is_mail_watch(watch) -> bool:
    """Whether a run of this watch may read the person's mailbox at all."""
    return any(str(tool) in MAIL_TOOLS for tool in (getattr(watch, "tools", None) or ()))


def uid_of(value) -> int | None:
    """Read a mailbox uid a run answered with, as a number above zero, or None."""
    if isinstance(value, bool):
        return None
    if isinstance(value, str) and value.strip().isdigit():
        value = int(value.strip())
    return value if isinstance(value, int) and value > 0 else None


def stored_uid(state) -> int | None:
    """The newest uid the last run of a watch already reported, if it reported one."""
    return uid_of(state.get(LAST_UID)) if isinstance(state, Mapping) else None


def mail_window(watch) -> str:
    """Say which mail is new, from the day of the last run and the newest uid already told.

    The runner hands the watch in as the store holds it, so the first run of a watch has
    neither and reads the mailbox from the top; every run after it is told the day it last
    looked and the newest uid it has already reported. A mailbox numbers a message once and
    never again, so a uid it has already spoken of cannot be spoken of twice.
    """
    state = getattr(watch, "state", None) or {}
    if state.get("mail_scope") and LAST_UID in state:
        uid = stored_uid(state) or 0
        return f" Look at mail newer than UID {uid}. Report only the new matching messages."
    moments = []
    last_run = getattr(watch, "last_run_at", None)
    if last_run is not None:
        moments.append(f"since {last_run.date().isoformat()}")
    if (uid := stored_uid(state)) is not None:
        moments.append(f"newer than UID {uid}")
    if not moments:
        return ""
    return f" Look at mail {', '.join(moments)}. Report only the new matching messages."


def instruction_for(watch) -> str:
    """The words a run is given: the watch's own instruction, plus how far back mail looks.

    A watch that names no mail tool is given exactly the instruction it was created with, so
    no run of it ever grows a sentence nobody asked for.
    """
    window = mail_window(watch) if is_mail_watch(watch) else ""
    return f"{watch.instruction}{window}" if window else watch.instruction
