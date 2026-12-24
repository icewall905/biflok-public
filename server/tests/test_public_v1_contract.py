"""The public HTTP and bridge contracts the frozen clients already read (SOL-8).

Every test drives ``create_app()`` without its lifespan: the app is assembled, then the
state the lifespan would have built is supplied by hand. No database connection is
opened, no model endpoint is called and no Home Assistant socket is made. The database
and conversation boundaries are patched, and each test checks the shape a deployed
client depends on rather than a whole payload, so an added optional key cannot break it.
"""

import json
import unittest
from unittest.mock import patch
from uuid import UUID, uuid4

from fastapi import FastAPI
from sqlalchemy.exc import OperationalError
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from biflok import bridge, conversation
from biflok.api import create_app
from biflok.config import Backend, Settings

KEY = "fixture-public-key"
HEADERS = {"Authorization": f"Bearer {KEY}"}
BRIDGE_ROUTE = "/v1/bridge"
# The keys the frozen client reads. SOL-8 approved one addition, display_name for SW-B25.
INFO_KEYS = {"version", "streaming", "tools", "conversation_routing", "web_search", "fast_path_mode",
             "model_max_streams", "assistants"}
# The frozen baseline predates the approved addition, so a response may leave it out;
# when it is there, the value assertion below is what pins it.
INFO_OPTIONAL_KEYS = {"display_name"}
# An assistant object is exactly id and name, as it was at the baseline: the one
# display_name SOL-8 approved sits at the top level of the payload, never inside these.
ASSISTANT_KEYS = {"id", "name"}
# Every field the JSON reply carries, and no others.
REPLY_KEYS = {"turn_id", "conversation_id", "text", "silent", "earcon", "volume"}
# The bridge's own frame limits, from biflok/bridge.py.
MAX_FRAME_BYTES = 262144
MAX_CONNECTIONS = 32


def settings(**overrides) -> Settings:
    values = {"api_key": KEY, "primary": Backend(url="http://model.test/v1", model="fixture")}
    values.update(overrides)
    return Settings(**values)


def public_app(database: object | None = None, **overrides) -> FastAPI:
    """An app built by create_app() whose lifespan state is supplied here instead.

    The default database sentinel has no ``connect`` at all, so a route that reached for
    a real connection would fail the test instead of opening one.
    """
    app = create_app()
    app.state.settings = settings(**overrides)
    app.state.db = object() if database is None else database
    app.state.bridge = bridge.BridgeCache()
    return app


def snapshot(bridge_id: str, states: dict[str, dict[str, str]]) -> dict[str, object]:
    return {"type": "snapshot", "bridge_id": bridge_id, "states": states}


class ReadinessDatabase:
    """A database that records the readiness probe instead of opening a connection."""

    def __init__(self, failure: Exception | None = None) -> None:
        self.failure = failure
        self.connects = 0
        self.statements: list[str] = []

    def connect(self) -> object:
        database = self

        class Connection:
            async def execute(self, statement, *args, **kwargs) -> None:
                database.statements.append(str(statement))

        class Opening:
            async def __aenter__(self) -> object:
                database.connects += 1
                if database.failure is not None:
                    raise database.failure
                return Connection()

            async def __aexit__(self, *exc_info) -> bool:
                return False

        return Opening()


class ContractTest(unittest.TestCase):
    """A client on a hand-built app, closed with the test."""

    def make_client(self, app: FastAPI) -> TestClient:
        client = TestClient(app)
        self.addCleanup(client.close)
        return client


class HealthTests(ContractTest):
    def test_an_unauthenticated_probe_answers_ok_after_the_readiness_check(self):
        database = ReadinessDatabase()
        client = self.make_client(public_app(database))
        response = client.get("/healthz")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json(), {"status": "ok"})
        self.assertEqual(database.statements, ["SELECT 1"])
        self.assertEqual(database.connects, 1)

    def test_database_errors_answer_503_with_a_detail(self):
        failures = [
            OperationalError("SELECT 1", {}, RuntimeError("fixture database is closed")),
            OSError("fixture database socket is gone"),
        ]
        for failure in failures:
            with self.subTest(failure=type(failure).__name__):
                client = self.make_client(public_app(ReadinessDatabase(failure)))
                response = client.get("/healthz")
                self.assertEqual(response.status_code, 503, response.text)
                body = response.json()
                # The current text is "Database unavailable". SOL-8 leaves response labels to
                # their own review, so this pins the status and the detail field, not its words.
                self.assertEqual(set(body), {"detail"})
                self.assertIsInstance(body["detail"], str)
                self.assertTrue(body["detail"])


