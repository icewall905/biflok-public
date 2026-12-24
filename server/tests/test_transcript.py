"""Thread keys and the transcript rows they are written on."""

from dataclasses import asdict
import os
from types import SimpleNamespace
import unittest
from uuid import uuid4

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from biflok.conversation import Turn
from biflok.db import database_url
from biflok.identity import Principal
from biflok.transcript import channel_of, record, record_outbound, thread_key

ASSISTANT = "mycroft"
PERSON = "fixture-adult"
SAT = "assist_satellite.kitchen_speaker_assist_satellite"
ROOM = "!kitchen:example.org"


def turn(*, satellite=None, conversation=None) -> SimpleNamespace:
    return SimpleNamespace(turn_id=uuid4(), satellite_id=satellite, conversation_id=conversation,
                           device_id=None, area_id=None, text="Fixture question")


def principal(trust="recognized", person=PERSON, *, shared=False, source="speaker_id") -> Principal:
    return Principal(person, trust, source, (), "adult", shared)


def inherited(base: Principal) -> SimpleNamespace:
    """The principal sticky identity hands back: the same person, as a probable match."""
    return SimpleNamespace(**{**asdict(base), "trust": "probable", "sticky": True})


class ThreadKeyTests(unittest.TestCase):
    def test_a_known_person_keeps_one_thread_on_every_channel(self):
        cases = {
            "verified, satellite": (principal("verified"), turn(satellite=SAT), f"p:{PERSON}:{ASSISTANT}"),
            "verified, matrix DM": (principal("verified", shared=False),
                                    turn(conversation=f"matrix:{ROOM}"), f"p:{PERSON}:{ASSISTANT}"),
            "verified, matrix group": (principal("verified", shared=True),
                                       turn(conversation=f"matrix:{ROOM}"), f"p:{PERSON}:{ASSISTANT}"),
            "verified, console": (principal("verified", source="console_user"),
                                  turn(conversation="console:fixture"), f"p:{PERSON}:{ASSISTANT}"),
            "recognized, satellite": (principal("recognized"), turn(satellite=SAT),
                                      f"p:{PERSON}:{ASSISTANT}"),
            "sticky probable, satellite": (inherited(principal("probable")), turn(satellite=SAT),
                                           f"p:{PERSON}:{ASSISTANT}"),
        }
        for label, (who, said, expected) in cases.items():
            with self.subTest(label):
                self.assertEqual(thread_key(who, said, ASSISTANT), expected)

    def test_a_known_person_is_only_personal_when_the_identity_holds(self):
        cases = {
            "probable, not sticky, satellite": (principal("probable"), turn(satellite=SAT), f"s:{SAT}"),
            "probable, not sticky, matrix DM": (principal("probable", shared=False),
                                                turn(conversation=f"matrix:{ROOM}"),
                                                f"c:matrix:{ROOM}"),
        }
        for label, (who, said, expected) in cases.items():
            with self.subTest(label):
                self.assertEqual(thread_key(who, said, ASSISTANT), expected)

    def test_everybody_else_falls_back_to_the_place_the_turn_happened(self):
        anonymous = turn()
        cases = {
            "household, satellite": (principal("household", None, shared=True), turn(satellite=SAT),
                                     f"s:{SAT}"),
            "unknown, satellite": (principal("unknown", None, shared=True), turn(satellite=SAT),
                                   f"s:{SAT}"),
            "household, matrix group": (principal("household", None, shared=True),
                                        turn(conversation=f"matrix:{ROOM}"), f"m:{ROOM}"),
            "allowlist account, matrix group": (
                principal("verified", None, shared=True, source="matrix_allowlist"),
                turn(conversation=f"matrix:{ROOM}"), f"m:{ROOM}"),
            "allowlist account, matrix DM": (
                principal("verified", None, shared=False, source="matrix_allowlist"),
                turn(conversation=f"matrix:{ROOM}"), f"c:matrix:{ROOM}"),
            "household, console": (principal("household", None, source="console_user"),
                                   turn(conversation="console:fixture"), "c:console:fixture"),
            "household, no conversation": (
                principal("household", None), anonymous, f"c:{anonymous.turn_id}"),
            "household, satellite and a room": (principal("household", None, shared=True),
                                                turn(satellite=SAT, conversation=f"matrix:{ROOM}"),
                                                f"s:{SAT}"),
        }
        for label, (who, said, expected) in cases.items():
            with self.subTest(label):
                self.assertEqual(thread_key(who, said, ASSISTANT), expected)


