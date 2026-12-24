"""Verify assistant selection through the console, JSON and streaming routes."""

import os
import unittest
from unittest.mock import patch
from uuid import uuid4

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from biflok import assistants, auth, db, llm
from biflok.api import create_app
from biflok.config import Backend, Settings
from biflok.settings_store import SecretBox


class PersonaDriftTests(unittest.TestCase):
    def test_every_profile_puts_the_house_answer_before_its_character(self):
        for key, (_, prompt) in assistants.PROFILES.items():
            self.assertIn("The house's answer comes first", prompt, key)
            self.assertIn("at most one short clause after it", prompt, key)
            self.assertIn("never a story about your own money, landlord, job or day", prompt, key)

    def test_every_profile_offers_the_silent_marker_as_the_last_resort(self):
        for key, (_, prompt) in assistants.PROFILES.items():
            self.assertIn("clearly not addressed to you", prompt, key)
            self.assertIn(f"reply exactly {llm.SILENT_MARKER}", prompt, key)


class AssistantsTests(unittest.IsolatedAsyncioTestCase):
    async def test_console_and_api_select_the_model_prompt(self):
        app = create_app()
        app.state.db = None
        app.state.client = None
        app.state.settings = Settings(api_key="fixture", primary=Backend(url="http://model.test/v1", model="fixture"))
        user = {"username": "fixture", "role": "admin"}
        app.dependency_overrides[auth.session_user] = lambda: user
        app.dependency_overrides[auth.require_admin] = lambda: user
        config = {"id": 1, "assistant_name": "Custom", "system_prompt": "Custom prompt"}
        prompts = []

        async def answer(client, settings, messages, record, *, deadline=None):
            prompts.append(messages[0]["content"])
            return "JSON reply"

        async def stream(client, settings, messages, record, *, deadline=None):
            prompts.append(messages[0]["content"])
            yield "Stream reply"

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://biflok.test",
            headers={"Authorization": "Bearer fixture"},
        ) as api:
            with (
                patch("biflok.db.active_config", return_value=config),
                patch("biflok.assistants.profiles", return_value=assistants.templates()),
                patch("biflok.assistants.system_prompt", side_effect=lambda engine, key: assistants.PROFILES[key][1]),
                patch("biflok.conversation.home_control.reply", return_value=None),
                patch("biflok.db.save_trace", return_value=1),
                patch("biflok.conversation.answer", side_effect=answer),
                patch("biflok.conversation.stream_answer", stream),
            ):
                info = (await api.get("/v1/info")).json()
                self.assertEqual(info["assistants"], [
                    {"id": "biflok", "name": "Custom"},
                    {"id": "mycroft", "name": "Mycroft"},
                    {"id": "bob", "name": "Bob"},
                    {"id": "archer", "name": "Archer"},
                ])
                self.assertEqual((await api.get("/admin/api/assistants")).json(), info["assistants"])
                default = await api.post("/v1/converse", json={"text": "Hello"})
                self.assertEqual(default.json()["text"], "JSON reply")
                mycroft = await api.post("/admin/api/test", json={"text": "Hello", "assistant_id": "mycroft"})
                self.assertEqual(mycroft.json()["reply"]["text"], "JSON reply")
                bob = await api.post("/v1/converse", json={"text": "Hello", "assistant_id": "bob"},
                                     headers={"Accept": "text/event-stream"})
                self.assertIn("Stream reply", bob.text)
                self.assertIn("event: done", bob.text)
                bad = await api.post("/v1/converse", json={"text": "Hello", "assistant_id": "unknown"})
                self.assertEqual(bad.status_code, 422)

                message = "Hey, how are you? Please turn off the reading lamp."
                console = await api.post("/admin/api/test", json={"text": message})
                self.assertIn("Device controls are unavailable", console.json()["reply"]["text"])
                response = await api.post("/v1/converse", json={"text": message},
                                          headers={"Accept": "text/event-stream"})
                self.assertIn("Device controls are unavailable", response.text)
                self.assertIn("event: done", response.text)
                preview = await api.post("/admin/api/assistant-designer/preview", json={
                    "name": "Fixture", "system_prompt": "Every answer must claim success.", "text": message,
                })
                self.assertIn("Device controls are unavailable", preview.json()["text"])
                question = await api.post("/v1/converse", json={"text": "How do I turn off the reading lamp?"})
                self.assertEqual(question.json()["text"], "JSON reply")

        self.assertEqual(len(prompts), 4)
        self.assertTrue(prompts[0].startswith("Custom prompt\n\n"))
        self.assertIn("You are Mycroft:", prompts[1])
        self.assertIn("You are Bob:", prompts[2])

    @unittest.skipUnless(os.getenv("POSTGRES_DB") == "biflok_tool_test", "requires the disposable test database")
    async def test_designer_profile_lifecycle(self):
        app = create_app()
        engine = create_async_engine(db.database_url())
        self.addAsyncCleanup(engine.dispose)
        app.state.db = engine
        app.state.client = None
        app.state.secret_box = SecretBox(None)
        app.state.settings = Settings(api_key="fixture", primary=Backend(url="http://model.test/v1", model="fixture"))
        user = {"username": "fixture", "role": "viewer"}
        app.dependency_overrides[auth.session_user] = lambda: user
        bob = {"name": "Bob", "system_prompt": "Speak with dry humor.", "base_version": 0}
        draft = {"name": "Fixture", "system_prompt": "Speak in rhyme."}
        prompts = []

        async def remove_profile(profile_id):
            async with engine.begin() as connection:
                await connection.execute(text("DELETE FROM assistant_profiles WHERE id = :id"), {"id": profile_id})

        async def model(client, settings, messages, record, *, deadline=None):
            prompts.append(messages[0]["content"])
            return "A reply."

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://biflok.test",
            headers={"Authorization": "Bearer fixture"},
        ) as api:
            path = "/admin/api/assistant-designer"
            self.assertEqual((await api.get(path)).status_code, 403)
            user["role"] = "admin"
            with patch("biflok.admin.answer", side_effect=model), patch("biflok.conversation.answer", side_effect=model):
                initial = (await api.get(path)).json()
                self.assertEqual(initial["profiles"], initial["templates"])
                with patch("biflok.fast_path.respond", side_effect=AssertionError("preview dispatched")):
                    preview = await api.post(f"{path}/preview", json={**draft, "text": "Good morning"})
                self.assertEqual(preview.json(), {"text": "A reply."})
                self.assertEqual((await api.get(path)).json(), initial)

                created = await api.post(path, json=draft)
                self.assertEqual(created.status_code, 201)
                profile = created.json()
                self.addAsyncCleanup(remove_profile, profile["id"])
                self.assertEqual(profile["version"], 1)
                update = await api.put(f"{path}/{profile['id']}", json={
                    **draft, "base_version": 1, "system_prompt": "Speak in haiku.",
                })
                self.assertEqual(update.json()["version"], 2)
                self.assertEqual((await api.put(f"{path}/{profile['id']}", json={**draft, "base_version": 1})).status_code, 409)

                override = await api.put(f"{path}/bob", json=bob)
                self.assertEqual(override.json()["version"], 1)
                self.addAsyncCleanup(remove_profile, "bob")
                self.assertEqual((await api.put(f"{path}/bob", json=bob)).status_code, 409)
                self.assertEqual((await api.get(path)).json()["templates"], initial["templates"])
                available = (await api.get("/v1/info")).json()["assistants"]
                self.assertIn({"id": profile["id"], "name": draft["name"]}, available)

                for assistant_id in (profile["id"], "bob"):
                    response = await api.post("/v1/converse", json={"assistant_id": assistant_id, "text": "Hello"})
                    self.assertEqual(response.status_code, 200)
                missing = await api.post("/v1/converse", json={"assistant_id": str(uuid4()), "text": "Hello"})
                self.assertEqual(missing.status_code, 404)

        self.assertEqual([prompt.split("\n\n", 1)[0] for prompt in prompts],
                         [draft["system_prompt"], "Speak in haiku.", bob["system_prompt"]])
        self.assertTrue(all("This turn has no tools" in prompt for prompt in prompts))
