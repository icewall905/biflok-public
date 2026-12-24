"""Seeding a new self from the fixed prompt an assistant used to answer with."""

import asyncio
import json
import os
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from biflok.api import create_app
from biflok.assistants import DEFAULT_ASSISTANT
from biflok.config import Backend, Settings
from biflok.db import database_url
from biflok.persona_seed import seed_from_prompt
from biflok.persona_self import SelfStore
from biflok.persona_vocab import SECTION_LIMITS

requires_database = pytest.mark.skipif(
    os.getenv("POSTGRES_DB") != "biflok_tool_test", reason="requires the disposable test database",
)

# A prompt as a house writes one: a character in the opening sentences, then the rules
# that decide how its words come out. Seeding has to take the first and leave the second.
PROMPT = (
    "You are Mycroft: warm, quick-witted, quietly unflappable, and you help run the house. "
    "Speak with easy confidence and never gush about the family. "
    "Tell genuinely good jokes, whole ones with a setup and a punchline. "
    "Numbers and units as words: twenty-two degrees, fifty percent. "
    "Never claim an action succeeded unless a tool actually returned success. "
    "If the utterance is clearly not addressed to you, reply exactly [IGNORE]"
)

# What a model answers when it reads that prompt well: three parts of a character and two
# lines that are not character at all. The first of those is a rule the guard words catch,
# the second a section the vocabulary has no place for.
SEEDED = {
    "traits": [
        {"section": "identity", "text": "Warm, quick-witted and quietly unflappable.", "weight": 0.9},
        {"section": "voice", "text": "Speaks with easy confidence and never gushes.", "weight": 0.7},
        {"section": "habit", "text": "Tells whole jokes, a setup and a punchline.", "weight": 0.5},
        {"section": "identity", "text": "Never claims a tool did what it did not do.", "weight": 0.8},
        {"section": "weather", "text": "Keeps a barometer by the door.", "weight": 0.3},
    ]
}


class Seedbed:
    """One assistant, one model answer and the disposable database, set up and taken down.

    Each test seeds an assistant nobody else is using, so tests running beside each other
    never read each other's selves, and the prompt it was given is the profile the seed
    reads back through `assistants.system_prompt`.
    """

    def __init__(self, answer, assistant: str | None = None, profile: bool = True, status: int = 200,
                 prompt: str = PROMPT) -> None:
        self.engine = create_async_engine(database_url())
        self.assistant = assistant or str(uuid4())
        self.profile = profile
        self.prompt = prompt
        self.answer = answer if isinstance(answer, str) else json.dumps(answer)
        self.status = status
        # Every request the seed made, so a test can see which prompt it was given.
        self.asked: list[dict] = []
        self.state = create_app().state
        self.state.db = self.engine
        self.state.settings = Settings(
            api_key="fixture", primary=Backend(url="http://model.test/v1", model="fixture"),
        )
        self.client = httpx.AsyncClient(transport=httpx.MockTransport(self.model))
        self.state.client = self.client
        self.store = SelfStore(self.engine, self.assistant)

    def model(self, request):
        """Answer like a chat endpoint that read the prompt without complaint."""
        self.asked.append(json.loads(request.content))
        if self.status != 200:
            return httpx.Response(self.status, json={"error": "not now"})
        return httpx.Response(200, json={
            "choices": [{"message": {"content": self.answer}, "finish_reason": "stop"}],
        })

    async def __aenter__(self):
        if self.profile and self.assistant != DEFAULT_ASSISTANT:
            async with self.engine.begin() as connection:
                await connection.execute(text("""
                    INSERT INTO assistant_profiles (id, name, system_prompt, version)
                    VALUES (:id, 'Seedbed', :prompt, 1)
                """), {"id": self.assistant, "prompt": self.prompt})
        return self

    async def __aexit__(self, *_):
        await self.client.aclose()
        async with self.engine.begin() as connection:
            for table in ("assistant_self_events", "assistant_self", "assistant_modes"):
                await connection.execute(text(f"DELETE FROM {table} WHERE assistant_id = :id"),
                                         {"id": self.assistant})
            await connection.execute(text("DELETE FROM assistant_profiles WHERE id = :id"),
                                     {"id": self.assistant})
        await self.engine.dispose()

    async def seed(self) -> int:
        return await seed_from_prompt(self.state, self.assistant)

    async def text_of(self) -> list[tuple[str, str, float, str]]:
        """The active self as section, words, weight and source, in the order it is read."""
        return [(row.section, row.text, row.weight, row.source) for row in await self.store.list()]


