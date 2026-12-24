"""The presence and recalled blocks that close the user message when memory v2 is on."""

from datetime import UTC, datetime, timedelta
import json
import os
from types import SimpleNamespace
import unittest
from uuid import uuid4

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from biflok import memory_v2_settings, presence
from biflok.config import Backend, Settings
from biflok.conversation import HOUSE_CONTEXT_GUIDANCE, MEMORY_V2_GUIDANCE, Turn, TurnTrace
from biflok.db import database_url
from biflok.identity import Principal

DATABASE = os.getenv("POSTGRES_DB") == "biflok_tool_test"
ASSISTANT = "biflok"


class SessionStartTests(unittest.TestCase):
    def test_the_session_starts_after_the_first_long_pause(self):
        now = datetime(2026, 1, 1, 12, tzinfo=UTC)
        times = [now - timedelta(minutes=minutes) for minutes in (1, 10, 50, 55)]
        self.assertEqual(presence.session_start(times, now, timedelta(minutes=30)), times[1])

    def test_a_quiet_thread_starts_its_session_now(self):
        now = datetime(2026, 1, 1, 12, tzinfo=UTC)
        times = [now - timedelta(hours=7)]
        self.assertEqual(presence.session_start(times, now, timedelta(minutes=30)), now)

    def test_only_a_known_person_or_a_sticky_voice_has_a_thread(self):
        self.assertEqual(presence.personal(Principal("p", "recognized", "x", (), None, False)), "p")
        self.assertIsNone(presence.personal(Principal("p", "probable", "x", (), None, True)))
        self.assertEqual(presence.personal(Principal("p", "probable", "x", (), None, True, sticky=True)), "p")
        self.assertIsNone(presence.personal(Principal(None, "household", "x", (), None, True)))


class SentRecentlyTests(unittest.IsolatedAsyncioTestCase):
    """Turn 1589: the apology for turn 1545 was listed as something "you sent recently"."""

    async def test_an_apology_for_a_background_turn_is_not_listed(self):
        now = datetime(2026, 12, 19, 13, 13, tzinfo=UTC)
        sent = [
            {"created_at": now - timedelta(hours=4, minutes=29), "outbound_kind": "background_failure",
             "reply_text": 'Sorry, I couldn\'t finish looking into "In Denmark, Christmas is on the '
                           'twenty-fourth of December, not twenty-fifth.".', "channel": "outbound"},
            {"created_at": now - timedelta(hours=2), "outbound_kind": "reminder",
             "reply_text": "Buy milk", "channel": "outbound"},
        ]

        class Connection:
            async def execute(self, statement, parameters=None):
                sql = str(statement)
                kept = [row for row in sent if "IS DISTINCT FROM 'background_failure'" not in sql
                        or row["outbound_kind"] != "background_failure"]
                return SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: []),
                                       mappings=lambda: SimpleNamespace(first=lambda: None, all=lambda: kept))

        async def no_loops(*args, **kwargs):
            return []

        original = presence.open_loops.due
        presence.open_loops.due = no_loops
        self.addCleanup(setattr, presence.open_loops, "due", original)
        block, _ = await presence.block(Connection(), Principal("hugo", "verified", "console_user", (), "adult"),
                                        ASSISTANT, now, memory_v2_settings.MemoryV2Settings())
        self.assertIn("you_sent_recently: 12:13 reminder \"Buy milk\"", block)
        self.assertNotIn("couldn't finish", block)


