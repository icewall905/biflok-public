"""Memory storage, recall ordering and deterministic curation."""

from datetime import datetime, timedelta, timezone
import json
import os
import unittest
from uuid import uuid4

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from biflok.db import database_url
from biflok.memory import (
    Curator,
    Decision,
    Memory,
    MemoryStore,
    NewMemory,
    Recall,
    combine,
    normalise_content,
    plan_decisions,
    recall_detail,
)

NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)
STALE_BEFORE = NOW - timedelta(days=180)


def memory(
    memory_id: int,
    *,
    person: str = "fixture-adult",
    content: str = "Synthetic memory",
    importance: float = 0.5,
    updated_at: datetime = NOW,
) -> Memory:
    return Memory(
        id=memory_id,
        assistant="biflok",
        person=person,
        category="fact",
        content=content,
        importance=importance,
        source_turn=None,
        source="learned",
        created_at=updated_at,
        updated_at=updated_at,
    )


def fixture_embedding(content: str) -> list[float]:
    seed = sum(ord(character) for character in content)
    return [1.0 if (index + seed) % 384 == 0 else 0.0 for index in range(384)]


class CuratorPlanTests(unittest.TestCase):
    def plan(self, memories):
        return plan_decisions(memories, stale_before=STALE_BEFORE)

    def test_duplicates_keep_the_highest_importance_whatever_the_order(self):
        weaker = memory(1, content="Prefers oat  milk", importance=0.4)
        stronger = memory(2, content="prefers OAT milk", importance=0.9)
        expected = [Decision("duplicate", 1, "duplicate_content")]
        self.assertEqual(self.plan([weaker, stronger]), expected)
        self.assertEqual(self.plan([stronger, weaker]), expected)

    def test_equal_importance_keeps_the_oldest_memory(self):
        older = memory(1, content="Same fixture", importance=0.6)
        newer = memory(2, content="same  fixture", importance=0.6)
        self.assertEqual(self.plan([newer, older]), [Decision("duplicate", 2, "duplicate_content")])

    def test_the_same_content_for_two_people_is_not_a_duplicate(self):
        self.assertEqual(self.plan([memory(1), memory(2, person="fixture-child")]), [])

    def test_low_importance_untouched_for_more_than_180_days_is_stale(self):
        stale = memory(1, content="alpha fixture", importance=0.2, updated_at=NOW - timedelta(days=181))
        boundary = memory(2, content="beta fixture", importance=0.2, updated_at=NOW - timedelta(days=180))
        self.assertEqual(self.plan([stale, boundary]), [Decision("stale", 1, "low_importance_stale")])

    def test_recent_and_important_rows_are_kept(self):
        recent = memory(1, content="alpha fixture", importance=0.2, updated_at=NOW - timedelta(days=179))
        important = memory(2, content="beta fixture", importance=0.8, updated_at=NOW - timedelta(days=400))
        self.assertEqual(self.plan([recent, important]), [])

    def test_a_memory_is_decided_once_and_decisions_are_ordered(self):
        stale_duplicate = memory(4, content="Duplicate", importance=0.1, updated_at=NOW - timedelta(days=365))
        keeper = memory(2, content="duplicate", importance=0.6, updated_at=NOW - timedelta(days=365))
        plain_stale = memory(1, content="Separate fixture", importance=0.1, updated_at=NOW - timedelta(days=200))
        self.assertEqual(self.plan([stale_duplicate, keeper, plain_stale]), [
            Decision("stale", 1, "low_importance_stale"),
            Decision("duplicate", 4, "duplicate_content"),
        ])

    def test_the_kept_duplicate_can_still_be_stale(self):
        keeper = memory(2, content="Synthetic memory", importance=0.1, updated_at=NOW - timedelta(days=365))
        duplicate = memory(3, content="synthetic  MEMORY", importance=0.05, updated_at=NOW - timedelta(days=365))
        self.assertEqual(self.plan([keeper, duplicate]), [
            Decision("stale", 2, "low_importance_stale"),
            Decision("duplicate", 3, "duplicate_content"),
        ])


