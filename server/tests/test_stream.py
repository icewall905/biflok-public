"""Regression tests for the streaming fallback boundary."""

import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx

from biflok import conversation, llm
from biflok.config import Backend, Settings
from biflok.llm import Callbacks, ModelError, VoiceFilter, refers_back, stream_answer


DELTA = b'data: {"choices":[{"delta":{"content":"hello"}}]}\n\n'
DONE = b'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n\n'


class StreamTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.settings = Settings(
            api_key="fixture",
            primary=Backend(url="http://primary.test/v1", model="primary"),
            fallback=Backend(url="http://fallback.test/v1", model="fallback"),
        )
        self.calls: list[str] = []
        self.spans: list[tuple[str, str]] = []
        self.primary = httpx.Response(503)
        self.client = httpx.AsyncClient(transport=httpx.MockTransport(self.response))
        self.addAsyncCleanup(self.client.aclose)

    def response(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request.url.host)
        if request.url.host == "primary.test":
            return self.primary
        return httpx.Response(200, content=DELTA + DONE)

    def stream(self):
        return stream_answer(
            self.client, self.settings, [{"role": "user", "content": "fixture"}],
            lambda stage, started, outcome: self.spans.append((stage, outcome)),
        )

    async def test_unavailable_primary_uses_fallback(self):
        self.assertEqual([part async for part in self.stream()], ["hello"])
        self.assertEqual(self.calls, ["primary.test", "fallback.test"])
        self.assertEqual([span for span in self.spans if not span[0].startswith("model.first_")],
                         [("model.primary", "upstream_503"), ("model.fallback", "ok")])
        self.assertIn(("model.first_chunk", "fallback"), self.spans)

    async def test_stream_disconnect_after_first_delta_never_retries(self):
        self.primary = httpx.Response(200, content=DELTA)
        parts = self.stream()
        self.assertEqual(await anext(parts), "hello")
        with self.assertRaisesRegex(ModelError, "incomplete_stream"):
            await anext(parts)
        self.assertEqual(self.calls, ["primary.test"])

    async def test_completed_primary_never_uses_fallback(self):
        self.primary = httpx.Response(200, content=DELTA + DONE)
        self.assertEqual([part async for part in self.stream()], ["hello"])
        self.assertEqual(self.calls, ["primary.test"])


class VoiceFilterTests(unittest.TestCase):
    def spoken(self, parts):
        style = VoiceFilter()
        said = [style.feed(part) for part in parts]
        return "".join([*said, style.finish()])

    def test_a_joke_or_story_is_told_to_its_end(self):
        said = ("A man walks into a pet shop and asks the owner whether they have anything at all that eats flies. "
                "The owner says, yes, we have a dog. The man asks what sort of dog would ever eat flies. "
                "The owner shrugs and says, a very patient one that has given up on everything else.")
        self.assertTrue(self.spoken([said]).endswith("Want more?"))
        for size in (1, 7, 400):
            style = VoiceFilter(whole=True)
            parts = [style.feed(said[i:i + size]) for i in range(0, len(said), size)]
            self.assertEqual("".join([*parts, style.finish()]), said)
        self.assertTrue(llm.told_whole("Tell me a joke.") and llm.told_whole("Read me a bedtime story"))
        self.assertFalse(llm.told_whole("What is the history of coins?"))

    def test_a_repetition_opener_is_not_spoken(self):
        self.assertEqual(self.spoken(["Still denied — the bedroom lamp is off."]),
                         "the bedroom lamp is off.")
        self.assertEqual(self.spoken(["Same story, nothing changed."]), "nothing changed.")
        self.assertEqual(self.spoken(["Again — I can't reach the kitchen light."]),
                         "I can't reach the kitchen light.")

    def test_the_opener_is_dropped_only_once_the_sentence_is_all_there(self):
        style = VoiceFilter()
        self.assertEqual(style.feed("Still denied"), "")
        self.assertEqual(style.feed(" — the bedroom"), "")
        self.assertEqual(style.feed(" lamp is off."), "the bedroom lamp is off.")
        self.assertEqual(style.feed(" Want another?"), " Want another?")
        self.assertEqual(style.finish(), "")

    def test_a_reply_that_is_only_the_opener_is_still_spoken(self):
        self.assertEqual(self.spoken(["Still nothing."]), "Still nothing.")

    def test_a_filler_opener_is_not_spoken(self):
        self.assertEqual(self.spoken(["There we go — the kitchen light is on."]),
                         "the kitchen light is on.")
        self.assertEqual(self.spoken(["Let me check. It's raining all day."]), "It's raining all day.")
        self.assertEqual(self.spoken(["Ha, the lamp was already on."]), "the lamp was already on.")
        self.assertEqual(self.spoken(["Honestly? That is a terrible idea."]), "That is a terrible idea.")

    def test_a_filler_that_is_part_of_a_sentence_is_kept(self):
        self.assertEqual(self.spoken(["Let me check that for you. Two invoices."]),
                         "Let me check that for you. Two invoices.")
        self.assertEqual(self.spoken(["So the lamp is off, then."]), "So the lamp is off, then.")

    def test_a_chain_of_openers_goes_before_the_answer(self):
        self.assertEqual(self.spoken(["Ha, well, let me check. Three packages came."]),
                         "Three packages came.")

    def test_an_opening_that_is_only_a_filler_is_still_spoken(self):
        self.assertEqual(self.spoken(["Ha."]), "Ha.")

    def test_an_ordinary_opening_is_left_alone(self):
        text = "Owls can't move their eyes, and a decimal like 3.5 is not a sentence end."
        style = VoiceFilter()
        self.assertEqual(style.feed(text) + style.finish(), text)

    def test_a_reply_that_ignores_the_utterance_is_not_spoken(self):
        style = VoiceFilter()
        self.assertEqual(style.feed("[IGNORE]"), "")
        self.assertEqual(style.finish(), "")
        self.assertTrue(style.silent)

    def test_the_marker_is_recognised_however_the_stream_splits_it(self):
        style = VoiceFilter()
        self.assertEqual(style.feed(" [IG"), "")
        self.assertEqual(style.feed("NORE] That was the telly."), "")
        self.assertEqual(style.finish(), "")
        self.assertTrue(style.silent)

    def test_a_word_that_only_starts_like_the_marker_is_still_spoken(self):
        text = "[IGNORED] That was the telly."
        self.assertEqual(self.spoken([text]), text)


