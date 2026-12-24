"""What a reply looks like once it is going to be spoken aloud."""

import unittest

from biflok import speech_format
from biflok.llm import VoiceFilter


class PlainTests(unittest.TestCase):
    def test_bold_and_inline_code_lose_their_markers(self):
        self.assertEqual(speech_format.plain("**Done.** The `office lamp` is on."),
                         "Done. The office lamp is on.")

    def test_headers_and_bullets_are_dropped_and_their_words_kept(self):
        text = "## Timers\n- pasta, four minutes\n- tea, three minutes"
        self.assertEqual(speech_format.plain(text), "Timers\npasta, four minutes\ntea, three minutes")

    def test_a_numbered_list_keeps_its_words(self):
        self.assertEqual(speech_format.plain("1. wash up\n2. put the bins out"),
                         "wash up\nput the bins out")

    def test_plain_text_is_untouched(self):
        text = "It's 21 degrees and the kitchen light is on at 40 percent."
        self.assertEqual(speech_format.plain(text), text)


class StreamingMarkdownTests(unittest.TestCase):
    def spoken(self, parts):
        style = VoiceFilter()
        return "".join([*[style.feed(part) for part in parts], style.finish()])

    def test_markers_split_across_chunks_are_still_stripped(self):
        self.assertEqual(self.spoken(["**Do", "ne.** The lamp is on."]), "Done. The lamp is on.")

    def test_a_bullet_split_across_chunks_is_still_stripped(self):
        self.assertEqual(self.spoken(["Two things.\n- mil", "k\n- eggs."]), "Two things.\nmilk\neggs.")

    def test_a_header_that_is_the_whole_reply_is_spoken_without_its_marks(self):
        self.assertEqual(self.spoken(["# Timers: none"]), "Timers: none")


class SpokenNumberTests(unittest.TestCase):
    def test_an_integer_is_said_the_way_a_person_says_it(self):
        self.assertEqual(speech_format.words(288), "two hundred and eighty-eight")
        self.assertEqual(speech_format.words(144), "one hundred and forty-four")
        self.assertEqual(speech_format.words(432), "four hundred and thirty-two")
        self.assertEqual(speech_format.words(1043), "one thousand and forty-three")
        self.assertEqual(speech_format.words(90), "ninety")

    def test_a_percentage_is_words_however_the_reply_wrote_it(self):
        self.assertEqual(speech_format.numbers("The lamp is at 40 percent."),
                         "The lamp is at forty percent.")
        self.assertEqual(speech_format.numbers("The lamp is at 40%."), "The lamp is at forty percent.")
        # The model already writes words; the fast path now reads the same.
        self.assertEqual(speech_format.numbers("The lamp is at forty percent."),
                         "The lamp is at forty percent.")

    def test_a_temperature_names_its_scale_when_the_reply_did(self):
        self.assertEqual(speech_format.numbers("It is 21°C outside."), "It is twenty-one degrees Celsius outside.")
        self.assertEqual(speech_format.numbers("It is 68 °F outside."), "It is sixty-eight degrees Fahrenheit outside.")
        self.assertEqual(speech_format.numbers("It is 21 degrees outside."), "It is twenty-one degrees outside.")
        self.assertEqual(speech_format.numbers("It is 21.5°."), "It is twenty-one point five degrees.")

    def test_a_clock_time_is_said_not_read(self):
        self.assertEqual(speech_format.numbers("The timer ends at 15:30."), "The timer ends at fifteen thirty.")
        self.assertEqual(speech_format.numbers("The eight o'clock news is at 8:05."),
                         "The eight o'clock news is at eight oh five.")
        self.assertEqual(speech_format.numbers("Dinner at 19:00."), "Dinner at nineteen o'clock.")

    def test_a_bare_number_is_left_as_it_is(self):
        self.assertEqual(speech_format.numbers("288 plus 144 is 432."), "288 plus 144 is 432.")


class VoiceNumberTests(unittest.TestCase):
    def test_a_streamed_reply_reaches_the_speaker_with_words(self):
        style = VoiceFilter()
        said = style.feed("The office is 21 degrees and the lamp is at 40 percent.")
        self.assertEqual(said + style.finish(),
                         "The office is twenty-one degrees and the lamp is at forty percent.")
