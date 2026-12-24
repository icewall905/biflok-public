"""Recall: the memories, episodes and past turns a turn's wording points back at."""

import asyncio
from datetime import UTC, datetime, timedelta
import json
import os
import unittest
from unittest.mock import patch
from uuid import uuid4

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from biflok import memory, recall
from biflok.db import database_url
from biflok.identity import Principal
from biflok.memory_v2_settings import MemoryV2Settings
from biflok.recall_cues import Cues, Window

DATABASE = os.getenv("POSTGRES_DB") == "biflok_tool_test"
ASSISTANT = "biflok"
NOW = datetime(2026, 12, 10, 5, 45, tzinfo=UTC)


def vector(index: int) -> list[float]:
    """An embedding on one axis, so two of them are either the same or square to each other."""
    values = [0.0] * memory.EMBEDDING_DIMENSIONS
    values[index] = 1.0
    return values


def angled(similarity: float) -> list[float]:
    """An embedding at a known cosine similarity to :func:`vector` zero."""
    values = [0.0] * memory.EMBEDDING_DIMENSIONS
    values[0] = similarity
    values[1] = max(1 - similarity ** 2, 0.0) ** 0.5
    return values


def principal(person=None, trust="verified", *, shared=False, sticky=False) -> Principal:
    return Principal(person, trust, "ha_user", (), None, shared, None, sticky)


class RenderTests(unittest.TestCase):
    """The recalled block, exactly as the model is taught to read it."""

    def test_one_item_of_each_kind_is_the_golden_block(self):
        items = [
            recall.RecallItem("memory", datetime(2026, 11, 2, 9, 0, tzinfo=UTC), "saved", None,
                              "Hugo is allergic to cashews.", 0.81, 1),
            recall.RecallItem(
                "conversation", datetime(2026, 12, 8, 20, 14, tzinfo=UTC), "matrix", None,
                'Hugo: "what was that Danish film we talked about?" \u2014 You: "Druk (Another '
                'Round), 2020."', 0.72, 2,
            ),
            recall.RecallItem(
                "episode", datetime(2026, 12, 6, 12, 0, tzinfo=UTC), "voice", "kitchen",
                "Planned Lena's birthday party: cake from Lagkagehuset, 12 guests. "
                "Open: book bouncy castle.", 0.63, 3,
            ),
        ]
        self.assertEqual(recall.render(items, NOW), (
            '<recalled note="Past conversations and saved memories. NOT part of the current '
            "conversation. Use only if relevant; never read them out verbatim; if unsure whether "
            'the user means one of these, ask.">\n'
            "[memory \u00b7 saved 2026-11-02] Hugo is allergic to cashews.\n"
            "[conversation \u00b7 Tue 2026-12-08 21:14 \u00b7 2 days ago \u00b7 Matrix] "
            'Hugo: "what was that Danish film we talked about?" \u2014 You: "Druk (Another '
            'Round), 2020."\n'
            "[episode \u00b7 Sun 2026-12-06 \u00b7 4 days ago \u00b7 Voice, kitchen] "
            "Planned Lena's birthday party: cake from Lagkagehuset, 12 guests. "
            "Open: book bouncy castle.\n"
            "</recalled>"
        ))

    def test_nothing_is_recalled_into_an_empty_block(self):
        self.assertEqual(recall.render([], NOW), "")

    def test_the_relative_age_reads_how_a_person_says_it(self):
        self.assertEqual(
            [recall._age(NOW - timedelta(days=days), NOW) for days in (0, 1, 4, 9, 21)],
            ["today", "yesterday", "4 days ago", "1 week ago", "3 weeks ago"],
        )

    def test_only_a_voice_names_the_room_it_was_spoken_in(self):
        self.assertEqual(recall._label("voice", "kitchen"), "Voice, kitchen")
        self.assertEqual(recall._label("voice", None), "Voice")
        self.assertEqual(recall._label("matrix", "kitchen"), "Matrix")
        self.assertEqual(recall._label("console", None), "Console")


class SlowSourceTests(unittest.IsolatedAsyncioTestCase):
    """A source that never answers costs the turn nothing."""

    async def test_a_source_slower_than_the_budget_contributes_nothing(self):
        async def slower_than_the_budget(*args, **kwargs):
            await asyncio.sleep(2)
            return [recall._Found("episode", datetime.now(UTC), "voice", 1, "Druk again", 0.9)]

        async def one_turn(*args, **kwargs):
            return [recall._Found("conversation", datetime.now(UTC), "matrix", 2,
                                  'Hugo: "Druk" \u2014 You: "Another Round"', 0.9)]

        started = asyncio.get_running_loop().time()
        with patch.object(recall, "_episodes", slower_than_the_budget), \
                patch.object(recall, "_turns", one_turn):
            items = await recall.gather(None, principal("fixture-person"), "Druk", None,
                                        Cues(True, None, ["druk"]), MemoryV2Settings())
        self.assertLess(asyncio.get_running_loop().time() - started, 0.5)
        self.assertEqual([(item.kind, item.id) for item in items], [("conversation", 2)])