class InfoTests(ContractTest):
    CONFIG = {"id": 7, "assistant_name": "Fixture house", "system_prompt": "Speak briefly."}
    SAVED_PROFILE = "8f14e45f-ceea-467a-9f98-2f0e2ce6a1c8"
    PROFILES = [{"id": "mycroft", "name": "Mycroft"}, {"id": SAVED_PROFILE, "name": "Fixture profile"}]

    def setUp(self):
        self.database = object()
        self.reads: list[object] = []
        self.profile_reads: list[object] = []
        self.enterContext(patch("biflok.db.active_config", self.read_config))
        self.enterContext(patch("biflok.assistants.profiles", self.read_profiles))

    async def read_config(self, engine) -> dict:
        self.reads.append(engine)
        return dict(self.CONFIG)

    async def read_profiles(self, engine) -> list[dict]:
        self.profile_reads.append(engine)
        return [dict(profile) for profile in self.PROFILES]

    def client(self, **overrides) -> TestClient:
        return self.make_client(public_app(self.database, **overrides))

    def info(self, **overrides) -> dict:
        response = self.client(**overrides).get("/v1/info", headers=HEADERS)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_the_required_key_set_and_its_types_are_frozen(self):
        info = self.info()
        self.assertLessEqual(INFO_KEYS, set(info), f"missing {INFO_KEYS - set(info)}")
        self.assertLessEqual(set(info) - INFO_KEYS, INFO_OPTIONAL_KEYS, f"unexpected {set(info) - INFO_KEYS}")
        self.assertIs(type(info["version"]), int)
        self.assertEqual(info["version"], 1)
        # The name a client shows for this house, which SW-B25 added beside version.
        self.assertIs(type(info["display_name"]), str)
        self.assertEqual(info["display_name"], "Biflok")
        self.assertIs(info["streaming"], True)
        # The fixture's own settings, read back: the defaults of a deployment like this one.
        self.assertIs(info["tools"], False)
        self.assertIs(info["conversation_routing"], False)
        self.assertIs(info["web_search"], False)
        self.assertEqual(info["fast_path_mode"], "off")
        streams = info["model_max_streams"]
        self.assertIsInstance(streams, dict)
        self.assertLessEqual(set(streams), {"primary", "fallback"})
        self.assertIn("primary", streams)
        self.assertEqual(streams["primary"], 1)
        self.assertNotIn("fallback", streams)
        for role, limit in streams.items():
            self.assertIs(type(limit), int, role)

    def test_the_flags_and_capacities_report_the_deployed_settings(self):
        info = self.info(tools_enabled=True, conversation_routing=True, fast_path_mode="active",
                         web_search_url="https://search.test/v1",
                         primary=Backend(url="http://model.test/v1", model="fixture", max_streams=2),
                         fallback=Backend(url="http://fallback.test/v1", model="fixture", max_streams=3))
        self.assertIs(info["tools"], True)
        self.assertIs(info["conversation_routing"], True)
        self.assertIs(info["web_search"], True)
        self.assertEqual(info["fast_path_mode"], "active")
        self.assertEqual(info["model_max_streams"], {"primary": 2, "fallback": 3})

    def test_the_assistants_keep_the_existing_id_semantics(self):
        assistants = self.info()["assistants"]
        self.assertIsInstance(assistants, list)
        self.assertEqual([item["id"] for item in assistants], ["biflok", "mycroft", self.SAVED_PROFILE])
        self.assertEqual(assistants[0]["name"], self.CONFIG["assistant_name"])
        for item in assistants:
            self.assertEqual(set(item), ASSISTANT_KEYS, item)
            self.assertIsInstance(item["id"], str)
            self.assertIsInstance(item["name"], str)
            with self.subTest(assistant=item["id"]):
                # The ids this route offers are the ids /v1/converse accepts.
                turn = conversation.Turn.model_validate({"text": "Hello", "assistant_id": item["id"]})
                self.assertEqual(turn.assistant_id, item["id"])

    def test_the_route_reads_the_configured_database_once(self):
        self.info()
        self.assertEqual(self.reads, [self.database])
        self.assertEqual(self.profile_reads, [self.database])

    def test_the_response_needs_the_bearer_key(self):
        client = self.client()
        for headers in ({}, {"Authorization": "Bearer wrong-fixture-key"}, {"Authorization": f"Basic {KEY}"},
                        {"Authorization": "Bearer"}):
            with self.subTest(headers=headers):
                response = client.get("/v1/info", headers=headers)
                self.assertEqual(response.status_code, 401, response.text)
                self.assertEqual(set(response.json()), {"detail"})
                # The display name is behind the key too: a caller without one never sees it.
                self.assertNotIn("display_name", response.json())
                self.assertEqual(response.headers.get("www-authenticate"), "Bearer")
        self.assertEqual((self.reads, self.profile_reads), ([], []))


