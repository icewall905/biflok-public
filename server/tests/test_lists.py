"""The household lists against a fake Home Assistant: what is read, written and refused.

C5 of the personal-assistant plan. Every request here goes through an ``httpx.MockTransport``
that the group is handed as ``state.list_transport``, the way the accounts API takes its
``state.account_transport``, so no Home Assistant anywhere is contacted: the fake records
the path and the JSON body it was sent and answers with the service response a real
instance would. One test reads the connection from the disposable database instead, because
the token a turn uses is a real row sealed by the deployment's box.
"""

import json
import os
import unittest
from types import SimpleNamespace
from uuid import uuid4

from cryptography.fernet import Fernet
import httpx
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from biflok import lists, pipeline
from biflok.bridge import BridgeCache
from biflok.config import Backend, Settings
from biflok.conversation import Turn
from biflok.db import database_url
from biflok.identity import Principal
from biflok.routing.catalog import Catalog
from biflok.routing.engine import Router
from biflok.settings_store import HomeAssistantSettings, SecretBox, save_home_assistant
from biflok.tools.execution import Budget, Executor
from biflok.tools.ledger import MemoryLedger
from biflok.tools.lists import KEYWORDS, ItemArguments, ShowArguments, list_tools
from biflok.tools.policy import Actor, Approvals, Context
from biflok.tools.registry import Registry

DATABASE = os.getenv("POSTGRES_DB") == "biflok_tool_test"
TOKEN = "fixture-list-token"
HA = "https://ha.example"


def service(request: httpx.Request) -> str:
    return request.url.path.rsplit("/", 1)[-1]


class Fake:
    """A Home Assistant that records what it was asked and answers as told."""

    def __init__(self, answer=None, states=None) -> None:
        self.requests: list[httpx.Request] = []
        self.lookups: list[str] = []
        self.bodies: dict[str, dict] = {}
        self.answer = answer or (lambda request: httpx.Response(200, json=[]))
        # Every list a test names exists, unless the test says which lists Home Assistant has.
        self.states = states

    def state_of(self, request: httpx.Request) -> httpx.Response:
        self.lookups.append(request.url.path)
        if self.states is None:
            entity = request.url.path.rsplit("/", 1)[-1]
            return httpx.Response(200, json={"entity_id": entity, "state": "1", "attributes": {}})
        if request.url.path == "/api/states":
            return httpx.Response(200, json=self.states)
        entity = request.url.path.rsplit("/", 1)[-1]
        found = next((row for row in self.states if row["entity_id"] == entity), None)
        return httpx.Response(200, json=found) if found else httpx.Response(404, json={"message": "Entity not found."})

    def transport(self) -> httpx.MockTransport:
        def handle(request: httpx.Request) -> httpx.Response:
            if request.method == "GET":
                return self.state_of(request)
            self.requests.append(request)
            self.bodies[service(request)] = json.loads(request.content or b"{}")
            return self.answer(request)

        return httpx.MockTransport(handle)

    @property
    def services(self) -> list[str]:
        return [service(request) for request in self.requests]


def connection():
    """The saved connection a turn would read, without a database behind it."""

    async def loader() -> HomeAssistantSettings:
        return HomeAssistantSettings(url=HA, token=TOKEN)

    return loader


def refusing(message: str = lists.MISSING):
    async def loader() -> HomeAssistantSettings:
        raise LookupError(message)

    return loader


def loading(person):
    async def loader():
        return person

    return loader


def profile(**preferences):
    return loading(SimpleNamespace(preferences=preferences))


def adult(role: str = "adult") -> Context:
    return Context(uuid4(), Actor("resident", role), allow_writes=True)


class Harness:
    """The four list tools over one fake Home Assistant and one person's preferences."""

    def __init__(self, fake: Fake | None = None, *, preferences: dict | None = None,
                 connect=None) -> None:
        self.fake = fake if fake is not None else Fake()
        self.state = SimpleNamespace(db=None, secret_box=None, list_transport=self.fake.transport())
        self.registry = Registry(list_tools(
            self.state, settings=profile(**(preferences or {})),
            connection=connect if connect is not None else connection(),
        ))
        self.executor = Executor(self.registry, MemoryLedger(), Approvals(b"fixture-key"))

    async def invoke(self, tool: str, arguments: dict | None = None, *, context: Context | None = None):
        return await self.executor.invoke(tool, arguments or {}, context or adult(), Budget())


class ReadingTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_items_of_the_shopping_list_are_read_from_the_service_response(self):
        def answer(request):
            return httpx.Response(200, json={"service_response": {"todo.shopping_list": {"items": [
                {"summary": "Milk", "status": "needs_action", "due": "2026-12-10", "description": "Oat"},
                {"summary": "Bread", "status": "completed", "uid": "abc", "completed": "2026-12-09"},
            ]}}})

        fake = Fake(answer)
        decision = await Harness(fake).invoke("lists.show")
        self.assertEqual(decision.status, "read")
        self.assertEqual(decision.target, "resident")
        self.assertEqual(fake.services, ["get_items"])
        self.assertEqual(fake.bodies["get_items"], {"entity_id": "todo.shopping_list"})
        self.assertEqual(fake.requests[0].url.query, b"return_response")
        self.assertEqual(decision.data["list"], "todo.shopping_list")
        self.assertEqual(decision.data["count"], 2)
        self.assertEqual(decision.data["items"], [
            {"name": "Milk", "status": "needs_action", "due": "2026-12-10", "description": "Oat"},
            {"name": "Bread", "status": "completed", "due": None, "description": None},
        ])
        self.assertEqual(fake.requests[0].headers["authorization"], f"Bearer {TOKEN}")

    async def test_a_list_of_hundreds_is_capped_and_counted(self):
        def answer(request):
            return httpx.Response(200, json={"service_response": {"todo.shopping_list": {"items": [
                {"summary": f"Item {index}", "status": "needs_action"} for index in range(130)
            ]}}})

        decision = await Harness(Fake(answer)).invoke("lists.show")
        self.assertEqual((decision.data["count"], len(decision.data["items"])), (130, 100))

    async def test_a_service_response_that_is_not_keyed_by_entity_is_still_read(self):
        fake = Fake(lambda request: httpx.Response(200, json={
            "service_response": {"items": [{"summary": "Milk", "status": "needs_action"}]}}))
        decision = await Harness(fake).invoke("lists.show")
        self.assertEqual([item["name"] for item in decision.data["items"]], ["Milk"])

    async def test_an_answer_without_items_is_reported_rather_than_shown_as_empty(self):
        fake = Fake(lambda request: httpx.Response(200, json={"service_response": {}}))
        decision = await Harness(fake).invoke("lists.show")
        self.assertEqual(decision.data["outcome"], "list_unavailable")
        self.assertEqual(decision.data["message"], lists.GARBLED)


