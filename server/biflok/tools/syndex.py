"""Read the speaker's homelab hub: what is broken, what is waiting, what changed.

The tools here are read-only and adult-only. They speak to the Syndex hub a person
connected under their accounts (kind ``syndex``: the hub's ``/mcp`` URL and an API key),
through the same MCP client the operator's tool sources use, and call a fixed set of the
hub's read tools. Nothing here resolves, acknowledges or dispatches anything: those are
the hub's write tools and are never called.

A read is aimed at the person's own account, which the server resolves from the actor, so
the model can say what to look at but never whose hub to look in.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
import json
from typing import Annotated, Literal

from mcp.types import TextContent
from pydantic import Field, StringConstraints
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from ..settings_store import SecretBox, SecretStorageUnavailable
from .providers.mcp_client import McpServer, session
from .registry import Tool, ToolArguments, ToolOutput

KEYWORDS = (
    "syndex", "homelab", "home lab", "the lab", "my lab", "server", "servers", "my services",
    "services running", "service down", "services down", "container", "containers", "uptime",
    "incident", "incidents", "outage", "outages", "cve", "cves", "patch", "patches", "proxmox",
    "docker", "kuma", "wazuh", "cmdb", "infrastructure", "infra",
)
# A homelab is an adult's own infrastructure, so a child is never offered it.
ADULTS = frozenset({"adult"})
MISSING = "I couldn't reach a Syndex hub for you: none is connected yet; add one under Accounts."
UNREADABLE = "I couldn't read your saved Syndex account right now."
FAILED = "I couldn't reach your Syndex hub just now."
TIMEOUT = 15.0
# The hub's own read tools, and nothing else: a model can only reach these names.
READ_TOOLS = frozenset({"lab_brief", "brief_section", "infra_health", "cmdb_search", "incident_get", "changes"})
# What a brief keeps of each open item: enough to say what and where, not the evidence.
ITEM_FIELDS = ("what", "host", "service", "why", "severity", "tickets", "agent")
ITEMS_SHOWN = 5
SECTIONS = ("act_now", "needs_hugo", "agent_problems", "likely_resolved", "in_progress",
            "patchable", "waiting_on_vendor", "scheduled")
# The brief's section names that brief_section spells differently.
SECTION_NAMES = {"agent_problems": "agent_problem", "needs_hugo": "needs_henrik"}
# The hub renamed this section; its older name is still read, and stays the name used here.
BRIEF_NAMES = {"needs_hugo": "needs_henrik"}
Words = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
OpenHub = Callable[[], Awaitable[McpServer | None]]


class NoHub(LookupError):
    """The person has no usable Syndex account."""


async def hub_for_person(engine: AsyncEngine, box: SecretBox | None, person_key: str) -> McpServer:
    """The person's own hub, as an MCP server that may call only the read tools here."""
    async with engine.connect() as connection:
        row = (await connection.execute(text("""
            SELECT config, secret FROM person_accounts
            WHERE person_key = :person_key AND kind = 'syndex' AND enabled
            ORDER BY verified_at DESC NULLS LAST, id LIMIT 1
        """), {"person_key": person_key})).mappings().first()
    url = str(((row["config"] or {}) if row is not None else {}).get("url") or "").strip()
    if row is None or not url or not row["secret"]:
        raise NoHub(MISSING)
    if box is None:
        raise LookupError(UNREADABLE)
    try:
        secret = box.decrypt(row["secret"])
    except SecretStorageUnavailable:
        raise LookupError(UNREADABLE) from None
    if not secret:
        raise NoHub(MISSING)
    try:
        return McpServer(transport="streamable-http", url=url, headers={"Authorization": f"Bearer {secret}"},
                         read_tools=READ_TOOLS, timeout=TIMEOUT)
    except ValueError:
        raise LookupError("The saved Syndex URL is not one Biflok can call; it must be https.") from None


def syndex_for(engine: AsyncEngine, box: SecretBox | None, person_key: str) -> OpenHub:
    """Bind one person's hub, read fresh on every call; ``None`` when they have none."""

    async def open_hub() -> McpServer | None:
        try:
            return await hub_for_person(engine, box, person_key)
        except NoHub:
            return None

    return open_hub


def parsed(texts: list[str]) -> dict:
    """The hub answers with one JSON text; anything else is passed on as words."""
    if len(texts) == 1:
        try:
            value = json.loads(texts[0])
        except ValueError:
            return {"text": texts[0]}
        return value if isinstance(value, dict) else {"result": value}
    return {"text": texts}


