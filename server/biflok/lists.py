"""Read and change the household's Home Assistant lists, with plain HTTP.

C5 of the personal-assistant plan. A list is a Home Assistant ``todo`` entity: the shopping
list the household shares, and whatever else a person keeps beside it ("tasks", "to-do").
Home Assistant stays the store, so nothing is copied here. The items of one list are read
with ``todo/get_items`` and ``return_response`` over the REST API, and a change is one
``todo/add_item``, ``todo/update_item`` or ``todo/remove_item`` call, all of them against
the URL, TLS setting and sealed access token saved in the console section that
:mod:`biflok.settings_store` reads. The token travels in an ``Authorization`` header and
nowhere else: no message this module raises repeats it.

Which list a request means is decided in one place, :func:`resolve`. A list the speaker
named wins: its ``todo`` entity id, or one of the few names the household says for a list
("shopping", "indkøb", "tasks"). Without one, the list the person saved as their
``default_list`` preference is used, and a person who saved nothing gets the household
shopping list. A name nobody recognises is not an error: it falls through to the same
default, because a request to "add milk to the list" names no list at all.
"""

from __future__ import annotations

from typing import Any

import httpx
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncEngine

from .settings_store import (
    ENTITY_ID, REJECTED, REJECTED_MESSAGE, HomeAssistantSettings, SecretBox,
    SecretStorageUnavailable, read_home_assistant,
)

SHOPPING = "todo.shopping_list"
TASKS = "todo.tasks"
# The few names a speaker says for a list, and the entity each one means.
SPOKEN = {
    "shopping": SHOPPING,
    "shopping list": SHOPPING,
    "the shopping list": SHOPPING,
    "indkøb": SHOPPING,
    "indkøbslisten": SHOPPING,
    "indkob": SHOPPING,
    "to-do": TASKS,
    "to do": TASKS,
    "to-do list": TASKS,
    "to do list": TASKS,
    "todo": TASKS,
    "todo list": TASKS,
    "tasks": TASKS,
    "task": TASKS,
    "task list": TASKS,
}
MAX_ITEMS = 100
MAX_ITEM = 200
MAX_LIST_NAME = 120
# Home Assistant answers a page of items well inside this; the token never leaves the header.
TIMEOUT = httpx.Timeout(10, connect=5)
MISSING = "Save a Home Assistant URL and access token before using the household lists."
UNREACHABLE = "Home Assistant could not be reached."
SLOW = "Home Assistant did not answer in time."
GARBLED = "Home Assistant answered with something unreadable."


def as_entity(value: str) -> str | None:
    """The list a name spells as an entity id, as ``todo.<name>``, or None when it spells none."""
    candidate = value.strip().casefold()
    if not candidate.startswith("todo.") or ENTITY_ID.fullmatch(candidate) is None:
        return None
    return candidate


def entity_for(value: Any) -> str | None:
    """The list a spoken or typed name means, or None when it names no list this household keeps."""
    if not isinstance(value, str) or not value.strip():
        return None
    if found := as_entity(value):
        return found
    return SPOKEN.get(" ".join(value.split()).casefold())


def resolve(requested: Any = None, preferences: dict[str, Any] | None = None) -> str:
    """The list a request means: the one named, the person's default, or the shopping list."""
    for candidate in (requested, (preferences or {}).get("default_list")):
        if (found := entity_for(candidate)) is not None:
            return found
    return SHOPPING


# The words a household's own list is called by in Home Assistant, for the two lists Biflok
# names itself. A house keeps its shopping as "Grocery shopping" as often as "Shopping list".
HOUSEHOLD_NAMES = {
    SHOPPING: ("shopping", "grocery", "groceries", "indkøb", "indkøbsliste", "indkøbslisten"),
    TASKS: ("tasks", "to do", "to-do", "todo"),
}
NO_LIST = "Home Assistant has no {name} list that Biflok can find. Name the list, or pin one in the settings."


async def entity_state(client: httpx.AsyncClient, entity: str) -> dict | None:
    """The state Home Assistant keeps for one entity, or None when it has none."""
    try:
        reply = await client.get(f"/api/states/{entity}")
    except httpx.TimeoutException:
        raise LookupError(SLOW) from None
    except httpx.HTTPError:
        raise LookupError(UNREACHABLE) from None
    if reply.status_code == 404:
        return None
    if reply.status_code in REJECTED:
        raise LookupError(REJECTED_MESSAGE)
    if not reply.is_success:
        raise LookupError(f"Home Assistant refused the request (HTTP {reply.status_code}).")
    try:
        found = reply.json()
    except ValueError:
        raise LookupError(GARBLED) from None
    return found if isinstance(found, dict) else {}


def _words(value: str) -> str:
    return " " + " ".join(value.casefold().replace("_", " ").replace("-", " ").split()) + " "


