from contextlib import asynccontextmanager
from types import SimpleNamespace
from uuid import UUID
import unittest
from unittest.mock import AsyncMock, patch

import httpx

from biflok import conversation, home_control, model_settings, pipeline
from biflok.bridge import BridgeCache, EntityState
from biflok.config import Backend, Settings
from biflok.conversation import HistoryMessage, Turn, TurnTrace
from biflok.identity import Principal
from biflok.settings_store import HomeAssistantSettings
from biflok.tools.execution import Budget, Decision
from biflok.tools.ledger import MemoryLedger
from biflok.tools.policy import Actor, Context
from biflok.tools.registry import Tool, ToolOutput
from test_home_control import Fixture
from test_tool_keywords import KeywordTests


def selected(store, turn: int, matched=(), key="conversation"):
    return store.select(key, turn, matched, ["light_control", "weather"])


def test_a_keyword_lease_covers_the_next_five_turns_then_expires():
    store = pipeline.ToolDecay()
    assert selected(store, 1, ["light_control"]) == ["light_control"]
    for turn in range(2, 7):
        assert selected(store, turn) == ["light_control"], turn
    assert selected(store, 7) == []


def test_using_a_carried_tool_refreshes_its_lease():
    store = pipeline.ToolDecay()
    store.select("conversation", 1, ["light_control"], ["light_control"])
    assert selected(store, 2) == ["light_control"]
    store.used("conversation", 2, ["light_control"])
    for turn in range(3, 8):
        assert selected(store, turn) == ["light_control"], turn
    assert selected(store, 8) == []


def test_a_new_keyword_match_refreshes_the_lease():
    store = pipeline.ToolDecay()
    store.select("conversation", 1, ["light_control"], ["light_control"])
    assert selected(store, 2) == ["light_control"]
    assert selected(store, 3, ["light_control"]) == ["light_control"]
    for turn in range(4, 9):
        assert selected(store, turn) == ["light_control"], turn
    assert selected(store, 9) == []


def test_leases_are_scoped_and_repeated_selection_is_idempotent():
    store = pipeline.ToolDecay()
    store.select("one", 1, ["light_control"], ["light_control"])
    assert selected(store, 1, key="two") == []
    assert selected(store, 1, key="one") == ["light_control"]
    assert store.items["one"].turn == 1
    assert selected(store, 2, key="one") == ["light_control"]


def test_unscoped_turns_do_not_share_a_lease_and_conversation_ids_isolate_chats():
    first = Turn(text="Turn on the office light")
    first._principal = Principal("hugo", "verified", "console_user", kind="adult")
    second = Turn(text="Please reverse that")
    second._principal = first._principal
    assert pipeline.tool_decay_key(first) is None
    assert pipeline.tool_decay_key(second) is None
    first = first.model_copy(update={"conversation_id": "chat-a"})
    second = second.model_copy(update={"conversation_id": "chat-b"})
    assert pipeline.tool_decay_key(first) != pipeline.tool_decay_key(second)
    shared = Turn(text="Turn on the office light", satellite_id="assist.office")
    shared._principal = Principal(None, "household", "satellite", shared=True)
    assert pipeline.tool_decay_key(shared) is not None
    assert pipeline.tool_decay_key(shared.model_copy(update={"satellite_id": None})) is None
    personal = shared.model_copy()
    personal._principal = Principal("anonymous", "household", "satellite", shared=True)
    assert pipeline.tool_decay_key(personal) != pipeline.tool_decay_key(shared)


def test_age_tool_decay_marks_each_turn_once_and_expires_direct_turns():
    state = SimpleNamespace(settings=Settings(
        api_key="fixture", primary=Backend(url="http://model.test/v1", model="fixture"),
        tool_selection="decay",
    ))
    store = pipeline.tool_decay_store(state)
    first = Turn(text="Turn on the office light", conversation_id="chat", turn_id=UUID(int=1))
    first._principal = Principal("hugo", "verified", "console_user", kind="adult")
    key = pipeline.tool_decay_key(first)
    store.select(key, first.turn_id, ["light_control"], ["light_control"])
    for number in range(2, 8):
        turn = first.model_copy(update={"turn_id": UUID(int=number)})
        pipeline.age_tool_decay(state, turn)
        pipeline.age_tool_decay(state, turn)
        assert store.items[key].turn == number
        if number <= 6:
            assert "light_control" in store.items[key].tools
    assert "light_control" not in store.items[key].tools


def test_decay_is_accepted_by_deployment_and_saved_settings():
    settings = Settings(
        api_key="fixture", primary=Backend(url="http://model.test/v1", model="fixture"),
        tool_selection="decay",
    )
    assert settings.tool_selection == "decay"
    update = model_settings.ModelUpdate.model_validate({"tool_selection": "decay"})
    assert update.tool_selection == "decay"


class DecayModeTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_light_tool_survives_keyword_free_followups_then_disappears(self):
        async with httpx.AsyncClient() as client:
            state = KeywordTests.state(client)
            state.settings = state.settings.model_copy(update={"tool_selection": "decay"})

            def offered(text: str, number: int) -> set[str]:
                turn = Turn(
                    text=text, user_id="allowed", bridge_id="fixture", conversation_id="chat", turn_id=UUID(int=number),
                )
                turn._principal = Principal("fixture", "verified", "ha_user", kind="adult")
                runtime = pipeline.runtime_for(state, turn, request_text=text, trace=TurnTrace())
                return set(runtime.registry.tools)

            self.assertIn("light_control", offered("Turn on the office light", 1))
            for number in range(2, 7):
                self.assertIn("light_control", offered("Please reverse that", number), number)
            self.assertNotIn("light_control", offered("Please reverse that", 7))

    async def test_a_direct_executor_call_refreshes_the_lease(self):
        async with httpx.AsyncClient() as client:
            state = KeywordTests.state(client)
            state.settings = state.settings.model_copy(update={"tool_selection": "decay"})

            def runtime(text: str, number: int):
                turn = Turn(
                    text=text, user_id="allowed", bridge_id="fixture", conversation_id="chat", turn_id=UUID(int=number),
                )
                turn._principal = Principal("fixture", "verified", "ha_user", kind="adult")
                return pipeline.runtime_for(state, turn, MemoryLedger(), request_text=text, trace=TurnTrace())

            runtime("Turn on the office light", 1)
            second = runtime("Please reverse that", 2)
            self.assertIn("light_control", second.registry.tools)

            async def handler(arguments):
                return ToolOutput(data={"state": "on"}, verified=True)

            second.executor.registry.tools["light_control"] = Tool(
                "light_control", "fixture", home_control.LightControlArguments, handler, "write",
                target_field="entity_id",
            )
            decision = await second.executor.invoke(
                "light_control", {"entity_id": "light.office", "action": "on"},
                Context(turn_id=UUID(int=2), actor=Actor("fixture", "adult"), allow_writes=True,
                        allowed_targets=frozenset({"light.office"})), Budget(),
            )
            self.assertEqual(decision.status, "applied")
            for number in range(3, 8):
                self.assertIn("light_control", runtime("Please reverse that", number).registry.tools, number)
            self.assertNotIn("light_control", runtime("Please reverse that", 8).registry.tools)

    async def test_a_same_turn_worker_inherits_the_lease_without_aging_it(self):
        async with httpx.AsyncClient() as client:
            state = KeywordTests.state(client)
            state.settings = state.settings.model_copy(update={"tool_selection": "decay"})

            def turn(text: str, number: int):
                value = Turn(
                    text=text, user_id="allowed", bridge_id="fixture", conversation_id="chat",
                    turn_id=UUID(int=number),
                )
                value._principal = Principal("fixture", "verified", "ha_user", kind="adult")
                return value

            first = turn("Turn on the office light", 1)
            pipeline.runtime_for(state, first, request_text=first.text, trace=TurnTrace())
            second = turn("Please reverse that", 2)
            parent = pipeline.runtime_for(state, second, request_text=second.text, trace=TurnTrace())
            self.assertIn("light_control", parent.registry.tools)
            worker = pipeline.runtime_for(
                state, second, request_text=second.text,
                selection_text="Delegated assignment: reverse the previous change", trace=TurnTrace(),
            )
            self.assertIn("light_control", worker.registry.tools)
            self.assertIsNotNone(worker.executor.on_used)
            key = pipeline.tool_decay_key(second)
            self.assertEqual(state.tool_decay.items[key].turn, 2)

    async def test_the_previous_message_does_not_refresh_a_decay_lease(self):
        async with httpx.AsyncClient() as client:
            state = KeywordTests.state(client)
            state.settings = state.settings.model_copy(update={"tool_selection": "decay"})

            def turn(text: str, number: int, history=()):
                value = Turn(
                    text=text, user_id="allowed", bridge_id="fixture", conversation_id="chat", turn_id=UUID(int=number),
                    history=list(history),
                )
                value._principal = Principal("fixture", "verified", "ha_user", kind="adult")
                return value

            first = turn("Turn on the office light", 1)
            pipeline.runtime_for(state, first, request_text=first.text, trace=TurnTrace())
            second = turn(
                "Please reverse that", 2,
                [HistoryMessage(role="user", content="Turn on the office light")],
            )
            pipeline.age_tool_decay(state, second)
            runtime = conversation.tools_for_turn(
                state, second, second, TurnTrace(), None,
                [{"role": "user", "content": second.text}], 30, None,
            )
            self.assertIsNotNone(runtime)
            self.assertIn("light_control", runtime.registry.tools)
            key = pipeline.tool_decay_key(second)
            self.assertEqual(state.tool_decay.items[key].turn, 2)
            self.assertEqual(state.tool_decay.items[key].tools["light_control"], 1)


def followup_state(mode="decay"):
    return SimpleNamespace(settings=Settings(
        api_key="fixture", primary=Backend(url="http://model.test/v1", model="fixture"),
        tool_selection=mode,
    ))


def followup_turn(text, number, *, trust="recognized", person="hugo", conversation_id="chat", history=()):
    turn = Turn(
        text=text, user_id="allowed", bridge_id="fixture", conversation_id=conversation_id,
        turn_id=UUID(int=number), satellite_id="assist.office", history=list(history),
    )
    turn._principal = Principal(person, trust, "speaker_id", kind="adult", shared=True)
    return turn


def prepare_followup(state, turn):
    pipeline.age_tool_decay(state, turn)
    pipeline.age_tool_decay(state, turn)
    return turn


def confirm_direct(state, turn, *, entity="light.office", action="on", group=False, status="confirmed"):
    return pipeline.record_direct_light(state, turn, {
        "status": status, "entity": entity, "action": action, "group": group,
    })