@unittest.skipUnless(DATABASE, "requires the disposable test database")
class RecallTests(unittest.IsolatedAsyncioTestCase):
    """One household of two people, their transcript and their saved memories."""

    async def asyncSetUp(self):
        # These tests are about what is found. A busy computer must not turn the live limit into a miss.
        patience = patch.object(recall, "TIMEOUT", 10)
        patience.start()
        self.addCleanup(patience.stop)
        self.engine = create_async_engine(database_url())
        self.addAsyncCleanup(self.engine.dispose)
        self.suffix = uuid4().hex[:8]
        self.person = f"recall-fixture-{self.suffix}"
        self.other = f"recall-fixture-{self.suffix}-mila"
        self.satellite = f"assist_satellite.recall_fixture_{self.suffix}"
        self.addAsyncCleanup(self.remove_rows)
        await self.remove_rows()
        async with self.engine.begin() as connection:
            await connection.execute(text("""
                INSERT INTO people (key, display_name, kind, timezone)
                VALUES (:person, 'Hugo', 'adult', 'Europe/Copenhagen'),
                       (:other, 'Mila', 'child', 'Europe/Copenhagen')
            """), {"person": self.person, "other": self.other})

    async def remove_rows(self):
        async with self.engine.begin() as connection:
            for table in ("memory_events", "memories"):
                await connection.execute(text(f"DELETE FROM {table} WHERE person LIKE :pattern"),
                                         {"pattern": f"recall-fixture-{self.suffix}%"})
            await connection.execute(text("""
                DELETE FROM conversation_turns WHERE person_key LIKE :pattern
                    OR satellite_id = :satellite
            """), {"pattern": f"recall-fixture-{self.suffix}%", "satellite": self.satellite})
            await connection.execute(text("DELETE FROM episodes WHERE person_key LIKE :pattern"),
                                     {"pattern": f"recall-fixture-{self.suffix}%"})
            await connection.execute(text("DELETE FROM people WHERE key LIKE :pattern"),
                                     {"pattern": f"recall-fixture-{self.suffix}%"})

    async def said(self, *, user="Fixture question", reply="Fixture reply", seconds=60,
                   person=None, thread=None, channel="matrix", area=None, satellite=None,
                   embedding=None, episode=None, recallable=True, turn_id=None) -> int:
        """One transcript row, as ``transcript.record`` writes it, and its id."""
        who = self.person if person is None else person
        key = thread or (f"s:{satellite}" if satellite else f"p:{who}:{ASSISTANT}")
        async with self.engine.begin() as connection:
            return await connection.scalar(text("""
                INSERT INTO conversation_turns (
                    turn_id, assistant_id, person_key, trust, thread_key, channel, source,
                    satellite_id, area_id, user_text, reply_text, kind, recallable, episode_id,
                    embedding, created_at
                ) VALUES (
                    :turn_id, :assistant, :person, 'verified', :thread, :channel, :channel,
                    :satellite, :area, :user_text, :reply_text, 'exchange', :recallable, :episode,
                    CAST(CAST(:embedding AS text) AS vector),
                    now() - make_interval(secs => :seconds)
                )
                RETURNING id
            """), {
                "turn_id": turn_id or uuid4(), "assistant": ASSISTANT, "person": who,
                "thread": key, "channel": channel, "satellite": satellite, "area": area,
                "user_text": user, "reply_text": reply, "recallable": recallable,
                "episode": episode,
                "embedding": None if embedding is None else memory.format_embedding(embedding),
                "seconds": seconds,
            })

    async def episode_at(self, *, person=None, summary="Fixture episode", seconds=86_400,
                         importance=0.5, embedding=None, open_loops=(), channel="voice",
                         area=None) -> int:
        """One closed session of a personal thread, and the area its last turn was spoken in."""
        who = self.person if person is None else person
        thread = f"p:{who}:{ASSISTANT}"
        async with self.engine.begin() as connection:
            found = await connection.scalar(text("""
                INSERT INTO episodes (assistant_id, person_key, thread_key, started_at, ended_at,
                    turn_count, channels, title, summary, keywords, open_loops, importance,
                    embedding, status)
                VALUES (:assistant, :person, :thread,
                    now() - make_interval(secs => :started), now() - make_interval(secs => :seconds),
                    2, CAST(:channels AS text[]), :title, :summary, CAST(:keywords AS text[]),
                    CAST(:open_loops AS jsonb), :importance,
                    CAST(CAST(:embedding AS text) AS vector), 'ready')
                RETURNING id
            """), {
                "assistant": ASSISTANT, "person": who, "thread": thread, "started": seconds + 600,
                "seconds": seconds, "channels": [channel], "title": summary[:80],
                "summary": summary, "keywords": [], "importance": importance,
                "open_loops": json.dumps([{"text": loop} for loop in open_loops]),
                "embedding": None if embedding is None else memory.format_embedding(embedding),
            })
            if area:
                await connection.execute(text("""
                    INSERT INTO conversation_turns (assistant_id, person_key, trust, thread_key,
                        channel, source, area_id, user_text, reply_text, kind, episode_id, created_at)
                    VALUES (:assistant, :person, 'verified', :thread, :channel, :channel, :area,
                        NULL, 'Fixture reply', 'outbound', :episode,
                        now() - make_interval(secs => :seconds))
                """), {"assistant": ASSISTANT, "person": who, "thread": thread,
                       "channel": channel, "area": area, "episode": found,
                       "seconds": max(seconds - 60, 0)})
            return found

    async def remember(self, *, content, person=None, scope="household", sensitivity="normal",
                       importance=0.5, seconds=86_400, embedding=None) -> int:
        """One saved memory, household-wide or one person's, as the memory store writes it."""
        async with self.engine.begin() as connection:
            return await connection.scalar(text("""
                INSERT INTO memories (assistant, person, category, content, importance, scope,
                    sensitivity, source, embedding, created_at, updated_at)
                VALUES (:assistant, :person, 'fact', :content, :importance, :scope, :sensitivity,
                    'explicit', CAST(CAST(:embedding AS text) AS vector),
                    now() - make_interval(secs => :seconds), now() - make_interval(secs => :seconds))
                RETURNING id
            """), {
                "assistant": ASSISTANT, "person": self.person if person is None else person,
                "content": content, "importance": importance, "scope": scope,
                "sensitivity": sensitivity,
                "embedding": None if embedding is None else memory.format_embedding(embedding),
                "seconds": seconds,
            })

    async def gather(self, *, query="Druk and the Danish film", cues=None, who=None,
                     settings=None, embedding=None, exclude=(), satellite=None):
        return await recall.gather(
            self.engine, who or principal(self.person), query, embedding,
            cues or Cues(True, None, ["druk"]), settings or MemoryV2Settings(), exclude,
            satellite_id=satellite,
        )

    async def test_another_persons_own_thread_never_comes_back(self):
        mine = await self.said(user="Druk was the Danish film, I think", seconds=3_600)
        theirs = await self.said(user="Druk was the Danish film, Mila says so", seconds=3_600,
                                 person=self.other)
        their_episode = await self.episode_at(summary="Druk and the Danish film, with Mila",
                                              person=self.other, seconds=7_200)
        items = await self.gather(cues=Cues(True, None, ["druk"]))
        self.assertEqual([(item.kind, item.id) for item in items], [("conversation", mine)])
        self.assertNotIn(theirs, [item.id for item in items])
        self.assertNotIn(their_episode, [item.id for item in items])

    async def test_the_satellite_thread_is_read_only_where_it_was_spoken(self):
        there = await self.said(user="Druk is on tonight", person=self.other, satellite=self.satellite,
                                channel="voice", area="kitchen", seconds=3_600)
        cues = Cues(True, None, ["druk"])
        self.assertEqual(await self.gather(cues=cues), [])
        items = await self.gather(cues=cues, satellite=self.satellite)
        self.assertEqual([(item.kind, item.id) for item in items], [("conversation", there)])
        self.assertTrue(items[0].text.startswith("Mila: "))
        self.assertEqual((items[0].channel, items[0].area), ("voice", "kitchen"))

    async def test_a_sticky_principal_reads_turns_but_no_private_memories(self):
        private = await self.remember(content="Hugo is allergic to cashews", scope="person",
                                      sensitivity="private")
        shared = await self.remember(content="Cashews are kept in the pantry")
        turn = await self.said(user="the cashew question", seconds=3_600)
        cues = Cues(True, None, ["cashew"])
        sticky = principal(self.person, "probable", shared=True, sticky=True)
        items = await self.gather(query="cashew", cues=cues, who=sticky)
        self.assertEqual({item.id for item in items if item.kind == "memory"}, {shared})
        self.assertIn(turn, [item.id for item in items])
        self.assertNotIn(private, [item.id for item in items if item.kind == "memory"])
        known = await self.gather(query="cashew", cues=cues)
        self.assertEqual({item.id for item in known if item.kind == "memory"}, {private, shared})

    async def test_an_anonymous_turn_gets_the_house_memories_only(self):
        shared = await self.remember(content="Cashews are kept in the pantry")
        await self.remember(content="Hugo is allergic to cashews", scope="person",
                            sensitivity="private")
        await self.said(user="the cashew question", seconds=3_600)
        await self.episode_at(summary="Cashews and the pantry", seconds=7_200)
        items = await self.gather(query="cashews", cues=Cues(True, None, ["cashews"]),
                                  who=principal(None, "unknown"))
        self.assertEqual([(item.kind, item.id) for item in items], [("memory", shared)])

    async def test_a_temporal_window_keeps_only_the_turns_inside_it(self):
        inside = await self.said(user="we booked the bouncy castle", seconds=86_400)
        outside = await self.said(user="we bought the cake", seconds=3 * 86_400)
        yesterday = datetime.now(UTC) - timedelta(days=1)
        window = Window(yesterday - timedelta(hours=2), yesterday + timedelta(hours=2))
        items = await self.gather(cues=Cues(False, window, []))
        self.assertEqual([(item.kind, item.id) for item in items], [("conversation", inside)])
        self.assertNotIn(outside, [item.id for item in items])

    async def test_a_weak_match_needs_a_cue_or_a_stronger_score(self):
        turn = await self.said(user="Druk was the Danish film", reply="Another Round, 2020",
                               seconds=5 * 86_400, embedding=angled(0.5))
        self.assertEqual(await self.gather(cues=Cues(False, None, []), embedding=vector(0)), [])
        # A shared word is not a reference: "turn on the kitchen lights" shares words too.
        self.assertEqual(await self.gather(cues=Cues(False, None, ["druk"]), embedding=vector(0)), [])
        hinted = await self.gather(cues=Cues(True, None, ["druk"]), embedding=vector(0))
        self.assertEqual([(item.kind, item.id) for item in hinted], [("conversation", turn)])

    async def test_the_turns_already_in_front_of_the_turn_are_not_recalled(self):
        older = await self.said(user="the party plan we agreed on", seconds=3 * 86_400)
        turn_id = uuid4()
        newer = await self.said(user="the party plan today", seconds=600, turn_id=turn_id)
        cues = Cues(True, None, ["party"])
        self.assertEqual({item.id for item in await self.gather(cues=cues)}, {older, newer})
        self.assertEqual([item.id for item in await self.gather(cues=cues, exclude=[newer])], [older])
        self.assertEqual([item.id for item in await self.gather(cues=cues, exclude=[(turn_id, newer)])],
                         [older])

    async def test_an_episode_takes_the_place_of_its_own_turns(self):
        episode = await self.episode_at(summary="Druk and the Danish film we watched",
                                        seconds=86_400, area="kitchen",
                                        open_loops=("book bouncy castle",))
        await self.said(user="Druk was the Danish film", seconds=86_400 + 120, episode=episode)
        items = await self.gather(cues=Cues(True, None, ["druk"]))
        self.assertEqual([(item.kind, item.id) for item in items], [("episode", episode)])
        self.assertTrue(items[0].text.endswith(" Open: book bouncy castle."))
        self.assertEqual((items[0].channel, items[0].area), ("voice", "kitchen"))

    async def test_two_turns_with_the_same_opening_are_one_line(self):
        await self.said(user="the party plan is set for saturday", seconds=3_600)
        await self.said(user="the party plan is set for saturday", seconds=3_500)
        items = await self.gather(cues=Cues(True, None, ["party"]))
        self.assertEqual(len(items), 1)

    async def test_recall_reads_every_source_when_it_is_handed_a_session(self):
        turn = await self.said(user="Druk was the Danish film", seconds=3_600)
        saved = await self.remember(content="Druk is a Danish film", importance=0.9)
        async with AsyncSession(self.engine) as session:
            items = await recall.gather(session, principal(self.person), "Druk", None,
                                        Cues(True, None, ["druk"]), MemoryV2Settings())
        self.assertEqual({item.id for item in items}, {turn, saved})
        self.assertEqual({item.kind for item in items}, {"conversation", "memory"})

    async def test_the_budget_caps_the_items_and_the_characters(self):
        for day in range(1, 6):
            await self.said(user=f"the party plan number {day}", seconds=day * 86_400 + 1)
        cues = Cues(True, None, ["party"])
        roomy = await self.gather(cues=cues, settings=MemoryV2Settings(recall_max_items=6,
                                                                      recall_budget_chars=10_000))
        self.assertEqual(len(roomy), 5)
        capped = await self.gather(cues=cues, settings=MemoryV2Settings(recall_max_items=3,
                                                                       recall_budget_chars=10_000))
        self.assertEqual(len(capped), 3)
        small = await self.gather(cues=cues, settings=MemoryV2Settings(recall_max_items=6,
                                                                      recall_budget_chars=400))
        self.assertTrue(0 < len(small) < 5)
        lines = recall.render(small, datetime.now(UTC)).splitlines()[1:-1]
        self.assertEqual(len(lines), len(small))
        self.assertLessEqual(sum(len(line) for line in lines), 400)