async def present(client: httpx.AsyncClient, entity: str, pinned: dict[str, str] | None = None) -> tuple[str, str]:
    """The list Home Assistant really keeps for ``entity``, and what the household calls it.

    A list named by its id is used as it is. The shopping and to-do lists Biflok names
    itself are looked up when Home Assistant has no entity by that id: a pinned entity
    first, then the one usable list whose name says shopping or grocery (turns 910, 958).
    A write to an entity Home Assistant does not have answers 200 and changes nothing, so
    a list that cannot be found is refused here rather than reported as changed (turn 770).
    """
    wanted = (pinned or {}).get(entity) or entity
    found = await entity_state(client, wanted)
    if found is not None:
        if found.get("state") == "unavailable":
            raise LookupError(f"The {label(wanted)} list is unavailable in Home Assistant.")
        name = (found.get("attributes") or {}).get("friendly_name")
        return wanted, name if isinstance(name, str) and name.strip() else label(wanted)
    if wanted != entity or entity not in HOUSEHOLD_NAMES:
        raise LookupError(f"Home Assistant has no list called {wanted}.")
    try:
        reply = await client.get("/api/states")
        states = reply.json() if reply.is_success else None
    except httpx.TimeoutException:
        raise LookupError(SLOW) from None
    except (httpx.HTTPError, ValueError):
        raise LookupError(UNREACHABLE) from None
    if not isinstance(states, list):
        raise LookupError(GARBLED)
    words = HOUSEHOLD_NAMES[entity]
    matches = []
    for row in states:
        if not isinstance(row, dict) or not str(row.get("entity_id", "")).startswith("todo."):
            continue
        if row.get("state") in {"unavailable", "unknown"}:
            continue
        name = (row.get("attributes") or {}).get("friendly_name") or label(row["entity_id"])
        spoken = _words(str(name))
        if any(_words(word) in spoken for word in words):
            matches.append((row["entity_id"], str(name)))
    if len(matches) != 1:
        raise LookupError(NO_LIST.format(name=label(entity).removesuffix(" list")) if not matches else
                          f"Home Assistant has more than one {label(entity)}: "
                          + ", ".join(name for _, name in matches) + ". Name the one you mean.")
    return matches[0]


def is_list_name(value: Any) -> bool:
    """Whether a value can be saved as a default list: a todo entity id or a spoken name."""
    if not isinstance(value, str) or not 1 <= len(" ".join(value.split())) <= MAX_LIST_NAME:
        return False
    return entity_for(value) is not None


def label(entity: str) -> str:
    """What the household calls a list, read from its entity id."""
    return entity.removeprefix("todo.").replace("_", " ")


async def read_connection(engine: AsyncEngine, box: SecretBox | None) -> HomeAssistantSettings:
    """The saved Home Assistant connection, or a LookupError that says what is missing."""
    try:
        settings = await read_home_assistant(engine, box if box is not None else SecretBox(None))
    except SecretStorageUnavailable as error:
        raise LookupError(error.message) from None
    except ValidationError:
        raise LookupError(MISSING) from None
    if not settings.url or settings.token is None:
        raise LookupError(MISSING)
    return settings


def client_for(
    settings: HomeAssistantSettings, *, transport: httpx.AsyncBaseTransport | None = None,
) -> httpx.AsyncClient:
    """A client for the saved connection, with its token in a header and its TLS as it was saved."""
    token = settings.token.get_secret_value() if settings.token is not None else None
    return httpx.AsyncClient(
        base_url=str(settings.url), headers={"Authorization": f"Bearer {token}"} if token else {},
        verify=settings.verify_tls, trust_env=False, timeout=TIMEOUT, transport=transport,
    )


async def call(client: httpx.AsyncClient, service: str, payload: dict, *, response: bool = False) -> Any:
    """Ask one todo service to do something, and read the JSON it answers with.

    A service that answers with data is asked for it in the query string: Home Assistant
    refuses ``return_response`` in the body with HTTP 400 (turns 910, 958).
    """
    path = f"/api/services/todo/{service}" + ("?return_response" if response else "")
    try:
        reply = await client.post(path, json=payload)
    except httpx.TimeoutException:
        raise LookupError(SLOW) from None
    except httpx.HTTPError:
        raise LookupError(UNREACHABLE) from None
    if reply.status_code in REJECTED:
        raise LookupError(REJECTED_MESSAGE)
    if not reply.is_success:
        raise LookupError(f"Home Assistant refused the request (HTTP {reply.status_code}).")
    if not reply.content:
        return None
    try:
        return reply.json()
    except ValueError:
        raise LookupError(GARBLED) from None


def text_of(value: Any) -> str | None:
    """One field of an item as words, or None when Home Assistant left it empty."""
    return value if isinstance(value, str) and value.strip() else None


def item_of(row: dict) -> dict:
    """One item as the model should read it: its words, its state and when it is due."""
    return {
        "name": text_of(row.get("summary") or row.get("name")),
        "status": text_of(row.get("status")),
        "due": text_of(row.get("due")),
        "description": text_of(row.get("description")),
    }


def items_from(answer: Any, entity: str) -> list[dict]:
    """The items of one list, read from the service response Home Assistant sent back."""
    response = answer.get("service_response") if isinstance(answer, dict) else None
    if response is None and isinstance(answer, dict) and "items" in answer:
        response = answer
    if isinstance(response, dict) and "items" not in response:
        named = response.get(entity)
        response = named if isinstance(named, dict) else next(
            (value for value in response.values() if isinstance(value, dict) and "items" in value), None)
    if isinstance(response, list):
        response = next(
            (value for value in response if isinstance(value, dict) and "items" in value), None)
    rows = response.get("items") if isinstance(response, dict) else None
    if not isinstance(rows, list):
        raise LookupError(GARBLED)
    return [item_of(row) for row in rows if isinstance(row, dict)]


async def show(client: httpx.AsyncClient, entity: str) -> list[dict]:
    """What is on one list, as Home Assistant describes each item."""
    answer = await call(client, "get_items", {"entity_id": entity}, response=True)
    return items_from(answer, entity)


async def add(client: httpx.AsyncClient, entity: str, item: str) -> None:
    """Put one item on a list."""
    await call(client, "add_item", {"entity_id": entity, "item": item})


async def complete(client: httpx.AsyncClient, entity: str, item: str) -> None:
    """Tick one item off a list, as done or bought."""
    await call(client, "update_item", {"entity_id": entity, "item": item, "status": "completed"})


async def remove(client: httpx.AsyncClient, entity: str, item: str) -> None:
    """Take one item off a list without completing it."""
    await call(client, "remove_item", {"entity_id": entity, "item": item})
