"""Turn labels over HTTP and in the nightly case export, against the disposable database."""

import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from biflok import auth, db, turn_labels
from biflok.api import create_app
from biflok.config import Backend, Settings

TOKEN = "agent-fixture-token-for-the-turn-labels-0123456789"
AGENT = "/agent/api"
LABELS = "/admin/api/turns"
SATELLITE = "assist_satellite.living_room"
COLUMNS = {"turn_id", "label", "labelled_by", "labelled_at"}


@unittest.skipUnless(os.getenv("POSTGRES_DB") == "biflok_tool_test", "requires the disposable test database")
class TurnLabelTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.app = create_app()
        self.engine = create_async_engine(db.database_url())
        self.addAsyncCleanup(self.engine.dispose)
        self.app.state.db = self.engine
        # The console app builds this in its lifespan; home control reads it for a voice turn.
        self.app.state.secret_box = None
        self.app.state.settings = Settings(
            api_key="service-key", agent_token=TOKEN, trace_retain_messages=True,
            primary=Backend(url="http://model.test/v1", model="fixture"),
        )
        self.role = "admin"
        self.app.dependency_overrides[auth.session_user] = lambda: {"username": "fixture", "role": self.role}
        self.api = await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="https://biflok.test",
        ))
        self.turns = []
        self.voice = await self.insert("Oh, there's a guy on the stairs.", satellite=SATELLITE)
        self.typed = await self.insert("Turn off the office lamp")

    async def asyncTearDown(self):
        async with self.engine.begin() as connection:
            await connection.execute(text("DELETE FROM turns WHERE turn_id = ANY(:turns)"), {"turns": self.turns})

    async def insert(self, prompt, *, satellite=None):
        turn_id = uuid4()
        context = {"assistant_id": "mycroft", "device_id": "office"}
        if satellite:
            context["satellite_id"] = satellite
        async with self.engine.begin() as connection:
            ident = await connection.scalar(text("""
                INSERT INTO turns (turn_id, source, outcome, duration_ms, revision, spans, messages)
                VALUES (:turn_id, 'api', 'ok', 12, (SELECT min(id) FROM config_revisions), '[]'::jsonb,
                    CAST(:messages AS json)) RETURNING id
            """), {"turn_id": turn_id, "messages": json.dumps({
                "input": prompt, "output": "Fixture reply", "context": context,
            })})
        self.turns.append(turn_id)
        return ident

    async def label(self, turn_id, verdict):
        return await self.api.put(f"{LABELS}/{turn_id}/label", json={"label": verdict})

    async def test_a_label_is_saved_replaced_and_listed_with_the_turn(self):
        saved = await self.label(self.voice, "overheard")
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertEqual(saved.json()["label"], "overheard")
        self.assertEqual(saved.json()["labelled_by"], "fixture")
        self.assertEqual(saved.json()["turn_id"], self.voice)

        listed = (await self.api.get(f"{AGENT}/turns", headers={"Authorization": f"Bearer {TOKEN}"},
                                     params={"limit": 200})).json()["turns"]
        row = next(turn for turn in listed if turn["id"] == self.voice)
        self.assertEqual((row["label"], row["labelled_by"]), ("overheard", "fixture"))
        self.assertIsNotNone(row["labelled_at"])
        unlabelled = next(turn for turn in listed if turn["id"] == self.typed)
        self.assertIsNone(unlabelled["label"])

        replaced = await self.label(self.voice, "addressed")
        self.assertEqual(replaced.json()["label"], "addressed")
        async with self.engine.connect() as connection:
            rows = await connection.scalar(
                text("SELECT count(*) FROM turn_labels WHERE turn_id = :id"), {"id": self.voice})
        self.assertEqual(rows, 1)

    async def test_the_text_log_names_the_label(self):
        await self.label(self.voice, "overheard")
        report = await self.api.get(f"{AGENT}/turns/{self.voice}", headers={"Authorization": f"Bearer {TOKEN}"},
                                    params={"format": "text"})
        self.assertEqual(report.status_code, 200, report.text)
        self.assertIn("label: overheard by fixture", report.text)
        listing = await self.api.get(f"{AGENT}/turns", headers={"Authorization": f"Bearer {TOKEN}"},
                                     params={"limit": 200, "format": "text"})
        self.assertIn("[overheard]", listing.text)

    async def test_an_unknown_turn_a_bad_label_and_a_viewer_are_refused(self):
        missing = await self.label(2**62, "overheard")
        self.assertEqual(missing.status_code, 404, missing.text)
        invalid = await self.api.put(f"{LABELS}/{self.voice}/label", json={"label": "noise"})
        self.assertEqual(invalid.status_code, 422, invalid.text)
        extra = await self.api.put(f"{LABELS}/{self.voice}/label", json={"label": "overheard", "note": "x"})
        self.assertEqual(extra.status_code, 422, extra.text)
        self.role = "viewer"
        refused = await self.label(self.voice, "overheard")
        self.assertEqual(refused.status_code, 403, refused.text)

    async def test_the_nightly_export_appends_the_labelled_voice_turn_once(self):
        await self.label(self.voice, "overheard")
        await self.label(self.typed, "addressed")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "eval" / "local" / "household-routing-labelled.json"
            self.assertEqual(await turn_labels.export(self.engine, path), 1)
            self.assertEqual(await turn_labels.export(self.engine, path), 0)
            cases = json.loads(path.read_text())
        self.assertEqual(len(cases), 1)
        self.assertEqual(cases[0]["id"], f"turn-{self.voice}")
        self.assertEqual(cases[0]["label"], "overheard")
        self.assertEqual(cases[0]["input"]["text"], "Oh, there's a guy on the stairs.")
        self.assertEqual(cases[0]["input"]["voice"], True)
        self.assertEqual(cases[0]["satellite"], SATELLITE)

    async def said(self, utterance, satellite=SATELLITE):
        response = await self.api.post("/v1/converse", headers={"Authorization": "Bearer service-key"},
                                       json={"text": utterance, "satellite_id": satellite})
        self.assertEqual(response.status_code, 200, response.text)
        async with self.engine.connect() as connection:
            recorded = await connection.scalar(text("""
                SELECT turn_id FROM turns WHERE messages::jsonb ->> 'input' = :text
                    AND messages::jsonb #>> '{context,satellite_id}' = :satellite
                ORDER BY id DESC LIMIT 1
            """), {"text": utterance, "satellite": satellite})
        self.turns.append(recorded)
        return response.json()

    async def test_a_spoken_verdict_labels_the_previous_turn_at_that_satellite(self):
        replied = await self.said("Mycroft, that wasn't for you")
        self.assertEqual(replied["text"], turn_labels.OVERHEARD_REPLY)
        async with self.engine.connect() as connection:
            saved = (await connection.execute(text("""
                SELECT label, labelled_by FROM turn_labels WHERE turn_id = :id
            """), {"id": self.voice})).mappings().first()
        self.assertEqual(dict(saved), {"label": "overheard", "labelled_by": turn_labels.VOICE_ACTOR})

        opposite = await self.said("you should have answered that")
        self.assertEqual(opposite["text"], turn_labels.ADDRESSED_REPLY)
        async with self.engine.connect() as connection:
            self.assertEqual(await connection.scalar(text(
                "SELECT label FROM turn_labels WHERE turn_id = :id"), {"id": self.voice}), "addressed")

    async def test_a_spoken_verdict_does_not_need_a_model(self):
        with patch("biflok.conversation.stream_answer", side_effect=AssertionError("the model was asked")):
            replied = await self.said("that wasn't for you")
        self.assertEqual(replied["text"], turn_labels.OVERHEARD_REPLY)

    async def test_a_satellite_that_has_said_nothing_has_nothing_to_label(self):
        replied = await self.said("that wasn't for you", satellite="assist_satellite.kitchen")
        self.assertEqual(replied["text"], turn_labels.NOTHING_TO_LABEL)

    async def test_a_deleted_turn_takes_its_label_with_it(self):
        await self.label(self.voice, "overheard")
        async with self.engine.begin() as connection:
            await connection.execute(text("DELETE FROM turns WHERE id = :id"), {"id": self.voice})
        async with self.engine.connect() as connection:
            self.assertEqual(await connection.scalar(text("""
                SELECT count(*) FROM turn_labels WHERE turn_id = :id
            """), {"id": self.voice}), 0)

    async def test_the_table_holds_one_label_per_turn(self):
        async with self.engine.connect() as connection:
            columns = {row[0] for row in await connection.execute(text(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_schema = 'public' AND table_name = 'turn_labels'"))}
            check = await connection.scalar(text(
                "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
                "WHERE conname = 'turn_labels_label_check'"))
            link = await connection.scalar(text(
                "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
                "WHERE conname = 'turn_labels_turn_id_fkey'"))
        self.assertEqual(columns, COLUMNS)
        self.assertIn("addressed", check)
        self.assertIn("overheard", check)
        self.assertEqual(link, "FOREIGN KEY (turn_id) REFERENCES turns(id) ON DELETE CASCADE")


if __name__ == "__main__":
    unittest.main()