class CallbackTests(unittest.TestCase):
    """One nod back at an earlier exchange, and never on the back of a refusal."""

    def spoken(self, parts, callbacks):
        style = VoiceFilter(callbacks)
        return "".join([*[style.feed(part) for part in parts], style.finish()])

    def test_a_conversation_may_nod_back_once(self):
        callbacks = Callbacks()
        reply = "Like you said earlier, the kitchen light is off."
        self.assertEqual(self.spoken([reply], callbacks), reply)
        self.assertFalse(callbacks.allows())
        self.assertEqual(self.spoken([reply], callbacks), "the kitchen light is off.")

    def test_no_nod_follows_a_refusal(self):
        callbacks = Callbacks()
        style = VoiceFilter(callbacks)
        self.assertEqual(style.feed("I need to know who's asking to change that."),
                         "I need to know who's asking to change that.")
        style.finish()
        self.assertTrue(callbacks.refused)
        self.assertEqual(self.spoken(["Remember when you asked for the heating? It's still off."], callbacks),
                         "It's still off.")

    def test_a_conversation_turned_down_before_it_began_answers_plainly(self):
        self.assertEqual(self.spoken(["As before — the bins went out at seven."], Callbacks(refused=True)),
                         "the bins went out at seven.")

    def test_a_nod_in_the_middle_of_an_answer_is_left_alone(self):
        reply = "The kitchen light is off, like you said it would be."
        self.assertEqual(self.spoken([reply], Callbacks(refused=True)), reply)

    def test_a_reply_that_is_only_the_nod_is_still_spoken(self):
        self.assertEqual(self.spoken(["Like earlier."], Callbacks(refused=True)), "Like earlier.")

    def test_a_plain_answer_is_not_a_nod(self):
        self.assertFalse(refers_back("The lamp is off and the bins went out."))


def words(count: int) -> str:
    return " ".join(["word"] * count)


class VoiceLengthTests(unittest.TestCase):
    def spoken(self, parts):
        style = VoiceFilter()
        return "".join([*[style.feed(part) for part in parts], style.finish()])

    def test_a_reply_over_the_limit_keeps_two_sentences_and_offers_more(self):
        first, second, third = f"{words(20)}.", f"{words(20)}.", f"{words(20)}."
        self.assertEqual(self.spoken([first, " ", second, " ", third]), f"{first} {second} Want more?")

    def test_a_short_reply_is_spoken_whole(self):
        text = f"{words(10)}. {words(10)}."
        self.assertEqual(self.spoken([text]), text)

    def test_three_sentences_under_the_limit_are_all_spoken(self):
        text = f"{words(8)}. {words(8)}. {words(8)}."
        self.assertEqual(self.spoken([text]), text)

    def test_one_long_sentence_is_never_cut(self):
        text = f"{words(60)}."
        self.assertEqual(self.spoken([text]), text)

    def test_a_sentence_before_the_last_is_said_at_once(self):
        style = VoiceFilter()
        self.assertEqual(style.feed(f"{words(5)}."), f"{words(5)}.")
        self.assertEqual(style.feed(f" {words(5)}."), f" {words(5)}.")
        self.assertEqual(style.finish(), "")