class WritingTests(unittest.IsolatedAsyncioTestCase):
    async def test_each_change_sends_its_own_service_and_payload(self):
        for tool, operation, payload, outcome in (
            ("lists.add", "add_item", {"entity_id": "todo.tasks", "item": "Sourdough"}, "added"),
            ("lists.complete", "update_item",
             {"entity_id": "todo.tasks", "item": "Sourdough", "status": "completed"}, "completed"),
            ("lists.remove", "remove_item", {"entity_id": "todo.tasks", "item": "Sourdough"}, "removed"),
        ):
            fake = Fake()
            decision = await Harness(fake).invoke(tool, {"list": "tasks", "item": "Sourdough"})
            self.assertEqual((decision.status, decision.verified), ("applied", True), tool)
            self.assertEqual(decision.data["outcome"], outcome, tool)
            self.assertEqual(fake.services, [operation], tool)
            self.assertEqual(fake.bodies[operation], payload, tool)
            self.assertIn("Sourdough", decision.data["echo"], tool)
            self.assertIn("tasks", decision.data["echo"], tool)

    async def test_the_saved_default_list_is_used_and_a_named_one_wins(self):
        fake = Fake()
        before = await Harness(fake, preferences={"default_list": "todo.tasks"}).invoke(
            "lists.add", {"item": "Sourdough"})
        self.assertEqual(before.data["list"], "todo.tasks")
        self.assertEqual(fake.bodies["add_item"], {"entity_id": "todo.tasks", "item": "Sourdough"})
        named = await Harness(fake, preferences={"default_list": "todo.tasks"}).invoke(
            "lists.add", {"list": "todo.weekend", "item": "Chalk"})
        self.assertEqual(named.data["list"], "todo.weekend")

    async def test_a_spoken_name_resolves_to_the_list_it_names(self):
        for name, entity in (("shopping", "todo.shopping_list"),
                             ("Shopping list", "todo.shopping_list"),
                             ("indkøb", "todo.shopping_list"),
                             ("indkob", "todo.shopping_list"),
                             ("to-do", "todo.tasks"),
                             ("todo", "todo.tasks"),
                             ("tasks", "todo.tasks"),
                             ("TODO.SHOPPING_LIST", "todo.shopping_list")):
            fake = Fake()
            decision = await Harness(fake).invoke("lists.remove", {"list": name, "item": "Chalk"})
            self.assertEqual(decision.data["list"], entity, name)
            self.assertEqual(fake.bodies["remove_item"]["entity_id"], entity, name)

    async def test_writes_stay_closed_without_an_explicit_allow(self):
        fake = Fake()
        denied = await Harness(fake).invoke(
            "lists.add", {"item": "Milk"},
            context=Context(uuid4(), Actor("resident", "adult"), allow_writes=False),
        )
        self.assertEqual((denied.status, denied.reason), ("denied", "writes_disabled"))
        self.assertEqual(fake.requests, [])

    async def test_a_child_may_add_to_the_household_list(self):
        fake = Fake()
        decision = await Harness(fake).invoke("lists.add", {"item": "Milk"}, context=adult("child"))
        self.assertEqual(decision.status, "applied")


class EveryoneTests(unittest.IsolatedAsyncioTestCase):
    """Turn 624: a voice nobody recognised asked for a plunger on the shopping list."""

    def harness(self, fake: Fake) -> tuple:
        state = SimpleNamespace(db=None, secret_box=None, list_transport=fake.transport())
        registry = Registry(list_tools(state, connection=connection(), shopping_only=True))
        return registry, Executor(registry, MemoryLedger(), Approvals(b"fixture-key"))

    async def test_an_unknown_voice_may_add_to_the_shopping_list(self):
        fake = Fake()
        _, executor = self.harness(fake)
        stranger = Context(uuid4(), Actor("household:assist_satellite.bathroom", "anonymous"), allow_writes=True)
        decision = await executor.invoke("lists.add", {"item": "Plunger"}, stranger, Budget())
        self.assertEqual(decision.status, "applied")
        self.assertEqual(fake.bodies["add_item"]["entity_id"], "todo.shopping_list")

    async def test_no_other_list_is_open_to_an_unknown_voice(self):
        fake = Fake()
        _, executor = self.harness(fake)
        stranger = Context(uuid4(), Actor("household:assist_satellite.bathroom", "anonymous"), allow_writes=True)
        decision = await executor.invoke("lists.add", {"item": "Plunger", "list": "tasks"}, stranger, Budget())
        self.assertEqual(decision.data["outcome"], "list_unavailable")
        self.assertNotIn("add_item", fake.bodies)


class RefusalTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_missing_connection_is_refused_in_words_and_nothing_is_sent(self):
        fake = Fake()
        harness = Harness(fake, connect=refusing())
        for tool, arguments in (("lists.show", {}), ("lists.add", {"item": "Milk"}),
                                ("lists.complete", {"item": "Milk"}),
                                ("lists.remove", {"item": "Milk"})):
            decision = await harness.invoke(tool, arguments)
            self.assertEqual(decision.data["outcome"], "list_unavailable", tool)
            self.assertEqual(decision.data["message"], lists.MISSING, tool)
            self.assertIsNot(decision.verified, True, tool)
        self.assertEqual(fake.requests, [])

    async def test_a_rejected_token_is_reported_without_the_token_in_it(self):
        fake = Fake(lambda request: httpx.Response(401))
        decision = await Harness(fake).invoke("lists.show")
        self.assertEqual(decision.data["message"], "Home Assistant rejected the token.")
        self.assertNotIn(TOKEN, json.dumps(decision.data))

    async def test_a_service_that_refuses_the_request_says_so(self):
        fake = Fake(lambda request: httpx.Response(400, json={"message": "Item not found"}))
        decision = await Harness(fake).invoke("lists.complete", {"item": "Sourdough"})
        self.assertEqual(decision.data["message"], "Home Assistant refused the request (HTTP 400).")
        self.assertIsNot(decision.verified, True)

    async def test_unusable_arguments_are_refused_before_anything_is_sent(self):
        fake = Fake()
        harness = Harness(fake)
        for tool, arguments in (
            ("lists.add", {"item": ""}),
            ("lists.add", {"item": "x" * 201}),
            ("lists.add", {"item": "   "}),
            ("lists.add", {"item": "Milk", "list": "todo.Shopping List"}),
            ("lists.add", {"item": "Milk", "list": "todo."}),
            ("lists.add", {"item": "Milk", "list": "x" * 121}),
            ("lists.add", {"item": "Milk", "list": "todo.shopping_list", "status": "completed"}),
            ("lists.complete", {"list": "shopping"}),
            ("lists.remove", {}),
        ):
            decision = await harness.invoke(tool, arguments)
            self.assertEqual((decision.status, decision.reason), ("denied", "invalid_arguments"),
                             (tool, arguments))
        self.assertEqual(fake.requests, [])

    async def test_a_list_saved_or_named_must_be_an_entity_or_a_word_for_one(self):
        for name in ("shopping", "indkøb", "tasks", "todo.weekend", "todo.Shopping"):
            self.assertTrue(lists.is_list_name(name), name)
        for name in ("", "the list", "hardware", "todo.", "shopping!", "x" * 121):
            self.assertFalse(lists.is_list_name(name), name)
        # An entity id is sent as Home Assistant spells it, whatever case it was typed in.
        self.assertEqual(lists.resolve("todo.Shopping", {}), "todo.shopping")


class GroupTests(unittest.IsolatedAsyncioTestCase):
    def test_the_group_carries_its_access_roles_and_words(self):
        carried = {tool.id: (tool.access, tool.target_source, tool.keywords)
                   for tool in Harness().registry.tools.values()}
        self.assertEqual(carried, {
            "lists.show": ("read", "context", KEYWORDS),
            "lists.add": ("write", "context", KEYWORDS),
            "lists.complete": ("write", "context", KEYWORDS),
            "lists.remove": ("write", "context", KEYWORDS),
        })
        self.assertTrue(all(tool.roles == frozenset({"adult", "child"})
                            for tool in Harness().registry.tools.values()))
        for word in ("shopping list", "add to the list", "to-do", "tasks", "buy"):
            self.assertIn(word, KEYWORDS)


