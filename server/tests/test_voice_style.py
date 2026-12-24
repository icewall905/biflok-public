"""What a satellite hears: openers dropped, Markdown gone, a long reply capped."""

import json
import unittest
from unittest.mock import patch

import httpx

from biflok.api import create_app
from biflok.config import Backend, Settings

OWLS = "Owls can't move their eyes."
# Two sentences of forty-four words, then a third: over the voice limit.
LONG = (
    "Owls can turn their heads two hundred and seventy degrees, which is far more than most birds "
    "manage. Their eyes are fixed in their sockets, so the neck does the work of looking around, "
    "and they can also hear a mouse under the snow. Owls are also quiet in flight."
)
LONG_KEPT = LONG.rsplit(" Owls are also quiet in flight.", 1)[0]


def events(response):
    return [(kind.removeprefix("event: "), json.loads(data.removeprefix("data: ")))
            for kind, data in (part.splitlines() for part in response.text.strip().split("\n\n"))]


class VoiceStyleTests(unittest.IsolatedAsyncioTestCase):
    async def reply(self, parts, body):
        """The spoken text and the done event of one streamed turn."""
        app = create_app()
        app.state.db = None
        app.state.client = None
        app.state.settings = Settings(api_key="fixture", primary=Backend(url="http://model.test/v1", model="fixture"))

        async def stream(client, settings, messages, record, *, deadline=None):
            for part in parts:
                yield part

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://biflok.test") as api:
            with (
                patch("biflok.db.active_config", return_value={"id": 1, "system_prompt": "Speak briefly."}),
                patch("biflok.db.save_trace", return_value=7),
                patch("biflok.conversation.stream_answer", stream),
            ):
                response = await api.post(
                    "/v1/converse", json={"text": "Tell me a fun fact about owls.", **body},
                    headers={"Authorization": "Bearer fixture", "Accept": "text/event-stream"},
                )
        received = events(response)
        self.assertEqual(received[-1][0], "done")
        said = "".join(data["text"] for kind, data in received if kind == "delta" and "phase" not in data)
        return said, received[-1][1]

    async def test_a_satellite_does_not_hear_the_repetition_it_opens_with(self):
        said, _ = await self.reply(["Still denied — the bin collection is tomorrow."],
                                   {"satellite_id": "assist_satellite.office"})
        self.assertEqual(said, "the bin collection is tomorrow.")

    async def test_the_console_keeps_what_the_model_wrote(self):
        said, _ = await self.reply(["Still denied — the bin collection is tomorrow."], {})
        self.assertEqual(said, "Still denied — the bin collection is tomorrow.")

    async def test_a_satellite_does_not_hear_a_filler_opener(self):
        said, _ = await self.reply(["There we go — owls can't move their eyes."],
                                   {"satellite_id": "assist_satellite.office"})
        self.assertEqual(said, "owls can't move their eyes.")

    async def test_a_satellite_hears_a_long_reply_cut_to_two_sentences(self):
        said, done = await self.reply([LONG], {"satellite_id": "assist_satellite.office"})
        self.assertEqual(said, f"{LONG_KEPT} Want more?")
        # "Want more?" asks the person something, so the satellite listens again.
        self.assertTrue(done["continue_conversation"])

    async def test_the_console_reads_the_whole_long_reply(self):
        said, done = await self.reply([LONG], {})
        self.assertEqual(said, LONG)
        self.assertFalse(done["continue_conversation"])

    async def test_a_satellite_hears_no_markdown(self):
        said, _ = await self.reply(["**Owls** can't move `their` eyes.\n- and they blink"],
                                   {"satellite_id": "assist_satellite.office"})
        self.assertEqual(said, "Owls can't move their eyes.\nand they blink")

    async def test_the_console_keeps_its_markdown(self):
        said, _ = await self.reply(["**Owls** can't move their eyes."], {})
        self.assertEqual(said, "**Owls** can't move their eyes.")

    async def test_a_short_spoken_answer_is_left_whole(self):
        said, done = await self.reply([OWLS], {"satellite_id": "assist_satellite.office"})
        self.assertEqual(said, OWLS)
        self.assertFalse(done["continue_conversation"])
