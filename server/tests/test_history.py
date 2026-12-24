"""The short-term history a turn follows, read back from the conversation transcript."""

import asyncio
from datetime import UTC, datetime, timedelta
import json
import os
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import uuid4

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from biflok import conversation, history, memory_v2_settings, transcript
from biflok.config import Backend, Settings
from biflok.conversation import HistoryMessage, Turn, TurnTrace
from biflok.db import database_url
from biflok.identity import Principal
from biflok.memory_v2_settings import MemoryV2Settings

DATABASE = os.getenv("POSTGRES_DB") == "biflok_tool_test"
ASSISTANT = "biflok"
SENT = datetime(2025, 12, 8, 21, 14, tzinfo=UTC)
THIS_PERSON = object()


def turn(*, satellite=None, conversation_id=None, text="are we still on for tonight?") -> Turn:
    return Turn(text=text, satellite_id=satellite, conversation_id=conversation_id)


def principal(person=None, trust="verified", *, shared=False, source="ha_user") -> Principal:
    return Principal(person, trust, source, (), None, shared)


def minutes_ago(*minutes) -> tuple[list[dict], datetime]:
    """Rows of a thread, newest first, and the moment the walk starts from."""
    now = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
    return [{"id": number, "created_at": now - timedelta(minutes=minute)}
            for number, minute in enumerate(minutes)], now


class SessionWalkTests(unittest.TestCase):
    """How far back the run of turns that reaches this one reaches."""

    def test_a_gap_of_exactly_the_switch_stays_in_the_session(self):
        rows, now = minutes_ago(0, 30)
        self.assertEqual(history._current_session(rows, seconds=1_800, limit=10, now=now), rows)

    def test_a_gap_one_second_over_the_switch_ends_the_session(self):
        rows, now = minutes_ago(0, 30)
        rows[1]["created_at"] -= timedelta(seconds=1)
        self.assertEqual(history._current_session(rows, seconds=1_800, limit=10, now=now), rows[:1])

    def test_a_thread_quiet_for_longer_than_the_switch_has_no_session(self):
        rows, now = minutes_ago(31, 32)
        self.assertEqual(history._current_session(rows, seconds=1_800, limit=10, now=now), [])

    def test_the_switch_caps_how_many_turns_are_kept(self):
        rows, now = minutes_ago(0, 1, 2, 3)
        self.assertEqual(history._current_session(rows, seconds=1_800, limit=2, now=now), rows[:2])


class Transcript:
    """A connection that hands every query the same rows and keeps the SQL it was asked."""

    def __init__(self, rows):
        self.rows, self.statements = rows, []

    async def execute(self, statement, parameters=None):
        self.statements.append(str(statement))
        return SimpleNamespace(mappings=lambda: [dict(row) for row in self.rows])


def sent(reply, outbound_kind, at):
    return {"id": hash(reply) & 0xFFFF, "turn_id": None, "created_at": at, "kind": "outbound",
            "outbound_kind": outbound_kind, "user_text": None, "reply_text": reply}


class FailureCopyTests(unittest.IsolatedAsyncioTestCase):
    """Turn 1545 failed in the background; its apology came back into turn 1589 as history."""

    APOLOGY = ('Sorry, I couldn\'t finish looking into "In Denmark, Christmas is on the '
               'twenty-fourth of December, not twenty-fifth.".')

    async def test_the_apology_never_reaches_the_next_turn(self):
        moment = datetime.now(UTC) - timedelta(hours=4, minutes=30)
        rows = [sent(self.APOLOGY, "background_failure", moment),
                sent("Your parcel is out for delivery.", "notify", moment + timedelta(minutes=5))]
        connection = Transcript(rows)
        said = turn(text="strange. I'll have to look into that", satellite="assist_satellite.office")
        messages = await history.load(connection, principal("hugo"), said, MemoryV2Settings(), ASSISTANT)
        self.assertEqual(len(messages), 1)
        self.assertNotIn("couldn't finish", messages[0].content)
        # Every read of the transcript leaves the apology out, so it cannot use up the limit.
        self.assertTrue(connection.statements)
        for statement in connection.statements:
            self.assertIn("outbound_kind IS DISTINCT FROM 'background_failure'", statement)

    def test_a_message_we_sent_carries_its_local_send_time(self):
        # Saturday 19 December 2026, 09:44 in Copenhagen.
        row = sent("Your parcel is out for delivery.", "background", datetime(2026, 12, 19, 8, 44, tzinfo=UTC))
        self.assertEqual(history._sent(row),
                         "(you sent this Sat 09:44, background) Your parcel is out for delivery.")