class DecayFollowupTests(unittest.TestCase):
    def test_only_the_immediately_following_turn_inherits_the_confirmed_entity(self):
        for previous, text, expected in (
            ("on", "Turn it off", "Turn off light.office"),
            ("on", "Ok turn it back off", "Turn off light.office"),
            ("on", "Please reverse that", "Turn off light.office"),
            ("on", "undo it", "Turn off light.office"),
            ("on", "do the opposite", "Turn off light.office"),
            ("off", "Turn it back on.", "Turn on light.office"),
        ):
            with self.subTest(previous=previous, text=text):
                state = followup_state()
                first = prepare_followup(state, followup_turn("Turn on the office light", 1))
                confirm_direct(state, first, action=previous)
                second = prepare_followup(state, followup_turn(text, 2, trust="probable"))
                self.assertEqual(pipeline.decay_light_request(state, second, text), expected)
                item = state.tool_decay.items[pipeline.tool_decay_key(second)]
                self.assertEqual(item.turn, 2)

    def test_same_action_back_conditions_extra_clauses_and_explicit_targets_do_not_inherit(self):
        for text in (
            "Turn it back on",
            "Turn it off if it is dark",
            "Turn it off and tell me the weather",
            "Turn off the other light",
            "Turn off all the lights",
        ):
            with self.subTest(text=text):
                state = followup_state()
                first = prepare_followup(state, followup_turn("Turn on the office light", 1))
                confirm_direct(state, first)
                second = prepare_followup(state, followup_turn(text, 2))
                self.assertEqual(pipeline.decay_light_request(state, second, text), text)

    def test_missing_non_adjacent_and_expired_context_do_not_inherit(self):
        state = followup_state()
        missing = prepare_followup(state, followup_turn("Turn it off", 1))
        self.assertEqual(pipeline.decay_light_request(state, missing, missing.text), missing.text)

        state = followup_state()
        first = prepare_followup(state, followup_turn("Turn on the office light", 1))
        confirm_direct(state, first)
        prepare_followup(state, followup_turn("hello", 2))
        later = prepare_followup(state, followup_turn("Turn it off", 3))
        self.assertEqual(pipeline.decay_light_request(state, later, later.text), later.text)

        state = followup_state()
        first = prepare_followup(state, followup_turn("Turn on the office light", 1))
        confirm_direct(state, first)
        for number in range(2, 8):
            expired = prepare_followup(state, followup_turn("Turn it off", number))
        key = pipeline.tool_decay_key(expired)
        self.assertNotIn("light_control", state.tool_decay.items[key].tools)
        self.assertIsNone(state.tool_decay.items[key].light_entity)
        self.assertEqual(pipeline.decay_light_request(state, expired, expired.text), expired.text)

    def test_decay_never_uses_legacy_history_repeats_or_forgotten_targets(self):
        history = [
            HistoryMessage(role="user", content="Turn off all the lights"),
            HistoryMessage(role="assistant", content="All the lights are off."),
        ]
        for text in ("do it again", "You forgot the mood light"):
            for mode in ("decay", "keywords", "all"):
                with self.subTest(text=text, mode=mode):
                    state = followup_state(mode)
                    turn = prepare_followup(state, followup_turn(text, 1, history=history))
                    resolved = pipeline.decay_light_request(state, turn, text)
                    if mode == "decay":
                        self.assertEqual(resolved, text)
                    else:
                        self.assertEqual(resolved, home_control.light_request(text, history))
                        self.assertNotEqual(resolved, text)

        state = followup_state()
        first = prepare_followup(state, followup_turn("Turn on the office light", 1))
        confirm_direct(state, first)
        second = prepare_followup(state, followup_turn("do it again", 2, history=history))
        self.assertEqual(pipeline.decay_light_request(state, second, second.text), second.text)

    def test_group_and_unconfirmed_results_never_create_target_context(self):
        for status, group in (("confirmed", True), ("already", True), ("refused", False),
                              ("unconfirmed", False), ("timeout", False), ("answered", False)):
            with self.subTest(status=status, group=group):
                state = followup_state()
                first = prepare_followup(state, followup_turn("Turn on the office light", 1))
                confirm_direct(state, first, group=group, status=status)
                second = prepare_followup(state, followup_turn("Turn it off", 2))
                self.assertEqual(pipeline.decay_light_request(state, second, second.text), second.text)
                item = state.tool_decay.items[pipeline.tool_decay_key(second)]
                self.assertIsNone(item.light_entity)
                if status in {"refused", "unconfirmed", "timeout", "answered"}:
                    self.assertNotIn("light_control", item.tools)

    def test_fast_path_and_model_results_refresh_only_after_confirmed_writes(self):
        for decision in (
            Decision(status="unverified", tool="light_control"),
            Decision(status="uncertain", tool="light_control"),
            Decision(status="denied", tool="light_control"),
            Decision(status="duplicate", reason="running", tool="light_control"),
        ):
            with self.subTest(decision=decision.status, reason=decision.reason):
                state = followup_state()
                turn = prepare_followup(state, followup_turn("Turn on the office light", 1))
                self.assertIsNone(pipeline.record_light_results(state, turn, [decision]))
                self.assertIsNone(pipeline.record_light_decision(
                    state, turn, decision, {"entity_id": "light.office", "action": "on"}))
                self.assertNotIn("light_control", state.tool_decay.items[pipeline.tool_decay_key(turn)].tools)

        state = followup_state()
        turn = prepare_followup(state, followup_turn("Turn on the office light", 1))
        pipeline.record_light_decision(
            state, turn,
            Decision(status="applied", tool="light_control", target="light.office",
                     data={"entity_id": "light.office", "group": False, "inherit": True, "state": "on"}),
            {"entity_id": "light.office", "action": "on"})
        second = prepare_followup(state, followup_turn("Turn it off", 2))
        self.assertEqual(pipeline.decay_light_request(state, second, second.text),
                         "Turn off light.office")

    def test_model_results_without_an_affirmative_single_marker_do_not_inherit(self):
        for decision in (
            Decision(status="applied", tool="light_control", target="light.office"),
            Decision(status="duplicate", reason="applied", tool="light_control", target="light.office"),
            Decision(status="applied", tool="light_control", target="light.office",
                     data={"entity_id": "light.office", "group": True, "inherit": True, "state": "on"}),
            Decision(status="applied", tool="light_control", target="light.office",
                     data={"group": False, "inherit": True, "state": "on"}),
            Decision(status="applied", tool="light_control", target="light.office",
                     data={"entity_id": "light.office", "group": False, "inherit": False, "state": "on"}),
            Decision(status="applied", tool="light_control", target="light.office",
                     data={"entity_id": "light.office", "group": False, "inherit": True}),
        ):
            with self.subTest(decision=decision.status, reason=decision.reason, data=decision.data):
                state = followup_state()
                turn = prepare_followup(state, followup_turn("Turn on the office light", 1))
                pipeline.record_light_decision(
                    state, turn, decision, {"entity_id": "light.office", "action": "on"})
                second = prepare_followup(state, followup_turn("Turn it off", 2))
                item = state.tool_decay.items[pipeline.tool_decay_key(second)]
                self.assertIn("light_control", item.tools)
                self.assertIsNone(item.light_entity)
                self.assertEqual(pipeline.decay_light_request(state, second, second.text), second.text)

    def test_a_second_distinct_lamp_latches_context_off_for_the_whole_turn(self):
        state = followup_state()
        turn = prepare_followup(state, followup_turn("Turn on the office light", 1))
        pipeline.record_light_use(state, turn, entity_id="light.office", action="on")
        pipeline.record_light_use(state, turn, entity_id="light.office", action="on")
        item = state.tool_decay.items[pipeline.tool_decay_key(turn)]
        self.assertEqual(item.light_entity, "light.office")
        pipeline.record_light_use(state, turn, entity_id="light.hall", action="on")
        self.assertIsNone(item.light_entity)
        pipeline.record_light_use(state, turn, entity_id="light.office", action="on")
        self.assertIsNone(item.light_entity)
        self.assertIn("light_control", item.tools)

        state = followup_state()
        turn = prepare_followup(state, followup_turn("Turn on the office light", 1))
        pipeline.record_light_use(state, turn)
        pipeline.record_light_use(state, turn, entity_id="light.office", action="on")
        self.assertIsNone(state.tool_decay.items[pipeline.tool_decay_key(turn)].light_entity)

    def test_model_group_results_refresh_the_lease_but_clear_target_context(self):
        for data, groups in (
            ({"entity_id": "light.office", "group": True, "inherit": False, "state": "on",
              "room": ["light.office"]}, {}),
            ({"entity_id": "light.group", "group": True, "inherit": False, "state": "on"},
             {"light.group": ("light.office",)}),
        ):
            with self.subTest(data=data, groups=groups):
                state = followup_state()
                state.home_light_groups = groups
                turn = prepare_followup(state, followup_turn("Turn on the office light", 1))
                entity = "light.group" if groups else "light.office"
                pipeline.record_light_decision(
                    state, turn, Decision(status="applied", tool="light_control", target=entity, data=data),
                    {"entity_id": entity, "action": "on"})
                second = prepare_followup(state, followup_turn("Turn it off", 2))
                item = state.tool_decay.items[pipeline.tool_decay_key(second)]
                self.assertIn("light_control", item.tools)
                self.assertIsNone(item.light_entity)
                self.assertEqual(pipeline.decay_light_request(state, second, second.text), second.text)

    def test_keywords_and_all_mode_keep_their_existing_request_behavior(self):
        for mode in ("keywords", "all"):
            with self.subTest(mode=mode):
                state = followup_state(mode)
                first = prepare_followup(state, followup_turn("Turn on the office light", 1))
                self.assertIsNone(confirm_direct(state, first))
                second = prepare_followup(state, followup_turn("Ok turn it back off", 2))
                self.assertEqual(pipeline.decay_light_request(state, second, second.text), second.text)

    def test_only_recognized_and_probable_share_an_identified_persons_lease(self):
        recognized = followup_turn("Turn on the office light", 1, trust="recognized")
        probable = followup_turn("Turn it off", 2, trust="probable")
        verified = followup_turn("Turn it off", 2, trust="verified")
        other = followup_turn("Turn it off", 2, person="someone-else")
        self.assertEqual(pipeline.tool_decay_key(recognized), pipeline.tool_decay_key(probable))
        self.assertNotEqual(pipeline.tool_decay_key(recognized), pipeline.tool_decay_key(verified))
        self.assertNotEqual(pipeline.tool_decay_key(recognized), pipeline.tool_decay_key(other))
        anonymous = followup_turn("Turn it off", 2, person=None, trust="household")
        self.assertNotEqual(pipeline.tool_decay_key(recognized), pipeline.tool_decay_key(anonymous))