def compact_brief(brief: dict) -> dict:
    """Counts for every section and the first few open items, without the legend or agent stats."""
    sections: dict[str, dict] = {}
    for name in SECTIONS:
        section = brief.get(BRIEF_NAMES.get(name, name), brief.get(name))
        if not isinstance(section, dict):
            continue
        items = [item for item in section.get("items") or [] if isinstance(item, dict)]
        kept = {"count": section.get("count", len(items))}
        if items:
            kept["items"] = [{key: item[key] for key in ITEM_FIELDS if item.get(key) not in (None, "", [])}
                             for item in items[:ITEMS_SHOWN]]
        sections[name] = kept
    return {"generated_at": brief.get("generated_at"), "sections": sections,
            "note": "act_now is broken now; needs_hugo waits on the owner; the rest is tracked."}


class NoArguments(ToolArguments):
    """No arguments: call it with an empty object {}."""


class SectionArguments(ToolArguments):
    section: Literal["act_now", "needs_hugo", "agent_problems", "likely_resolved", "in_progress",
                     "patchable", "waiting_on_vendor", "scheduled"] = Field(
        description="Which part of the brief to read in full")


class HealthArguments(ToolArguments):
    kind: Literal["summary", "units", "guests", "storage", "checks", "patches", "certs"] = Field(
        default="summary", description="summary first; the others list one kind of problem")
    host: Words | None = Field(default=None, description="Only this host, by IP or name")


class FindArguments(ToolArguments):
    q: Words = Field(description="A host, service, container or IP to look up in the CMDB")


class IncidentArguments(ToolArguments):
    ticket: Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^INC-[WKHOD]-\d{1,9}$")] = Field(
        description="A ticket such as INC-W-133 or INC-K-12")


class ChangesArguments(ToolArguments):
    hours: Annotated[int, Field(ge=1, le=168, description="How far back to look")] = 24


def syndex_tools(hub: OpenHub | None = None) -> list[Tool]:
    """Bind one person's hub to the read tools."""

    async def call(name: str, arguments: dict) -> dict:
        server = await hub() if hub is not None else None
        if server is None:
            raise NoHub(MISSING)
        try:
            async with asyncio.timeout(TIMEOUT), session(server) as connection:
                result = await connection.call_tool(name, arguments)
        except Exception:
            # Transport errors can carry the key or the hub's response body.
            raise LookupError(FAILED) from None
        texts = [item.text for item in result.content if isinstance(item, TextContent)]
        if result.isError:
            raise LookupError(texts[0][:300] if texts else FAILED)
        if result.structuredContent is not None:
            return dict(result.structuredContent)
        return parsed(texts)

    def reading(name: str, shape: Callable[[ToolArguments], dict] = lambda _: {},
                after: Callable[[dict], dict] = lambda data: data):
        async def handler(arguments: ToolArguments) -> ToolOutput:
            try:
                data = await call(name, shape(arguments))
            except LookupError as error:
                return ToolOutput({"outcome": "syndex_unavailable", "message": str(error)}, verified=False)
            return ToolOutput(after(data))
        return handler

    def without_none(arguments: ToolArguments) -> dict:
        return arguments.model_dump(exclude_none=True)

    def section_of(arguments: ToolArguments) -> dict:
        # The brief names it agent_problems; the hub's brief_section wants agent_problem.
        section = arguments.model_dump()["section"]
        return {"section": SECTION_NAMES.get(section, section)}

    return [
        Tool("syndex.brief",
             "Read the speaker's homelab hub (Syndex) for how the lab is doing right now: a count "
             "for each open-items section (act_now = broken now, needs_hugo = waits on the owner, "
             "agent_problems, likely_resolved, in_progress, patchable, waiting_on_vendor, scheduled) "
             "and the first few items of each. Start here for \"is everything running\". "
             "Takes no arguments: call it with {}.",
             NoArguments, reading("lab_brief", after=compact_brief), "read", ADULTS, keywords=KEYWORDS),
        Tool("syndex.section",
             "Read one section of the homelab brief in full, with each item's evidence.",
             SectionArguments, reading("brief_section", section_of), "read", ADULTS, keywords=KEYWORDS),
        Tool("syndex.health",
             "Read the homelab's infrastructure health: a summary, or the failed units, guests, "
             "storage, health checks, pending patches or certificates, optionally for one host.",
             HealthArguments, reading("infra_health", without_none), "read", ADULTS, keywords=KEYWORDS),
        Tool("syndex.find",
             "Look up a host, service, container or IP in the homelab's CMDB.",
             FindArguments, reading("cmdb_search", without_none), "read", ADULTS, keywords=KEYWORDS),
        Tool("syndex.incident",
             "Read one homelab incident by its ticket (INC-W-, INC-K-, INC-H-, INC-O- or INC-D-).",
             IncidentArguments, reading("incident_get", without_none), "read", ADULTS, keywords=KEYWORDS),
        Tool("syndex.changes",
             "What happened in the homelab recently: reboots, outages, repair plans and health flips.",
             ChangesArguments, reading("changes", without_none), "read", ADULTS, keywords=KEYWORDS),
    ]