@requires_database
def test_the_model_splits_the_prompt_into_traits_and_the_rules_stay_out():
    async def exercise():
        async with Seedbed(SEEDED) as bed:
            assert await bed.store.set_mode("evolving", "admin:root") == "evolving"
            assert await bed.seed() == 3
            assert await bed.text_of() == [
                ("identity", "Warm, quick-witted and quietly unflappable.", 0.9, "seed"),
                ("voice", "Speaks with easy confidence and never gushes.", 0.7, "seed"),
                ("habit", "Tells whole jokes, a setup and a punchline.", 0.5, "seed"),
            ]
            # The prompt the model was asked about is the one the assistant answers with,
            # and it was asked once.
            assert len(bed.asked) == 1
            assert json.loads(bed.asked[0]["messages"][1]["content"])["prompt"] == PROMPT
            # A seed is a change to the self, so it is on the timeline like any other, in
            # the words the console shows.
            events = await bed.store.events()
            assert [(event.action, event.actor) for event in events] == [("add", "seed")] * 3
    asyncio.run(exercise())


@requires_database
def test_a_seed_wrapped_in_a_code_fence_is_still_read():
    async def exercise():
        # The local model answers with ```json ... ``` around the object.
        async with Seedbed("```json\n" + json.dumps(SEEDED) + "\n```") as bed:
            assert await bed.seed() == 3
            assert [row[0] for row in await bed.text_of()] == ["identity", "voice", "habit"]
    asyncio.run(exercise())


@requires_database
def test_invalid_json_falls_back_to_the_opening_of_the_prompt():
    async def exercise():
        async with Seedbed("Sure - it is mostly warm, with a dry joke now and then.") as bed:
            assert await bed.seed() == 1
            assert await bed.text_of() == [
                ("identity", " ".join(PROMPT.split())[:SECTION_LIMITS.per_text], 1.0, "seed"),
            ]
    asyncio.run(exercise())


@requires_database
def test_a_prompt_shorter_than_one_trait_falls_back_to_all_of_it():
    async def exercise():
        # The fallback is a first trait's worth of the prompt, never a row the store refuses.
        short = "You are Mycroft, and you keep the house."
        async with Seedbed("{not json", prompt=short) as bed:
            assert await bed.seed() == 1
            assert await bed.text_of() == [("identity", short, 1.0, "seed")]
    asyncio.run(exercise())


@requires_database
def test_a_model_that_will_not_answer_falls_back_to_the_opening_of_the_prompt():
    async def exercise():
        async with Seedbed(SEEDED, status=503) as bed:
            assert await bed.seed() == 1
            assert await bed.text_of() == [
                ("identity", " ".join(PROMPT.split())[:SECTION_LIMITS.per_text], 1.0, "seed"),
            ]
    asyncio.run(exercise())


@requires_database
def test_a_second_call_leaves_a_self_that_is_not_empty_alone():
    async def exercise():
        async with Seedbed(SEEDED) as bed:
            assert await bed.seed() == 3
            # Switching the mode again, or an administrator pressing seed twice, must not
            # rewrite a character that has grown since: it is not empty any more.
            assert await bed.seed() == 0
            assert len(await bed.text_of()) == 3
            # Nor is a self that somebody retired by hand an empty one to fill again.
            for trait in await bed.store.list():
                await bed.store.retire(trait.id, actor="admin:root", reason="Starting over")
            assert await bed.seed() == 0
            assert await bed.text_of() == []
    asyncio.run(exercise())


@requires_database
def test_the_default_assistant_is_seeded_from_the_config_the_house_edited():
    async def exercise():
        config = {"id": 1, "assistant_name": "Mycroft", "system_prompt": PROMPT}
        with patch("biflok.persona_seed.db.active_config", new=AsyncMock(return_value=config)):
            async with Seedbed(SEEDED, assistant=DEFAULT_ASSISTANT, profile=False) as bed:
                assert await bed.seed() == 3
                assert [section for section, *_ in await bed.text_of()] == ["identity", "voice", "habit"]
    asyncio.run(exercise())


@requires_database
def test_an_assistant_with_no_prompt_of_its_own_seeds_nothing():
    async def exercise():
        async with Seedbed(SEEDED, profile=False) as bed:
            assert await bed.seed() == 0
            assert await bed.text_of() == []
            assert bed.asked == []
    asyncio.run(exercise())


def test_unfenced_strips_only_a_surrounding_code_fence():
    from biflok.llm import unfenced
    assert unfenced('```json\n{"a": 1}\n```') == '{"a": 1}'
    assert unfenced('```\n{"a": 1}```') == '{"a": 1}'
    assert unfenced('{"a": 1}') == '{"a": 1}'
    assert unfenced('Sure: ```json {"a": 1}```') == 'Sure: ```json {"a": 1}```'