LIVING_ROOM = "light.livingroomfloor"
OTHER_LAMP = "light.living_room_floor_lamp_2"


def live_light_state(client, fixture):
    fixture.states[LIVING_ROOM] = "on"
    fixture.names[LIVING_ROOM] = "Living room floor lamp"
    fixture.attributes[LIVING_ROOM] = {"supported_color_modes": ["onoff"]}
    fixture.states[OTHER_LAMP] = "off"
    fixture.names[OTHER_LAMP] = "Living room floor lamp 2"
    fixture.attributes[OTHER_LAMP] = {"supported_color_modes": ["onoff"]}
    state = KeywordTests.state(client)
    state.settings = state.settings.model_copy(update={
        "tool_selection": "decay", "tool_light_targets": {LIVING_ROOM, OTHER_LAMP},
    })
    bridge = BridgeCache()
    bridge.snapshots["fixture"] = (object(), {
        entity: EntityState(state=fixture.states[entity]) for entity in (LIVING_ROOM, OTHER_LAMP)
    })
    state.bridge = bridge
    state.home_light_aliases = {
        fixture.names[LIVING_ROOM]: LIVING_ROOM,
        fixture.names[OTHER_LAMP]: OTHER_LAMP,
    }
    state.home_light_areas = {}
    state.home_light_groups = {}

    @asynccontextmanager
    async def transaction():
        yield SimpleNamespace(scalar=AsyncMock(return_value={
            "control": {"enabled": True, "mode": "all"},
        }))

    state.db = SimpleNamespace(begin=transaction)
    return state


