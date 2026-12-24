"""Search checks for the recent turns list on the disposable PostgreSQL database."""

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

TRACES = "/admin/api/traces"


@unittest.skipUnless(os.getenv("POSTGRES_DB") == "biflok_tool_test", "requires the disposable test database")
class TraceSearchTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.app = create_app()
        self.engine = create_async_engine(db.database_url())
        self.addAsyncCleanup(self.engine.dispose)
        self.app.state.db = self.engine
        self.app.state.settings = Settings(
            api_key="fixture", primary=Backend(url="http://model.test/v1", model="fixture"),
        )
        self.app.dependency_overrides[auth.session_user] = lambda: {"username": "fixture", "role": "admin"}
        self.api = await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="https://biflok.test",
        ))
        self.token = uuid4().hex[:10]
        self.turns = []
        self.ids = []

    async def asyncTearDown(self):
        async with self.engine.begin() as connection:
            await connection.execute(text("DELETE FROM turns WHERE turn_id = ANY(:turns)"), {"turns": self.turns})

    async def insert(self, **turn):
        turn_id = uuid4()
        async with self.engine.begin() as connection:
            ident = await connection.scalar(text("""
                INSERT INTO turns (turn_id, source, outcome, duration_ms, revision, spans, messages)
                VALUES (:turn_id, :source, :outcome, 12, (SELECT min(id) FROM config_revisions),
                    '[]'::jsonb, CAST(:messages AS json)) RETURNING id
            """), {**turn, "turn_id": turn_id,
                   "messages": json.dumps(turn.get("messages")) if turn.get("messages") is not None else None})
        self.turns.append(turn_id)
        self.ids.append(ident)
        return ident

    async def search(self, **params):
        response = await self.api.get(TRACES, params={"limit": 100, **params})
        self.assertEqual(response.status_code, 200, response.text)
        return [row["id"] for row in response.json()]

    async def test_input_is_the_default_scope(self):
        matching = await self.insert(source="api", outcome="ok", messages={
            "input": f"Switch on the {self.token} lamp", "output": "Done", "progress": [], "silent": False,
        })
        reply = await self.insert(source="api", outcome="ok", messages={
            "input": "Unrelated question", "output": f"The {self.token} lamp is on", "progress": [], "silent": False,
        })

        self.assertIn(matching, await self.search(search=self.token.upper()))
        self.assertNotIn(reply, await self.search(search=self.token))
        self.assertIn(reply, await self.search(search=self.token, scope="output"))
        self.assertNotIn(matching, await self.search(search=self.token, scope="output"))

    async def test_tags_cover_source_outcome_and_context(self):
        silent = await self.insert(source="stream", outcome="ok", messages=None)
        failed = await self.insert(source="api", outcome="model_error", messages={
            "input": "Unrelated question", "output": "", "progress": [], "silent": False,
            "context": {"device_id": f"nimbus-{self.token}"},
        })

        self.assertIn(silent, await self.search(search="streaming turn", scope="tags"))
        self.assertIn(silent, await self.search(search="complete", scope="tags"))
        self.assertNotIn(failed, await self.search(search="complete", scope="tags"))
        self.assertIn(failed, await self.search(search="model error", scope="tags"))
        self.assertIn(failed, await self.search(search=self.token, scope="tags"))
        self.assertNotIn(failed, await self.search(search="person_key", scope="tags"))
        self.assertNotIn(failed, await self.search(search=self.token))

    async def test_paging_and_validation(self):
        older = await self.insert(source="api", outcome="ok", messages={
            "input": f"First {self.token} question", "output": "", "progress": [], "silent": False,
        })
        middle = await self.insert(source="api", outcome="ok", messages={
            "input": f"Second {self.token} question", "output": "", "progress": [], "silent": False,
        })
        newer = await self.insert(source="console", outcome="ok", messages={
            "input": f"Third {self.token} question", "output": "", "progress": [], "silent": False,
        })

        matches = await self.search(search=self.token)
        self.assertEqual([ident for ident in matches if ident in self.ids], [newer, middle, older])
        self.assertEqual(await self.search(search=self.token, before=middle), [older])
        self.assertEqual(await self.search(search="   "), await self.search())

        self.assertEqual((await self.api.get(TRACES, params={"scope": "spans"})).status_code, 422)
        self.assertEqual((await self.api.get(TRACES, params={"search": "x" * 161})).status_code, 422)

    async def test_standing_tasks_can_be_left_out(self):
        heard = await self.insert(source="stream", outcome="ok", messages={
            "input": f"{self.token} lamp", "output": "Done", "progress": [], "silent": False})
        standing = await self.insert(source="agent", outcome="ok", messages={
            "input": f"{self.token} digest", "output": "Done", "progress": [], "silent": False})
        response = await self.api.get(TRACES, params={"limit": 100, "exclude_source": "agent"})
        self.assertEqual(response.status_code, 200, response.text)
        listed = {row["id"] for row in response.json()}
        self.assertIn(heard, listed)
        self.assertNotIn(standing, listed)
        everything = {row["id"] for row in (await self.api.get(TRACES, params={"limit": 100})).json()}
        self.assertTrue({heard, standing} <= everything)

    async def test_the_list_carries_the_message_each_turn_heard(self):
        said = await self.insert(source="api", outcome="ok", messages={
            "input": f"Switch on the {self.token} lamp", "output": "Done", "progress": [], "silent": False,
        })
        quiet = await self.insert(source="stream", outcome="ok", messages=None)

        response = await self.api.get(TRACES, params={"limit": 100})
        self.assertEqual(response.status_code, 200, response.text)
        listed = {row["id"]: row for row in response.json()}
        self.assertEqual(listed[said]["input"], f"Switch on the {self.token} lamp")
        self.assertEqual(listed[said]["output"], "Done")
        self.assertIsNone(listed[quiet]["input"])
        self.assertIsNone(listed[quiet]["output"])
        self.assertEqual(listed[quiet]["origin"], {})

    async def test_the_list_says_where_a_turn_came_from_and_who_wrote_it(self):
        heard = await self.insert(source="stream", outcome="ok", messages={
            "input": f"Is the {self.token} lamp on?", "output": "It is.", "progress": [], "silent": False,
            "context": {
                "satellite_id": "assist_satellite.kitchen_assist_satellite", "area_id": "kitchen",
                "language": "en", "conversation_id": "01M9HW3SMG0364Z3Q5B4HFF0WT",
                "speaker": {"status": "recognized", "id": "hugo", "name": "Hugo"},
                "principal": {"person_key": "hugo", "trust": "verified", "source": "ha_user"},
            },
        })

        response = await self.api.get(TRACES, params={"limit": 100})
        self.assertEqual(response.status_code, 200, response.text)
        listed = {row["id"]: row for row in response.json()}
        origin = listed[heard]["origin"]
        self.assertEqual(origin["satellite"], "assist_satellite.kitchen_assist_satellite")
        self.assertEqual(origin["area"], "kitchen")
        self.assertEqual(origin["person"], "hugo")
        self.assertEqual(origin["trust"], "verified")
        self.assertEqual(origin["voice"], "recognized")
        self.assertEqual(origin["voice_name"], "Hugo")
        self.assertEqual(listed[heard]["output"], "It is.")