class ChannelTests(unittest.TestCase):
    def test_a_satellite_is_voice_whatever_carried_it(self):
        self.assertEqual(channel_of("stream", turn(satellite=SAT)), "voice")
        self.assertEqual(channel_of("console", turn(satellite=SAT)), "voice")

    def test_matrix_and_the_console_keep_their_names_and_the_rest_is_the_api(self):
        cases = {
            "matrix": ("matrix", turn(satellite=None, conversation=f"matrix:{ROOM}"), "matrix"),
            "console": ("console", turn(conversation="console:fixture"), "console"),
            "stream": ("stream", turn(), "api"),
            "api": ("api", turn(), "api"),
            "background": ("background", turn(), "api"),
        }
        for label, (source, said, expected) in cases.items():
            with self.subTest(label):
                self.assertEqual(channel_of(source, said), expected)


class FakeTrace:
    def __init__(self) -> None:
        self.spans: list[tuple[str, str]] = []
        self.diagnostics: list[dict] = []

    def record(self, stage: str, started: float, outcome: str = "ok") -> None:
        self.spans.append((stage, outcome))

    def diagnostic(self, stage: str, **detail) -> None:
        self.diagnostics.append({"stage": stage, **detail})


@unittest.skipUnless(os.getenv("POSTGRES_DB") == "biflok_tool_test", "requires the disposable test database")
class TranscriptRecordTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.engine = create_async_engine(database_url())
        self.addAsyncCleanup(self.engine.dispose)
        suffix = uuid4().hex[:8]
        self.person = f"fixture-{suffix}"
        self.satellite = f"assist_satellite.fixture-{suffix}"
        self.room = f"!fixture-{suffix}:example.org"
        self.addAsyncCleanup(self.remove_rows)

    async def remove_rows(self):
        async with self.engine.begin() as connection:
            await connection.execute(text("""
                DELETE FROM conversation_turns
                WHERE person_key = :person OR satellite_id = :satellite OR room_id = :room
            """), {"person": self.person, "satellite": self.satellite, "room": self.room})

    async def stored(self, transcript_id: int) -> dict:
        async with self.engine.connect() as connection:
            row = (await connection.execute(text("""
                SELECT turn_id, assistant_id, person_key, trust, sticky, thread_key, channel, source,
                    satellite_id, device_id, area_id, room_id, conversation_id, user_text, reply_text,
                    kind, outbound_kind, recallable
                FROM conversation_turns WHERE id = :id
            """), {"id": transcript_id})).mappings().one()
        return dict(row)

    async def test_an_exchange_is_one_row_carrying_everything_the_turn_knew(self):
        trace = FakeTrace()
        said = Turn(text="add toilet paper to the list", assistant_id=ASSISTANT, satellite_id=self.satellite,
                    area_id="kitchen", device_id=f"device-{self.satellite}")
        who = principal("recognized", self.person, shared=True)
        async with self.engine.begin() as connection:
            transcript_id = await record(connection, trace=trace, principal=who, turn=said,
                                         reply_text="Added toilet paper.", assistant_id=ASSISTANT,
                                         source="stream")
        row = await self.stored(transcript_id)
        self.assertEqual(row["turn_id"], said.turn_id)
        self.assertEqual(row["assistant_id"], ASSISTANT)
        self.assertEqual(row["person_key"], self.person)
        self.assertEqual(row["trust"], "recognized")
        self.assertFalse(row["sticky"])
        self.assertEqual(row["thread_key"], f"p:{self.person}:{ASSISTANT}")
        self.assertEqual(row["channel"], "voice")
        self.assertEqual(row["source"], "stream")
        self.assertEqual(row["satellite_id"], self.satellite)
        self.assertEqual(row["device_id"], f"device-{self.satellite}")
        self.assertEqual(row["area_id"], "kitchen")
        self.assertIsNone(row["room_id"])
        self.assertIsNone(row["conversation_id"])
        self.assertEqual(row["user_text"], said.text)
        self.assertEqual(row["reply_text"], "Added toilet paper.")
        self.assertEqual(row["kind"], "exchange")
        self.assertIsNone(row["outbound_kind"])
        self.assertTrue(row["recallable"])
        self.assertEqual(trace.spans, [("transcript.record", "ok")])
        self.assertEqual(trace.diagnostics, [{"stage": "transcript.record", "id": transcript_id,
                                              "thread_key": f"p:{self.person}:{ASSISTANT}"}])

    async def test_a_shared_room_exchange_keeps_its_room(self):
        said = Turn(text="what is for dinner", conversation_id=f"matrix:{self.room}")
        who = principal("household", None, shared=True)
        async with self.engine.begin() as connection:
            transcript_id = await record(connection, trace=FakeTrace(), principal=who, turn=said,
                                         reply_text="Lasagne.", assistant_id=ASSISTANT, source="matrix")
        row = await self.stored(transcript_id)
        self.assertEqual(row["thread_key"], f"m:{self.room}")
        self.assertEqual(row["room_id"], self.room)
        self.assertEqual(row["conversation_id"], f"matrix:{self.room}")
        self.assertEqual(row["channel"], "matrix")
        self.assertEqual(row["source"], "matrix")
        self.assertIsNone(row["person_key"])
        self.assertEqual(row["trust"], "household")

    async def test_lab_and_agent_turns_are_not_the_persons_conversation(self):
        said = Turn(text="Fixture question")
        async with self.engine.begin() as connection:
            for source in ("console_lab", "agent"):
                with self.subTest(source):
                    self.assertIsNone(await record(
                        connection, trace=None, principal=principal("verified", self.person, source=source),
                        turn=said, reply_text="Fixture reply", assistant_id=ASSISTANT, source="console"))
            written = await connection.scalar(text(
                "SELECT count(*) FROM conversation_turns WHERE turn_id = :turn"), {"turn": said.turn_id})
        self.assertEqual(written, 0)

    async def test_an_outbound_message_goes_to_the_person_or_to_the_place(self):
        async with self.engine.begin() as connection:
            to_person = await record_outbound(
                connection, person_key=self.person, assistant_id=ASSISTANT, channel="matrix",
                text="Buy toilet paper", outbound_kind="reminder")
            to_satellite = await record_outbound(
                connection, person_key=None, assistant_id=ASSISTANT, channel="voice",
                text="Dinner is ready", outbound_kind="notify", satellite_id=self.satellite)
            to_room = await record_outbound(
                connection, person_key=None, assistant_id=ASSISTANT, channel="matrix",
                text="The washing machine is done", outbound_kind="background", room_id=self.room)
        person_row = await self.stored(to_person)
        self.assertEqual(person_row["thread_key"], f"p:{self.person}:{ASSISTANT}")
        self.assertEqual(person_row["person_key"], self.person)
        self.assertEqual(person_row["trust"], "verified")
        self.assertEqual(person_row["kind"], "outbound")
        self.assertEqual(person_row["outbound_kind"], "reminder")
        self.assertIsNone(person_row["user_text"])
        self.assertEqual(person_row["reply_text"], "Buy toilet paper")
        self.assertEqual(person_row["channel"], "matrix")
        self.assertIsNone(person_row["turn_id"])
        satellite_row = await self.stored(to_satellite)
        self.assertEqual(satellite_row["thread_key"], f"s:{self.satellite}")
        self.assertIsNone(satellite_row["person_key"])
        self.assertEqual(satellite_row["trust"], "household")
        self.assertEqual(satellite_row["satellite_id"], self.satellite)
        self.assertEqual(satellite_row["channel"], "voice")
        room_row = await self.stored(to_room)
        self.assertEqual(room_row["thread_key"], f"m:{self.room}")
        self.assertEqual(room_row["room_id"], self.room)
        self.assertEqual(room_row["trust"], "household")
        self.assertEqual(room_row["outbound_kind"], "background")

    async def test_an_outbound_message_with_nowhere_to_go_is_refused(self):
        async with self.engine.connect() as connection:
            with self.assertRaises(ValueError):
                await record_outbound(connection, person_key=None, assistant_id=ASSISTANT,
                                      channel="outbound", text="Nobody to tell",
                                      outbound_kind="notify")
