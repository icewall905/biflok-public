"""Pictures in a turn: what the model is sent, what a trace keeps, and the camera tool."""

import base64
import json
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

import httpx
from pydantic import ValidationError

from biflok import images, pipeline
from biflok.conversation import Turn
from biflok.llm import completion_request
from biflok.config import Backend
from biflok.settings_store import HomeAssistantSettings
from biflok.tools.execution import Budget, Decision
from biflok.tools.ha_inspect import CameraArguments, StateArguments, camera_tools, live_tools

JPEG = b"\xff\xd8\xff\xe0fixture-jpeg\xff\xd9"
PICTURE = "data:image/jpeg;base64," + base64.b64encode(JPEG).decode()
STATES = [
    {"entity_id": "camera.hallway", "state": "idle", "attributes": {"friendly_name": "Hallway camera"}},
    {"entity_id": "camera.front_door", "state": "unavailable", "attributes": {"friendly_name": "Front door"}},
    {"entity_id": "camera.garden", "state": "idle", "attributes": {"friendly_name": "Garden"}},
    {"entity_id": "camera.front_door_fluent", "state": "idle", "attributes": {"friendly_name": "Front Door Fluent"}},
    {"entity_id": "climate.roommind_office", "state": "heat", "attributes": {"friendly_name": "Office"}},
    {"entity_id": "sensor.roommind_office_temperature", "state": "20.5",
     "attributes": {"friendly_name": "Office temperature", "unit_of_measurement": "°C"}},
]


class PictureMessageTests(unittest.TestCase):
    def test_a_picture_reaches_the_model_as_a_content_part(self):
        messages = [{"role": "system", "content": "Be brief."},
                    {"role": "user", "content": "What is this?", images.KEY: [PICTURE]}]
        request = completion_request(httpx.AsyncClient(), Backend(url="http://model.test/v1", model="m"),
                                     messages, stream=False)
        sent = json.loads(request.content)["messages"]
        self.assertEqual(sent[0], {"role": "system", "content": "Be brief."})
        self.assertEqual(sent[1]["content"], [
            {"type": "text", "text": "What is this?"},
            {"type": "image_url", "image_url": {"url": PICTURE}},
        ])
        self.assertNotIn(images.KEY, sent[1])
        # The turn's own messages are left as they were, text and all.
        self.assertEqual(messages[1]["content"], "What is this?")

    def test_a_trace_keeps_the_type_and_size_not_the_bytes(self):
        kept = images.stored([{"role": "user", "content": "look", images.KEY: [PICTURE]}])
        self.assertEqual(kept[0][images.KEY], ["[image/jpeg, 0 kB]"])

    def test_a_turn_takes_only_bounded_pictures(self):
        self.assertEqual(Turn(text="what is this", images=[PICTURE]).images, [PICTURE])
        for bad in ("https://example.com/cat.jpg", "data:text/html;base64,PGgxPg==",
                    "data:image/png;base64,not base64!"):
            with self.assertRaises(ValidationError):
                Turn(text="what is this", images=[bad])
        with self.assertRaises(ValidationError):
            Turn(text="what is this", images=[PICTURE] * (images.MAX_IMAGES + 1))

    def test_a_picture_is_refused_when_too_large(self):
        with self.assertRaises(ValueError):
            images.data_url(b"x" * (images.MAX_BYTES + 1), "image/png")


class ToolPictureTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_tool_picture_follows_the_batch_as_a_user_message(self):
        async def invoke(name, values, context, budget):
            images.attach(PICTURE)
            return Decision(status="read", tool=name, data={"entity": "camera.hallway"})

        call = SimpleNamespace(id="call_1", function=SimpleNamespace(name="camera.snapshot",
                                                                     arguments='{"camera": "hallway"}'))
        trace = SimpleNamespace(record=lambda *args, **kwargs: None, diagnostic=lambda *args, **kwargs: None)
        results, outcome = await pipeline.execute([call], executor=SimpleNamespace(invoke=invoke),
                                                  context=None, budget=Budget(), trace=trace)
        self.assertEqual(outcome, "ok")
        self.assertEqual([message["role"] for message in results], ["tool", "user"])
        self.assertEqual(results[1][images.KEY], [PICTURE])
        self.assertNotIn("base64", results[0]["content"])
        # Outside a batch nothing collects pictures, so a stray one goes nowhere.
        self.assertFalse(images.attach(PICTURE))


class CameraTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.requests: list[httpx.Request] = []
        connection = HomeAssistantSettings(url="https://ha.test", token="fixture")
        patcher = patch("biflok.lists.read_connection", AsyncMock(return_value=connection))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.state = SimpleNamespace(db=object(), secret_box=None)

    def answer(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.url.path == "/api/states":
            return httpx.Response(200, json=STATES)
        if request.url.path == "/api/states/sensor.roommind_office_temperature":
            return httpx.Response(200, json=STATES[-1])
        if request.url.path.startswith("/api/states/"):
            return httpx.Response(404, json={"message": "Entity not found."})
        if request.url.path == "/api/template":
            return httpx.Response(200, text=json.dumps([
                {"entity": "camera.front_door_fluent", "area": "Entrance"}, {"entity": "camera.garden", "area": ""}]))
        if request.url.path in {"/api/camera_proxy/camera.hallway", "/api/camera_proxy/camera.front_door_fluent"}:
            return httpx.Response(200, content=JPEG, headers={"content-type": "image/jpeg"})
        return httpx.Response(500)

    async def snapshot(self, camera: str):
        tool = camera_tools(self.state, transport=httpx.MockTransport(self.answer))[0]
        token = images.captured.set([])
        try:
            result = await tool.handler(CameraArguments(camera=camera))
            return result, images.captured.get()
        finally:
            images.captured.reset(token)

    async def test_a_camera_named_by_its_room_is_looked_through(self):
        result, pictures = await self.snapshot("hallway")
        self.assertEqual(result.data["entity"], "camera.hallway")
        self.assertEqual(result.data["picture"], "follows this result")
        self.assertEqual(pictures, [PICTURE])
        proxy = self.requests[-1]
        self.assertEqual(proxy.url.params["width"], "1024")
        self.assertEqual(proxy.headers["Authorization"], "Bearer fixture")

    async def test_an_entity_id_works_too(self):
        result, pictures = await self.snapshot("camera.hallway")
        self.assertEqual(result.data["entity"], "camera.hallway")
        self.assertEqual(len(pictures), 1)

    async def test_a_camera_is_found_by_its_area(self):
        result, pictures = await self.snapshot("entrance")
        self.assertEqual(result.data["entity"], "camera.front_door_fluent")
        self.assertEqual(result.data["area"], "Entrance")
        self.assertEqual(len(pictures), 1)

    async def test_a_working_camera_beats_a_dead_one_of_the_same_name(self):
        result, pictures = await self.snapshot("front door")
        self.assertEqual(result.data["entity"], "camera.front_door_fluent")
        self.assertEqual(len(pictures), 1)

    async def test_an_unavailable_camera_says_so_and_takes_no_picture(self):
        result, pictures = await self.snapshot("camera.front_door")
        self.assertEqual(result.data["reason"], "camera_unavailable")
        self.assertEqual(pictures, [])

    async def test_an_unknown_camera_lists_the_cameras_there_are(self):
        result, pictures = await self.snapshot("attic")
        self.assertEqual(result.data["reason"], "no_such_camera")
        self.assertEqual([row["entity"] for row in result.data["cameras"]],
                         ["camera.hallway", "camera.front_door", "camera.garden", "camera.front_door_fluent"])
        self.assertEqual(pictures, [])

    async def test_a_broken_snapshot_is_reported_not_raised(self):
        result, pictures = await self.snapshot("garden")
        self.assertEqual(result.data["reason"], "snapshot_failed")
        self.assertEqual(pictures, [])

    async def test_only_a_known_person_may_look(self):
        tool = camera_tools(self.state)[0]
        self.assertEqual(tool.roles, frozenset({"adult", "child"}))

    async def test_a_guessed_entity_gets_the_real_ones_to_pick_from(self):
        tools = {tool.id: tool for tool in live_tools(self.state, transport=httpx.MockTransport(self.answer))}
        result = await tools["ha.state"].handler(StateArguments(entity="climate.office"))
        self.assertIs(result.data["found"], False)
        self.assertEqual(result.data["similar"][0]["entity"], "climate.roommind_office")


class MatrixPictureTests(unittest.IsolatedAsyncioTestCase):
    def sync(self, *events) -> dict:
        return {"rooms": {"join": {"!room:test": {
            "summary": {"m.joined_member_count": 2},
            "timeline": {"events": [{"type": "m.room.message", "sender": "@ice:test", "event_id": f"$e{index}",
                                     "content": content} for index, content in enumerate(events)]}}}}}

    def test_a_picture_is_read_with_or_without_its_caption(self):
        from biflok.matrix_bot import messages
        found = messages(self.sync(
            {"msgtype": "m.image", "body": "IMG_2041.jpg", "url": "mxc://test/abc"},
            {"msgtype": "m.image", "body": "Is this ripe?", "filename": "pear.jpg", "url": "mxc://test/def"},
            {"msgtype": "m.text", "body": "Can you see the image?"},
            {"msgtype": "m.image", "body": "x.png", "url": "https://elsewhere/x.png"},
        ), "@bot:test")
        self.assertEqual([(item.body, item.image) for item in found], [
            ("", "mxc://test/abc"), ("Is this ripe?", "mxc://test/def"), ("Can you see the image?", None)])

    async def test_a_picture_sent_alone_goes_with_the_next_question(self):
        from biflok.matrix_bot import MatrixLoop, Message
        loop = MatrixLoop(SimpleNamespace(state=SimpleNamespace()))
        alone = Message("!room:test", "$1", "@ice:test", "", (), False, image="mxc://test/abc")
        loop.hold_picture(alone)
        question = Message("!room:test", "$2", "@ice:test", "Can you see the image?", (), False)
        other = Message("!room:test", "$3", "@someone:test", "And mine?", (), False)
        self.assertEqual(loop.take_pictures(other), [])
        self.assertEqual(loop.take_pictures(question), ["mxc://test/abc"])
        # Used once: the next question is about something else.
        self.assertEqual(loop.take_pictures(question), [])

    async def test_a_picture_is_fetched_as_a_thumbnail_first(self):
        from biflok.matrix_bot import MatrixLoop
        seen = []

        def answer(request):
            seen.append(request.url.path)
            if "/thumbnail/" in request.url.path:
                return httpx.Response(404)
            return httpx.Response(200, content=JPEG, headers={"content-type": "image/jpeg"})

        loop = MatrixLoop(SimpleNamespace(state=SimpleNamespace()))
        async with httpx.AsyncClient(base_url="https://matrix.test", transport=httpx.MockTransport(answer)) as client:
            self.assertEqual(await loop.picture(client, "mxc://test/abc"), PICTURE)
            self.assertIsNone(await loop.picture(client, "https://elsewhere/x.png"))
        self.assertEqual(seen, ["/_matrix/client/v1/media/thumbnail/test/abc",
                                "/_matrix/client/v1/media/download/test/abc"])