class PipelineWiringTests(unittest.TestCase):
    """The group joins a registered speaker's tools and answers to the list words."""

    def state(self) -> SimpleNamespace:
        return SimpleNamespace(
            router=Router(Catalog()), db=None, bridge=BridgeCache(), configured_tools=[],
            settings=Settings(api_key="fixture",
                              primary=Backend(url="http://model.test/v1", model="fixture")),
        )

    def speaker(self, key: str = "resident"):
        turn = Turn(text="add milk to the shopping list", user_id="ha-user-1")
        turn._principal = Principal(key, "verified", "ha_user", kind="adult")
        return turn

    def test_a_registered_speaker_is_offered_the_list_tools(self):
        registry = pipeline.turn_registry(self.state(), self.speaker())
        self.assertTrue({"lists.show", "lists.add", "lists.complete", "lists.remove"}
                        <= registry.tools.keys())

    def test_a_speaker_without_scheduling_is_offered_the_shopping_list_only(self):
        # Turn 624: the shopping list is everyone's, so an unnamed voice still gets it.
        turn = self.speaker()
        turn.satellite_id = "assist_satellite.bathroom"
        turn._principal = Principal(None, "household", "satellite", shared=True)
        tools = pipeline.turn_registry(self.state(), turn).tools
        self.assertIn("lists.add", tools)
        self.assertEqual(tools["lists.add"].description, "Put an item on the household shopping list.")

    def test_the_shopping_list_alone_is_not_withheld_as_personal(self):
        turn = self.speaker()
        turn.text = "Add a plunger to the shopping list."
        turn.satellite_id = "assist_satellite.bathroom"
        turn._principal = Principal(None, "household", "satellite", shared=True)
        state = self.state()
        state.settings = SimpleNamespace(tools_enabled=True)
        self.assertIsNone(pipeline.withheld_personal_reply(state, turn))
        turn.text = "Add dentist to my calendar."
        self.assertIsNotNone(pipeline.withheld_personal_reply(state, turn))

    def test_nobody_outside_the_house_gets_the_shopping_list(self):
        turn = self.speaker()
        turn._principal = Principal(None, "unknown", "none")
        self.assertNotIn("lists.show", pipeline.turn_registry(self.state(), turn).tools)

    def test_the_list_words_keep_the_group_for_a_spoken_request(self):
        registry = pipeline.turn_registry(self.state(), self.speaker())
        for phrase in ("what is on the shopping list", "add milk to the list", "buy bread",
                       "what are my tasks", "read me the to-do list", "any todo items today"):
            kept = {tool.id for tool in pipeline.matching_tools(registry.tools.values(), phrase)}
            self.assertIn("lists.show", kept, phrase)
        kept = {tool.id for tool in pipeline.matching_tools(
            registry.tools.values(), "turn off the kitchen light")}
        self.assertNotIn("lists.show", kept)


@unittest.skipUnless(DATABASE, "requires the disposable test database")
class SavedConnectionTests(unittest.IsolatedAsyncioTestCase):
    """The token a list turn uses comes from the console section, sealed at rest."""

    async def asyncSetUp(self):
        self.author = f"lists-fixture-{uuid4()}"
        self.engine = create_async_engine(database_url())
        self.box = SecretBox(Fernet.generate_key().decode())
        self.addAsyncCleanup(self.engine.dispose)
        self.addAsyncCleanup(self.remove_section)
        await self.remove_section()

    async def remove_section(self):
        async with self.engine.begin() as connection:
            await connection.execute(text("DELETE FROM settings WHERE key = 'home_assistant'"))
            await connection.execute(text("DELETE FROM settings_revisions WHERE author = :author"),
                                     {"author": self.author})

    async def test_settings_that_are_not_saved_are_refused_with_the_words_to_say(self):
        with self.assertRaises(LookupError) as raised:
            await lists.read_connection(self.engine, self.box)
        self.assertEqual(str(raised.exception), lists.MISSING)
        await save_home_assistant(self.engine, self.author, url=HA, clear_token=True, box=self.box)
        with self.assertRaises(LookupError) as raised:
            await lists.read_connection(self.engine, self.box)
        self.assertEqual(str(raised.exception), lists.MISSING)

    async def test_a_token_no_box_can_open_is_not_guessed_at(self):
        await save_home_assistant(self.engine, self.author, url=HA, token=TOKEN, box=self.box)
        with self.assertRaises(LookupError) as raised:
            await lists.read_connection(self.engine, SecretBox(Fernet.generate_key().decode()))
        self.assertIn("BIFLOK_SECRET_KEY", str(raised.exception))
        with self.assertRaises(LookupError) as raised:
            await lists.read_connection(self.engine, None)
        self.assertIn("BIFLOK_SECRET_KEY", str(raised.exception))

    async def test_the_saved_token_reaches_the_list_request_and_no_other_place(self):
        await save_home_assistant(self.engine, self.author, url=HA, token=TOKEN, box=self.box)
        fake = Fake(lambda request: httpx.Response(200, json={
            "service_response": {"todo.shopping_list": {"items": [{"summary": "Milk",
                                                                   "status": "needs_action"}]}}}))
        state = SimpleNamespace(db=self.engine, secret_box=self.box, list_transport=fake.transport())
        registry = Registry(list_tools(state, settings=profile()))
        executor = Executor(registry, MemoryLedger(), Approvals(b"fixture-key"))
        decision = await executor.invoke("lists.show", {}, adult(), Budget())
        self.assertEqual(decision.data["items"], [
            {"name": "Milk", "status": "needs_action", "due": None, "description": None},
        ])
        (request,) = fake.requests
        self.assertEqual(str(request.url), f"{HA}/api/services/todo/get_items?return_response")
        self.assertEqual(request.headers["authorization"], f"Bearer {TOKEN}")
        self.assertNotIn(TOKEN, str(request.url))


