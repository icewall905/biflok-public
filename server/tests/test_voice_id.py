"""Verify the Voice ID client against Home Assistant templates and the backend API."""

import json
import re
import unittest
from pathlib import Path

import httpx

from biflok import home_control, voice_id
from biflok.settings_store import HomeAssistantSettings

HA = HomeAssistantSettings(url="http://ha.example:8123", token="shared-secret")
SPEAKERS = [
    {"id": "hugo", "name": "Hugo", "threshold": 0.7, "samples": 3, "recordings": 4, "seconds": 9.5},
]


def console(template: str, **kwargs) -> httpx.AsyncClient:
    """A Home Assistant client as the console builds one, with a bearer token and no network."""
    return home_control.client_for(HA, transport=httpx.MockTransport(template), **kwargs)


def backend(answer, url: str = "http://198.51.100.16:10351") -> voice_id.Backend:
    return voice_id.Backend(url, "backend-secret", transport=httpx.MockTransport(answer))


class DeviceTests(unittest.IsolatedAsyncioTestCase):
    async def test_devices_are_read_once_per_device_and_named_from_the_registry(self):
        def answer(request: httpx.Request) -> httpx.Response:
            self.assertEqual((request.method, request.url.path), ("POST", "/api/template"))
            self.assertEqual(request.headers["authorization"], "Bearer shared-secret")
            template = json.loads(request.content)["template"]
            self.assertIn("integration_entities('speaker_id')", template)
            self.assertIn("device_attr(", template)
            return httpx.Response(200, text=json.dumps([
                {"id": "dev2", "name": "Kitchen Speaker ID"},
                {"id": "dev1", "name": "Assist Speaker ID"},
                {"id": None, "name": ""},
                {"id": "dev2", "name": "Kitchen Speaker ID"},
            ]))

        async with console(answer) as client:
            found = await voice_id.devices(client)
        self.assertEqual(found, [
            {"id": "dev1", "name": "Assist Speaker ID"},
            {"id": "dev2", "name": "Kitchen Speaker ID"},
        ])

    async def test_a_failed_or_unreadable_template_is_reported(self):
        def failing(request: httpx.Request) -> httpx.Response:
            return httpx.Response(500, text="boom")

        def unreadable(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, text="not json")

        def unreachable(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("fixture refusal", request=request)

        for handler, message in ((failing, "Home Assistant answered 500 for a template."),
                                 (unreadable, "Home Assistant answered with something unreadable."),
                                 (unreachable, "Could not reach Home Assistant.")):
            async with console(handler) as client:
                with self.assertRaises(voice_id.VoiceIdError) as raised:
                    await voice_id.devices(client)
            self.assertEqual(raised.exception.args[0], message)
            self.assertNotIn("shared-secret", str(raised.exception))


class SatelliteTests(unittest.IsolatedAsyncioTestCase):
    async def test_satellites_come_from_the_entity_list_with_one_area_call(self):
        asked: list[str] = []

        def answer(request: httpx.Request) -> httpx.Response:
            asked.append(request.url.path)
            if request.url.path == "/api/states":
                return httpx.Response(200, json=[
                    {"entity_id": "assist_satellite.office", "state": "idle",
                     "attributes": {"friendly_name": "Office speaker"}},
                    {"entity_id": "light.kitchen", "state": "on", "attributes": {"friendly_name": "Kitchen"}},
                    {"entity_id": "assist_satellite.hall", "state": "idle",
                     "attributes": {"friendly_name": "Hall speaker"}},
                ])
            self.assertEqual((request.method, request.url.path), ("POST", "/api/template"))
            self.assertIn("area_name(", json.loads(request.content)["template"])
            return httpx.Response(200, text=json.dumps([{"entity_id": "assist_satellite.office", "area": "Office"}]))

        async with console(answer) as client:
            found = await voice_id.satellites(client)
        self.assertEqual(asked, ["/api/states", "/api/template"])
        self.assertEqual(found, [
            {"entity_id": "assist_satellite.hall", "name": "Hall speaker", "area": None},
            {"entity_id": "assist_satellite.office", "name": "Office speaker", "area": "Office"},
        ])

    async def test_an_unreadable_entity_list_is_reported(self):
        def answer(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"detail": "not a list"})

        async with console(answer) as client:
            with self.assertRaises(voice_id.VoiceIdError) as raised:
                await voice_id.satellites(client)
        self.assertEqual(raised.exception.args[0], "Could not read the Home Assistant entity list.")


class StatusTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_enrollment_sensor_is_found_by_its_options(self):
        def answer(request: httpx.Request) -> httpx.Response:
            self.assertEqual((request.method, request.url.path), ("POST", "/api/template"))
            template = json.loads(request.content)["template"]
            self.assertIn("device_entities('0d568d0887414acfee821fb0d94674fe')", template)
            self.assertIn("state_attr(e, 'options')", template)
            return httpx.Response(200, text=json.dumps([{
                "entity_id": "sensor.assist_speaker_id_enrollment", "state": "recording",
                "speaker": "hugo", "name": "Hugo", "satellite": "assist_satellite.office",
                "done": 3, "count": 10, "total": 5, "target": 10,
            }]))

        async with console(answer) as client:
            found = await voice_id.status(client, "0d568d0887414acfee821fb0d94674fe")
        self.assertEqual(found, {
            "entity_id": "sensor.assist_speaker_id_enrollment",
            "state": "recording",
            "speaker": "hugo",
            "name": "Hugo",
            "satellite": "assist_satellite.office",
            "done": 3,
            "count": 10,
            "total": 5,
            "target": 10,
        })

    async def test_an_idle_sensor_reports_no_round_and_counts_as_text(self):
        def answer(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, text=json.dumps([{
                "entity_id": "sensor.assist_speaker_id_enrollment", "state": "idle",
                "speaker": None, "name": " ", "satellite": None,
                "done": "0", "count": "0", "total": "0", "target": None,
            }]))

        async with console(answer) as client:
            found = await voice_id.status(client, "dev1")
        self.assertEqual(found["state"], "idle")
        self.assertIsNone(found["speaker"])
        self.assertIsNone(found["name"])
        self.assertEqual((found["done"], found["count"], found["total"]), (0, 0, 0))
        self.assertIsNone(found["target"])

    async def test_an_unknown_entity_or_device_is_reported_without_a_request(self):
        asked: list[str] = []

        def empty(request: httpx.Request) -> httpx.Response:
            asked.append(request.url.path)
            return httpx.Response(200, text="[]")

        async with console(empty) as client:
            with self.assertRaises(voice_id.VoiceIdError) as raised:
                await voice_id.status(client, "dev1")
            self.assertEqual(raised.exception.args[0], "That device has no Speaker ID enrollment sensor.")
            for device in ("../../config", "Device One", "x" * 65, ""):
                with self.assertRaises(voice_id.VoiceIdError) as raised:
                    await voice_id.status(client, device)
                self.assertEqual(raised.exception.args[0], "That is not a Home Assistant device ID.")
        self.assertEqual(asked, ["/api/template"])


class ServiceCallTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_call_asks_for_a_response_and_returns_it(self):
        def answer(request: httpx.Request) -> httpx.Response:
            self.assertEqual(request.method, "POST")
            self.assertEqual(request.url.path, "/api/services/speaker_id/start_enrollment")
            self.assertEqual(request.url.query, b"return_response")
            self.assertEqual(json.loads(request.content), {
                "speaker": "hugo", "name": "Hugo", "count": 10, "satellite": "assist_satellite.office",
            })
            return httpx.Response(200, json={"changed_states": [], "service_response": {"started": True}})

        async with console(answer) as client:
            returned = await voice_id.call(client, "start_enrollment", {
                "speaker": "hugo", "name": "Hugo", "count": 10, "satellite": "assist_satellite.office",
            })
        self.assertEqual(returned, {"started": True})

    async def test_a_service_without_arguments_still_carries_an_empty_body(self):
        def answer(request: httpx.Request) -> httpx.Response:
            self.assertEqual(request.url.path, "/api/services/speaker_id/stop_enrollment")
            self.assertEqual(request.url.query, b"return_response")
            self.assertEqual(json.loads(request.content), {})
            return httpx.Response(200, json={"changed_states": []})

        async with console(answer) as client:
            self.assertIsNone(await voice_id.call(client, "stop_enrollment"))

    async def test_an_unknown_service_is_refused_before_any_request(self):
        asked: list[str] = []

        def answer(request: httpx.Request) -> httpx.Response:
            asked.append(request.url.path)
            return httpx.Response(200, json={})

        async with console(answer) as client:
            with self.assertRaises(voice_id.VoiceIdError):
                await voice_id.call(client, "delete_everything")
        self.assertEqual(asked, [])

    async def test_a_refusal_or_an_unreadable_answer_is_reported(self):
        def refused(request: httpx.Request) -> httpx.Response:
            return httpx.Response(400, text="service not found")

        def unreadable(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, text="not json")

        async with console(refused) as client:
            with self.assertRaises(voice_id.VoiceIdError) as raised:
                await voice_id.call(client, "reset_speaker", {"speaker": "hugo"})
        self.assertEqual(raised.exception.args[0], "Home Assistant answered 400 for the reset_speaker call.")
        async with console(unreadable) as client:
            with self.assertRaises(voice_id.VoiceIdError):
                await voice_id.call(client, "reset_speaker", {"speaker": "hugo"})


