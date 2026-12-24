"""Regression tests for the read-only Home Assistant bridge lifecycle."""

import json
from contextlib import ExitStack
from types import SimpleNamespace
import unittest

from fastapi import FastAPI
from pydantic import SecretStr
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from biflok import bridge

KEY = "fixture-bridge-key"
ROUTE = "/v1/bridge"
BRIDGE_ID = "home-1"


def snapshot(bridge_id: str, states: dict[str, str]) -> str:
    return json.dumps({
        "type": "snapshot",
        "bridge_id": bridge_id,
        "states": {entity_id: {"state": state} for entity_id, state in states.items()},
    })


class BridgeTests(unittest.TestCase):
    def setUp(self):
        self.app = FastAPI()
        self.app.state.settings = SimpleNamespace(api_key=SecretStr(KEY))
        self.cache = bridge.BridgeCache()
        self.app.state.bridge = self.cache
        self.app.include_router(bridge.router)
        self.client = self.enterContext(TestClient(self.app))

    def connect(self, authorization: str = f"Bearer {KEY}"):
        headers = {"authorization": authorization} if authorization else {}
        return self.client.websocket_connect(ROUTE, headers=headers)

    def close_code(self, authorization: str = "") -> int:
        with self.assertRaises(WebSocketDisconnect) as closed:
            with self.connect(authorization):
                pass
        return closed.exception.code

    def states(self, bridge_id: str = BRIDGE_ID) -> dict[str, str]:
        return {entity_id: state.state for entity_id, state in self.cache.read(bridge_id).items()}

    def test_unauthenticated_sockets_close_without_a_snapshot(self):
        self.assertEqual(self.close_code(), 1008)
        self.assertEqual(self.close_code(f"Basic {KEY}"), 1008)
        self.assertEqual(self.close_code("Bearer wrong-fixture-key"), 1008)
        self.assertEqual((self.cache.sizes(), self.cache.active_connections), ({}, 0))

    def test_replacement_snapshot_removes_omitted_entities(self):
        with self.connect() as socket:
            socket.send_text(snapshot(BRIDGE_ID, {"light.a": "on", "light.b": "off"}))
            self.assertEqual(socket.receive_json(), {"type": "ack"})
            self.assertEqual(self.states(), {"light.a": "on", "light.b": "off"})
            socket.send_text(snapshot(BRIDGE_ID, {"light.a": "off"}))
            self.assertEqual(socket.receive_json(), {"type": "ack"})
            self.assertEqual(self.states(), {"light.a": "off"})
        self.assertEqual(self.cache.sizes(), {})

    def test_reconnect_with_the_same_bridge_id_takes_ownership(self):
        superseded = ExitStack()
        replacement = ExitStack()
        self.addCleanup(replacement.close)
        self.addCleanup(superseded.close)
        original = superseded.enter_context(self.connect())
        original.send_text(snapshot(BRIDGE_ID, {"light.a": "on"}))
        self.assertEqual(original.receive_json(), {"type": "ack"})
        current = replacement.enter_context(self.connect())
        current.send_text(snapshot(BRIDGE_ID, {"light.b": "on"}))
        self.assertEqual(current.receive_json(), {"type": "ack"})
        self.assertEqual(self.states(), {"light.b": "on"})
        superseded.close()
        self.assertEqual(self.states(), {"light.b": "on"})
        replacement.close()
        self.assertEqual(self.cache.sizes(), {})

    def test_one_socket_cannot_change_its_bridge_id(self):
        with self.connect() as socket:
            socket.send_text(snapshot(BRIDGE_ID, {"light.a": "on"}))
            self.assertEqual(socket.receive_json(), {"type": "ack"})
            socket.send_text(snapshot("home-2", {"light.a": "on"}))
            with self.assertRaises(WebSocketDisconnect) as closed:
                socket.receive_json()
            self.assertEqual(closed.exception.code, 1008)
        self.assertEqual(self.cache.sizes(), {})
