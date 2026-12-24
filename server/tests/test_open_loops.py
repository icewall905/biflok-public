"""A loop is offered once when it is due, answered or dropped, and swept when it expires."""

from datetime import datetime, timezone
import os
import unittest
from uuid import uuid4

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from biflok import open_loops
from biflok.db import database_url

DATABASE = os.getenv("POSTGRES_DB") == "biflok_tool_test"
ASSISTANT = "mycroft"
OTHER = "librarian"
NOBODY = object()
DENTIST = "Ask how the dentist appointment went"
HOURS_25 = 25 * 3600
HOURS_23 = 23 * 3600


def now() -> datetime:
    return datetime.now(timezone.utc)


class ContentWordTests(unittest.TestCase):
    def test_short_and_filler_words_are_not_matched_on(self):
        self.assertEqual(open_loops.content_words("Ask how the dentist appointment went"),
                         {"ask", "dentist", "appointment", "went"})
        self.assertEqual(open_loops.content_words("Go to it"), set())

    def test_case_and_punctuation_do_not_matter(self):
        self.assertEqual(open_loops.content_words("Dentist, Friday!"), {"dentist", "friday"})

    def test_danish_filler_words_are_skipped_too(self):
        self.assertEqual(open_loops.content_words("Spørg hvordan tandlægen gik"),
                         {"spørg", "tandlægen", "gik"})

    def test_no_text_is_no_words(self):
        self.assertEqual(open_loops.content_words(""), set())


