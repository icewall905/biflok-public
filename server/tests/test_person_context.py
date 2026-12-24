"""The ``<person>`` block: a person's own rules, fitted to the turn and the trust."""

import os
import re
import time
from datetime import datetime, timezone
from types import SimpleNamespace
import unittest
from uuid import uuid4

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from biflok import identity, person_context
from biflok.config import Backend, Settings
from biflok.conversation import Turn, TurnTrace
from biflok.db import database_url
from biflok.identity import Principal
from biflok.person_context import (
    CANDIDATE_LIMIT, CHARACTER_BUDGET, DONT_LIMIT, DO_LIMIT, FACT_LIMIT, STYLE_LIMIT, TASTE_LIMIT,
    choose, newest, overlap, render,
)
from biflok.rules import PersonRule

NOW = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)
requires_database = unittest.skipUnless(
    os.getenv("POSTGRES_DB") == "biflok_tool_test", "requires the disposable test database",
)
EVERY_KIND = (
    ("style", "keep answers short", "active"),
    ("style", "no emoji", "active"),
    ("do", "use metric units", "active"),
    ("dont", "mention my weight", "active"),
    ("like", "jazz", "active"),
    ("like", "long walks", "active"),
    ("dislike", "phone calls", "active"),
    ("fact_about_me", "works night shifts", "active"),
    ("like", "marmite", "pending"),
    ("dont", "call me before nine", "rejected"),
)


def rule(identifier, kind, body, status="active"):
    return PersonRule(id=identifier, person_key="alex", kind=kind, text=body, source="explicit",
                      confidence=1.0, status=status, created_at=NOW, updated_at=NOW)


def present(block, kind):
    """Count the rules of one kind that survived into the rendered block."""
    return sum(bool(re.search(rf"\b{kind} {index}\b", block)) for index in range(1, 7))


class Encoder:
    """Stand in for the routing encoder, giving each rule text a fixed vector."""

    def __init__(self, vectors, *, delay=0.0, broken=False):
        self.vectors = vectors
        self.delay = delay
        self.broken = broken
        self.calls: list[list[str]] = []

    def embed(self, texts):
        self.calls.append(list(texts))
        if self.delay:
            time.sleep(self.delay)
        if self.broken:
            raise RuntimeError("fixture encoder is broken")
        return [self.vectors.get(text, [0.0, 1.0]) for text in texts]


class RelevanceTests(unittest.IsolatedAsyncioTestCase):
    """Choosing between the encoder and word overlap, without a database."""

    async def test_the_encoder_decides_which_rules_match_the_turn(self):
        rules = [rule(1, "like", "herring"), rule(2, "like", "jazz")]
        encoder = Encoder({"herring": [1.0, 0.0], "jazz": [0.0, 1.0]})
        scores = await person_context.relevance(SimpleNamespace(memory_encoder=encoder),
                                                "play some jazz", rules, [1.0, 0.0])
        self.assertEqual(scores, {1: 1.0, 2: 0.0})
        self.assertEqual(encoder.calls, [["herring", "jazz"]])

    async def test_a_slow_encoder_falls_back_to_word_overlap(self):
        rules = [rule(1, "like", "herring"), rule(2, "like", "jazz")]
        encoder = Encoder({"herring": [1.0, 0.0], "jazz": [0.0, 1.0]}, delay=.2)
        scores = await person_context.relevance(SimpleNamespace(memory_encoder=encoder),
                                                "play some jazz", rules, [1.0, 0.0])
        self.assertEqual(scores, {1: 0.0, 2: 0.5})

    async def test_a_broken_encoder_falls_back_to_word_overlap(self):
        rules = [rule(1, "like", "herring"), rule(2, "like", "jazz")]
        encoder = Encoder({"herring": [1.0, 0.0], "jazz": [0.0, 1.0]}, broken=True)
        scores = await person_context.relevance(SimpleNamespace(memory_encoder=encoder),
                                                "play some jazz", rules, [1.0, 0.0])
        self.assertEqual(scores, {1: 0.0, 2: 0.5})

    async def test_without_a_query_vector_every_rule_is_scored_by_words(self):
        rules = [rule(1, "like", "herring"), rule(2, "like", "jazz")]
        encoder = Encoder({"herring": [1.0, 0.0], "jazz": [0.0, 1.0]})
        scores = await person_context.relevance(SimpleNamespace(memory_encoder=encoder),
                                                "play some jazz", rules, None)
        self.assertEqual(scores, {1: 0.0, 2: 0.5})
        self.assertEqual(encoder.calls, [])