def test_a_reply_that_ignores_the_utterance_leaves_the_turn_silent(monkeypatch):
    async def go():
        state = SimpleNamespace(
            settings=Settings(api_key="fixture", primary=Backend(url="http://model.test/v1", model="fixture")),
            db=None, client=None, background=set(), turns=None,
            recent_turns=SimpleNamespace(reply=lambda *args: None),
            continuity=SimpleNamespace(remember=lambda *args: None),
        )
        request = SimpleNamespace(app=SimpleNamespace(state=state))
        preferences = conversation.conversation_settings.ConversationSettings()

        async def prepare(self, turn, request, **kwargs):
            return 1, [{"role": "system", "content": "Fixture."}], preferences, None

        async def save(self, *args, **kwargs):
            return 7

        async def model(*args, **kwargs):
            yield "[IGNORE]"

        monkeypatch.setattr(conversation.TurnTrace, "prepare", prepare)
        monkeypatch.setattr(conversation.TurnTrace, "save", save)
        monkeypatch.setattr(conversation, "direct_reply", AsyncMock(return_value=None))
        monkeypatch.setattr(conversation, "stream_answer", model)

        turn = conversation.Turn(text="Under or they're gonna get healed?",
                                 satellite_id="assist_satellite.living_room")
        events = [part async for part in await conversation.stream_turn(turn, request)]
        assert not [part for part in events if "event: delta" in part]
        assert '"silent": true' in events[-1]
        assert '"continue_conversation": false' in events[-1]
        assert state.background == set()

    asyncio.run(go())


def test_a_second_nod_in_one_conversation_is_dropped(monkeypatch):
    async def go():
        state = SimpleNamespace(
            settings=Settings(api_key="fixture", primary=Backend(url="http://model.test/v1", model="fixture")),
            db=None, client=None, background=set(), turns=None,
            recent_turns=SimpleNamespace(reply=lambda *args: None),
            continuity=SimpleNamespace(remember=lambda *args: None),
        )
        request = SimpleNamespace(app=SimpleNamespace(state=state))
        preferences = conversation.conversation_settings.ConversationSettings()

        async def prepare(self, turn, request, **kwargs):
            return 1, [{"role": "system", "content": "Fixture."}], preferences, None

        async def save(self, *args, **kwargs):
            return 7

        async def model(*args, **kwargs):
            yield "Like you said earlier, the kitchen light is off."

        monkeypatch.setattr(conversation.TurnTrace, "prepare", prepare)
        monkeypatch.setattr(conversation.TurnTrace, "save", save)
        monkeypatch.setattr(conversation, "direct_reply", AsyncMock(return_value=None))
        monkeypatch.setattr(conversation, "stream_answer", model)

        async def turn():
            asking = conversation.Turn(text="Is the kitchen light still off?",
                                       satellite_id="assist_satellite.kitchen")
            return [part async for part in await conversation.stream_turn(asking, request)]

        assert any("Like you said earlier, the kitchen light is off." in part for part in await turn())
        assert not any("Like you said earlier" in part for part in await turn())
        assert len(state.callbacks) == 1

    asyncio.run(go())


def test_turn_2169_a_cut_never_ends_on_a_dash():
    from biflok import conversation
    assert conversation.close("still at full brightness —") == "still at full brightness."
    assert conversation.close("still at full brightness –") == "still at full brightness."
    assert conversation.close(" — ") == ""
    said = ("Looks like I said it was off before, but the house is reading it still at full brightness — "
            "so something between us is not landing the way it should tonight.")
    assert conversation.short_reply(said, 19) == ("Looks like I said it was off before, but the house is reading "
                                                  "it still at full brightness.")
    for part_words in (1, 4):
        shortener = conversation.Shorten(limit=19)
        words = said.split(" ")
        parts = [(" " if i else "") + " ".join(words[i:i + part_words]) for i in range(0, len(words), part_words)]
        spoken = "".join(shortener.feed(part) for part in parts).strip()
        assert not spoken.endswith(("—.", "–.", ",.", " .")), spoken
        assert spoken.endswith("."), spoken
