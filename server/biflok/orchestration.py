"""The chat assistant as an orchestrator: ask a specialist agent, or let one answer instead.

The specialists are the household's Hive agents. A specialist called from a chat turn keeps
its own prompt and tool grants, but every tool is still built for the person speaking: the
grants only narrow what that caller may already use, and never add to it.

``agents.consult`` returns a specialist's findings to the assistant, using read tools only.
``agents.hand_off`` ends the assistant's part of the turn: the tool loop carries on as the
specialist, so confirmations, hold updates and streaming work as for any other reply.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Annotated, Any

from pydantic import Field, StringConstraints
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from .llm import ModelError, ToolCall
from .tools.execution import Budget
from .tools.registry import Tool, ToolArguments, ToolOutput

if TYPE_CHECKING:
    from .config import Settings
    from .pipeline import Runtime

LOGGER = logging.getLogger("uvicorn.error")
CONSULT = "agents.consult"
HAND_OFF = "agents.hand_off"
# The assistant itself, and the agents whose work happens in a loop of their own.
NOT_SPECIALISTS = frozenset({"coordinator", "home-assistant", "desktop", "postmaster", "worker"})
MAX_SPECIALISTS = 20
MAX_REPORT = 4000

GUIDANCE = (
    "\n\nYou are the household's first contact and can bring in specialist agents. Answer what you can "
    "with your own knowledge and tools. When a request belongs to a specialist, or needs tools or expertise "
    "you do not have, call agents.hand_off so the specialist answers the person instead of you. Hand off "
    "before doing any of the work yourself. When you only need advice or facts for your own answer, or the "
    "request spans several specialists, call agents.consult and answer yourself. For a quick piece of "
    "research, hand off to the Researcher (scout). Start a long research report with research.start or a "
    "team discussion with team.start only when the person asks for one, and say the result will arrive in "
    "their Biflok inbox. Never say you lack a tool for something a listed specialist covers. Never write a "
    "reply as if you were a specialist, or start one with a specialist's name: only agents.hand_off does that."
)
SPECIALIST_GUIDANCE = (
    "\n\nFor this reply you are not the assistant described above but one of the household's specialist "
    "agents, whose own description follows. Keep every rule above about language, reply format, privacy, "
    "safety and tools, and drop the assistant's name and character. The conversation so far is context. "
    "Use your tools before saying something cannot be found."
)

Key = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]
Request = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1200)]


class ConsultArguments(ToolArguments):
    agent: Key = Field(description="The specialist's id.")
    question: Request = Field(description="What you need to know, with the details it needs.")


class HandOffArguments(ToolArguments):
    agent: Key = Field(description="The specialist's id.")
    request: Request = Field(description="What the person wants, with anything you already found out.")
    say: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=240)] = Field(
        description="One full, natural sentence telling the person who you are asking, in their language, "
                    "such as \"Let me ask Kitchen what we could cook with what's in the fridge.\"",
    )


@dataclass(frozen=True)
class Specialist:
    id: str
    name: str
    about: str
    prompt: str
    model_role: str = "primary"
    grants: tuple[str, ...] = ()


@dataclass(frozen=True)
class Opened:
    """A specialist ready to answer this turn."""

    settings: Settings
    messages: list[dict]
    runtime: Runtime


@dataclass(frozen=True)
class HandedOff:
    specialist: Specialist
    say: str
    opened: Opened


class Orchestra:
    """The specialists one turn may call, and the hand-off it made, if any."""

    def __init__(self, specialists: tuple[Specialist, ...], *,
                 open_agent: Callable[[Specialist, str, bool], Opened | None],
                 ask: Callable[[Specialist, Opened], Awaitable[str]], timeout: float, voice: bool,
                 announce: Callable[[str], Awaitable[None]] | None = None) -> None:
        self.specialists = {item.id: item for item in specialists}
        self.open_agent = open_agent
        self.ask = ask
        self.timeout = timeout
        self.voice = voice
        self.announce = announce
        self.handed_off: HandedOff | None = None
        # The turn's own budget, so a hand-off can tell whether something was already changed.
        self.budget: Budget | None = None

    def tools(self) -> tuple[Tool, Tool]:
        roster = " Specialists: " + " ".join(
            f"{item.id} ({item.name}): {item.about}" for item in self.specialists.values())
        return (
            Tool(CONSULT, "Ask a specialist agent for advice or facts and get its answer back, so you can "
                 "answer the person yourself. It can look things up but change nothing." + roster,
                 ConsultArguments, self.consult, "read", timeout=self.timeout),
            Tool(HAND_OFF, "Hand the person's request to a specialist agent, which then answers them "
                 "instead of you, with its own tools. Call it on its own." + roster,
                 HandOffArguments, self.hand_off, "read"),
        )

    def find(self, agent: str) -> Specialist | None:
        wanted = agent.casefold()
        return self.specialists.get(wanted) or next(
            (item for item in self.specialists.values() if item.name.casefold() == wanted), None)

    def unavailable(self, agent: str) -> ToolOutput:
        return ToolOutput({"available": False, "reason": f"{agent} cannot help with this request here.",
                           "specialists": list(self.specialists)})

    async def consult(self, arguments: ConsultArguments) -> ToolOutput:
        specialist = self.find(arguments.agent)
        opened = self.open_agent(specialist, arguments.question, True) if specialist else None
        if specialist is None or opened is None:
            return self.unavailable(arguments.agent)
        try:
            report = await self.ask(specialist, opened)
        except ModelError:
            return ToolOutput({"agent": specialist.name, "error": "The specialist could not answer."})
        return ToolOutput({"agent": specialist.name, "report": report[:MAX_REPORT]})

    async def hand_off(self, arguments: HandOffArguments) -> ToolOutput:
        if self.budget is not None and self.budget.writes:
            # The specialist's reply replaces this one, so a change made here would go unreported.
            return ToolOutput({"handed_off": False, "reason": "You already changed something in this turn. "
                               "Use agents.consult and answer the person yourself."})
        specialist = self.find(arguments.agent)
        opened = self.open_agent(specialist, arguments.request, False) if specialist else None
        if specialist is None or opened is None:
            return self.unavailable(arguments.agent)
        self.handed_off = HandedOff(specialist, " ".join(arguments.say.split()), opened)
        return ToolOutput({"handed_off": True, "agent": specialist.name})

    def label(self, taken: HandedOff) -> str:
        """What opens a written reply, so the thread shows who answered. A room heard it already."""
        return "" if self.voice else f"{taken.specialist.name}: "


def settle(calls: list[ToolCall]) -> list[ToolCall]:
    """A hand-off runs alone: made beside other calls, those go first and their results decide."""
    if len(calls) < 2:
        return calls
    others = [call for call in calls if call.function.name != HAND_OFF]
    return others or calls[:1]


async def load(state: Any, principal: Any) -> tuple[Specialist, ...]:
    """The enabled agents this caller may be passed to: the household's, and the person's own."""
    from .hive.bees import effective_grants

    engine = getattr(state, "db", None)
    if engine is None or principal is None:
        return ()
    person = None if getattr(principal, "shared", False) else getattr(principal, "person_key", None)
    try:
        async with engine.connect() as connection:
            rows = (await connection.execute(text("""
                SELECT b.id, b.name, b.tagline, b.description, b.skills, b.prompt, b.model_role,
                       b.tool_grants, p.grants AS pack_grants
                FROM bees b LEFT JOIN tool_packs p ON p.id = b.tool_pack
                WHERE b.enabled AND b.kind IN ('builtin', 'custom') AND NOT (b.id = ANY(:excluded))
                  AND (b.owner_person IS NULL OR b.owner_person = CAST(:person AS text))
                ORDER BY b.kind, b.id
                LIMIT :limit
            """), {"excluded": sorted(NOT_SPECIALISTS), "person": person,
                   "limit": MAX_SPECIALISTS})).mappings().all()
    except (SQLAlchemyError, AttributeError, TypeError):
        LOGGER.warning("The specialist agents could not be read", exc_info=True)
        return ()
    return tuple(Specialist(
        id=row["id"], name=row["name"], about=about(row), prompt=row["prompt"] or "",
        model_role=row["model_role"] or "primary",
        grants=tuple(effective_grants(row, {"grants": row["pack_grants"]})),
    ) for row in rows)


def about(row: Any) -> str:
    words = " ".join(str(row["description"] or row["tagline"] or "").split())[:200].rstrip(". ")
    skills = ", ".join(list(row["skills"] or [])[:6])
    return f"{words} [{skills}]." if skills else f"{words}."