class BridgeStatusTests(ContractTest):
    def setUp(self):
        self.app = public_app()
        self.cache = self.app.state.bridge
        self.client = self.make_client(self.app)

    def seed(self) -> None:
        self.cache.snapshots["home-1"] = (object(), {
            "light.a": bridge.EntityState(state="on"),
            "light.b": bridge.EntityState(state="off", area_id="area_fixture"),
        })
        self.cache.snapshots["home-2"] = (object(), {"sensor.a": bridge.EntityState(state="1")})

    def test_an_empty_cache_reports_no_bridges(self):
        response = self.client.get("/v1/bridge/status", headers=HEADERS)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json(), {"bridges": {}})

    def test_each_bridge_reports_how_many_entities_it_last_sent(self):
        self.seed()
        body = self.client.get("/v1/bridge/status", headers=HEADERS).json()
        self.assertEqual(set(body), {"bridges"})
        self.assertEqual(body["bridges"], {"home-1": 2, "home-2": 1})
        for bridge_id, count in body["bridges"].items():
            self.assertIs(type(count), int, bridge_id)

    def test_the_status_needs_the_bearer_key(self):
        self.seed()
        for headers in ({}, {"Authorization": "Bearer wrong-fixture-key"}, {"Authorization": f"Basic {KEY}"}):
            with self.subTest(headers=headers):
                response = self.client.get("/v1/bridge/status", headers=headers)
                self.assertEqual(response.status_code, 401, response.text)
                self.assertEqual(set(response.json()), {"detail"})
                self.assertEqual(response.headers.get("www-authenticate"), "Bearer")
        self.assertEqual(self.cache.sizes(), {"home-1": 2, "home-2": 1})


