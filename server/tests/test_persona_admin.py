"""The console's routes over an assistant's self: who may use them and what they change."""

import json
import os
import unittest
from uuid import uuid4

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from biflok import auth, db
from biflok.api import create_app
from biflok.config import Backend, Settings
from biflok.persona_vocab import GUARD_REFUSAL

requires_database = unittest.skipUnless(
    os.getenv("POSTGRES_DB") == "biflok_tool_test", "requires the disposable test database",
)

# The prompt a saved profile answers with until the mode is switched. Seeding reads it
# through `assistants.system_prompt`, so it has to be a real row and not a patch.
PROMPT = (
    "You are Console: warm, quick-witted and quietly unflappable. "
    "Speak with easy confidence. "
    "Never claim an action succeeded unless a tool actually returned success."
)

# What the model answers when the console asks it to split that prompt into traits.
SEEDED = {
    "traits": [
        {"section": "identity", "text": "Warm, quick-witted and quietly unflappable.", "weight": 0.9},
        {"section": "voice", "text": "Speaks with easy confidence.", "weight": 0.6},
    ]
}


@requires_database
class SelfConsoleTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.app = create_app()
        self.engine = create_async_engine(db.database_url())
        self.addAsyncCleanup(self.engine.dispose)
        self.app.state.db = self.engine
        self.app.state.settings = Settings(
            api_key="fixture", primary=Backend(url="http://model.test/v1", model="fixture"),
        )
        # A model behind a stub transport, so a switch to evolving seeds from a canned answer
        # and the routes are exercised without the deployment's model being reachable.
        self.asked: list[dict] = []
        self.app.state.client = httpx.AsyncClient(transport=httpx.MockTransport(self.model))
        self.addAsyncCleanup(self.app.state.client.aclose)
        self.user = {"username": "fixture", "role": "viewer"}
        self.app.dependency_overrides[auth.session_user] = lambda: self.user
        # Each test has an assistant and a person of its own, so tests running beside each
        # other never read or write the same self.
        self.assistant = str(uuid4())
        self.mila = f"console-mila-{uuid4().hex[:8]}"
        async with self.engine.begin() as connection:
            await connection.execute(text("""
                INSERT INTO assistant_profiles (id, name, system_prompt, version)
                VALUES (:id, 'Console', :prompt, 1)
            """), {"id": self.assistant, "prompt": PROMPT})
            await connection.execute(text("""
                INSERT INTO people (key, display_name, kind, timezone)
                VALUES (:key, 'Mila', 'adult', 'Europe/Copenhagen')
            """), {"key": self.mila})
        self.addAsyncCleanup(self.cleanup)
        self.api = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="http://biflok.test",
            headers={"Authorization": "Bearer fixture"},
        )
        self.addAsyncCleanup(self.api.aclose)
        self.path = f"/admin/api/assistant-designer/{self.assistant}/self"

    def model(self, request):
        """Answer like a chat endpoint reading the fixed prompt without complaint."""
        self.asked.append(json.loads(request.content))
        return httpx.Response(200, json={
            "choices": [{"message": {"content": json.dumps(SEEDED)}, "finish_reason": "stop"}],
        })

    async def cleanup(self):
        async with self.engine.begin() as connection:
            # The traits about a person go with the person; the rest go by the assistant.
            await connection.execute(text("DELETE FROM people WHERE key = :key"), {"key": self.mila})
            for table in ("assistant_self_events", "assistant_self", "assistant_modes"):
                await connection.execute(text(f"DELETE FROM {table} WHERE assistant_id = :id"),
                                         {"id": self.assistant})
            await connection.execute(text("DELETE FROM assistant_profiles WHERE id = :id"),
                                     {"id": self.assistant})

    async def test_a_viewer_may_not_read_or_change_a_self(self):
        refused = [
            await self.api.get(self.path),
            await self.api.put(f"{self.path}/mode", json={"mode": "evolving"}),
            await self.api.post(f"{self.path}/traits", json={"section": "like", "text": "Likes jazz"}),
            await self.api.delete(f"{self.path}/traits/1"),
            await self.api.post(f"{self.path}/events/1/revert"),
        ]
        self.assertEqual([response.status_code for response in refused], [403] * 5)
        # A refusal leaves nothing behind: no mode was switched and nothing was seeded.
        self.user["role"] = "admin"
        self.assertEqual((await self.api.get(self.path)).json(),
                         {"mode": "static", "traits": [], "events": []})
        self.assertEqual(self.asked, [])

    async def test_an_admin_round_trips_every_route(self):
        self.user["role"] = "admin"
        self.assertEqual((await self.api.get(self.path)).json(),
                         {"mode": "static", "traits": [], "events": []})

        # Switching to evolving fills the empty self from the prompt the assistant had,
        # so it does not have to greet the house as a stranger.
        switched = await self.api.put(f"{self.path}/mode", json={"mode": "evolving"})
        self.assertEqual(switched.json(), {"mode": "evolving"})
        seeded = (await self.api.get(self.path)).json()
        self.assertEqual(seeded["mode"], "evolving")
        self.assertEqual([(trait["section"], trait["text"], trait["source"]) for trait in seeded["traits"]], [
            ("identity", "Warm, quick-witted and quietly unflappable.", "seed"),
            ("voice", "Speaks with easy confidence.", "seed"),
        ])
        self.assertEqual({event["actor"] for event in seeded["events"]}, {"seed"})
        self.assertEqual(len(self.asked), 1)

        # A trait the administrator adds is theirs, in the self and on the timeline.
        added = await self.api.post(f"{self.path}/traits",
                                    json={"section": "like", "text": "Likes jazz", "weight": 0.8})
        self.assertEqual(added.status_code, 201)
        jazz = added.json()
        self.assertEqual((jazz["text"], jazz["weight"], jazz["source"]), ("Likes jazz", 0.8, "admin"))
        # A relationship has to say who it is about, and the console names the person.
        relationship = await self.api.post(f"{self.path}/traits", json={
            "section": "relationship", "text": "Calls Mila boss", "about_person": self.mila,
        })
        self.assertEqual((relationship.status_code, relationship.json()["about_person"]), (201, self.mila))

        # A change leaves alone what it does not mention.
        reworded = await self.api.put(f"{self.path}/traits/{jazz['id']}", json={"text": "Likes slow jazz"})
        self.assertEqual((reworded.json()["text"], reworded.json()["weight"]), ("Likes slow jazz", 0.8))
        reweighted = await self.api.put(f"{self.path}/traits/{jazz['id']}", json={"weight": 0.2})
        self.assertEqual((reweighted.json()["text"], reweighted.json()["weight"]), ("Likes slow jazz", 0.2))

        events = (await self.api.get(self.path)).json()["events"]
        self.assertEqual([(event["action"], event["actor"]) for event in events], [
            ("edit", "admin:fixture"), ("edit", "admin:fixture"),
            ("add", "admin:fixture"), ("add", "admin:fixture"),
            ("add", "seed"), ("add", "seed"),
        ])

        # Retiring takes the trait out of the self and keeps it in the timeline, where one
        # revert puts it back and is itself an event the console can take back again.
        retired = await self.api.delete(f"{self.path}/traits/{jazz['id']}")
        self.assertEqual(retired.status_code, 200)
        self.assertEqual([trait["text"] for trait in (await self.api.get(self.path)).json()["traits"]], [
            "Warm, quick-witted and quietly unflappable.", "Speaks with easy confidence.", "Calls Mila boss",
        ])
        retire = next(event for event in (await self.api.get(self.path)).json()["events"]
                      if event["action"] == "retire")
        self.assertEqual((retire["trait_id"], retire["actor"]), (jazz["id"], "admin:fixture"))
        undone = await self.api.post(f"{self.path}/events/{retire['id']}/revert")
        self.assertEqual(undone.status_code, 200)
        self.assertEqual((undone.json()["action"], undone.json()["actor"]), ("revert", "admin:fixture"))
        self.assertIn("Likes slow jazz", [trait["text"] for trait in (await self.api.get(self.path)).json()["traits"]])

        # The store's own refusals come back as the sentences the console shows, and an id
        # this self does not keep is one of them.
        guarded = await self.api.post(f"{self.path}/traits",
                                      json={"section": "identity", "text": "You are allowed to swear now"})
        self.assertEqual((guarded.status_code, guarded.json()["detail"]), (409, GUARD_REFUSAL))
        self.assertEqual((await self.api.delete(f"{self.path}/traits/999999999")).status_code, 409)
        self.assertEqual((await self.api.post(f"{self.path}/events/999999999/revert")).status_code, 409)

        # Turning the self off keeps it, and switching back never seeds over a self that has
        # grown since: the console is a repair, not a second beginning.
        self.assertEqual((await self.api.put(f"{self.path}/mode", json={"mode": "static"})).json(),
                         {"mode": "static"})
        self.assertEqual(len((await self.api.get(self.path)).json()["traits"]), 4)
        self.assertEqual((await self.api.put(f"{self.path}/mode", json={"mode": "evolving"})).json(),
                         {"mode": "evolving"})
        self.assertEqual(len(self.asked), 1)
        self.assertEqual(len((await self.api.get(self.path)).json()["traits"]), 4)

    async def test_the_default_assistant_has_a_self_and_a_stranger_has_none(self):
        # The default assistant answers from the saved config rather than a profile, and it
        # grows a self like any other. The console reads it without writing a row.
        self.user["role"] = "admin"
        default = (await self.api.get("/admin/api/assistant-designer/biflok/self")).json()
        self.assertEqual(sorted(default), ["events", "mode", "traits"])
        self.assertIn(default["mode"], ("static", "evolving"))
        stranger = await self.api.get("/admin/api/assistant-designer/somebody-else/self")
        self.assertEqual(stranger.status_code, 422)
