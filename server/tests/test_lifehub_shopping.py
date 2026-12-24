"""Life Hub's shopping chat: the list tool against a fake Life Hub, and one Hale turn."""
from __future__ import annotations

import json
import unittest
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import httpx

from biflok.health import chat, notes, prompt
from biflok.tools import lifehub_shopping as shop
from test_health_chat import Model, NoteStub, run_turn, text_reply, tool_reply

NOW = datetime(2026, 12, 23, 14, 0, tzinfo=UTC)


class LifeHub:
    """The parts of ~/git/life/healthhub server/index.js the tools use, with its quirks."""

    def __init__(self, *items: tuple[str, bool]):
        self.items = {i: {"id": i, "name": name, "category": "General", "checked": checked,
                          "source": "manual", "deleted_at": None}
                      for i, (name, checked) in enumerate(items, 1)}
        self.calls: list[tuple[str, str]] = []
        self.fail = False

    def __call__(self, request: httpx.Request) -> httpx.Response:
        method, path = request.method, request.url.path
        self.calls.append((method, path))
        if self.fail:
            return httpx.Response(500, json={"error": "x"})
        body = json.loads(request.content) if request.content else {}
        if (method, path) == ("GET", "/api/shopping"):
            return httpx.Response(200, json=list(self.items.values()))
        if (method, path) == ("POST", "/api/shopping/batch"):
            known = {r["name"].lower() for r in self.items.values() if not r["deleted_at"]}
            for item in body["items"]:
                if item["name"].lower() not in known:  # a ticked name is skipped too
                    i = max(self.items, default=0) + 1
                    self.items[i] = {"id": i, "name": item["name"][0].upper() + item["name"][1:],
                                     "category": item["category"], "checked": False,
                                     "source": body["source"], "deleted_at": None}
            return httpx.Response(200, json={"success": True})
        if (method, path) == ("PUT", "/api/shopping/batch-status"):
            for update in body["updates"]:
                self.items[update["id"]]["checked"] = update["checked"]
            return httpx.Response(200, json={"success": True})
        if (method, path) == ("POST", "/api/shopping/delete-batch"):
            for i in body["ids"]:  # ticked and hidden, not gone
                self.items[i] |= {"checked": True, "deleted_at": "2026-12-23T14:00:00.000Z"}
            return httpx.Response(200, json={"success": True})
        return httpx.Response(404, json={})

    def open(self) -> list[str]:
        return [r["name"] for r in self.items.values() if not r["checked"]]


class ToolTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.pending: dict = {}

    async def run_tool(self, hub: LifeHub, now: datetime = NOW, tool=None, **values):
        tool = tool or shop.shopping_tool("mila", "http://hub.test/", self.pending, now=now,
                                          transport=httpx.MockTransport(hub))
        return await tool.handler(tool.arguments.model_validate(values))

    async def test_list_hides_deleted_items(self):
        hub = LifeHub(("Mælk", False), ("Kaffe", True), ("Smør", True))
        hub.items[3]["deleted_at"] = "2026-12-23T13:59:00.000Z"
        data = (await self.run_tool(hub)).data
        self.assertEqual(data, {"open": [{"id": 1, "name": "Mælk"}], "open_total": 1,
                                "ticked": [{"id": 2, "name": "Kaffe"}], "ticked_total": 1})

    async def test_ticked_items_give_way_when_the_list_is_long(self):
        hub = LifeHub(*((f"Vare med et langt navn {i}", i >= 45) for i in range(120)))
        data = (await self.run_tool(hub)).data
        self.assertEqual((data["open_total"], len(data["open"]), data["ticked_total"]), (45, 45, 75))
        self.assertLess(len(data["ticked"]), shop.SHOWN_TICKED)
        self.assertLessEqual(len(json.dumps(data, ensure_ascii=False)), shop.FITS)

    async def test_add_puts_a_ticked_item_back_and_skips_an_open_one(self):
        hub = LifeHub(("Mælk", False), ("Kaffe", True))
        out = await self.run_tool(hub, action="add", items=[
            {"name": "mælk"}, {"name": "kaffe"}, {"name": "laks", "category": "Fisk"}])
        self.assertTrue(out.verified)
        self.assertEqual((out.data["already_on_list"], out.data["open_total"]), (["mælk"], 3))
        self.assertEqual([i["name"] for i in out.data["added"]], ["Kaffe", "Laks"])
        self.assertEqual(hub.open(), ["Mælk", "Kaffe", "Laks"])

    async def test_removes_and_unticks_what_a_person_added(self):
        hub = LifeHub(("Mælk", False), ("Kaffe", True))
        self.assertTrue((await self.run_tool(hub, action="remove", ids=[1])).verified)
        self.assertTrue((await self.run_tool(hub, action="uncheck", ids=[2])).verified)
        self.assertEqual(hub.open(), ["Kaffe"])
        partly = await self.run_tool(hub, action="check", ids=[2, 99])
        self.assertEqual((partly.data["outcome"], partly.data["unknown_ids"]), ("partial", [99]))
        gone = await self.run_tool(hub, action="remove", ids=[1])
        self.assertEqual(gone.data["error"], "not_found")

    async def test_clearing_the_list_needs_a_yes_in_a_later_turn(self):
        hub = LifeHub(("Mælk", False), ("Kaffe", True))
        tool = shop.shopping_tool("mila", "http://hub.test", self.pending, now=NOW,
                                  transport=httpx.MockTransport(hub))
        for _ in range(2):  # the same turn cannot say yes to itself
            out = await self.run_tool(hub, tool=tool, action="clear", scope="all")
            self.assertEqual(out.data["error"], "needs_confirmation")
        self.assertEqual(hub.open(), ["Mælk"])
        late = await self.run_tool(hub, NOW + timedelta(minutes=11), action="clear", scope="all")
        self.assertEqual(late.data["error"], "needs_confirmation")
        done = await self.run_tool(hub, NOW + timedelta(minutes=12), action="clear", scope="all")
        self.assertEqual((done.data["outcome"], done.data["changed"], hub.open()), ("cleared", 2, []))

    async def test_a_yes_covers_only_the_change_that_was_asked_about(self):
        hub = LifeHub(*((f"Vare {i}", False) for i in range(24)))
        first, other = list(range(1, 12)), list(range(12, 24))
        self.assertEqual((await self.run_tool(hub, action="remove", ids=first)).data["error"],
                         "needs_confirmation")
        self.assertEqual((await self.run_tool(hub, action="remove", ids=other)).data["error"],
                         "needs_confirmation")
        self.assertEqual(len(hub.open()), 24)
        self.assertTrue((await self.run_tool(hub, action="remove", ids=other)).verified)
        self.assertEqual(len(hub.open()), 12)

    async def test_clearing_ticked_items_needs_no_question(self):
        hub = LifeHub(("Mælk", False), ("Kaffe", True))
        out = await self.run_tool(hub, action="clear", scope="checked")
        self.assertEqual((out.data["outcome"], out.data["names"], out.data["open_total"]),
                         ("cleared", ["Kaffe"], 1))
        self.assertEqual(hub.open(), ["Mælk"])

    async def test_a_life_hub_failure_is_said(self):
        hub = LifeHub(("Mælk", False))
        hub.fail = True
        for values in ({}, {"action": "remove", "ids": [1]}):
            out = await self.run_tool(hub, **values)
            self.assertEqual((out.data["error"], out.verified), ("unavailable", False))


class TurnTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_page_tools_replace_hales_own_for_that_turn(self):
        hub = LifeHub(("Mælk", False))
        tool = shop.shopping_tool("alice", "http://hub.test", {}, now=NOW, transport=httpx.MockTransport(hub))
        model = Model([tool_reply("health.shopping", {"action": "remove", "ids": [1]}),
                       text_reply("Removed Mælk.")])
        with patch.object(notes, "take_note", NoteStub()):
            result, fake, _ = await run_turn(model, text="remove the milk", page=chat.ChatPage(
                "On the list.", tools=(tool,), only=frozenset({"health.food_search"}), sections=("profile",)))
        self.assertEqual(result.text, "Removed Mælk.")
        self.assertEqual(hub.open(), [])
        self.assertTrue(any("health.shopping" in line for line in result.writes))
        self.assertFalse([c for c in fake.calls if c["path"].startswith("/shopping")])
        offered = json.dumps(model.requests[0].get("tools"))
        self.assertNotIn("weight_log", offered)
        self.assertIn("food_search", offered)
        system, user = (message["content"] for message in model.requests[0]["messages"][:2])
        self.assertNotIn(prompt.HEALTH_RULES_TRAINING[:80], system)
        self.assertIn(prompt.HEALTH_CORE_PROMPT[:80], system)
        self.assertIn("## PROFILE", user)
        self.assertNotIn("## WEIGHT", user)