class RenderTests(unittest.TestCase):
    """The block itself, without a database."""

    def test_style_leads_and_each_kind_keeps_its_own_order(self):
        rules = [rule(1, "style", "keep answers short"), rule(2, "do", "use metric units"),
                 rule(3, "do", "book the train"), rule(4, "like", "jazz"),
                 rule(5, "dislike", "phone calls"), rule(6, "fact_about_me", "works night shifts")]
        scores = {item.id: overlap("what time is the train to Aarhus", item.text) for item in rules}
        kept = choose(rules, scores)
        self.assertEqual([item.id for item in kept], [3, 6, 5, 4, 2, 1])
        block = render({"display_name": "Alex", "age": 36}, kept, assistant_name="Alfred")
        self.assertEqual(block.splitlines(), [
            "<person>",
            "Alex, 36, is the person you are answering. You are Alfred to them.",
            "Style to follow:",
            "- keep answers short.",
            "Always do:",
            "- book the train.",
            "- use metric units.",
            "They like: jazz.",
            "They dislike: phone calls.",
            "About them:",
            "- works night shifts.",
            person_context.FOOTER,
            "</person>",
        ])

    def test_a_rule_about_this_turn_outranks_a_newer_one(self):
        rules = [rule(1, "like", "jazz records"), rule(2, "like", "phone calls")]
        scores = {item.id: overlap("play some jazz", item.text) for item in rules}
        self.assertIn("They like: jazz records, phone calls.", render({}, choose(rules, scores)))

    def test_pending_and_rejected_rules_never_reach_the_block(self):
        rules = [rule(1, "dont", "mention my weight", "pending"),
                 rule(2, "dont", "call me before nine", "rejected"),
                 rule(3, "style", "no emoji")]
        block = render({}, choose(rules, {}))
        self.assertNotIn("weight", block)
        self.assertNotIn("nine", block)
        self.assertIn("- no emoji.", block)

    def test_style_alone_is_a_complete_block_for_a_low_trust_principal(self):
        rules = [rule(1, "style", "keep answers short"), rule(2, "like", "jazz")]
        block = render({"display_name": "Alex", "age": 36, "reminders_today": []},
                       choose(rules, {}), assistant_name="Alfred", full=False)
        self.assertEqual(block.splitlines(), [
            "<person>", "Style to follow:", "- keep answers short.", person_context.FOOTER, "</person>",
        ])

    def test_the_budget_drops_whole_sections_instead_of_lopping_text(self):
        rules = [rule(index, "style", f"style rule {index} " + "x" * 420) for index in range(1, 5)]
        rules += [rule(index, "do", f"do rule {index} " + "y" * 420) for index in range(5, 9)]
        block = render({"display_name": "Alex"}, choose(rules, {}), assistant_name="Alfred")
        self.assertLessEqual(len(block), CHARACTER_BUDGET)
        self.assertTrue(block.startswith("<person>\nAlex is the person you are answering."))
        self.assertTrue(block.endswith(person_context.FOOTER + "\n</person>"))
        self.assertEqual(sum(line.startswith("- ") for line in block.splitlines()), STYLE_LIMIT)
        self.assertNotIn("Always do:", block)

    def test_a_long_list_of_one_kind_cannot_crowd_out_another(self):
        rules = [rule(index, "style", f"style {index}") for index in range(1, 21)]
        rules.append(rule(21, "like", "jazz"))
        candidates = newest(rules)
        self.assertEqual([item.id for item in candidates if item.kind == "like"], [21])
        self.assertEqual(len([item for item in candidates if item.kind == "style"]), CANDIDATE_LIMIT)

    def test_no_person_and_no_rules_render_nothing(self):
        self.assertEqual(render({}, []), "")