class DecayLiveSequenceTests(unittest.IsolatedAsyncioTestCase):
    async def test_turns_2006_2007_and_the_1995_followup_write_only_the_confirmed_lamp(self):
        async with httpx.AsyncClient() as client:
            fixture = Fixture()
            state = live_light_state(client, fixture)
            real_client = home_control.client_for
            with (
                patch("biflok.home_control.home_assistant_from_value",
                      return_value=HomeAssistantSettings(url="https://ha.example", token="fixture")),
                patch("biflok.home_control.client_for", side_effect=lambda settings: real_client(
                    settings, transport=httpx.MockTransport(fixture.respond))),
            ):
                first = prepare_followup(state, followup_turn(
                    "Turn off the living room floor lamp.", 2006, trust="recognized"))
                first_key = pipeline.tool_decay_key(first)
                reply = await conversation.direct_reply(first, state, TurnTrace(), True)
                self.assertEqual(reply, "Living room floor lamp is off.")
                self.assertEqual(fixture.states[LIVING_ROOM], "off")
                item = state.tool_decay.items[first_key]
                self.assertEqual((item.turn, item.light_entity, item.light_action), (1, LIVING_ROOM, "off"))

                second = prepare_followup(state, followup_turn(
                    "Turn it back on.", 2007, trust="probable"))
                self.assertEqual(pipeline.tool_decay_key(second), first_key)
                self.assertEqual(state.tool_decay.items[first_key].turn, 2)
                runtime = pipeline.runtime_for(
                    state, second, MemoryLedger(), request_text=second.text, trace=TurnTrace())
                self.assertIn("light_control", runtime.registry.tools)
                context = pipeline.turn_context(state, second)
                writes = len(fixture.posts)
                wrong = await runtime.executor.invoke(
                    "light_control", {"entity_id": OTHER_LAMP, "action": "on"}, context, runtime.budget)
                self.assertEqual(wrong.status, "unverified")
                self.assertEqual(wrong.data["reason"], "requested_target_mismatch")
                self.assertEqual(len(fixture.posts), writes)
                applied = await runtime.executor.invoke(
                    "light_control", {"entity_id": LIVING_ROOM, "action": "on"}, context, runtime.budget)
                self.assertEqual(applied.status, "applied")
                self.assertEqual(fixture.posts[-1]["entity_id"], LIVING_ROOM)
                self.assertEqual(fixture.states[OTHER_LAMP], "off")
                item = state.tool_decay.items[first_key]
                self.assertEqual((item.turn, item.light_entity, item.light_action), (2, LIVING_ROOM, "on"))

                third = prepare_followup(state, followup_turn(
                    "Ok turn it back off", 1995, trust="probable"))
                reply = await conversation.direct_reply(third, state, TurnTrace(), True)
                self.assertEqual(reply, "Living room floor lamp is off.")
                self.assertEqual(fixture.posts[-1]["entity_id"], LIVING_ROOM)
                self.assertEqual(fixture.states[LIVING_ROOM], "off")
                self.assertEqual(fixture.states[OTHER_LAMP], "off")
                self.assertEqual(state.tool_decay.items[first_key].turn, 3)

    async def test_a_legacy_history_repeat_sends_no_decay_write(self):
        async with httpx.AsyncClient() as client:
            fixture = Fixture()
            state = live_light_state(client, fixture)
            state.settings = state.settings.model_copy(update={"fast_path_mode": "active"})
            fixture.states[OTHER_LAMP] = "on"
            state.bridge.snapshots["fixture"] = (object(), {
                entity: EntityState(state="on") for entity in (LIVING_ROOM, OTHER_LAMP)
            })
            history = [
                HistoryMessage(role="user", content="Turn off all the lights"),
                HistoryMessage(role="assistant", content="All the lights are off."),
            ]
            turn = prepare_followup(state, followup_turn("do it again", 2007, history=history))
            real_client = home_control.client_for
            with (
                patch("biflok.home_control.home_assistant_from_value",
                      return_value=HomeAssistantSettings(url="https://ha.example", token="fixture")),
                patch("biflok.home_control.client_for", side_effect=lambda settings: real_client(
                    settings, transport=httpx.MockTransport(fixture.respond))),
            ):
                await conversation.direct_reply(turn, state, TurnTrace(), True)
            self.assertEqual(fixture.posts, [])
            self.assertEqual(fixture.states[LIVING_ROOM], "on")
            self.assertEqual(fixture.states[OTHER_LAMP], "on")

    async def test_an_applied_group_with_stale_cache_never_becomes_target_context(self):
        group = "light.stale_group"
        async with httpx.AsyncClient() as client:
            fixture = Fixture()
            state = live_light_state(client, fixture)
            fixture.states[group] = "on"
            fixture.names[group] = "Stale group"
            fixture.attributes[group] = {
                "entity_id": [LIVING_ROOM, OTHER_LAMP], "supported_color_modes": ["onoff"],
            }
            bridge = BridgeCache()
            bridge.snapshots["fixture"] = (object(), {group: EntityState(state="on")})
            state.bridge = bridge
            state.settings = state.settings.model_copy(update={
                "tool_light_targets": {group}, "fast_path_mode": "active",
            })
            state.home_light_aliases = {fixture.names[group]: group}
            state.home_light_groups = {}
            first = prepare_followup(state, followup_turn("Turn off the stale group", 2006))
            real_client = home_control.client_for
            with (
                patch("biflok.home_control.home_assistant_from_value",
                      return_value=HomeAssistantSettings(url="https://ha.example", token="fixture")),
                patch("biflok.home_control.client_for", side_effect=lambda settings: real_client(
                    settings, transport=httpx.MockTransport(fixture.respond))),
            ):
                runtime = pipeline.runtime_for(
                    state, first, MemoryLedger(), request_text=first.text, trace=TurnTrace())
                decision = await runtime.executor.invoke(
                    "light_control", {"entity_id": group, "action": "off"},
                    pipeline.turn_context(state, first), runtime.budget)
                self.assertEqual(decision.status, "applied")
                self.assertEqual(decision.data["entity_id"], group)
                self.assertIs(decision.data["group"], True)
                self.assertIs(decision.data["inherit"], False)
                self.assertEqual(fixture.posts[-1]["entity_id"], group)
                key = pipeline.tool_decay_key(first)
                item = state.tool_decay.items[key]
                self.assertIn("light_control", item.tools)
                self.assertIsNone(item.light_entity)

                second = prepare_followup(state, followup_turn(
                    "Turn it back on", 2007, trust="probable"))
                self.assertEqual(pipeline.decay_light_request(state, second, second.text), second.text)
                writes = len(fixture.posts)
                await conversation.direct_reply(second, state, TurnTrace(), True)
                self.assertEqual(len(fixture.posts), writes)

    async def test_model_driven_sweeps_and_sequences_never_create_target_context(self):
        for text, entity in (
            ("Turn on all the lights", LIVING_ROOM),
            ("Turn off the living room floor lamp and then turn on the living room floor lamp 2", OTHER_LAMP),
        ):
            with self.subTest(text=text):
                async with httpx.AsyncClient() as client:
                    fixture = Fixture()
                    state = live_light_state(client, fixture)
                    state.settings = state.settings.model_copy(update={"fast_path_mode": "off"})
                    for lamp in (LIVING_ROOM, OTHER_LAMP):
                        fixture.states[lamp] = "off"
                    state.bridge.snapshots["fixture"] = (object(), {
                        lamp: EntityState(state="off") for lamp in (LIVING_ROOM, OTHER_LAMP)
                    })
                    first = prepare_followup(state, followup_turn(text, 2006))
                    real_client = home_control.client_for
                    with (
                        patch("biflok.home_control.home_assistant_from_value",
                              return_value=HomeAssistantSettings(url="https://ha.example", token="fixture")),
                        patch("biflok.home_control.client_for", side_effect=lambda settings: real_client(
                            settings, transport=httpx.MockTransport(fixture.respond))),
                    ):
                        runtime = pipeline.runtime_for(
                            state, first, MemoryLedger(), request_text=first.text, trace=TurnTrace())
                        decision = await runtime.executor.invoke(
                            "light_control", {"entity_id": entity, "action": "on"},
                            pipeline.turn_context(state, first), runtime.budget)
                        self.assertEqual(decision.status, "applied")
                        self.assertIs(decision.data["group"], False)
                        self.assertIs(decision.data["inherit"], False)
                        item = state.tool_decay.items[pipeline.tool_decay_key(first)]
                        self.assertIn("light_control", item.tools)
                        self.assertIsNone(item.light_entity)

                        second = prepare_followup(state, followup_turn("Turn it back on", 2007))
                        self.assertEqual(pipeline.decay_light_request(state, second, second.text), second.text)
                        writes = len(fixture.posts)
                        await conversation.direct_reply(second, state, TurnTrace(), True)
                        self.assertEqual(len(fixture.posts), writes)

    async def test_a_confirmed_mixed_direct_write_never_creates_target_context(self):
        async with httpx.AsyncClient() as client:
            fixture = Fixture()
            state = live_light_state(client, fixture)
            state.settings = state.settings.model_copy(update={"fast_path_mode": "off"})
            first = prepare_followup(state, followup_turn(
                "Turn off the living room floor lamp and tell me the weather", 2006))
            trace = TurnTrace()
            trace.speaker_context = ""
            messages = [{"role": "user", "content": first.text}]
            real_client = home_control.client_for
            with (
                patch("biflok.home_control.home_assistant_from_value",
                      return_value=HomeAssistantSettings(url="https://ha.example", token="fixture")),
                patch("biflok.home_control.client_for", side_effect=lambda settings: real_client(
                    settings, transport=httpx.MockTransport(fixture.respond))),
            ):
                _, prefix, _ = await conversation.split_reply(
                    first, state, trace, True, SimpleNamespace(mixed_home_control=True), messages)
                self.assertEqual(prefix, "Living room floor lamp is off.")
                self.assertEqual(fixture.posts[-1]["entity_id"], LIVING_ROOM)
                item = state.tool_decay.items[pipeline.tool_decay_key(first)]
                self.assertIn("light_control", item.tools)
                self.assertIsNone(item.light_entity)

                second = prepare_followup(state, followup_turn("Turn it back on", 2007))
                self.assertEqual(pipeline.decay_light_request(state, second, second.text), second.text)
                writes = len(fixture.posts)
                await conversation.direct_reply(second, state, TurnTrace(), True)
                self.assertEqual(len(fixture.posts), writes)

    async def test_reverse_uses_the_confirmed_state_not_the_requested_action(self):
        async with httpx.AsyncClient() as client:
            fixture = Fixture()
            state = live_light_state(client, fixture)
            state.settings = state.settings.model_copy(update={"fast_path_mode": "off"})
            first = prepare_followup(state, followup_turn(
                "Turn on the living room floor lamp at 0 percent", 2006))
            real_client = home_control.client_for
            with (
                patch("biflok.home_control.home_assistant_from_value",
                      return_value=HomeAssistantSettings(url="https://ha.example", token="fixture")),
                patch("biflok.home_control.client_for", side_effect=lambda settings: real_client(
                    settings, transport=httpx.MockTransport(fixture.respond))),
            ):
                runtime = pipeline.runtime_for(
                    state, first, MemoryLedger(), request_text=first.text, trace=TurnTrace())
                decision = await runtime.executor.invoke(
                    "light_control", {"entity_id": LIVING_ROOM, "action": "on", "percent": 0},
                    pipeline.turn_context(state, first), runtime.budget)
                self.assertEqual(decision.status, "applied")
                self.assertEqual(decision.data["state"], "off")
                self.assertIs(decision.data["inherit"], True)
                item = state.tool_decay.items[pipeline.tool_decay_key(first)]
                self.assertEqual((item.light_entity, item.light_action), (LIVING_ROOM, "off"))

                second = prepare_followup(state, followup_turn("Please reverse that", 2007))
                self.assertEqual(pipeline.decay_light_request(state, second, second.text),
                                 f"Turn on {LIVING_ROOM}")
                reply = await conversation.direct_reply(second, state, TurnTrace(), True)
                self.assertEqual(reply, "Living room floor lamp is on.")
                self.assertEqual(fixture.posts[-1]["entity_id"], LIVING_ROOM)
                self.assertEqual(fixture.states[LIVING_ROOM], "on")

    async def test_two_fuzzy_matched_lamps_latch_context_off_across_runtimes(self):
        async with httpx.AsyncClient() as client:
            fixture = Fixture()
            state = live_light_state(client, fixture)
            state.settings = state.settings.model_copy(update={"fast_path_mode": "off"})
            state.home_light_areas = {LIVING_ROOM: "Office", OTHER_LAMP: "Office"}
            for lamp in (LIVING_ROOM, OTHER_LAMP):
                fixture.states[lamp] = "off"
            state.bridge.snapshots["fixture"] = (object(), {
                lamp: EntityState(state="off", area_id="office") for lamp in (LIVING_ROOM, OTHER_LAMP)
            })
            first = prepare_followup(state, followup_turn("Turn on the office light", 2006))
            real_client = home_control.client_for
            with (
                patch("biflok.home_control.home_assistant_from_value",
                      return_value=HomeAssistantSettings(url="https://ha.example", token="fixture")),
                patch("biflok.home_control.client_for", side_effect=lambda settings: real_client(
                    settings, transport=httpx.MockTransport(fixture.respond))),
            ):
                parent = pipeline.runtime_for(
                    state, first, MemoryLedger(), request_text=first.text, trace=TurnTrace())
                worker = pipeline.runtime_for(
                    state, first, MemoryLedger(), request_text=first.text,
                    selection_text="Delegated assignment: turn on the office light", trace=TurnTrace())
                one = await parent.executor.invoke(
                    "light_control", {"entity_id": LIVING_ROOM, "action": "on"},
                    pipeline.turn_context(state, first), parent.budget)
                two = await worker.executor.invoke(
                    "light_control", {"entity_id": OTHER_LAMP, "action": "on"},
                    pipeline.turn_context(state, first), worker.budget)
                self.assertEqual((one.status, two.status), ("applied", "applied"))
                self.assertIs(one.data["inherit"], True)
                self.assertIs(two.data["inherit"], True)
                item = state.tool_decay.items[pipeline.tool_decay_key(first)]
                self.assertEqual(item.light_writes, {LIVING_ROOM, OTHER_LAMP})
                self.assertIsNone(item.light_entity)

                second = prepare_followup(state, followup_turn("Turn it off", 2007))
                self.assertEqual(pipeline.decay_light_request(state, second, second.text), second.text)
                writes = len(fixture.posts)
                await conversation.direct_reply(second, state, TurnTrace(), True)
                self.assertEqual(len(fixture.posts), writes)

    async def test_group_metadata_on_the_confirmed_readback_clears_target_context(self):
        async with httpx.AsyncClient() as client:
            fixture = Fixture()
            state = live_light_state(client, fixture)
            state.settings = state.settings.model_copy(update={"fast_path_mode": "off"})
            fixture.states[LIVING_ROOM] = "off"
            state.bridge.snapshots["fixture"] = (object(), {
                LIVING_ROOM: EntityState(state="off"), OTHER_LAMP: EntityState(state="off"),
            })

            def respond(request):
                response = fixture.respond(request)
                if request.method == "POST":
                    # The write changes the entity into a group before the confirming read.
                    fixture.attributes[LIVING_ROOM]["entity_id"] = [LIVING_ROOM, OTHER_LAMP]
                return response

            first = prepare_followup(state, followup_turn("Turn on the living room floor lamp", 2006))
            real_client = home_control.client_for
            with (
                patch("biflok.home_control.home_assistant_from_value",
                      return_value=HomeAssistantSettings(url="https://ha.example", token="fixture")),
                patch("biflok.home_control.client_for", side_effect=lambda settings: real_client(
                    settings, transport=httpx.MockTransport(respond))),
            ):
                runtime = pipeline.runtime_for(
                    state, first, MemoryLedger(), request_text=first.text, trace=TurnTrace())
                decision = await runtime.executor.invoke(
                    "light_control", {"entity_id": LIVING_ROOM, "action": "on"},
                    pipeline.turn_context(state, first), runtime.budget)
                self.assertEqual(decision.status, "applied")
                self.assertIs(decision.data["group"], True)
                self.assertIs(decision.data["inherit"], False)
                item = state.tool_decay.items[pipeline.tool_decay_key(first)]
                self.assertIsNone(item.light_entity)

                second = prepare_followup(state, followup_turn("Turn it off", 2007))
                self.assertEqual(pipeline.decay_light_request(state, second, second.text), second.text)
                writes = len(fixture.posts)
                await conversation.direct_reply(second, state, TurnTrace(), True)
                self.assertEqual(len(fixture.posts), writes)

    async def test_direct_write_uses_group_metadata_from_the_confirmed_readback(self):
        async with httpx.AsyncClient() as client:
            fixture = Fixture()
            state = live_light_state(client, fixture)
            state.settings = state.settings.model_copy(update={"fast_path_mode": "off"})
            fixture.states[LIVING_ROOM] = "off"
            state.bridge.snapshots["fixture"] = (object(), {
                LIVING_ROOM: EntityState(state="off"), OTHER_LAMP: EntityState(state="off"),
            })

            def respond(request):
                response = fixture.respond(request)
                if request.method == "POST":
                    fixture.attributes[LIVING_ROOM]["entity_id"] = [LIVING_ROOM, OTHER_LAMP]
                return response

            first = prepare_followup(state, followup_turn("Turn on the living room floor lamp", 2006))
            trace = TurnTrace(retain_messages=True)
            real_client = home_control.client_for
            with (
                patch("biflok.home_control.home_assistant_from_value",
                      return_value=HomeAssistantSettings(url="https://ha.example", token="fixture")),
                patch("biflok.home_control.client_for", side_effect=lambda settings: real_client(
                    settings, transport=httpx.MockTransport(respond))),
            ):
                reply = await conversation.direct_reply(first, state, trace, True)
                self.assertEqual(reply, "Living room floor lamp is on.")
                diagnostic = next(item for item in trace.diagnostics
                                  if item["stage"] == "route.home_control")
                self.assertIs(diagnostic["group"], True)
                item = state.tool_decay.items[pipeline.tool_decay_key(first)]
                self.assertIn("light_control", item.tools)
                self.assertIsNone(item.light_entity)

                second = prepare_followup(state, followup_turn("Turn it off", 2007))
                self.assertEqual(pipeline.decay_light_request(state, second, second.text), second.text)
                writes = len(fixture.posts)
                await conversation.direct_reply(second, state, TurnTrace(), True)
                self.assertEqual(len(fixture.posts), writes)