class ContentTests(unittest.TestCase):
    def test_normalisation_collapses_whitespace_and_case(self):
        self.assertEqual(normalise_content("  Oat\tMilk\nplease "), "oat milk please")
        self.assertEqual(normalise_content("Straße"), normalise_content("STRASSE"))

    def test_new_memory_strips_and_defaults(self):
        stored = NewMemory(category="fact", content="  Loves rye bread  ")
        self.assertEqual((stored.content, stored.importance), ("Loves rye bread", 0.5))

    def test_new_memory_rejects_empty_or_oversized_content(self):
        for content in ("", "   ", "x" * 2001):
            with self.assertRaises(ValueError):
                NewMemory(category="fact", content=content)

    def test_new_memory_rejects_importance_outside_the_unit_interval(self):
        for importance in (-0.01, 1.01):
            with self.assertRaises(ValueError):
                NewMemory(category="fact", content="Synthetic memory", importance=importance)


class RecallOrderTests(unittest.TestCase):
    def test_nearest_neighbours_precede_importance_and_repeats_are_dropped(self):
        nearest = [Recall(memory=memory(3), score=0.97), Recall(memory=memory(1), score=0.81)]
        filler = [
            Recall(memory=memory(1), score=0.9),
            Recall(memory=memory(5), score=0.6),
            Recall(memory=memory(7), score=0.5),
        ]
        self.assertEqual([recall.memory.id for recall in combine(nearest, filler, limit=4)], [3, 1, 5, 7])
        self.assertEqual([recall.memory.id for recall in combine(nearest, filler, limit=2)], [3, 1])
        self.assertEqual(combine([], [], limit=5), [])


class EventRedactionTests(unittest.TestCase):
    def test_recall_detail_carries_identifiers_and_scores_but_no_content(self):
        recalls = [
            Recall(memory=memory(1, content="Secret oat milk preference"), score=0.987654321),
            Recall(memory=memory(7, content="Secret front door code"), score=0.5),
        ]
        detail = recall_detail(recalls)
        self.assertEqual(detail, {"memory_ids": [1, 7], "scores": [0.987654, 0.5]})
        rendered = json.dumps(detail)
        self.assertNotIn("Secret", rendered)
        self.assertNotIn("oat milk", rendered)
        self.assertNotIn("door code", rendered)


