"""The household lists: what is on one, and adding, ticking off or removing an item.

C5 of the personal-assistant plan. Every list is a Home Assistant ``todo`` entity, and the
four tools here speak to the connection saved in the console through :mod:`biflok.lists`:
``lists.show`` reads one list, and ``lists.add``, ``lists.complete`` and ``lists.remove``
change it. Which list a request means is decided by :func:`biflok.lists.resolve` — the
list the speaker named, the ``default_list`` they saved in their preferences, and
otherwise the household shopping list — so the model may say what to put on a list without
having to name one. Every write goes through the same policy and ledger as every other
write, with the actor in the context as its target: a model may say what to add, never
whose list it is.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from time import monotonic
from typing import Annotated, Any

import httpx
from pydantic import StringConstraints, field_validator

from .. import lists
from ..settings_store import HomeAssistantSettings
from .registry import Tool, ToolArguments, ToolOutput
from .scheduling import LoadProfile

ListName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1,
                                            max_length=lists.MAX_LIST_NAME)]
Item = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=lists.MAX_ITEM)]
KEYWORDS = ("shopping list", "shopping", "list", "my list", "the list", "add to the list", "to-do",
            "to do", "todo", "tasks", "task", "buy", "groceries", "grocery", "checklist", "pick up",
            "supermarket", "to buy", "buy list", "household list")
OpenConnection = Callable[[], Awaitable[HomeAssistantSettings]]
# How long "also add pecans" and "take it back off" still mean the change just made.
RECENT_SECONDS = 120


@dataclass(frozen=True)
class ShoppingChange:
    """The last item put on the household shopping list, whoever asked and from whichever room."""

    item: str
    at: float


def recent_addition(state) -> ShoppingChange | None:
    change = getattr(state, "shopping_change", None)
    return change if change is not None and monotonic() - change.at <= RECENT_SECONDS else None


class ShowArguments(ToolArguments):
    """Which list to read or change: named as it is said, or left to the person's default."""

    list: ListName | None = None

    @field_validator("list")
    @classmethod
    def names_a_list(cls, value: str | None) -> str | None:
        if value is not None and value.casefold().startswith("todo.") and not lists.is_list_name(value):
            raise ValueError("Name a Home Assistant list as todo.<name>, with no spaces")
        return value


class ItemArguments(ShowArguments):
    item: Item


