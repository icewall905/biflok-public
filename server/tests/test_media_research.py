"""Turn 1159: a film's age rating, with a misheard title, asks again instead of listing poets."""

from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from biflok import pipeline
from biflok.tools.execution import Budget

QUESTION = "What's the age rating in Denmark for Sue Lander?\n\n<turn_context>\n</turn_context>"


class TitleHintTests(unittest.TestCase):
    def test_a_research_turn_about_a_film_is_told_the_title_may_be_misheard(self):
        messages = [{"role": "system", "content": "s"}, {"role": "user", "content": QUESTION}]
        pipeline.title_hint(SimpleNamespace(search_first=True), messages)
        self.assertIn("misheard", messages[-1]["content"])
        self.assertTrue(messages[-1]["content"].endswith("</turn_context>"))

    def test_other_research_is_left_alone(self):
        messages = [{"role": "user", "content": "How tall is the Eiffel tower?\n\n<turn_context>\n</turn_context>"}]
        pipeline.title_hint(SimpleNamespace(search_first=True), messages)
        self.assertNotIn("misheard", messages[-1]["content"])


class FallbackTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_failed_synthesis_about_a_film_asks_for_the_title(self):
        from biflok.llm import ModelError
        messages = [{"role": "system", "content": "s"}, {"role": "user", "content": QUESTION}]
        runtime = SimpleNamespace(rounds=2, budget=Budget())
        trace = SimpleNamespace(record=lambda *a, **k: None)
        with (patch("biflok.pipeline.answer", AsyncMock(side_effect=ModelError("no_time"))),
              patch("biflok.pipeline.relevant_sources", return_value=[("https://poet.example", "Sue Landers")]),
              patch("biflok.pipeline.recorder", return_value=None)):
            reply = await pipeline.finish_research(None, None, messages, runtime, trace, deadline=None)
        self.assertEqual(reply, pipeline.UNSURE_TITLE)


if __name__ == "__main__":
    unittest.main()
