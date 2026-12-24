"""A blocked lock stays shut whatever name reaches it, and the household can still ask about it."""

import asyncio
import json

import httpx
import pytest

from biflok.home_control import Command, apply_control
from biflok.settings_store import HomeControlSettings

LOCK = "lock.lock_pro"
ROWS = [
    {"entity_id": LOCK, "state": "locked", "attributes": {"friendly_name": "Lock Pro"}},
    {"entity_id": "lock.front_door", "state": "locked", "attributes": {"friendly_name": "Front door", "entity_id": [LOCK]}},
    {"entity_id": "lock.outside", "state": "locked", "attributes": {"friendly_name": "Outside", "entity_id": ["lock.front_door"]}},
    {"entity_id": "lock.shed", "state": "locked", "attributes": {"friendly_name": "Shed", "entity_id": ["lock.shed_1"]}},
]


async def ask(action: str, target: str) -> tuple[str, list]:
    written = []

    def answer(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            written.append((request.url.path, json.loads(request.content)["entity_id"]))
            return httpx.Response(200, json=[])
        if request.url.path == "/api/states":
            return httpx.Response(200, json=ROWS)
        entity = request.url.path.rsplit("/", 1)[1]
        return httpx.Response(200, json={"entity_id": entity, "state": f"{action}ed", "attributes": {}})

    policy = HomeControlSettings(enabled=True, mode="blocklist", blocklist=[LOCK])
    async with httpx.AsyncClient(base_url="http://ha", transport=httpx.MockTransport(answer)) as client:
        return str(await apply_control(client, Command(action, target), policy)), written


@pytest.mark.parametrize("action", ["lock", "unlock"])
@pytest.mark.parametrize("target", [LOCK, "Lock Pro", "lock.front_door", "front door", "the front door", "outside"])
def test_no_name_or_group_reaches_a_blocked_lock(action, target):
    reply, written = asyncio.run(ask(action, target))
    assert written == [] and "don't allow control" in reply


def test_a_group_without_a_blocked_member_still_works():
    _, written = asyncio.run(ask("unlock", "shed"))
    assert written == [("/api/services/lock/unlock", "lock.shed")]
