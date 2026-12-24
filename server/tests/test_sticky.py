"""The thread an unnamed voice keeps on the satellite that heard somebody a moment ago."""

import asyncio
import json
import os
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import uuid4

import httpx
from sqlalchemy import text
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import create_async_engine

from biflok import conversation, memory_v2_settings, sticky
from biflok.config import Backend, Settings
from biflok.conversation import Turn, TurnTrace
from biflok.db import database_url
from biflok.identity import Principal
from biflok.memory_v2_settings import MemoryV2Settings
from biflok.transcript import thread_key

DATABASE = os.getenv("POSTGRES_DB") == "biflok_tool_test"
ASSISTANT = "mycroft"


def turn(*, satellite=None) -> Turn:
    return Turn(text="and put the kettle on", satellite_id=satellite)


def principal(trust="household", person=None, *, shared=True) -> Principal:
    return Principal(person, trust, "satellite" if shared else "none", ("no mapped identity",),
                     shared=shared)


class Broken:
    """A session that answers nothing: the shape ``apply`` takes from a connection."""

    def __init__(self, error: Exception) -> None:
        self.error = error

    async def scalar(self, *args, **kwargs):
        raise self.error


class AudienceTests(unittest.TestCase):
    def test_a_guessed_voice_keeps_no_memories_and_no_schedule_whatever_its_rules_say(self):
        for permissions in (None, {"probable": {"memory": True, "schedule": True}}):
            with self.subTest(permissions):
                who = Principal("hugo", "probable", "satellite", (), "adult", True, permissions, sticky=True)
                self.assertFalse(who.allows("memory"))
                self.assertFalse(who.allows("schedule"))
                # Device control is not a guess's to lose: the rules never looked at the trust.
                self.assertTrue(who.allows("device_writes"))

    def test_an_identity_read_from_a_name_is_not_a_guess(self):
        self.assertFalse(Principal("hugo", "verified", "ha_user").sticky)