class ArgumentTests(unittest.TestCase):
    def test_the_list_may_be_left_out_and_the_item_may_not(self):
        self.assertIsNone(ShowArguments().list)
        self.assertEqual(ItemArguments(item="Milk", list="shopping").list, "shopping")
        with self.assertRaises(ValidationError):
            ItemArguments()
        with self.assertRaises(ValidationError):
            ItemArguments(item="Milk", list="todo.Shopping List")


class HouseholdListTests(unittest.IsolatedAsyncioTestCase):
    STATES = [
        {"entity_id": "todo.grocery_shopping_2", "state": "1", "attributes": {"friendly_name": "Grocery shopping"}},
        {"entity_id": "todo.chores", "state": "0", "attributes": {"friendly_name": "Chores"}},
        {"entity_id": "todo.to_do", "state": "unavailable", "attributes": {"friendly_name": "To do"}},
    ]

    async def test_turns_910_958_the_shopping_list_is_the_one_home_assistant_keeps(self):
        fake = Fake(lambda request: httpx.Response(200, json={"service_response": {
            "todo.grocery_shopping_2": {"items": [{"summary": "Buldak sauce", "status": "needs_action"}]}}}),
            states=self.STATES)
        decision = await Harness(fake).invoke("lists.show", {"list": "shopping"})
        self.assertEqual(decision.status, "read")
        self.assertEqual(decision.data["list"], "todo.grocery_shopping_2")
        self.assertEqual(decision.data["name"], "Grocery shopping")
        self.assertEqual(decision.data["items"][0]["name"], "Buldak sauce")

    async def test_turn_770_a_write_to_a_list_home_assistant_lacks_is_refused(self):
        fake = Fake(states=self.STATES[1:])
        decision = await Harness(fake).invoke("lists.add", {"item": "Onion powder"})
        self.assertEqual(decision.data["outcome"], "list_unavailable")
        self.assertIn("no shopping list", decision.data["message"])
        self.assertEqual(fake.requests, [])
        self.assertNotEqual(decision.status, "applied")

    async def test_an_unavailable_list_is_not_reached_by_name(self):
        fake = Fake(states=self.STATES)
        decision = await Harness(fake).invoke("lists.show", {"list": "tasks"})
        self.assertEqual(decision.data["outcome"], "list_unavailable")
        self.assertEqual(fake.requests, [])

    async def test_a_pinned_list_wins(self):
        fake = Fake(lambda request: httpx.Response(200, json={"service_response": {
            "todo.chores": {"items": []}}}), states=self.STATES)
        harness = Harness(fake)
        harness.state.settings = SimpleNamespace(shopping_list="todo.chores", tasks_list=None)
        decision = await harness.invoke("lists.show")
        self.assertEqual(decision.data["list"], "todo.chores")
        self.assertEqual(fake.bodies["get_items"], {"entity_id": "todo.chores"})


class OpenFirstTests(unittest.IsolatedAsyncioTestCase):
    async def test_what_is_still_to_buy_is_never_cut_behind_completed_items(self):
        rows = [{"summary": f"Old {n}", "status": "completed"} for n in range(300)]
        rows.append({"summary": "Buldak sauce", "status": "needs_action"})
        fake = Fake(lambda request: httpx.Response(200, json={"service_response": {
            "todo.shopping_list": {"items": rows}}}))
        decision = await Harness(fake).invoke("lists.show")
        self.assertEqual(decision.data["items"][0]["name"], "Buldak sauce")
        self.assertEqual((decision.data["count"], decision.data["open"]), (301, 1))