@unittest.skipUnless(os.getenv("POSTGRES_DB") == "biflok_tool_test", "requires the disposable test database")
class MemoryStoreTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.person = f"memory-fixture-{uuid4()}"
        self.other = f"{self.person}-other"
        self.engine = create_async_engine(database_url())
        self.store = MemoryStore(self.engine, embedder=fixture_embedding)
        self.bare = MemoryStore(self.engine)
        self.addAsyncCleanup(self.engine.dispose)
        self.addAsyncCleanup(self.remove_rows)

    async def remove_rows(self):
        async with self.engine.begin() as connection:
            for table in ("memory_events", "memories"):
                await connection.execute(
                    text(f"DELETE FROM {table} WHERE person LIKE :prefix"), {"prefix": f"{self.person}%"},
                )

    async def remember(self, content, *, category="fact", importance=0.5, store=None, **extra):
        return await (store or self.store).remember(
            NewMemory(category=category, content=content, importance=importance), person=self.person, **extra,
        )

    async def test_round_trip_orders_by_importance_and_redacts_events(self):
        turn = uuid4()
        low = await self.remember("alpha fixture", importance=0.1)
        high = await self.remember("beta fixture", category="event", importance=0.9)
        middle = await self.remember("gamma fixture", category="routine", importance=0.5,
                                     assistant="archer", source_turn=turn)
        recalls = await self.store.recall(self.person, limit=2)
        self.assertEqual([recall.memory.id for recall in recalls], [high.id, middle.id])
        self.assertEqual((recalls[0].memory.category, recalls[0].memory.assistant), ("event", "biflok"))
        self.assertEqual((recalls[1].memory.assistant, recalls[1].memory.source_turn), ("archer", turn))
        scoped = await self.store.recall(self.person, categories=["fact", "event"])
        self.assertEqual([recall.memory.id for recall in scoped], [high.id, low.id])
        events = await self.store.events(self.person)
        kinds = [event.kind for event in events]
        self.assertCountEqual(kinds, ["recall", "recall", "remember", "remember", "remember"])
        self.assertEqual(events[0].detail["memory_ids"], [high.id, low.id])
        self.assertEqual(events[1].detail["memory_ids"], [high.id, middle.id])
        rendered = json.dumps([event.detail for event in events])
        for content in ("alpha", "beta", "gamma"):
            self.assertNotIn(content, rendered)

    async def test_recall_is_person_scoped_and_excludes_soft_deletes(self):
        mine = await self.remember("alpha fixture")
        theirs = await self.store.remember(NewMemory(category="fact", content="beta fixture"), person=self.other)
        self.assertEqual([recall.memory.id for recall in await self.store.recall(self.person)], [mine.id])
        self.assertEqual([recall.memory.id for recall in await self.store.recall(self.other)], [theirs.id])
        self.assertFalse(await self.store.forget(self.person, theirs.id))
        self.assertTrue(await self.store.forget(self.person, mine.id))
        self.assertFalse(await self.store.forget(self.person, mine.id))
        self.assertEqual(await self.store.recall(self.person), [])
        self.assertEqual([recall.memory.id for recall in await self.store.recall(self.other)], [theirs.id])
        async with self.engine.connect() as connection:
            deleted_at = await connection.scalar(
                text("SELECT deleted_at FROM memories WHERE id = :id"), {"id": mine.id},
            )
        self.assertIsNotNone(deleted_at)
        kinds = [event.kind for event in await self.store.events(self.person, limit=10)]
        self.assertEqual(kinds[0], "recall")
        self.assertCountEqual(kinds[1:], ["forget", "recall", "remember"])

    async def test_recall_prefers_the_nearest_embedding_then_fills_by_importance(self):
        target = await self.remember("alpha fixture", importance=0.2)
        distant = await self.remember("beta fixture", importance=0.9)
        first = await self.remember("gamma fixture", importance=0.95, store=self.bare)
        second = await self.remember("delta fixture", importance=0.4, store=self.bare)
        self.assertIsNone(self.bare.embed("gamma fixture"))
        query = fixture_embedding("alpha fixture")
        by_distance = await self.store.recall(self.person, limit=3, query_embedding=query)
        self.assertEqual([recall.memory.id for recall in by_distance], [target.id, distant.id, first.id])
        self.assertAlmostEqual(by_distance[0].score, 1.0, places=6)
        self.assertAlmostEqual(by_distance[1].score, 0.0, places=6)
        self.assertAlmostEqual(by_distance[2].score, 0.95, places=3)
        filled = await self.store.recall(self.person, limit=4, query_embedding=query)
        self.assertEqual([recall.memory.id for recall in filled], [target.id, distant.id, first.id, second.id])
        by_importance = await self.store.recall(self.person, limit=4)
        self.assertEqual([recall.memory.id for recall in by_importance], [first.id, distant.id, second.id, target.id])
        with self.assertRaises(ValueError):
            await self.store.recall(self.person, query_embedding=[0.0, 1.0])

    async def test_curator_soft_deletes_duplicates_once(self):
        keep = await self.remember("Prefers oat milk", category="preference", importance=0.8)
        duplicate = await self.remember(" prefers  OAT   milk ", category="preference", importance=0.3)
        curator = Curator(self.store)
        self.assertEqual(await curator.plan(self.person), [Decision("duplicate", duplicate.id, "duplicate_content")])
        self.assertEqual(await curator.apply(self.person), 1)
        self.assertEqual([memory.id for memory in await self.store.live(self.person)], [keep.id])
        self.assertEqual(await curator.apply(self.person), 0)
        curate = [event for event in await self.store.events(self.person) if event.kind == "curate"]
        self.assertEqual([(event.memory_id, event.detail) for event in curate], [
            (duplicate.id, {"kind": "duplicate", "reason": "duplicate_content"}),
        ])

    async def test_curator_marks_low_importance_rows_untouched_for_more_than_180_days(self):
        stale = await self.remember("alpha fixture", category="event", importance=0.1)
        fresh = await self.remember("beta fixture", category="event", importance=0.1)
        sharp = await self.remember("gamma fixture", category="event", importance=0.9)
        async with self.engine.begin() as connection:
            await connection.execute(text("""
                UPDATE memories SET source = 'learned', created_at = now() - interval '181 days', updated_at = now() - interval '181 days'
                WHERE id = ANY(CAST(:ids AS bigint[]))
            """), {"ids": [stale.id, sharp.id]})
        self.assertEqual(await Curator(self.store).plan(self.person), [
            Decision("stale", stale.id, "low_importance_stale"),
        ])
        self.assertEqual(await Curator(self.store).apply(self.person), 1)
        self.assertEqual([memory.id for memory in await self.store.live(self.person)], [fresh.id, sharp.id])