@unittest.skipUnless(DATABASE, "requires the disposable test database")
class HistoryTests(unittest.IsolatedAsyncioTestCase):
    """One person's thread, the satellite they stand at and the room they type in."""

    async def asyncSetUp(self):
        self.engine = create_async_engine(database_url())
        self.addAsyncCleanup(self.engine.dispose)
        self.suffix = uuid4().hex[:8]
        self.person = f"fixture-{self.suffix}"
        self.other = f"fixture-{self.suffix}-other"
        self.thread = f"p:{self.person}:{ASSISTANT}"
        self.satellite = f"assist_satellite.fixture_{self.suffix}"
        self.room = f"!fixture-{self.suffix}:matrix.test"
        self.addAsyncCleanup(memory_v2_settings.invalidate)
        self.addAsyncCleanup(self.remove_rows)

    async def remove_rows(self):
        async with self.engine.begin() as connection:
            await connection.execute(text("""
                DELETE FROM conversation_turns
                WHERE person_key LIKE :person OR satellite_id LIKE :satellite
                    OR conversation_id LIKE :conversation
            """), {"person": f"fixture-{self.suffix}%", "satellite": f"assist_satellite.fixture_{self.suffix}%",
                   "conversation": f"%{self.suffix}%"})
            await connection.execute(text("DELETE FROM settings WHERE key = 'memory_v2'"))
        memory_v2_settings.invalidate()

    async def store(self, *, thread=None, person=THIS_PERSON, trust="recognized", satellite=None,
                    channel="voice", conversation_id=None, user="Fixture question",
                    reply="Fixture reply", seconds=0, kind="exchange", outbound_kind=None) -> None:
        """Write one row of the transcript the way a finished turn, or a message, writes it."""
        outbound = kind == "outbound"
        who = self.person if person is THIS_PERSON else person
        async with self.engine.begin() as connection:
            await connection.execute(text("""
                INSERT INTO conversation_turns (
                    turn_id, assistant_id, person_key, trust, thread_key, channel, source,
                    satellite_id, conversation_id, user_text, reply_text, kind, outbound_kind,
                    created_at
                ) VALUES (
                    :turn_id, :assistant, :person, :trust, :thread, :channel, :source,
                    :satellite, :conversation, :user_text, :reply_text, :kind, :outbound_kind,
                    now() - make_interval(secs => :seconds)
                )
            """), {
                "turn_id": None if outbound else uuid4(), "assistant": ASSISTANT,
                "person": who, "trust": trust, "thread": thread or self.thread,
                "channel": channel, "source": "outbound" if outbound else channel,
                "satellite": satellite, "conversation": conversation_id,
                "user_text": None if outbound else user, "reply_text": reply,
                "kind": kind, "outbound_kind": outbound_kind, "seconds": seconds,
            })

    async def load(self, said, who=None, settings=None) -> list[HistoryMessage]:
        return await history.load(self.engine, who or principal(self.person), said,
                                  settings or MemoryV2Settings(), ASSISTANT)

    async def switched(self, enabled: bool) -> None:
        async with self.engine.begin() as connection:
            await connection.execute(text("""
                INSERT INTO settings (key, value, updated_by)
                VALUES ('memory_v2', CAST(:value AS jsonb), 'fixture')
                ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_by = EXCLUDED.updated_by
            """), {"value": json.dumps({"enabled": enabled})})
        memory_v2_settings.invalidate()

    def request(self) -> SimpleNamespace:
        state = SimpleNamespace(
            db=self.engine, memory_encoder=None,
            secret_box=SimpleNamespace(decrypt=lambda value: "fixture"),
            client=httpx.AsyncClient(transport=httpx.MockTransport(
                lambda request: httpx.Response(200, json={"city": {"timezone": 0}, "list": []}))),
            settings=Settings(api_key="fixture", primary=Backend(url="http://model.test/v1", model="fixture")),
        )
        self.addAsyncCleanup(state.client.aclose)
        return SimpleNamespace(app=SimpleNamespace(state=state))

    async def contents(self, said, request=None) -> list[str]:
        """The prompt's messages without the system prompt and the turn's own user message."""
        _, messages, _, _ = await TurnTrace().prepare(said, request or self.request(),
                                                     authenticated_ha=False)
        self.assertEqual(messages[0]["role"], "system")
        self.assertEqual(messages[-1]["role"], "user")
        return messages

    async def test_the_session_stops_at_the_first_gap_over_the_switch(self):
        await self.store(user="this morning", seconds=5_000)
        await self.store(user="the session before", seconds=3_721)
        await self.store(user="half an hour ago", seconds=1_920)
        await self.store(user="a moment ago", seconds=60)
        messages = await self.load(turn(conversation_id=f"matrix:{self.room}"))
        self.assertEqual([message.content for message in messages],
                         ["a moment ago", "Fixture reply"])
        self.assertEqual([message.role for message in messages], ["user", "assistant"])

    async def test_the_session_is_read_oldest_first(self):
        await self.store(user="three minutes ago", seconds=180)
        await self.store(user="two minutes ago", seconds=120)
        await self.store(user="a moment ago", seconds=60)
        messages = await self.load(turn())
        self.assertEqual([message.content for message in messages],
                         ["three minutes ago", "Fixture reply", "two minutes ago", "Fixture reply",
                          "a moment ago", "Fixture reply"])

    async def test_the_switch_says_how_much_of_the_session_is_kept(self):
        for minute in (4, 3, 2, 1):
            await self.store(user=f"minute {minute}", seconds=minute * 60)
        messages = await self.load(turn(), settings=MemoryV2Settings(personal_history_turns=2))
        self.assertEqual([message.content for message in messages],
                         ["minute 2", "Fixture reply", "minute 1", "Fixture reply"])

    async def test_a_reminder_sent_earlier_is_a_message_from_the_assistant(self):
        await self.store(kind="outbound", channel="matrix", user=None, reply="buy toilet paper",
                         outbound_kind="reminder", seconds=6 * 3600)
        messages = await self.load(turn(text="Thanks"))
        self.assertEqual([message.role for message in messages], ["assistant"])
        self.assertRegex(messages[0].content, r"^\(you sent this \w{3} \d\d:\d\d, reminder\) buy toilet paper$")
        self.assertIsNotNone(messages[0].sent_at)

    async def test_an_apology_for_a_background_turn_is_not_history(self):
        """Turn 1589: the "couldn't finish" copy came back and the model picked Christmas up again."""
        await self.store(user="In Denmark, Christmas is on the twenty-fourth of December, not twenty-fifth.",
                         reply="Sorry, I couldn't finish looking into it.", seconds=3_000)
        await self.store(kind="outbound", channel="matrix", user=None, outbound_kind="background_failure",
                         reply="Sorry, I couldn't finish looking into it.", seconds=2_990)
        await self.store(kind="outbound", user=None, satellite=self.satellite, person=None,
                         thread=f"s:{self.satellite}", outbound_kind="background_failure",
                         reply="Sorry, I couldn't finish looking into it.", seconds=2_990)
        messages = await self.load(turn(text="strange. I'll have to look into that", satellite=self.satellite))
        self.assertFalse(any(message.content.startswith("(you sent this") for message in messages))

    async def test_a_message_we_sent_yesterday_is_not_short_term_history(self):
        await self.store(kind="outbound", user=None, reply="buy toilet paper",
                         outbound_kind="reminder", seconds=13 * 3600)
        self.assertEqual(await self.load(turn(text="Thanks")), [])

    async def test_a_message_we_sent_belongs_in_its_place_in_the_thread(self):
        await self.store(user="remind me to call the dentist", seconds=1_200)
        await self.store(kind="outbound", channel="matrix", user=None, reply="dentist at 15:00",
                         outbound_kind="reminder", seconds=600)
        await self.store(user="Thanks", seconds=60)
        messages = await self.load(turn(text="Thanks"))
        contents = [message.content for message in messages]
        self.assertRegex(contents.pop(2), r"^\(you sent this \w{3} \d\d:\d\d, reminder\) dentist at 15:00$")
        self.assertEqual(contents, ["remind me to call the dentist", "Fixture reply", "Thanks", "Fixture reply"])

    async def test_the_satellite_thread_survives_an_unrecognized_turn(self):
        said = turn(satellite=self.satellite)
        known = principal(self.person, "recognized", shared=True, source="speaker_id")
        await self.store(thread=transcript.thread_key(known, said, ASSISTANT), person=self.person,
                         satellite=self.satellite, user="add milk to the list", seconds=120)
        await self.store(thread=f"s:{self.satellite}", trust="household", satellite=self.satellite,
                         user="and put the kettle on", seconds=60)
        messages = await self.load(said, known)
        self.assertEqual([message.content for message in messages],
                         ["add milk to the list", "Fixture reply", "and put the kettle on", "Fixture reply"])

    async def test_a_satellite_thread_is_its_own_window(self):
        said = turn(satellite=self.satellite)
        await self.store(thread=f"s:{self.satellite}", trust="household", satellite=self.satellite,
                         user="an hour ago", seconds=3_600)
        await self.store(thread=f"s:{self.satellite}", trust="household", satellite=self.satellite,
                         user="a moment ago", seconds=60)
        messages = await self.load(said, principal(None, "household", shared=True, source="satellite"))
        self.assertEqual([message.content for message in messages], ["a moment ago", "Fixture reply"])

    async def test_matrix_and_voice_are_one_thread(self):
        who = principal(self.person, "verified", source="matrix")
        typed, spoken = turn(conversation_id=f"matrix:{self.room}"), turn(satellite=self.satellite)
        self.assertEqual(transcript.thread_key(who, typed, ASSISTANT),
                         transcript.thread_key(who, spoken, ASSISTANT))
        await self.store(thread=transcript.thread_key(who, typed, ASSISTANT), person=self.person,
                         channel="matrix", conversation_id=f"matrix:{self.room}",
                         user="the film was Druk", seconds=300)
        messages = await self.load(spoken, who)
        self.assertEqual([message.content for message in messages], ["the film was Druk", "Fixture reply"])

    async def test_another_persons_conversation_never_appears(self):
        ours, theirs = principal(self.person, "verified"), principal(self.other, "verified")
        self.assertNotEqual(transcript.thread_key(ours, turn(), ASSISTANT),
                            transcript.thread_key(theirs, turn(), ASSISTANT))
        await self.store(thread=f"p:{self.other}:{ASSISTANT}", person=self.other,
                         user="my therapy is on Tuesday", seconds=120)
        # A row that carries this person's thread key but somebody else's name.
        await self.store(thread=self.thread, person=self.other, user="a row that is theirs", seconds=60)
        messages = await self.load(turn(), ours)
        self.assertEqual(messages, [])

    async def test_a_shared_matrix_room_keeps_its_own_thread(self):
        said = turn(conversation_id=f"matrix:{self.room}")
        in_room = principal(None, "household", shared=True, source="matrix_allowlist")
        self.assertEqual(transcript.thread_key(in_room, said, ASSISTANT), f"m:{self.room}")
        await self.store(thread=f"m:{self.room}", trust="household", channel="matrix",
                         conversation_id=f"matrix:{self.room}", user="what is for dinner?",
                         seconds=600, kind="exchange")
        await self.store(thread=f"m:{self.room}", trust="household", channel="matrix",
                         conversation_id=f"matrix:{self.room}", user="three hours ago", seconds=3 * 3600)
        self.assertEqual([message.content for message in await self.load(said, in_room)],
                         ["what is for dinner?", "Fixture reply"])

    async def test_the_switch_on_reads_the_thread_instead_of_the_caller(self):
        await self.switched(True)
        await self.store(user="the stored question", reply="the stored answer", seconds=120)
        said = turn(conversation_id=f"matrix:{self.room}")
        said.history = [HistoryMessage(role="user", content="what the caller sent", sent_at=SENT)]
        said._principal = principal(self.person, "verified", source="matrix")
        messages = await self.contents(said)
        self.assertEqual([message["content"] for message in messages[1:-1]],
                         ["the stored question", "the stored answer"])
        self.assertNotIn("what the caller sent", json.dumps(messages))
        self.assertIn("Timing of the prior conversation messages", messages[-1]["content"])

    async def test_a_thread_with_nothing_stored_still_uses_what_the_caller_sent(self):
        await self.switched(True)
        said = turn(conversation_id=f"matrix:{self.room}")
        said.history = [HistoryMessage(role="user", content="what the caller sent", sent_at=SENT)]
        said._principal = principal(self.person, "verified", source="matrix")
        messages = await self.contents(said)
        self.assertEqual([message["content"] for message in messages[1:-1]], ["what the caller sent"])

    async def test_the_switch_off_leaves_the_prompt_exactly_as_the_caller_sent_it(self):
        """The stored thread is invisible while memory v2 is off, and the row's absence is too."""
        await self.store(user="the stored question", reply="the stored answer", seconds=120)
        said = turn(conversation_id=f"matrix:{self.room}")
        said.history = [HistoryMessage(role="user", content="what the caller sent", sent_at=SENT),
                        HistoryMessage(role="assistant", content="what I answered", sent_at=SENT)]
        said._principal = principal(self.person, "verified", source="matrix")
        missing = await self.contents(said)
        await self.switched(False)
        off = await self.contents(said)
        self.assertEqual(off, missing)
        self.assertEqual([message["content"] for message in off[1:-1]],
                         ["what the caller sent", "what I answered"])
        self.assertNotIn("the stored question", json.dumps(off))

    async def test_a_shared_principal_keeps_its_history_only_with_the_switch_on(self):
        await self.store(thread=f"s:{self.satellite}", trust="household", satellite=self.satellite,
                         user="turn the kitchen lights off", seconds=60)
        said = turn(satellite=self.satellite)
        said._principal = principal(None, "household", shared=True, source="satellite")
        off = await self.contents(said)
        self.assertEqual(off[1:-1], [])
        await self.switched(True)
        on = await self.contents(said)
        self.assertEqual([message["content"] for message in on[1:-1]],
                         ["turn the kitchen lights off", "Fixture reply"])

    async def test_a_history_read_that_is_slow_or_fails_leaves_the_caller_his_history(self):
        await self.switched(True)
        await self.store(user="the stored question", reply="the stored answer", seconds=120)

        async def slow(*args, **kwargs):
            await asyncio.sleep(0.4)

        async def failed(*args, **kwargs):
            raise RuntimeError("fixture")

        for label, reading in {"slow": slow, "failed": failed}.items():
            with self.subTest(label):
                said = turn(conversation_id=f"matrix:{self.room}")
                said.history = [HistoryMessage(role="user", content="what the caller sent", sent_at=SENT)]
                said._principal = principal(self.person, "verified", source="matrix")
                with patch.object(conversation.history, "load", reading):
                    with self.assertLogs("uvicorn.error", level="WARNING"):
                        _, messages, _, _ = await TurnTrace().prepare(said, self.request(),
                                                                     authenticated_ha=False)
                self.assertEqual([message["content"] for message in messages[1:-1]],
                                 ["what the caller sent"])
