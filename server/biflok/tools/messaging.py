"""Announce one message through every speaker in the house.

Mycroft's ``ha-broadcast-tool`` read every satellite and called
``assist_satellite/announce`` on each in parallel. This is that tool for Biflok. The model
supplies only what to say; the server decides which speakers hear it, and the person's own
profile supplies the name the house hears, so a room knows who is asking.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Annotated
from uuid import UUID, uuid5

import httpx
from pydantic import StringConstraints
from sqlalchemy import text as sql
from sqlalchemy.ext.asyncio import AsyncEngine

from .. import broadcast as fanout, lists, person_message
from ..jobs import JobConflict, JobQueue, SystemJob
from ..settings_store import HomeAssistantSettings, public_home_assistant_sections
from .registry import Tool, ToolArguments, ToolOutput

MAX_TEXT = 500
KEYWORDS = ("broadcast", "announce", "announcement", "everyone", "everybody", "whole house",
            "the whole house", "all rooms", "tell the house", "say to everyone")
SEND_KEYWORDS = ("text", "message", "send a message", "send him", "send her", "tell my", "let my", "tell him",
                 "tell her", "let him know", "let her know")
# The worker usually delivers within half a second; wait a little so the reply can say so.
SEND_POLLS, SEND_POLL_SECONDS = 16, .25
NameLookup = Callable[[], Awaitable[str | None]]
OpenConnection = Callable[[], Awaitable[HomeAssistantSettings]]


class BroadcastArguments(ToolArguments):
    """What the house should hear, in the speaker's own words, without their name."""

    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=MAX_TEXT)]


QUOTED = re.compile(r"""["'“”‘’](.+)["'“”‘’]([.!?]?)""", re.S)


def unquoted(text: str) -> str:
    """The message without the quotes it was read out in: "broadcast 'Lily is home'"."""
    text = text.strip()
    if match := QUOTED.fullmatch(text):
        inner = match[1].strip()
        return inner if inner[-1:] in {".", "!", "?"} else inner + match[2]
    return text


def spoken(text: str, name: str | None) -> str:
    """The sentence a room hears: who it is from, then what they said. Only a question
    "asks"; "Lily is home" is something Dad says (turn of 22 Dec 2026)."""
    text = unquoted(text)
    if not (name and name.strip()):
        return text
    verb = "asks" if text.rstrip().endswith("?") else "says"
    return f"{name.strip()} {verb}: {text}"


def speakers(count: int) -> str:
    return f"{count} speaker" if count == 1 else f"{count} speakers"


def broadcast_tool(
    state, *, speaker: NameLookup | None = None, connection: OpenConnection | None = None,
    origin: str | None = None,
) -> Tool:
    """Bind the house announcement to the connection and the person saved in the console.

    The connection is read on every call, so a token saved after the turn started is the one
    this call uses; a test hands the tool its own HTTP by setting ``state.broadcast_transport``,
    the way the lists do, so no Home Assistant anywhere is contacted. ``speaker`` names the
    person asking, read at most once per call, so the house hears "Dad says: …".

    ``origin`` is the satellite the request was spoken to. It is still in the middle of that
    conversation, and an announcement there cuts its pipeline off: the room heard "Dad asks."
    and nothing more, and Home Assistant dropped the turn. So that room is left out of the
    fan-out and hears the announcement as the reply instead (``echo``).
    """

    def transport() -> httpx.AsyncBaseTransport | None:
        return getattr(state, "broadcast_transport", None)

    async def open_connection() -> HomeAssistantSettings:
        if connection is not None:
            return await connection()
        return await lists.read_connection(state.db, getattr(state, "secret_box", None))

    async def send(arguments: BroadcastArguments) -> ToolOutput:
        name = await speaker() if speaker is not None else None
        text = spoken(arguments.text, name)
        try:
            settings = await open_connection()
        except LookupError as error:
            return ToolOutput({"outcome": "unavailable", "message": str(error)}, verified=False)
        async with lists.client_for(settings, transport=transport()) as client:
            try:
                targets = await fanout.satellites(client)
            except (httpx.HTTPError, ValueError):
                return ToolOutput({"outcome": "unreachable", "message":
                                   "I couldn't read the list of speakers from Home Assistant."},
                                  verified=False)
            if state.db is not None:
                _, policy = await public_home_assistant_sections(state.db)
                blocked = set(policy["blocklist"])
                targets = [target for target in targets if target not in blocked]
            asked_here = bool(origin) and origin in targets
            targets = [target for target in targets if target != origin]
            if not targets and asked_here:
                # The only speaker is the one asking: the reply says it there.
                return ToolOutput({"outcome": "announced", "text": text, "speakers": 1, "speakers_reached": 1,
                                   "speakers_failed": 0, "speakers_unconfirmed": 0, "asked_here": True,
                                   "echo": text}, verified=True)
            if not targets:
                return ToolOutput({"outcome": "no_speakers", "message":
                                   "Home Assistant reports no speaker that can take an announcement."},
                                  verified=False)
            # A fan-out that would leave rooms out is reported as a partial house, not a whole one.
            skipped = max(0, len(targets) - fanout.MAX_SATELLITES)
            results = await fanout.announce(client, text, targets[:fanout.MAX_SATELLITES])
        report = fanout.summary(results, text, skipped=skipped)
        report["asked_here"] = asked_here
        reached = report["speakers_reached"]
        unconfirmed = report["speakers_unconfirmed"]
        missed = report["speakers_failed"] - unconfirmed
        if report["outcome"] == "announced":
            # The asking room hears the announcement itself, the way every other room did.
            echo = text if asked_here else f"Announced it through {speakers(reached)}."
        elif not reached and not unconfirmed:
            echo = "No speaker took the announcement."
        else:
            echo = f"Reached {reached} of {speakers(report['speakers'])}."
            if missed:
                echo += f" {speakers(missed)} missed it."
            if unconfirmed:
                echo += f" {speakers(unconfirmed)} did not confirm delivery."
        if asked_here and report["outcome"] != "announced":
            echo = f"{text} — {echo}"
        report["echo"] = echo
        return ToolOutput(report, verified=report["outcome"] == "announced")

    return Tool(
        "messaging.broadcast",
        "Say one short message out loud through every speaker in the house at once, for example "
        "that dinner is ready. The house hears who it is from. Pass only the message itself, "
        "without the quotes it was read out in. The room you were asked in is not announced to: "
        "reply with the result's echo word for word so that room hears it too. Use it only when "
        "the whole house should hear it.",
        BroadcastArguments, send, "write", frozenset({"adult", "child", "anonymous"}),
        target_source="context", keywords=KEYWORDS, timeout=25, house_control=True,
    )