def list_tools(
    state, *, settings: LoadProfile | None = None, connection: OpenConnection | None = None,
    shopping_only: bool = False,
) -> list[Tool]:
    """Bind the household lists to the four tools the model may call.

    The connection is read on every call, so a token saved after the turn started is the
    one this call uses; a test hands the group its own HTTP by setting
    ``state.list_transport``, the way the accounts API takes ``state.account_transport``, so
    no Home Assistant anywhere is contacted. ``settings`` is the person's profile, read at
    most once per call, which is where the default list they saved lives.

    ``shopping_only`` is the set for a speaker Biflok cannot name: the shopping list is the
    whole household's, so anyone may read and change it (turn 624), and no other list is
    reachable at all.
    """

    def transport() -> httpx.AsyncBaseTransport | None:
        return getattr(state, "list_transport", None)

    async def open_connection() -> HomeAssistantSettings:
        if connection is not None:
            return await connection()
        return await lists.read_connection(state.db, getattr(state, "secret_box", None))

    async def preferences() -> dict[str, Any]:
        person = await settings() if settings is not None else None
        return dict(person.preferences or {}) if person is not None else {}

    def pinned() -> dict[str, str]:
        """The household lists an operator pinned, by the names Biflok gives them."""
        config = getattr(state, "settings", None)
        chosen = {lists.SHOPPING: getattr(config, "shopping_list", None),
                  lists.TASKS: getattr(config, "tasks_list", None)}
        return {alias: entity for alias, entity in chosen.items() if isinstance(entity, str) and entity}

    @asynccontextmanager
    async def opened(arguments: ShowArguments):
        """The list this request means, and a client for the saved connection."""
        entity = lists.resolve(arguments.list, await preferences())
        if shopping_only and entity != lists.SHOPPING:
            raise LookupError("Only the shopping list is open to everyone; other lists need to know who is asking.")
        shopping = entity == lists.SHOPPING
        async with lists.client_for(await open_connection(), transport=transport()) as client:
            entity, name = await lists.present(client, entity, pinned())
            yield entity, name, client, shopping or entity == pinned().get(lists.SHOPPING)

    def unavailable(error: LookupError) -> ToolOutput:
        # The model once heard a failed read as an empty list (turn 958).
        return ToolOutput({"outcome": "list_unavailable", "message": str(error),
                           "hint": "The list could not be reached. Say so; never say it is empty or that "
                                   "anything was added or removed."}, verified=False)

    async def show_items(arguments: ShowArguments) -> ToolOutput:
        try:
            async with opened(arguments) as (entity, name, client, _):
                items = await lists.show(client, entity)
        except LookupError as error:
            return unavailable(error)
        # A list keeps every item ever ticked off; what is still to buy comes first, so the
        # cap never hides it behind hundreds of completed ones (613 on the household list).
        items = sorted(items, key=lambda item: item.get("status") == "completed")
        still = sum(item.get("status") != "completed" for item in items)
        return ToolOutput({"list": entity, "name": name, "count": len(items), "open": still,
                           "items": items[:lists.MAX_ITEMS]})

    async def add_item(arguments: ItemArguments) -> ToolOutput:
        try:
            async with opened(arguments) as (entity, name, client, shopping):
                await lists.add(client, entity, arguments.item)
                state.shopping_change = ShoppingChange(arguments.item, monotonic()) if shopping else None
        except LookupError as error:
            return unavailable(error)
        return ToolOutput({
            "outcome": "added", "list": entity, "item": arguments.item,
            "echo": f"Added {arguments.item} to {name}.",
        }, verified=True)

    async def complete_item(arguments: ItemArguments) -> ToolOutput:
        try:
            async with opened(arguments) as (entity, name, client, _):
                await lists.complete(client, entity, arguments.item)
        except LookupError as error:
            return unavailable(error)
        return ToolOutput({
            "outcome": "completed", "list": entity, "item": arguments.item,
            "echo": f"Ticked {arguments.item} off {name}.",
        }, verified=True)

    async def remove_item(arguments: ItemArguments) -> ToolOutput:
        try:
            async with opened(arguments) as (entity, name, client, shopping):
                await lists.remove(client, entity, arguments.item)
                if shopping:
                    state.shopping_change = None
        except LookupError as error:
            return unavailable(error)
        return ToolOutput({
            "outcome": "removed", "list": entity, "item": arguments.item,
            "echo": f"Took {arguments.item} off {name}.",
        }, verified=True)

    roles = frozenset({"adult", "child", "anonymous"}) if shopping_only else frozenset({"adult", "child"})
    if shopping_only:
        # The shopping list is the household's, open to anyone in the room like a light.
        return [
            Tool("lists.show", "Read what is on the household shopping list.",
                 ShowArguments, show_items, "read", roles, target_source="context", keywords=KEYWORDS,
                 house_control=True),
            Tool("lists.add", "Put an item on the household shopping list.",
                 ItemArguments, add_item, "write", roles, target_source="context", keywords=KEYWORDS,
                 house_control=True),
            Tool("lists.complete", "Tick an item off the household shopping list once it is bought.",
                 ItemArguments, complete_item, "write", roles, target_source="context", keywords=KEYWORDS,
                 house_control=True),
            Tool("lists.remove", "Take an item off the household shopping list without ticking it off.",
                 ItemArguments, remove_item, "write", roles, target_source="context", keywords=KEYWORDS,
                 house_control=True),
        ]
    return [
        Tool("lists.show",
             "Read what is on a household list, such as the shopping list or the to-do list, "
             "with each item's name, whether it is done and when it is due. Name the list as "
             "shopping, tasks or its todo entity id, or leave it out for the person's own list.",
             ShowArguments, show_items, "read", roles, target_source="context", keywords=KEYWORDS),
        Tool("lists.add",
             "Put an item on a household list, for example what to buy on the shopping list. "
             "Name the list as shopping, tasks or its todo entity id, or leave it out for the "
             "person's own list.",
             ItemArguments, add_item, "write", roles, target_source="context", keywords=KEYWORDS),
        Tool("lists.complete",
             "Tick an item off a household list once it is done or bought. Name the list as "
             "shopping, tasks or its todo entity id, or leave it out for the person's own list.",
             ItemArguments, complete_item, "write", roles, target_source="context", keywords=KEYWORDS),
        Tool("lists.remove",
             "Take an item off a household list without ticking it off. Name the list as "
             "shopping, tasks or its todo entity id, or leave it out for the person's own list.",
             ItemArguments, remove_item, "write", roles, target_source="context", keywords=KEYWORDS),
    ]