class Person:
    """One adult with rules and, when asked, a reminder due today."""

    def __init__(self, engine, rules=EVERY_KIND, *, birthday="1990-01-01", reminder=None):
        self.engine = engine
        self.key = "person-ctx-" + uuid4().hex[:10]
        self.voice = "voice-" + uuid4().hex[:10]
        self.rules = rules
        self.birthday = birthday
        self.reminder = reminder

    async def __aenter__(self):
        async with self.engine.begin() as connection:
            await connection.execute(text("""
                INSERT INTO people (key, display_name, kind, birthday, timezone)
                VALUES (:key, 'Alex', 'adult', CAST(CAST(:birthday AS text) AS date), 'UTC')
            """), {"key": self.key, "birthday": self.birthday})
            await connection.execute(text("""
                INSERT INTO person_identities (person_key, kind, value, trust)
                VALUES (:key, 'speaker_id', :voice, 'recognized')
            """), {"key": self.key, "voice": self.voice})
            for kind, body, status in self.rules:
                await connection.execute(text("""
                    INSERT INTO person_rules (person_key, kind, text, source, confidence, status)
                    VALUES (:key, :kind, :body, 'explicit', 1, :status)
                """), {"key": self.key, "kind": kind, "body": body, "status": status})
            if self.reminder is not None:
                await connection.execute(text("""
                    INSERT INTO jobs (owner, idempotency_key, request_hash, kind, message, due_at, person_key)
                    VALUES (:key, :turn, decode('00', 'hex'), 'reminder', :message,
                            date_trunc('day', now()) + interval '8 hours', :key)
                """), {"key": self.key, "turn": uuid4(), "message": self.reminder})
        return self

    async def __aexit__(self, *_):
        async with self.engine.begin() as connection:
            # Rules and identities go with the person, through ON DELETE CASCADE.
            await connection.execute(text("DELETE FROM jobs WHERE person_key = :key"), {"key": self.key})
            await connection.execute(text("DELETE FROM heard_identities WHERE value = :voice"),
                                     {"voice": self.voice})
            await connection.execute(text("DELETE FROM people WHERE key = :key"), {"key": self.key})

    async def describe(self, principal):
        return await identity.describe(SimpleNamespace(db=self.engine), principal)

    def principal(self, trust="verified", *, shared=False):
        return Principal(self.key, trust, "speaker_id", kind="adult", shared=shared)