class SendArguments(ToolArguments):
    """Who the message is for, as the speaker named them, and the words to send."""

    person: Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=64)]
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_TEXT)]


async def queued_job(engine: AsyncEngine, owner: str, key: UUID) -> int:
    async with engine.connect() as connection:
        return int(await connection.scalar(
            sql("SELECT id FROM jobs WHERE owner = :owner AND idempotency_key = :key"),
            {"owner": owner, "key": key}))


async def delivery_status(engine: AsyncEngine, job_id: int) -> str:
    async with engine.connect() as connection:
        return str(await connection.scalar(
            sql("SELECT notify_status FROM jobs WHERE id = :id"), {"id": job_id}) or "pending")


def send_tool(state, *, sender: str, sender_name: NameLookup, turn: UUID) -> Tool:
    """Bind a private message from this speaker to one person of the household.

    The message is a job owned by the recipient, so the worker delivers it through their own
    channels, quiet hours and retries. The server names the sender, never the model.
    """

    async def send(arguments: SendArguments) -> ToolOutput:
        people = await person_message.household(state.db)
        person = person_message.find(arguments.person, people, sender)
        if person is None:
            return ToolOutput({"outcome": "unknown_person", "echo":
                               f"I don't know who {arguments.person} is, so I didn't send it."}, verified=False)
        if not person.reachable:
            return ToolOutput({"outcome": "no_channel", "echo":
                               f"{person.name} has no phone or Matrix account I can write to."}, verified=False)
        name = await sender_name()
        text = f"{name}: {arguments.text}" if name and person.key != sender else arguments.text
        now = datetime.now(timezone.utc)
        # The turn, the person and the words are the key, so a repeated call sends nothing new.
        key = uuid5(turn, f"message:{person.key}:{arguments.text}")
        try:
            job, _ = await JobQueue(state.db).create(person.key, SystemJob(
                kind="intention", message=text, due_at=now, idempotency_key=key,
            ))
            job_id = job.id
        except JobConflict:
            # Same key, later due time: this message is already on its way.
            job_id = await queued_job(state.db, person.key, key)
        status = "pending"
        for _ in range(SEND_POLLS):
            status = await delivery_status(state.db, job_id)
            if status != "pending":
                break
            await asyncio.sleep(SEND_POLL_SECONDS)
        echo = {
            "sent": f"Sent to {person.name}.",
            "pending": f"Your message to {person.name} is queued, but not delivered yet.",
            # The worker tries a failed delivery again, so this is not the last word on it.
            "failed": f"I couldn't reach {person.name} just now. I'll try again shortly.",
            "uncertain": f"I sent it to {person.name}, but couldn't confirm it arrived.",
        }.get(status, f"That didn't go through to {person.name}.")
        return ToolOutput({"outcome": status, "person": person.name, "job_id": job_id, "echo": echo},
                          verified=status in {"sent", "pending"})

    return Tool(
        "messaging.send",
        "Send one private text message to one person in the household, on their phone or Matrix. "
        "Use it when the speaker asks to text, message or tell someone something. Name the person as "
        "the speaker did (a name, or wife, husband, mom, dad). The recipient sees who sent it. "
        "Say only what the result reports.",
        SendArguments, send, "write", frozenset({"adult", "child"}),
        target_source="context", keywords=SEND_KEYWORDS, timeout=15,
    )