class HouseReferenceDecayTests(unittest.IsolatedAsyncioTestCase):
    """Decay keeps its own history out of repeats, but a reference still reads this conversation."""

    def test_decay_resolves_turn_it_off_and_an_accepted_offer_from_real_history(self):
        from test_home_control import PARTY_MODE
        for mode in ("decay", "keywords", "all"):
            with self.subTest(mode=mode):
                state = followup_state(mode)
                history = [HistoryMessage(role="user", content="Turn off the kids room ceiling though"),
                           HistoryMessage(role="assistant", content="It still reads full brightness.")]
                turn = prepare_followup(state, followup_turn("Please turn it off then.", 1, history=history))
                self.assertEqual(pipeline.decay_light_request(state, turn, turn.text),
                                 "Turn off the kids room ceiling")
                offered = [HistoryMessage(role="user", content="how is everything at home?"),
                           HistoryMessage(role="assistant", content=PARTY_MODE)]
                turn = prepare_followup(state, followup_turn("yes please", 2, history=offered))
                self.assertEqual(pipeline.decay_light_request(state, turn, turn.text), "Turn off every light")

    def test_a_direct_light_followup_without_history_still_uses_the_confirmed_lamp(self):
        state = followup_state()
        first = prepare_followup(state, followup_turn("Turn on the office light", 1))
        confirm_direct(state, first)
        second = prepare_followup(state, followup_turn("Turn it off", 2))
        self.assertEqual(pipeline.decay_light_request(state, second, second.text), "Turn off light.office")

    async def test_turn_1412_the_script_gate_reads_the_resolved_request(self):
        from biflok.home_scripts import Script
        async with httpx.AsyncClient() as client:
            state = KeywordTests.state(client)
            state.settings = state.settings.model_copy(update={"tool_selection": "decay"})
            history = [HistoryMessage(role="user", content="Turn off the. No, wait. Never mind. TV? Maybe TV?"),
                       HistoryMessage(role="assistant", content="Nothing's changed then — TV's still on.")]
            turn = Turn(text="Turn it off.", satellite_id="assist.living_room", conversation_id="voice",
                        turn_id=UUID(int=1412), history=history)
            turn._principal = Principal(None, "household", "satellite", shared=True)
            turn._home_scripts = {
                "script.cinema_on": Script("script.cinema_on", "Cinema ON", ("Tv on", "Turn TV on")),
                "script.cinema_off": Script("script.cinema_off", "Cinema OFF", ("Tv off", "Turn TV off")),
            }
            runtime = pipeline.runtime_for(state, turn, request_text=turn.text, trace=TurnTrace())
            self.assertIn("ha.script", runtime.registry.tools)
            posts = []

            @asynccontextmanager
            async def transaction():
                yield SimpleNamespace(scalar=AsyncMock(return_value={"control": {"enabled": True, "mode": "all"}}))

            state.db = SimpleNamespace(begin=transaction)
            with (
                patch("biflok.home_scripts.home_assistant_from_value",
                      return_value=HomeAssistantSettings(url="https://ha.example", token="fixture")),
                patch("biflok.home_scripts.client_for", side_effect=lambda settings: httpx.AsyncClient(
                    base_url=settings.url, transport=httpx.MockTransport(
                        lambda request: posts.append(request.url.path) or httpx.Response(200, json=[])))),
            ):
                tool = runtime.registry.tools["ha.script"]
                refused = await tool.handler(tool.arguments(entity_id="script.cinema_on"))
                started = await tool.handler(tool.arguments(entity_id="script.cinema_off"))
            self.assertEqual(refused.data["reason"], "explicit_command_required")
            self.assertEqual(started.data, {"name": "Cinema OFF", "started": True, "message": "Turning off the TV."})
            self.assertEqual(posts, ["/api/services/script/turn_on"])