@unittest.skipUnless(DATABASE, "requires the disposable test database")
class OpenLoopTests(unittest.IsolatedAsyncioTestCase):
    """One person's loops, and the loops of a second person and a second assistant."""

    async def asyncSetUp(self):
        self.engine = create_async_engine(database_url())
        self.addAsyncCleanup(self.engine.dispose)
        self.person = f"open-loop-fixture-{uuid4().hex[:8]}"
        self.other_person = f"{self.person}-other"
        self.addAsyncCleanup(self.remove_rows)
        await self.remove_rows()

    async def remove_rows(self):
        async with self.engine.begin() as connection:
            await connection.execute(text("DELETE FROM open_loops WHERE person_key LIKE :pattern"),
                                     {"pattern": f"{self.person}%"})

    async def loop(self, *, due: float, expires: float | None = 7 * 86_400, status: str = "open",
                   assistant=NOBODY, person=NOBODY, surfaced: float | None = None,
                   said: str = DENTIST) -> int:
        """One loop, due ``due`` seconds from now, expiring ``expires``, shown ``surfaced`` ago."""
        async with self.engine.begin() as connection:
            return await connection.scalar(text("""
                INSERT INTO open_loops (
                    person_key, assistant_id, text, due_after, expires_at, status, surfaced_at
                ) VALUES (
                    :person, :assistant, :said,
                    now() + make_interval(secs => CAST(:due AS double precision)),
                    CASE WHEN CAST(:expires AS double precision) IS NULL THEN NULL
                         ELSE now() + make_interval(secs => CAST(:expires AS double precision)) END,
                    :status,
                    CASE WHEN CAST(:surfaced AS double precision) IS NULL THEN NULL
                         ELSE now() - make_interval(secs => CAST(:surfaced AS double precision)) END
                )
                RETURNING id
            """), {"person": self.person if person is NOBODY else person,
                   "assistant": ASSISTANT if assistant is NOBODY else assistant,
                   "said": said, "due": due, "expires": expires, "status": status,
                   "surfaced": surfaced})

    async def find(self, loop_id: int) -> dict:
        """One loop as it now stands."""
        async with self.engine.connect() as connection:
            return dict((await connection.execute(text("""
                SELECT status, surfaced_at, due_after, expires_at FROM open_loops WHERE id = :id
            """), {"id": loop_id})).mappings().one())

    async def offered(self, *, assistant: str | None = ASSISTANT, person=NOBODY) -> list[dict]:
        return await open_loops.due(self.engine, self.person if person is NOBODY else person,
                                    assistant, now())

    async def test_the_loop_that_has_been_due_longest_comes_back_alone(self):
        oldest = await self.loop(due=-7200)
        await self.loop(due=-60)
        found = await self.offered()
        self.assertEqual([row["id"] for row in found], [oldest])
        self.assertEqual(found[0]["text"], DENTIST)
        self.assertEqual(set(found[0]), {"id", "text", "due_after", "expires_at", "created_at"})

    async def test_a_loop_is_offered_from_its_due_time_until_it_expires(self):
        await self.loop(due=60)
        self.assertEqual(await self.offered(), [])
        await self.remove_rows()
        await self.loop(due=-7200, expires=-60)
        self.assertEqual(await self.offered(), [])
        await self.remove_rows()
        await self.loop(due=-7200, expires=None)
        self.assertEqual(len(await self.offered()), 1)

    async def test_a_loop_already_shown_or_closed_is_not_due(self):
        for status in ("surfaced", "done", "dismissed"):
            with self.subTest(status=status):
                await self.remove_rows()
                await self.loop(due=-7200, status=status, surfaced=60)
                self.assertEqual(await self.offered(), [])

    async def test_a_loop_stays_with_the_assistant_that_wrote_it(self):
        written = await self.loop(due=-7200, assistant=OTHER)
        self.assertEqual(await self.offered(), [])
        self.assertEqual([row["id"] for row in await self.offered(assistant=OTHER)], [written])
        self.assertEqual(len(await self.offered(assistant=None)), 1)

    async def test_a_loop_with_no_assistant_belongs_to_whoever_reads_it(self):
        written = await self.loop(due=-7200, assistant=None)
        for assistant in (ASSISTANT, OTHER):
            with self.subTest(assistant=assistant):
                self.assertEqual([row["id"] for row in await self.offered(assistant=assistant)],
                                 [written])

    async def test_another_person_is_offered_nothing(self):
        await self.loop(due=-7200, person=self.other_person)
        self.assertEqual(await self.offered(), [])
        self.assertEqual(len(await self.offered(person=self.other_person)), 1)

    async def test_marking_a_loop_surfaced_takes_it_out_of_due(self):
        loop_id = await self.loop(due=-7200)
        shown_at = now()
        self.assertTrue(await open_loops.mark_surfaced(self.engine, loop_id, shown_at))
        row = await self.find(loop_id)
        self.assertEqual(row["status"], "surfaced")
        self.assertLess(abs((row["surfaced_at"] - shown_at).total_seconds()), 1)
        self.assertEqual(await self.offered(), [])

    async def test_only_an_open_loop_is_marked_surfaced(self):
        for status in ("surfaced", "done", "dismissed"):
            with self.subTest(status=status):
                loop_id = await self.loop(due=-7200, status=status, surfaced=3600)
                before = await self.find(loop_id)
                self.assertFalse(await open_loops.mark_surfaced(self.engine, loop_id, now()))
                after = await self.find(loop_id)
                self.assertEqual((after["status"], after["surfaced_at"]),
                                 (status, before["surfaced_at"]))

    async def test_a_reply_that_names_the_loop_closes_it(self):
        loop_id = await self.loop(due=-7200, status="surfaced", surfaced=600)
        closed = await open_loops.resolve_from_turn(
            self.engine, self.person, "The dentist went fine, they said come back in May")
        self.assertEqual(closed, 1)
        self.assertEqual((await self.find(loop_id))["status"], "done")

    async def test_one_shared_word_is_not_an_answer(self):
        loop_id = await self.loop(due=-7200, status="surfaced", surfaced=600)
        closed = await open_loops.resolve_from_turn(self.engine, self.person,
                                                    "Was that the dentist?")
        self.assertEqual(closed, 0)
        self.assertEqual((await self.find(loop_id))["status"], "surfaced")

    async def test_a_loop_shown_a_day_ago_is_closed_unanswered(self):
        loop_id = await self.loop(due=-7200, status="surfaced", surfaced=HOURS_25)
        closed = await open_loops.resolve_from_turn(self.engine, self.person,
                                                    "Turn on the kitchen lights")
        self.assertEqual(closed, 1)
        self.assertEqual((await self.find(loop_id))["status"], "done")

    async def test_a_loop_shown_hours_ago_still_waits_for_its_answer(self):
        loop_id = await self.loop(due=-7200, status="surfaced", surfaced=HOURS_23)
        closed = await open_loops.resolve_from_turn(self.engine, self.person,
                                                    "Turn on the kitchen lights")
        self.assertEqual(closed, 0)
        self.assertEqual((await self.find(loop_id))["status"], "surfaced")

    async def test_an_answer_and_a_day_of_silence_are_both_counted(self):
        answered = await self.loop(due=-7200, status="surfaced", surfaced=600)
        stale = await self.loop(due=-7200, status="surfaced", surfaced=HOURS_25,
                                said="Ask about the trip to Aarhus")
        waiting = await self.loop(due=-7200, status="surfaced", surfaced=600,
                                  said="Ask about the birthday cake")
        closed = await open_loops.resolve_from_turn(
            self.engine, self.person, "The dentist went fine, thanks")
        self.assertEqual(closed, 2)
        self.assertEqual((await self.find(answered))["status"], "done")
        self.assertEqual((await self.find(stale))["status"], "done")
        self.assertEqual((await self.find(waiting))["status"], "surfaced")

    async def test_another_person_s_turn_closes_nothing_here(self):
        loop_id = await self.loop(due=-7200, status="surfaced", surfaced=600)
        closed = await open_loops.resolve_from_turn(self.engine, self.other_person,
                                                    "The dentist went fine")
        self.assertEqual(closed, 0)
        self.assertEqual((await self.find(loop_id))["status"], "surfaced")

    async def test_the_sweep_closes_expired_and_unanswered_loops(self):
        expired = await self.loop(due=-7200, expires=-60)
        unanswered = await self.loop(due=-90_000, expires=None, status="surfaced",
                                     surfaced=HOURS_25, said="Ask about the trip to Aarhus")
        fresh = await self.loop(due=-60, expires=86_400)
        shown_today = await self.loop(due=-60, expires=86_400, status="surfaced", surfaced=3600,
                                      said="Ask about the birthday cake")
        dismissed = await self.loop(due=-7200, expires=-60, status="dismissed",
                                    said="Ask about the car")
        swept = await open_loops.expire(self.engine, now())
        self.assertEqual(swept, 2)
        self.assertEqual((await self.find(expired))["status"], "done")
        self.assertEqual((await self.find(unanswered))["status"], "done")
        self.assertEqual((await self.find(fresh))["status"], "open")
        self.assertEqual((await self.find(shown_today))["status"], "surfaced")
        self.assertEqual((await self.find(dismissed))["status"], "dismissed")

    async def test_the_sweep_runs_on_the_worker_s_engine_and_on_a_caller_s_session(self):
        loop_id = await self.loop(due=-7200, expires=-60)
        async with self.engine.begin() as connection:
            self.assertEqual(await open_loops.expire(connection, now()), 1)
        self.assertEqual((await self.find(loop_id))["status"], "done")
        self.assertEqual(await open_loops.expire(self.engine, now()), 0)