@unittest.skipUnless(DATABASE, "requires the disposable test database")
class PromptTailTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.engine = create_async_engine(database_url())
        self.addAsyncCleanup(self.engine.dispose)
        self.suffix = uuid4().hex[:8]
        self.person = f"tail-fixture-{self.suffix}"
        self.other = f"tail-fixture-{self.suffix}-mila"
        self.addAsyncCleanup(memory_v2_settings.invalidate)
        self.addAsyncCleanup(self.remove_rows)
        async with self.engine.begin() as connection:
            await connection.execute(text("""
                INSERT INTO people (key, display_name, kind, timezone)
                VALUES (:person, 'Hugo', 'adult', 'Europe/Copenhagen'),
                       (:other, 'Mila', 'adult', 'Europe/Copenhagen')
            """), {"person": self.person, "other": self.other})

    async def remove_rows(self):
        async with self.engine.begin() as connection:
            await connection.execute(text("DELETE FROM open_loops WHERE person_key LIKE :p"),
                                     {"p": f"tail-fixture-{self.suffix}%"})
            await connection.execute(text("DELETE FROM conversation_turns WHERE person_key LIKE :p"),
                                     {"p": f"tail-fixture-{self.suffix}%"})
            await connection.execute(text("DELETE FROM people WHERE key LIKE :p"),
                                     {"p": f"tail-fixture-{self.suffix}%"})
            await connection.execute(text("DELETE FROM settings WHERE key = 'memory_v2'"))
        memory_v2_settings.invalidate()

    async def switched(self, enabled: bool) -> None:
        async with self.engine.begin() as connection:
            await connection.execute(text("""
                INSERT INTO settings (key, value, updated_by)
                VALUES ('memory_v2', CAST(:value AS jsonb), 'fixture')
                ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value
            """), {"value": json.dumps({"enabled": enabled})})
        memory_v2_settings.invalidate()

    async def store(self, *, person=None, user="Fixture question", reply="Fixture reply",
                    seconds=0, kind="exchange", outbound_kind=None, channel="matrix") -> None:
        who = person or self.person
        outbound = kind == "outbound"
        async with self.engine.begin() as connection:
            await connection.execute(text("""
                INSERT INTO conversation_turns (turn_id, assistant_id, person_key, trust, thread_key,
                    channel, source, user_text, reply_text, kind, outbound_kind, created_at)
                VALUES (:turn_id, :assistant, :person, 'recognized', :thread, :channel, :channel,
                    :user_text, :reply, :kind, :outbound_kind, now() - make_interval(secs => :seconds))
            """), {"turn_id": None if outbound else uuid4(), "assistant": ASSISTANT, "person": who,
                   "thread": f"p:{who}:{ASSISTANT}", "channel": channel,
                   "user_text": None if outbound else user, "reply": reply, "kind": kind,
                   "outbound_kind": outbound_kind, "seconds": seconds})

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

    async def user_message(self, said_text: str, who: Principal | None = None) -> str:
        said = Turn(text=said_text, persona=ASSISTANT)
        said._principal = who or Principal(self.person, "verified", "ha_user", (), None, False)
        _, messages, _, _ = await TurnTrace().prepare(said, self.request(), authenticated_ha=False)
        return messages[-1]["content"]

    async def test_the_blocks_close_the_user_message_in_order(self):
        await self.switched(True)
        await self.store(user="what was that Danish film called", reply="Druk, from 2020", seconds=3 * 86_400)
        await self.store(kind="outbound", outbound_kind="reminder", reply="buy toilet paper", seconds=2_700)
        content = await self.user_message("what was that film we talked about?")
        turn_context = content.index("</turn_context>")
        presence_at = content.index("<presence>")
        recalled_at = content.index("<recalled")
        self.assertLess(turn_context, presence_at)
        self.assertLess(presence_at, recalled_at)
        self.assertTrue(content.rstrip().endswith("</recalled>"))
        self.assertIn('you_sent_recently:', content)
        self.assertIn('reminder "buy toilet paper"', content)
        self.assertIn("Druk", content[recalled_at:])
        self.assertIn("Matrix", content[recalled_at:])

    async def test_a_quiet_command_carries_no_recalled_block(self):
        await self.switched(True)
        await self.store(user="turn on the kitchen lights", reply="Done", seconds=2 * 86_400)
        content = await self.user_message("turn on the kitchen lights")
        self.assertNotIn("<recalled", content)

    async def test_another_persons_past_never_reaches_the_prompt(self):
        await self.switched(True)
        await self.store(person=self.other, user="the secret Druk plan", seconds=86_400)
        content = await self.user_message("what was the Druk plan we talked about?")
        self.assertNotIn("secret", content)

    async def test_a_due_loop_is_raised_once(self):
        await self.switched(True)
        async with self.engine.begin() as connection:
            await connection.execute(text("""
                INSERT INTO open_loops (person_key, assistant_id, text, due_after, expires_at)
                VALUES (:person, :assistant, 'ask how the dentist appointment went',
                        now() - interval '1 hour', now() + interval '2 days')
            """), {"person": self.person, "assistant": ASSISTANT})
        first = await self.user_message("good morning")
        self.assertIn("open_loop_due: ask how the dentist appointment went", first)
        second = await self.user_message("good morning")
        self.assertNotIn("open_loop_due", second)

    async def test_with_the_switch_off_the_prompt_has_neither_block(self):
        await self.switched(False)
        await self.store(user="what was that Danish film called", reply="Druk", seconds=3 * 86_400)
        content = await self.user_message("what was that film we talked about?")
        self.assertNotIn("<presence>", content)
        self.assertNotIn("<recalled", content)
        self.assertTrue(content.rstrip().endswith("</turn_context>"))

    async def test_the_guidance_is_in_the_system_prompt_only_with_the_switch_on(self):
        said = Turn(text="hello", persona=ASSISTANT)
        said._principal = Principal(self.person, "verified", "ha_user", (), None, False)
        await self.switched(True)
        _, on, _, _ = await TurnTrace().prepare(said, self.request(), authenticated_ha=False)
        self.assertIn(MEMORY_V2_GUIDANCE, on[0]["content"])
        await self.switched(False)
        _, off, _, _ = await TurnTrace().prepare(said, self.request(), authenticated_ha=False)
        self.assertNotIn("Continuity:", off[0]["content"])
        self.assertIn(HOUSE_CONTEXT_GUIDANCE, off[0]["content"])
        self.assertIn(HOUSE_CONTEXT_GUIDANCE, on[0]["content"])

    async def test_now_playing_follows_the_turn_context_and_precedes_presence(self):
        from biflok import now_playing
        from biflok.now_playing import PlayerNow
        import time as clock
        await self.switched(True)
        request = self.request()
        request.app.state.now_playing = now_playing.NowPlaying([PlayerNow(
            "media_player.kitchen", "Kitchen", "kitchen", "playing", "Song", "Artist", None, 0.4, (),
            datetime.now(UTC))], clock.monotonic(), True)
        said = Turn(text="skip this track", persona=ASSISTANT, area_id="kitchen")
        said._principal = Principal(self.person, "verified", "ha_user", (), None, False)
        _, messages, _, _ = await TurnTrace().prepare(said, request, authenticated_ha=False)
        content = messages[-1]["content"]
        self.assertLess(content.index("</turn_context>"), content.index("<now_playing>"))
        self.assertLess(content.index("</now_playing>"), content.index("<presence>"))
        self.assertNotIn('"Song" by Artist', messages[0]["content"])

    async def test_a_satellite_turn_names_its_room_in_the_turn_context(self):
        await self.switched(True)
        said = Turn(text="Play some cool rock music in here.", persona=ASSISTANT, area_id="bedroom")
        said._principal = Principal(self.person, "verified", "ha_user", (), None, False)
        _, messages, _, _ = await TurnTrace().prepare(said, self.request(), authenticated_ha=False)
        content = messages[-1]["content"]
        line = content.index("This request came from the bedroom speaker; 'here' / 'in here' means the bedroom.")
        self.assertLess(content.index("<turn_context>"), line)
        self.assertLess(line, content.index("</turn_context>"))

    async def test_an_unknown_voice_has_no_presence(self):
        await self.switched(True)
        content = await self.user_message(
            "good morning", Principal(None, "household", "satellite", (), None, True))
        self.assertNotIn("<presence>", content)