@requires_database
class BlockTests(unittest.IsolatedAsyncioTestCase):
    """The block as ``TurnTrace.prepare`` reads it from the database."""

    async def asyncSetUp(self):
        self.engine = create_async_engine(database_url())
        self.addAsyncCleanup(self.engine.dispose)

    async def test_every_kind_of_rule_renders_in_order_without_pending_or_rejected(self):
        async with Person(self.engine, reminder="create that VM") as person:
            principal = person.principal()
            described = await person.describe(principal)
            block = await person_context.block(SimpleNamespace(db=self.engine), principal,
                                               "put on some jazz while I cook", described,
                                               assistant_name="Alfred")
            age = described["age"]
            self.assertEqual(block.text.splitlines(), [
                "<person>",
                f"Alex, {age}, is the person you are answering. You are Alfred to them.",
                "Style to follow:",
                # Neither style rule matches the turn, so the newer one leads.
                "- no emoji.",
                "- keep answers short.",
                "Always do:",
                "- use metric units.",
                "Never do:",
                "- mention my weight.",
                "They like: jazz, long walks.",
                "They dislike: phone calls.",
                "About them:",
                "- works night shifts.",
                'Today: 1 reminder due, next is "create that VM".',
                person_context.FOOTER,
                "</person>",
            ])
            self.assertNotIn("marmite", block.text)
            self.assertNotIn("before nine", block.text)
            self.assertEqual(len(block.rule_ids), 8)

    async def test_a_shared_satellite_and_low_trust_keep_only_style(self):
        async with Person(self.engine) as person:
            state = SimpleNamespace(db=self.engine)
            for principal in (person.principal(shared=True), person.principal("probable"),
                              person.principal("household")):
                with self.subTest(principal=principal):
                    described = await person.describe(principal)
                    block = await person_context.block(state, principal, "put on some jazz", described,
                                                       assistant_name="Alfred")
                    self.assertEqual(block.text.splitlines(), [
                        "<person>", "Style to follow:", "- no emoji.", "- keep answers short.",
                        person_context.FOOTER, "</person>",
                    ])

    async def test_unknown_trust_and_an_unknown_person_leave_the_block_empty(self):
        async with Person(self.engine) as person:
            state = SimpleNamespace(db=self.engine)
            for principal in (Principal(None, "unknown", "none", shared=True),
                              Principal(None, "household", "satellite", shared=True),
                              Principal(person.key, "unknown", "speaker_id")):
                with self.subTest(principal=principal):
                    block = await person_context.block(state, principal, "put on some jazz", {},
                                                       assistant_name="Alfred")
                    self.assertEqual((block.text, block.rule_ids), ("", ()))

    async def test_a_disabled_person_keeps_their_rules_to_themselves(self):
        async with Person(self.engine) as person:
            async with self.engine.begin() as connection:
                await connection.execute(text("UPDATE people SET enabled = false WHERE key = :key"),
                                         {"key": person.key})
            principal = person.principal()
            self.assertEqual(await person.describe(principal), {})
            block = await person_context.block(SimpleNamespace(db=self.engine), principal,
                                               "put on some jazz", {"trust": "verified"},
                                               assistant_name="Alfred")
            self.assertEqual(block.text, "")

    async def test_a_person_with_only_pending_rules_gets_no_block(self):
        async with Person(self.engine, [("style", "no emoji", "pending")]) as person:
            principal = person.principal()
            block = await person_context.block(SimpleNamespace(db=self.engine), principal, "hello",
                                               await person.describe(principal), assistant_name="Alfred")
            self.assertEqual((block.text, block.rule_ids), ("", ()))

    async def test_age_appears_only_when_the_profile_exposes_it(self):
        async with Person(self.engine, [("style", "no emoji", "active")], birthday=None) as person:
            described = await person.describe(person.principal())
            self.assertNotIn("age", described)
            block = await person_context.block(SimpleNamespace(db=self.engine), person.principal(),
                                               "hello", described, assistant_name="Alfred")
            self.assertIn("Alex is the person you are answering. You are Alfred to them.", block.text)

    async def test_per_kind_caps_keep_the_newest(self):
        rules = [(kind, f"{kind} {index}", "active")
                 for kind in ("style", "do", "dont", "like", "dislike", "fact_about_me")
                 for index in range(1, 7)]
        async with Person(self.engine, rules) as person:
            principal = person.principal()
            block = await person_context.block(SimpleNamespace(db=self.engine), principal, "hello",
                                               await person.describe(principal), assistant_name="Alfred")
            counts = {kind: present(block.text, kind) for kind in
                      ("style", "do", "dont", "like", "dislike", "fact_about_me")}
            self.assertEqual((counts["style"], counts["do"], counts["dont"], counts["fact_about_me"]),
                             (STYLE_LIMIT, DO_LIMIT, DONT_LIMIT, FACT_LIMIT))
            # Likes and dislikes share one allowance between them.
            self.assertEqual(counts["like"] + counts["dislike"], TASTE_LIMIT)
            for kind in counts:
                self.assertIn(f"{kind} 6", block.text)
                self.assertNotIn(f"{kind} 1", block.text)

    async def test_the_encoder_outranks_word_overlap_for_likes(self):
        async with Person(self.engine, [("like", "herring", "active"),
                                        ("like", "jazz", "active")]) as person:
            principal = person.principal()
            block = await person_context.block(
                SimpleNamespace(db=self.engine, memory_encoder=Encoder({"herring": [1.0, 0.0]})),
                principal, "put on some jazz", await person.describe(principal),
                assistant_name="Alfred", embedding=[1.0, 0.0],
            )
            self.assertIn("They like: herring, jazz.", block.text)

    async def test_prepare_appends_the_person_block_after_the_speaker_block(self):
        async with Person(self.engine) as person:
            state = SimpleNamespace(
                db=self.engine,
                memory_encoder=None,
                secret_box=SimpleNamespace(decrypt=lambda value: "fixture"),
                client=httpx.AsyncClient(transport=httpx.MockTransport(
                    lambda request: httpx.Response(200, json={"city": {"timezone": 0}, "list": []}))),
                settings=Settings(api_key="fixture", primary=Backend(url="http://primary.test/v1",
                                                                     model="primary")),
            )
            self.addAsyncCleanup(state.client.aclose)
            request = SimpleNamespace(app=SimpleNamespace(state=state))
            turn = Turn(text="put on some jazz while I cook",
                        speaker={"status": "recognized", "id": person.voice})
            trace = TurnTrace()
            _, messages, _, _ = await trace.prepare(turn, request, authenticated_ha=True)
            content = messages[-1]["content"]
            self.assertTrue(content.startswith("put on some jazz while I cook\n\n<speaker>"))
            self.assertIn("</speaker>\n\n<person>\n", content)
            # The person block closes the speaker data; per-turn context follows it.
            self.assertTrue(content.split("\n\n<turn_context>")[0].endswith(trace.person_context))
            self.assertIn("They like: jazz, long walks.", trace.person_context)
            self.assertIn("person.context", [span["stage"] for span in trace.spans])