class BridgeSocketTests(ContractTest):
    def setUp(self):
        self.app = public_app()
        self.cache = self.app.state.bridge
        self.client = self.make_client(self.app)

    def connect(self, authorization: str | None = HEADERS["Authorization"]):
        return self.client.websocket_connect(
            BRIDGE_ROUTE, headers={"Authorization": authorization} if authorization else {},
        )

    def close_code(self, authorization: str | None = HEADERS["Authorization"]) -> int:
        with self.assertRaises(WebSocketDisconnect) as closed:
            with self.connect(authorization):
                pass
        return closed.exception.code

    def test_an_authenticated_socket_acknowledges_a_snapshot(self):
        with self.connect() as socket:
            socket.send_json(snapshot("home-1", {
                "light.a": {"state": "on"},
                "light.b": {"state": "off", "area_id": "area_fixture"},
            }))
            self.assertEqual(socket.receive_json(), {"type": "ack"})
            self.assertEqual(self.cache.sizes(), {"home-1": 2})
            self.assertEqual(self.cache.read("home-1")["light.b"].area_id, "area_fixture")
        # Disconnecting leaves nothing of that bridge behind.
        self.assertEqual(self.cache.sizes(), {})
        self.assertEqual(self.cache.active_connections, 0)

    def test_the_status_route_reports_a_bridge_that_just_connected(self):
        with self.connect() as socket:
            socket.send_json(snapshot("home-1", {"light.a": {"state": "on"}}))
            self.assertEqual(socket.receive_json(), {"type": "ack"})
            status = self.client.get("/v1/bridge/status", headers=HEADERS).json()
            self.assertEqual(status, {"bridges": {"home-1": 1}})
        self.assertEqual(self.client.get("/v1/bridge/status", headers=HEADERS).json(), {"bridges": {}})

    def test_a_socket_without_a_valid_key_closes_with_a_policy_violation(self):
        for authorization in ("", f"Basic {KEY}", "Bearer wrong-fixture-key"):
            with self.subTest(authorization=authorization):
                self.assertEqual(self.close_code(authorization), 1008)
        self.assertEqual((self.cache.sizes(), self.cache.active_connections), ({}, 0))

    def test_a_snapshot_that_does_not_validate_closes_with_a_policy_violation(self):
        for payload in (
            "not json",
            json.dumps({"type": "update", "bridge_id": "home-1", "states": {}}),
            json.dumps({"type": "snapshot", "bridge_id": "not a bridge id", "states": {}}),
            json.dumps({"type": "snapshot", "bridge_id": "home-1"}),
            json.dumps(snapshot("home-1", {"NotAnEntity": {"state": "on"}})),
        ):
            with self.subTest(payload=payload[:48]):
                with self.connect() as socket:
                    socket.send_text(payload)
                    with self.assertRaises(WebSocketDisconnect) as closed:
                        socket.receive_json()
                self.assertEqual(closed.exception.code, 1008)
                self.assertEqual(self.cache.sizes(), {})
        self.assertEqual(self.cache.active_connections, 0)

    def test_a_socket_cannot_change_its_bridge_id(self):
        with self.connect() as socket:
            socket.send_json(snapshot("home-1", {"light.a": {"state": "on"}}))
            self.assertEqual(socket.receive_json(), {"type": "ack"})
            socket.send_json(snapshot("home-2", {"light.a": {"state": "on"}}))
            with self.assertRaises(WebSocketDisconnect) as closed:
                socket.receive_json()
        self.assertEqual(closed.exception.code, 1008)
        self.assertEqual(self.cache.sizes(), {})

    def test_an_oversize_frame_closes_with_the_too_big_code(self):
        with self.connect() as socket:
            socket.send_text("x" * (MAX_FRAME_BYTES + 1))
            with self.assertRaises(WebSocketDisconnect) as closed:
                socket.receive_json()
        self.assertEqual(closed.exception.code, 1009)
        self.assertEqual(self.cache.sizes(), {})
        self.assertEqual(self.cache.active_connections, 0)

    def test_a_socket_beyond_capacity_is_turned_away(self):
        self.cache.snapshots["home-1"] = (object(), {"light.a": bridge.EntityState(state="on")})
        self.cache.active_connections = MAX_CONNECTIONS
        try:
            self.assertEqual(self.close_code(), 1013)
        finally:
            self.cache.active_connections = 0
        # The bridge already connected keeps its state; the refused one cached nothing.
        self.assertEqual(self.cache.sizes(), {"home-1": 1})