class BackendTests(unittest.IsolatedAsyncioTestCase):
    async def test_info_speakers_and_every_write_use_the_documented_paths(self):
        seen: list[tuple[str, str, bytes, dict | None]] = []

        def answer(request: httpx.Request) -> httpx.Response:
            self.assertEqual(request.headers["authorization"], "Bearer backend-secret")
            body = json.loads(request.content) if request.content else None
            seen.append((request.method, request.url.path, request.url.query, body))
            if request.url.path == "/api/info":
                return httpx.Response(200, json={
                    "version": "0.8.0", "model": "wespeaker", "threshold": 0.7, "margin": 0.1,
                    "speakers": 1, "enrollment": None,
                })
            if request.url.path == "/api/speakers":
                return httpx.Response(200, json=SPEAKERS)
            if request.url.path == "/api/calibrate":
                return httpx.Response(200, json={"applied": bool(request.url.query), "rows": []})
            return httpx.Response(200, json=SPEAKERS[0])

        client = backend(answer)
        self.assertEqual((await client.info())["version"], "0.8.0")
        self.assertEqual(await client.speakers(), SPEAKERS)
        self.assertEqual(await client.delete_sample("hugo", 2), SPEAKERS[0])
        self.assertEqual(await client.reset("hugo"), SPEAKERS[0])
        self.assertEqual(await client.delete("hugo"), SPEAKERS[0])
        self.assertEqual(await client.add_last("hugo"), SPEAKERS[0])
        self.assertTrue((await client.calibrate(True))["applied"])
        self.assertFalse((await client.calibrate(False))["applied"])
        self.assertEqual(seen, [
            ("GET", "/api/info", b"", None),
            ("GET", "/api/speakers", b"", None),
            ("DELETE", "/api/speakers/hugo/samples/2", b"", None),
            ("POST", "/api/speakers/hugo/reset", b"", None),
            ("DELETE", "/api/speakers/hugo", b"", None),
            ("POST", "/api/speakers/hugo/samples/last", b"", None),
            ("POST", "/api/calibrate", b"apply=1", None),
            ("POST", "/api/calibrate", b"", None),
        ])

    async def test_a_delete_that_answers_with_no_body_is_not_an_error(self):
        def answer(request: httpx.Request) -> httpx.Response:
            return httpx.Response(204)

        self.assertIsNone(await backend(answer).delete("hugo"))

    async def test_a_url_is_taken_as_the_api_base_and_a_missing_token_is_not_sent(self):
        def answer(request: httpx.Request) -> httpx.Response:
            self.assertEqual(str(request.url), "http://198.51.100.16:10351/api/speakers")
            self.assertNotIn("authorization", request.headers)
            return httpx.Response(200, json=[])

        client = voice_id.Backend("http://198.51.100.16:10351/", None, transport=httpx.MockTransport(answer))
        self.assertEqual(await client.speakers(), [])

    async def test_a_speaker_id_stays_one_path_segment(self):
        def answer(request: httpx.Request) -> httpx.Response:
            self.assertEqual(request.url.raw_path, b"/api/speakers/a%2Fb/reset")
            return httpx.Response(200, json=SPEAKERS[0])

        await backend(answer).reset("a/b")

    async def test_every_failure_is_a_short_message_without_the_token(self):
        def refused(request: httpx.Request) -> httpx.Response:
            return httpx.Response(500, text='{"detail": "backend-secret is wrong"}')

        def unreadable(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, text="not json")

        def unreachable(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("fixture refusal", request=request)

        for handler, message in ((refused, "The speaker ID backend answered 500."),
                                 (unreadable, "The speaker ID backend answered with something unreadable."),
                                 (unreachable, "Could not reach the speaker ID backend.")):
            with self.assertRaises(voice_id.VoiceIdError) as raised:
                await backend(handler).speakers()
            self.assertEqual(raised.exception.args[0], message)
            self.assertNotIn("backend-secret", str(raised.exception))

    async def test_a_shape_the_console_cannot_use_is_refused(self):
        def not_a_list(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"speakers": SPEAKERS})

        def not_an_object(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json=[SPEAKERS[0]])

        with self.assertRaises(voice_id.VoiceIdError):
            await backend(not_a_list).speakers()
        with self.assertRaises(voice_id.VoiceIdError):
            await backend(not_an_object).info()
        with self.assertRaises(voice_id.VoiceIdError):
            await backend(not_an_object).reset("hugo")
        with self.assertRaises(voice_id.VoiceIdError):
            await backend(not_an_object).add_last("hugo")
        with self.assertRaises(voice_id.VoiceIdError):
            await backend(not_an_object).calibrate()
        self.assertEqual(await backend(lambda request: httpx.Response(200, json=[{"id": "x"}, "y"])).speakers(),
                         [{"id": "x"}])

    async def test_a_sample_number_must_be_whole_and_not_negative(self):
        asked: list[str] = []

        def answer(request: httpx.Request) -> httpx.Response:
            asked.append(request.url.path)
            return httpx.Response(200, json=SPEAKERS[0])

        for sample in (-1, "2", 1.5):
            with self.assertRaises(voice_id.VoiceIdError):
                await backend(answer).delete_sample("hugo", sample)
        self.assertEqual(asked, [])