@unittest.skipUnless(DATABASE, "requires the disposable test database")
class StickyTests(unittest.IsolatedAsyncioTestCase):
    """One missed voice keeps the thread it heard; nothing else inherits anything."""

    async def asyncSetUp(self):
        self.engine = create_async_engine(database_url())
        self.addAsyncCleanup(self.engine.dispose)
        self.suffix = uuid4().hex[:8]
        self.person = f"fixture-{self.suffix}"
        self.other = f"fixture-{self.suffix}-other"
        self.satellite = f"assist_satellite.fixture_{self.suffix}"
        self.addAsyncCleanup(memory_v2_settings.invalidate)
        self.addAsyncCleanup(self.remove_rows)

    async def remove_rows(self):
        async with self.engine.begin() as connection:
            await connection.execute(text("""
                DELETE FROM conversation_turns
                WHERE satellite_id LIKE :satellite OR person_key LIKE :person
            """), {"satellite": f"assist_satellite.fixture_{self.suffix}%",
                   "person": f"fixture-{self.suffix}%"})
            await connection.execute(text("DELETE FROM settings WHERE key = 'memory_v2'"))

    async def heard(self, *, satellite=None, person=None, trust="recognized", seconds=0,
                    kind="exchange") -> None:
        """Write the transcript row the satellite keeps: an exchange, or a message sent there."""
        heard_by = self.person if person is None else person
        outbound = kind == "outbound"
        async with self.engine.begin() as connection:
            await connection.execute(text("""
                INSERT INTO conversation_turns (
                    assistant_id, person_key, trust, thread_key, channel, source, satellite_id,
                    user_text, reply_text, kind, outbound_kind, created_at
                ) VALUES (
                    :assistant, :person, :trust, :thread, 'voice', :source, :satellite,
                    :user_text, 'Fixture reply', :kind, :outbound_kind,
                    now() - make_interval(secs => :seconds)
                )
            """), {
                "assistant": ASSISTANT, "person": heard_by, "trust": trust,
                "satellite": satellite or self.satellite, "thread": f"p:{heard_by}:{ASSISTANT}",
                "seconds": seconds, "kind": kind, "source": "outbound" if outbound else "stream",
                "user_text": None if outbound else "Fixture question",
                "outbound_kind": "reminder" if outbound else None,
            })

    async def test_a_voice_heard_here_a_moment_ago_keeps_the_thread(self):
        await self.heard(seconds=10)
        said = turn(satellite=self.satellite)
        inherited = await sticky.apply(self.engine, principal(), said, MemoryV2Settings())
        self.assertEqual((inherited.person_key, inherited.trust, inherited.sticky, inherited.shared),
                         (self.person, "probable", True, True))
        self.assertEqual(thread_key(inherited, said, ASSISTANT), f"p:{self.person}:{ASSISTANT}")
        # The reasons gain one; the rest of the resolved identity stands, and so does its kind.
        self.assertEqual(inherited.reasons, ("no mapped identity", "heard on this satellite within 180 s"))
        self.assertEqual((inherited.source, inherited.kind), ("satellite", None))

    async def test_a_voice_heard_longer_ago_is_not_inherited(self):
        await self.heard(seconds=181)
        who, said = principal(), turn(satellite=self.satellite)
        self.assertIs(await sticky.apply(self.engine, who, said, MemoryV2Settings()), who)

    async def test_the_switch_says_how_long_a_voice_is_kept(self):
        await self.heard(seconds=181)
        inherited = await sticky.apply(self.engine, principal(), turn(satellite=self.satellite),
                                      MemoryV2Settings(sticky_seconds=600))
        self.assertEqual((inherited.person_key, inherited.sticky), (self.person, True))

    async def test_a_voice_heard_at_another_satellite_is_not_inherited(self):
        await self.heard(satellite=f"{self.satellite}_hall", seconds=10)
        who, said = principal(), turn(satellite=self.satellite)
        self.assertIs(await sticky.apply(self.engine, who, said, MemoryV2Settings()), who)

    async def test_a_turn_away_from_a_satellite_inherits_nothing(self):
        await self.heard(seconds=10)
        who, said = principal(), turn()
        self.assertIs(await sticky.apply(self.engine, who, said, MemoryV2Settings()), who)

    async def test_a_person_named_this_turn_is_left_alone(self):
        await self.heard(seconds=5)
        for trust in ("recognized", "verified"):
            with self.subTest(trust):
                who, said = principal(trust, self.other), turn(satellite=self.satellite)
                self.assertIs(await sticky.apply(self.engine, who, said, MemoryV2Settings()), who)

    async def test_household_and_unknown_voices_both_inherit(self):
        await self.heard(seconds=20)
        for trust in ("household", "unknown"):
            with self.subTest(trust):
                inherited = await sticky.apply(self.engine, principal(trust),
                                              turn(satellite=self.satellite), MemoryV2Settings())
                self.assertEqual((inherited.person_key, inherited.trust, inherited.sticky),
                                 (self.person, "probable", True))

    async def test_only_a_voice_heard_by_name_leaves_a_thread_to_keep(self):
        for trust in ("household", "probable", "unknown"):
            with self.subTest(trust):
                here = f"{self.satellite}_{trust}"
                await self.heard(satellite=here, person=self.person, trust=trust, seconds=5)
                who, said = principal(), turn(satellite=here)
                self.assertIs(await sticky.apply(self.engine, who, said, MemoryV2Settings()), who)

    async def test_the_latest_voice_heard_here_is_the_one_that_is_kept(self):
        await self.heard(seconds=60)
        await self.heard(person=self.other, seconds=5)
        inherited = await sticky.apply(self.engine, principal(), turn(satellite=self.satellite),
                                      MemoryV2Settings())
        self.assertEqual(inherited.person_key, self.other)

    async def test_a_message_the_assistant_announced_here_is_not_a_voice_heard(self):
        await self.heard(seconds=10, trust="verified", kind="outbound")
        who, said = principal(), turn(satellite=self.satellite)
        self.assertIs(await sticky.apply(self.engine, who, said, MemoryV2Settings()), who)
        await self.heard(seconds=5)
        inherited = await sticky.apply(self.engine, principal(), turn(satellite=self.satellite),
                                      MemoryV2Settings())
        self.assertEqual((inherited.person_key, inherited.sticky), (self.person, True))

    async def test_a_read_that_fails_keeps_the_identity_the_turn_resolved(self):
        who, said = principal(), turn(satellite=self.satellite)
        for error in (OperationalError("SELECT 1", {}, Exception("connection lost")), RuntimeError("fixture")):
            with self.subTest(type(error).__name__):
                with self.assertLogs("biflok.sticky", level="WARNING"):
                    self.assertIs(await sticky.apply(Broken(error), who, said, MemoryV2Settings()), who)

    async def switched(self, enabled: bool) -> None:
        """Set the memory v2 row the way the console would, for the turn of this test."""
        async with self.engine.begin() as connection:
            await connection.execute(text("""
                INSERT INTO settings (key, value, updated_by)
                VALUES ('memory_v2', CAST(:value AS jsonb), 'fixture')
                ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_by = EXCLUDED.updated_by
            """), {"value": json.dumps({"enabled": enabled})})
        memory_v2_settings.invalidate()

    def asked(self) -> tuple[Turn, SimpleNamespace]:
        """A household satellite turn and the request state a prepared turn reads."""
        state = SimpleNamespace(
            db=self.engine, memory_encoder=None,
            secret_box=SimpleNamespace(decrypt=lambda value: "fixture"),
            client=httpx.AsyncClient(transport=httpx.MockTransport(
                lambda request: httpx.Response(200, json={"city": {"timezone": 0}, "list": []}))),
            settings=Settings(api_key="fixture", primary=Backend(url="http://model.test/v1", model="fixture")),
        )
        self.addAsyncCleanup(state.client.aclose)
        said = turn(satellite=self.satellite)
        said._principal = principal()
        return said, SimpleNamespace(app=SimpleNamespace(state=state))

    async def test_prepare_hands_the_turn_the_thread_of_the_voice_heard_here(self):
        await self.switched(True)
        await self.heard(seconds=30)
        said, request = self.asked()
        trace = TurnTrace(retain_messages=True)
        await trace.prepare(said, request, authenticated_ha=False)
        self.assertEqual((said._principal.person_key, said._principal.trust, said._principal.sticky),
                         (self.person, "probable", True))
        self.assertIn({"stage": "identity.sticky", "person": self.person}, trace.diagnostics)
        self.assertIn("identity.resolve", [span["stage"] for span in trace.spans])

    async def test_prepare_leaves_the_identity_alone_while_memory_v2_is_off(self):
        await self.switched(False)
        await self.heard(seconds=30)
        said, request = self.asked()
        await TurnTrace().prepare(said, request, authenticated_ha=False)
        self.assertEqual((said._principal.person_key, said._principal.trust, said._principal.sticky),
                         (None, "household", False))

    async def test_a_sticky_read_that_is_slow_or_fails_never_holds_the_prompt(self):
        await self.switched(True)

        async def slow(*args, **kwargs):
            await asyncio.sleep(0.4)

        async def failed(*args, **kwargs):
            raise OperationalError("SELECT 1", {}, Exception("connection lost"))

        for label, reading in {"slow": slow, "failed": failed}.items():
            with self.subTest(label):
                said, request = self.asked()
                with patch.object(conversation.sticky, "apply", reading):
                    with self.assertLogs("uvicorn.error", level="WARNING"):
                        _, messages, _, _ = await TurnTrace().prepare(said, request, authenticated_ha=False)
                self.assertEqual((said._principal.trust, said._principal.sticky), ("household", False))
                self.assertEqual(messages[-1]["role"], "user")
