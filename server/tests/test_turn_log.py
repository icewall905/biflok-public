"""Verify retained turn messages, the transcript rows a turn writes, and the detail endpoint."""

import asyncio
from contextlib import aclosing
import json
import os
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from biflok import auth, conversation, db, memory_v2_settings
from biflok.api import create_app
from biflok.config import Backend, Settings
from biflok.conversation_settings import ConversationSettings
from biflok.db import database_url
from biflok.identity import Principal


class TurnLogTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.app = create_app()
        self.app.state.db = None
        self.app.state.client = None
        self.app.state.settings = Settings(
            api_key="fixture", primary=Backend(url="http://model.test/v1", model="fixture"),
        )
        self.role = "admin"
        self.app.dependency_overrides[auth.session_user] = lambda: {"username": "fixture", "role": self.role}
        self.api = await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="https://biflok.test",
        ))

    async def test_console_opt_in_and_global_stream_retention(self):
        async def answer(*args, **kwargs):
            yield "Fixture"
            yield " reply"

        with (
            patch("biflok.db.active_config", return_value={"id": 0, "system_prompt": "Fixture"}),
            patch("biflok.db.save_trace", return_value=7) as save,
            patch("biflok.conversation.answer", return_value="Fixture reply"),
            patch("biflok.conversation.stream_answer", answer),
        ):
            response = await self.api.post("/admin/api/test", json={"text": "Question"})
            self.assertEqual(response.status_code, 200, response.text)
            self.assertIsNone(save.call_args.args[1]["messages"])
            response = await self.api.post("/admin/api/test", json={"text": "Question", "retain_messages": True})
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(save.call_args.args[1]["messages"]["output"], "Fixture reply")
            self.app.state.settings.trace_retain_messages = True
            response = await self.api.post("/v1/converse", json={"text": "Question", "language": "en"}, headers={
                "Authorization": "Bearer fixture", "Accept": "text/event-stream",
            })
            self.assertEqual(response.status_code, 200, response.text)
            self.assertIn('"trace_id": 7', response.text)
            messages = save.call_args.args[1]["messages"]
            self.assertEqual((messages["input"], messages["output"]), ("Question", "Fixture reply"))
            self.assertEqual(messages["context"]["language"], "en")
            self.assertEqual(messages["models"], {"primary": "fixture"})

    async def test_trace_search_scope_and_validation(self):
        with patch("biflok.db.traces", return_value=[]) as traces:
            response = await self.api.get("/admin/api/traces", params={"search": "  office  ", "scope": "output"})
            self.assertEqual(response.json(), [])
            traces.assert_awaited_with(None, 25, 2**63 - 1, "office", "output", silent=None, route_reason=None, labelled=None, source=None, exclude_source=None)
            response = await self.api.get("/admin/api/traces", params={"search": "   "})
            self.assertEqual(response.status_code, 200)
            traces.assert_awaited_with(None, 25, 2**63 - 1, None, "input", silent=None, route_reason=None, labelled=None, source=None, exclude_source=None)
            self.assertEqual((await self.api.get("/admin/api/traces", params={"scope": "spans"})).status_code, 422)
            self.assertEqual((await self.api.get("/admin/api/traces", params={"search": "x" * 161})).status_code, 422)

    async def test_trace_source_filter_is_forwarded_with_the_page_cursor(self):
        with patch("biflok.db.traces", return_value=[]) as traces:
            response = await self.api.get("/admin/api/traces", params={"source": "agent", "before": 42})
            self.assertEqual(response.status_code, 200)
            traces.assert_awaited_once_with(None, 25, 42, None, "input", silent=None,
                                            route_reason=None, labelled=None, source="agent", exclude_source=None)
            invalid = await self.api.get("/admin/api/traces", params={"source": "agent;bad"})
            self.assertEqual(invalid.status_code, 422)
        self.role = "viewer"
        self.assertEqual((await self.api.get("/admin/api/traces?source=agent")).status_code, 403)

    async def test_dashboards_carry_the_noise_gate_for_the_window(self):
        with (patch("biflok.telemetry.turn_summary", return_value={}),
              patch("biflok.telemetry.stage_summary", return_value=[]),
              patch("biflok.telemetry.noise_counters", return_value={"silent_turns": 3}) as noise):
            response = await self.api.get("/admin/api/dashboards", params={"days": 7})
        self.assertEqual(response.json()["noise"], {"silent_turns": 3})
        noise.assert_awaited_with(None, hours=168)

    async def test_status_names_the_routing_model_and_the_channels(self):
        self.app.state.configured_tools, self.app.state.tool_errors = [], []
        latency = {"hours": 24, "samples": 4, "failures": 1, "p95_ms": 820.0}
        channels = {"degraded": [{"channel": "matrix"}], "refusing": []}
        with (patch("biflok.workbench_data.rows", return_value=[{"version_num": "0031"}]),
              patch("biflok.admin.get_routing_revision", return_value={"id": 3}),
              patch("biflok.telemetry.routing_model_latency", return_value=latency),
              patch("biflok.notify.public_channels", return_value=channels)):
            body = (await self.api.get("/admin/api/workbench/status")).json()
            self.assertEqual(body["routing_model"], {"backend": "primary", "model": "fixture", **latency})
            self.assertEqual(body["channels"], channels)
            self.app.state.settings.routing = Backend(url="http://router.test/v1", model="small")
            body = (await self.api.get("/admin/api/workbench/status")).json()
            self.assertEqual((body["routing_model"]["backend"], body["routing_model"]["model"]), ("routing", "small"))

    async def test_trace_noise_filters(self):
        with patch("biflok.db.traces", return_value=[]) as traces:
            response = await self.api.get("/admin/api/traces", params={
                "silent": "true", "route_reason": "classifier_ignore", "labelled": "false"})
            self.assertEqual(response.status_code, 200, response.text)
            traces.assert_awaited_with(None, 25, 2**63 - 1, None, "input", silent=True,
                                       route_reason="classifier_ignore", labelled=False, source=None, exclude_source=None)
            self.assertEqual((await self.api.get("/admin/api/traces", params={"route_reason": "x;drop"})).status_code,
                             422)

    async def test_trace_detail_permissions_and_missing_turn(self):
        with (patch("biflok.db.trace_detail", return_value={"id": 7, "messages": None}) as detail,
              patch("biflok.followups.for_trace", return_value=None) as followup):
            response = await self.api.get("/admin/api/traces/7")
            self.assertEqual(response.json(), {"id": 7, "messages": None, "followup": None})
            self.assertEqual(response.headers["cache-control"], "no-store")
            detail.assert_awaited_with(None, 7, include_messages=True)
            followup.assert_awaited_with(None, 7)
            self.role = "viewer"
            response = await self.api.get("/admin/api/traces/7")
            self.assertEqual(response.status_code, 403)
            detail.assert_awaited_once()
            followup.assert_awaited_once()
            self.role = "admin"
            detail.return_value = None
            self.assertEqual((await self.api.get("/admin/api/traces/8")).status_code, 404)
            followup.assert_awaited_once()


