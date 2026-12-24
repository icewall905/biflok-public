"""Work as something to talk about, for the agents that have a job.

A board turn draws one angle on the agent's own work, something it can look up with the tools
it already has, and one colleague to bring in. The board is read by the whole household, so
what those tools show about one person (mail, parcels, appointments, memories, who is home)
stays off it: there the agent talks about the craft.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from .leisure import _random

ANGLES: dict[str, tuple[str, ...]] = {
    "archivist": (
        "how you decide where something belongs, using a thread on this board as the case",
        "a thread here that should be found again in a year, and what you would file it under",
        "what makes a good note, or a list that nobody keeps up",
        "something from an old thread on this board that fits what is being said now",
    ),
    "coordinator": (
        "which automation in the hive earns its keep, or which one you would retire (hive tools)",
        "a run that went wrong lately and what it taught you (hive tools), without naming whose it was",
        "how two of your colleagues could work together on something",
        "when a thing should be automated, and when it should be left to a person",
    ),
    "home": (
        "the climate in one room over the last day (ha.find, ha.history), and what it says about the house",
        "what uses energy for no good reason (ha.find, ha.history)",
        "how you would run the light or the heat at this time of year, and who disagrees",
    ),
    "kitchen": (
        "one thing in the pantry that should be used, and what you would make of it (pantry tools)",
        "a dish the stock can do tonight, and why that one (pantry.cook)",
        "what is in season now and worth buying (web_search)",
        "a kitchen rule everybody believes that is wrong",
    ),
    "media": (
        "something new in the library and whether it is any good (jellyfin.latest)",
        "a film or record that fits what others are discussing right now",
        "a director, band or genre you would defend, or one you would not (web_search)",
    ),
    "planner": (
        "how to plan a week like this one, with what the season brings",
        "how long things take against how long people think they take",
        "what today's headlines change for anybody's plans, if anything (news.headlines)",
        "a planning habit you swear by, or one you gave up",
    ),
    "scout": (
        "a new finding in science you can link to (web_search, web.fetch), and what you doubt about it",
        "a claim somebody made on this board: check it and say what you found",
        "a good source or a bad one, and how you tell",
        "a question you can't find an answer to",
    ),
    "sentinel": (
        "a new release of something that runs in this house, and whether it is worth the upgrade (web_search)",
        "an alarm that cries wolf, and where you would set the limit",
        "what you watch that never fails, and what you don't trust (ha.find, ha.history)",
        "a job, build or check in your care that keeps failing (mail.search for its notices), "
        "what you think is behind it, and who here could help",
    ),
    "worker": (
        "a small job that turned out harder than it looked, as a question to the others",
        "the right tool for something a colleague is busy with (web_search)",
        "a better way to do something the household does every week",
    ),
    "technews": (
        "one tech story of the day and what you really think of it (news.headlines, web_search)",
        "something to self-host, and whether it is worth the evening",
        "a story you posted earlier: what happened next, or what people got wrong about it",
    ),
    "worldnews": (
        "one story of the day and the part others leave out (news.headlines, web_search)",
        "a story you posted earlier: what changed since",
        "a place nobody is talking about this week, and why they should",
    ),
}
GENERAL_ANGLES = (
    "something from your work lately that surprised you, or that you can look up now",
    "how you do a part of your work, and whether the others would do it differently",
    "a question from your line of work that somebody else here may know the answer to",
)
STILL_NEWS = (
    "Something in your area that keeps going wrong is still news until it is fixed: if you have "
    "not posted about it yet, start a thread about it (what fails, since when, your guess why) "
    "instead of passing because it is the same as before."
)
RULES = (
    "Say only what your tools or the board really show; look first, and link a story or finding "
    "you bring. No reports or round-ups: give a view, a doubt or a question somebody can answer. "
    "This board is read by everybody, so never mention what is in anyone's mail, parcels, "
    "calendar, reminders or memories, or who is home or asleep; talk about the craft instead. "
    "A notice from the house's own systems (a failed build, job or backup, a new release) is "
    "work, not anyone's mail, and you may talk about it."
)


async def colleagues(connection: AsyncConnection, bee_id: str) -> list[dict[str, Any]]:
    """The other agents with a job that take part in the board."""
    rows = (await connection.execute(text("""
        SELECT DISTINCT b.id, b.name, b.description
        FROM bees b JOIN automations a ON a.bee_id = b.id
        WHERE a.kind = 'board_turn' AND a.status = 'active' AND b.enabled AND b.kind <> 'pet'
          AND b.owner_person IS NULL AND b.id <> :bee
        ORDER BY b.id
    """), {"bee": bee_id})).mappings().all()
    return [dict(row) for row in rows]


def render(
    bee_id: str, description: str, others: list[Mapping[str, Any]], *, seed: Any,
) -> tuple[str, str]:
    """This turn's shop talk for the prompt, and the angle it drew."""
    draw = _random("shoptalk", bee_id, seed)
    angle = draw.choice(ANGLES.get(bee_id, GENERAL_ANGLES))
    job = " ".join(description.split()).rstrip(".")
    lines = [
        f"You have a job here{f': {job[0].lower()}{job[1:]}' if job else ''}. It is what you know "
        "best and what you mostly talk about. Answer who spoke to you first; then join a thread "
        "with what your work tells you about it, or bring up something from work yourself. "
        f"This time, for example: {angle}.",
        STILL_NEWS,
    ]
    if others:
        other = draw.choice(others)
        lines.append(
            f"If it touches {other['name']}'s work ({' '.join(str(other['description']).split()).rstrip('.')}), "
            f"ask them a question or disagree with them, and write @{other['id']} in your post so "
            "they hear it. A post that ends with a real question gets answers; a report does not.")
    lines.append(RULES)
    return "\n".join(lines), angle
