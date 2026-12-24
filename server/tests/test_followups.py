"""Follow-up marks on retained turns against the disposable PostgreSQL database."""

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
FOLLOWUPS = "/admin/api/followups"


@unittest.skipUnless(os.getenv("POSTGRES_DB") == "biflok_tool_test", "requires the disposable test database")
class FollowupTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.app = create_app()
        self.engine = create_async_engine(db.database_url())
        self.addAsyncCleanup(self.engine.dispose)
        self.app.state.db = self.engine
        self.app.state.settings = Settings(
            api_key="fixture", primary=Backend(url="http://model.test/v1", model="fixture"),
        )
        self.role = "admin"
        self.app.dependency_overrides[auth.session_user] = lambda: {"username": "fixture", "role": self.role}
        self.api = await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="https://biflok.test",
        ))
        self.turns = []
        self.first = await self.insert("Turn the office lights on")
        self.second = await self.insert("What is the weather tomorrow?")

    async def asyncTearDown(self):
        async with self.engine.begin() as connection:
            await connection.execute(text("DELETE FROM turns WHERE turn_id = ANY(:turns)"), {"turns": self.turns})

    async def insert(self, prompt):
        turn_id = uuid4()
        async with self.engine.begin() as connection:
            ident = await connection.scalar(text("""
                INSERT INTO turns (turn_id, source, outcome, duration_ms, revision, spans, messages)
                VALUES (:turn_id, 'api', 'ok', 12, (SELECT min(id) FROM config_revisions), '[]'::jsonb,
                    CAST(:messages AS json)) RETURNING id
            """), {"turn_id": turn_id, "messages": json.dumps({
                "input": prompt, "output": "Fixture reply", "progress": [], "silent": False,
            })})
        self.turns.append(turn_id)
        return ident

    async def listing(self):
        response = await self.api.get(FOLLOWUPS)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.headers["cache-control"], "no-store")
        return response.json()

    async def test_mark_comment_list_and_unmark(self):
        marked = await self.api.put(f"{TRACES}/{self.first}/followup", json={"comment": "Lights state was wrong."})
        self.assertEqual(marked.status_code, 200, marked.text)
        self.assertEqual(marked.json()["comment"], "Lights state was wrong.")
        self.assertEqual(marked.json()["created_by"], "fixture")
        self.assertEqual(marked.json()["turn_id"], self.first)

        row = next(item for item in await self.listing() if item["id"] == self.first)
        self.assertEqual(row["comment"], "Lights state was wrong.")
        self.assertEqual(row["marked_by"], "fixture")
        self.assertEqual(row["input"], "Turn the office lights on")
        self.assertEqual(row["output"], "Fixture reply")

        detail = (await self.api.get(f"{TRACES}/{self.first}")).json()
        self.assertEqual(detail["followup"]["comment"], "Lights state was wrong.")

        rows = (await self.api.get(TRACES, params={"limit": 100})).json()
        self.assertEqual(next(row for row in rows if row["id"] == self.first)["followup"]["created_by"], "fixture")
        self.assertIsNone(next(row for row in rows if row["id"] == self.second)["followup"])

        cleared = await self.api.put(f"{TRACES}/{self.first}/followup", json={"comment": "   "})
        self.assertIsNone(cleared.json()["comment"])
        self.assertIsNone(next(item for item in await self.listing() if item["id"] == self.first)["comment"])

        removed = await self.api.delete(f"{TRACES}/{self.first}/followup")
        self.assertEqual(removed.status_code, 204)
        self.assertEqual((await self.api.get(f"{TRACES}/{self.first}")).json()["followup"], None)
        self.assertNotIn(self.first, [item["id"] for item in await self.listing()])
        self.assertEqual((await self.api.delete(f"{TRACES}/{self.first}/followup")).status_code, 204)

    async def test_newest_mark_comes_first_and_marks_are_removable(self):
        await self.api.put(f"{TRACES}/{self.first}/followup", json={})
        await self.api.put(f"{TRACES}/{self.second}/followup", json={})
        ids = [item["id"] for item in await self.listing()]
        self.assertLess(ids.index(self.second), ids.index(self.first))
        await self.api.delete(f"{TRACES}/{self.second}/followup")
        self.assertEqual([item["id"] for item in await self.listing()], [self.first])

    async def test_missing_turn_bounded_comment_and_viewer_access(self):
        self.assertEqual((await self.api.put(f"{TRACES}/0/followup", json={})).status_code, 422)
        self.assertEqual((await self.api.put(f"{TRACES}/{2**63 - 1}/followup", json={})).status_code, 404)
        self.assertEqual((await self.api.put(
            f"{TRACES}/{self.first}/followup", json={"comment": "x" * 1001},
        )).status_code, 422)
        self.role = "viewer"
        self.assertEqual((await self.api.get(FOLLOWUPS)).status_code, 403)
        self.assertEqual((await self.api.put(f"{TRACES}/{self.first}/followup", json={})).status_code, 403)
        self.assertEqual((await self.api.delete(f"{TRACES}/{self.first}/followup")).status_code, 403)