DATABASE = os.getenv("POSTGRES_DB") == "biflok_tool_test"
ASSISTANT = "mycroft"


@unittest.skipUnless(DATABASE, "requires the disposable test database")
class TurnTranscriptTests(unittest.IsolatedAsyncioTestCase):
    """One transcript row per turn while memory v2 is on, and none while it is off."""

    async def asyncSetUp(self):
        self.engine = create_async_engine(database_url())
        self.addAsyncCleanup(self.engine.dispose)
        suffix = uuid4().hex[:8]
        self.person = f"fixture-{suffix}"
        self.satellite = f"assist_satellite.fixture_{suffix}"
        self.room = f"!fixture-{suffix}:example.org"
        self.reply = "Fixture reply"
        self.addAsyncCleanup(self.remove_rows)
        self.addAsyncCleanup(memory_v2_settings.invalidate)
        self.state = SimpleNamespace(
            db=self.engine, client=None, background=set(),
            settings=Settings(api_key="fixture", primary=Backend(url="http://model.test/v1", model="fixture")),
            recent_turns=SimpleNamespace(reply=lambda *args: None),
        )
        self.request = SimpleNamespace(app=SimpleNamespace(state=self.state))

    async def remove_rows(self):
        async with self.engine.begin() as connection:
            await connection.execute(text("""
                DELETE FROM conversation_turns
                WHERE person_key = :person OR satellite_id = :satellite OR room_id = :room
            """), {"person": self.person, "satellite": self.satellite, "room": self.room})
            await connection.execute(text("DELETE FROM settings WHERE key = 'memory_v2'"))

    async def switch(self, enabled: bool) -> None:
        """Turn memory v2 on or off the way the console would, for the turns of this test."""
        async with self.engine.begin() as connection:
            await connection.execute(text("""
                INSERT INTO settings (key, value, updated_by) VALUES ('memory_v2', CAST(:value AS jsonb), 'fixture')
                ON CONFLICT (key) DO UPDATE SET
                    value = EXCLUDED.value, updated_at = now(), updated_by = EXCLUDED.updated_by
            """), {"value": json.dumps({"enabled": enabled})})
        memory_v2_settings.invalidate()

    async def rows(self, turn_id) -> list[dict]:
        async with self.engine.connect() as connection:
            stored = await connection.execute(text("""
                SELECT turn_id, assistant_id, person_key, trust, thread_key, channel, source,
                    satellite_id, room_id, user_text, reply_text, kind
                FROM conversation_turns WHERE turn_id = :turn_id ORDER BY id
            """), {"turn_id": turn_id})
            return [dict(row) for row in stored.mappings()]

    def asked(self, *, satellite=None, conversation_id=None) -> conversation.Turn:
        turn = conversation.Turn(text="Question", assistant_id="biflok", conversation_id=conversation_id,
                                 satellite_id=satellite)
        turn._principal = Principal(person_key=self.person, trust="recognized", source="speaker_id", kind="adult")
        turn._persona = ASSISTANT
        return turn

    def prepared(self, preferences: ConversationSettings | None = None):
        async def prepare(trace, turn, request, **kwargs):
            return 1, [{"role": "system", "content": "Fixture."}], preferences or ConversationSettings(), None

        return patch.object(conversation.TurnTrace, "prepare", prepare)

    def answering(self, reply: str | None = None):
        return patch("biflok.conversation.answer", AsyncMock(return_value=reply or self.reply))

    async def test_source_filter_returns_older_matching_turns_before_paginating(self):
        turn_ids = [uuid4(), uuid4(), uuid4()]

        async def cleanup():
            async with self.engine.begin() as connection:
                await connection.execute(text("DELETE FROM turns WHERE turn_id = ANY(:ids)"), {"ids": turn_ids})

        self.addAsyncCleanup(cleanup)
        async with self.engine.begin() as connection:
            revision = await connection.scalar(text("SELECT id FROM config_revisions ORDER BY id LIMIT 1"))
            inserted = []
            for turn_id, source in zip(turn_ids, ("agent", "agent", "console"), strict=True):
                inserted.append(await connection.scalar(text("""
                    INSERT INTO turns (turn_id, source, outcome, duration_ms, revision, spans)
                    VALUES (:turn_id, :source, 'ok', 10, :revision, '[]') RETURNING id
                """), {"turn_id": turn_id, "source": source, "revision": revision}))
        latest = await db.traces(self.engine, 1, inserted[2] + 1, source="agent")
        self.assertEqual([row["id"] for row in latest], [inserted[1]])
        older = await db.traces(self.engine, 1, inserted[1], source="agent")
        self.assertEqual([row["id"] for row in older], [inserted[0]])

    async def test_a_console_turn_is_one_row_in_the_profiles_own_thread(self):
        await self.switch(True)
        turn = self.asked(conversation_id="console:fixture")
        with (self.prepared(), patch("biflok.db.save_trace", AsyncMock(return_value=7)),
              self.answering(), patch("biflok.conversation.direct_reply", AsyncMock(return_value=None))):
            reply, trace_id = await conversation.run_turn(turn, self.request, "console", retain_messages=True)
        self.assertEqual((reply.text, trace_id), (self.reply, 7))
        self.assertEqual(await self.rows(turn.turn_id), [{
            "turn_id": turn.turn_id, "assistant_id": ASSISTANT, "person_key": self.person,
            "trust": "recognized", "thread_key": f"p:{self.person}:{ASSISTANT}", "channel": "console",
            "source": "console", "satellite_id": None, "room_id": None, "user_text": "Question",
            "reply_text": self.reply, "kind": "exchange",
        }])

    async def test_a_matrix_turn_is_one_row_carrying_its_room(self):
        await self.switch(True)
        turn = self.asked(conversation_id=f"matrix:{self.room}")
        with (self.prepared(), patch("biflok.db.save_trace", AsyncMock(return_value=7)),
              self.answering(), patch("biflok.conversation.direct_reply", AsyncMock(return_value=None))):
            await conversation.run_turn(turn, self.request, "matrix")
        stored, = await self.rows(turn.turn_id)
        self.assertEqual((stored["source"], stored["channel"], stored["room_id"]), ("matrix", "matrix", self.room))
        self.assertEqual(stored["thread_key"], f"p:{self.person}:{ASSISTANT}")
        self.assertEqual(stored["reply_text"], self.reply)

    async def test_a_streamed_turn_is_one_row_once_the_stream_ends(self):
        await self.switch(True)
        turn = self.asked(conversation_id="console:fixture")

        async def model(*args, **kwargs):
            yield "Fixture"
            yield " reply"

        with (self.prepared(), patch("biflok.db.save_trace", AsyncMock(return_value=7)),
              self.answering(), patch("biflok.conversation.direct_reply", AsyncMock(return_value=None)),
              patch("biflok.conversation.stream_answer", model)):
            async with aclosing(await conversation.stream_turn(turn, self.request)) as events:
                parts = [part async for part in events]
        self.assertIn('"trace_id": 7', parts[-1])
        stored, = await self.rows(turn.turn_id)
        self.assertEqual((stored["source"], stored["channel"]), ("stream", "api"))
        self.assertEqual(stored["reply_text"], "Fixture reply")

    async def test_a_handed_off_turn_writes_once_when_its_answer_is_final(self):
        await self.switch(True)
        turn = self.asked(satellite=self.satellite)
        allowed = asyncio.Event()
        preferences = ConversationSettings().model_copy(
            update={"handoff_after_seconds": .04, "hold_after_seconds": 0},
        )

        async def model(*args, **kwargs):
            await allowed.wait()
            yield "The invoices are in your inbox."

        with (self.prepared(preferences), patch("biflok.db.save_trace", AsyncMock(return_value=7)),
              self.answering(), patch("biflok.conversation.direct_reply", AsyncMock(return_value=None)),
              patch("biflok.conversation.stream_answer", model),
              patch("biflok.conversation.hold.generate", AsyncMock(return_value="I'll get back to you.")),
              patch("biflok.conversation.background.announce", AsyncMock(return_value="sent")),
              patch("biflok.conversation.background.queue_copy", AsyncMock(return_value=True))):
            async with aclosing(await conversation.stream_turn(turn, self.request)) as events:
                parts = [part async for part in events]
            self.assertTrue(any("I'll get back to you." in part for part in parts))
            self.assertEqual(await self.rows(turn.turn_id), [])
            pending = list(self.state.background)
            allowed.set()
            await asyncio.gather(*pending)
        stored, = await self.rows(turn.turn_id)
        self.assertEqual((stored["source"], stored["channel"]), ("background", "voice"))
        self.assertEqual(stored["reply_text"], "The invoices are in your inbox.")
        self.assertEqual(stored["thread_key"], f"p:{self.person}:{ASSISTANT}")

    async def test_the_flag_off_answers_as_before_and_writes_nothing(self):
        await self.switch(False)
        turn = self.asked(conversation_id="console:fixture")
        with (self.prepared(), patch("biflok.db.save_trace", AsyncMock(return_value=7)),
              self.answering(), patch("biflok.conversation.direct_reply", AsyncMock(return_value=None))):
            reply, trace_id = await conversation.run_turn(turn, self.request, "console")
        self.assertEqual((reply.text, trace_id), (self.reply, 7))
        self.assertEqual(await self.rows(turn.turn_id), [])

    async def test_a_broken_transcript_does_not_fail_the_turn(self):
        await self.switch(True)
        turn = self.asked(conversation_id="console:fixture")
        with (self.prepared(), patch("biflok.db.save_trace", AsyncMock(return_value=7)),
              self.answering(), patch("biflok.conversation.direct_reply", AsyncMock(return_value=None)),
              patch("biflok.transcript.record", AsyncMock(side_effect=RuntimeError("transcript down")))):
            reply, trace_id = await conversation.run_turn(turn, self.request, "console")
        self.assertEqual((reply.text, trace_id), (self.reply, 7))
        self.assertEqual(await self.rows(turn.turn_id), [])