class ConverseTests(ContractTest):
    def setUp(self):
        self.app = public_app()
        self.client = self.make_client(self.app)
        self.turns: list[tuple] = []
        self.enterContext(patch("biflok.api.run_turn", self.run_turn))
        # A model endpoint or an SSE stream would mean the route left the frozen boundary.
        provider = AssertionError("a model endpoint was called")
        self.enterContext(patch("biflok.conversation.answer", side_effect=provider))
        self.enterContext(patch("biflok.conversation.stream_answer", side_effect=provider))

    def answer(self, turn: conversation.Turn) -> conversation.Reply:
        return conversation.Reply(turn_id=turn.turn_id, conversation_id=turn.conversation_id,
                                  text="Fixture reply.")

    async def run_turn(self, turn: conversation.Turn, request, source: str, **options):
        self.turns.append((turn, source, options))
        return self.answer(turn), None

    def post(self, body, headers: dict[str, str] = HEADERS):
        return self.client.post("/v1/converse", json=body, headers=headers)

    def test_an_authenticated_turn_answers_the_frozen_reply_fields(self):
        turn_id = uuid4()
        response = self.post({"text": "What is the fixture?", "turn_id": str(turn_id),
                              "conversation_id": "fixture-conversation"})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertTrue(response.headers["content-type"].startswith("application/json"))
        body = response.json()
        self.assertEqual(set(body), REPLY_KEYS)
        self.assertEqual(body["turn_id"], str(turn_id))
        self.assertEqual(UUID(body["turn_id"]), turn_id)
        self.assertEqual(body["conversation_id"], "fixture-conversation")
        self.assertIsInstance(body["text"], str)
        self.assertIs(body["silent"], False)
        self.assertIsNone(body["earcon"])
        self.assertIsNone(body["volume"])
        self.assertEqual(len(self.turns), 1)
        turn, source, options = self.turns[0]
        self.assertEqual(turn.text, "What is the fixture?")
        self.assertEqual((source, options), ("api", {"allow_home_control": True}))

    def test_a_turn_without_ids_gets_a_fresh_uuid_and_a_null_conversation(self):
        body = self.post({"text": "Hello"}).json()
        self.assertIsNone(body["conversation_id"])
        self.assertIsInstance(body["turn_id"], str)
        UUID(body["turn_id"])
        self.assertEqual([str(turn.turn_id) for turn, _, _ in self.turns], [body["turn_id"]])

    def test_a_quiet_turn_keeps_its_earcon_and_volume(self):
        quiet = conversation.Reply(
            turn_id=uuid4(), conversation_id=None, text="Fixture whisper.", silent=True,
            earcon="sound/fixture-chime.mp3", volume=0.35,
        )
        # A turn the house kept quiet answers with the chirp and the volume it asked for.
        self.answer = lambda turn: quiet.model_copy(update={"turn_id": turn.turn_id})
        body = self.post({"text": "Hey"}).json()
        self.assertEqual(set(body), REPLY_KEYS)
        self.assertIs(body["silent"], True)
        self.assertEqual(body["earcon"], "sound/fixture-chime.mp3")
        self.assertIs(type(body["volume"]), float)
        self.assertEqual(body["volume"], 0.35)

    def test_an_invalid_body_answers_422_with_a_detail(self):
        bodies = {
            "missing text": {},
            "empty text": {"text": ""},
            "blank text": {"text": "   "},
            "overlong text": {"text": "x" * 8193},
            "bad turn id": {"text": "Hello", "turn_id": "not-a-uuid"},
            "unknown assistant": {"text": "Hello", "assistant_id": "nobody"},
            "overlong conversation": {"text": "Hello", "conversation_id": "c" * 256},
            "not an object": [1, 2, 3],
        }
        for name, body in bodies.items():
            with self.subTest(name):
                response = self.post(body)
                self.assertEqual(response.status_code, 422, response.text)
                self.assertEqual(set(response.json()), {"detail"})
                self.assertIsInstance(response.json()["detail"], str)
        self.assertEqual(self.turns, [])

    def test_the_route_needs_the_bearer_key(self):
        for headers in ({}, {"Authorization": "Bearer wrong-fixture-key"}, {"Authorization": f"Basic {KEY}"},
                        {"Authorization": "Bearer"}):
            with self.subTest(headers=headers):
                response = self.post({"text": "Hello"}, headers=headers)
                self.assertEqual(response.status_code, 401, response.text)
                self.assertEqual(set(response.json()), {"detail"})
                self.assertEqual(response.headers.get("www-authenticate"), "Bearer")
        self.assertEqual(self.turns, [])