TAG = re.compile(r"\{%.*?%\}|\{\{.*?\}\}")


def literal(template: str) -> str:
    """What a template prints once its tags are gone: the skeleton a reader can check."""
    return TAG.sub("", template)


def unbalanced(text: str) -> bool:
    """Whether the literal text leaves a brace or a bracket open, or closes one it never opened."""
    closing = {"}": "{", "]": "["}
    opened: list[str] = []
    for character in text:
        if character in "{[":
            opened.append(character)
        elif character in closing:
            if not opened or opened.pop() != closing[character]:
                return True
    return bool(opened)


class TemplateTests(unittest.TestCase):
    """Each template prints one object inside one array, tags aside, which is what parses.

    Home Assistant answers with the rendered text and Biflok reads it as JSON, so a brace
    the template forgets is an answer nothing can read. Rendering nothing, the literal text
    left after the tags is checked instead: it is the part that must open and close.
    """

    def test_every_template_prints_one_closed_object_inside_one_array(self):
        for name, template in (
            ("devices", voice_id.DEVICES),
            ("satellites", voice_id.SATELLITE_AREAS),
            ("enrollment", voice_id.enrollment_template("0d568d0887414acfee821fb0d94674fe")),
        ):
            # The commas a loop adds at render time are not part of the shape.
            text = literal(template).replace(",", "")
            self.assertFalse(unbalanced(text), f"{name} leaves a brace open: {text}")
            self.assertTrue(text.startswith("[{"), f"{name} is not an array of objects: {text}")
            self.assertTrue(text.endswith("}]"), f"{name} does not close the object: {text}")
            self.assertEqual((text.count("["), text.count("]"), text.count("{"), text.count("}")),
                             (1, 1, 1, 1), f"{name} is not one object in one array: {text}")

    def test_the_enrollment_object_carries_every_field_the_console_reads(self):
        template = voice_id.enrollment_template("0d568d0887414acfee821fb0d94674fe")
        text = literal(template)
        self.assertTrue(text.startswith('[{"entity_id": '), text)
        self.assertIn('"state": ', text)
        for field in voice_id.TEXT_FIELDS + voice_id.NUMBER_FIELDS:
            self.assertIn(f"'{field}'", template, field)


class SpeakerIdTests(unittest.TestCase):
    def test_a_person_key_becomes_the_id_the_integration_uses(self):
        for text, expected in (
            ("hugo", "hugo"),
            ("Hugo", "hugo"),
            ("Hugo's Office", "hugo_s_office"),
            ("  Mila  ", "mila"),
            ("a-b c", "a_b_c"),
            ("x" * 40, "x" * 32),
            ("...", "person"),
            ("", "person"),
        ):
            self.assertEqual(voice_id.speaker_id_for(text), expected)

    def test_the_module_carries_no_web_framework(self):
        source = Path(voice_id.__file__).read_text(encoding="utf-8")
        self.assertNotIn("fastapi", source.casefold())
