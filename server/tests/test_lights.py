"""Verify what a light request turns into, without a Home Assistant server."""

import unittest
from typing import Literal, get_args

from biflok import home_control, lights

ATTRIBUTES = {
    "friendly_name": "Reading lamp",
    "brightness": 128,
    "color_temp_kelvin": 2700,
    "supported_color_modes": ["color_temp", "xy"],
    "min_color_temp_kelvin": 2202,
    "max_color_temp_kelvin": 6535,
}
WHITE_ONLY = {**ATTRIBUTES, "supported_color_modes": ["brightness"]}


class ReadTests(unittest.TestCase):
    def test_a_row_becomes_the_lamp_state_and_its_limits(self):
        state, limits = lights.read({"state": "on", "attributes": ATTRIBUTES})
        self.assertEqual((state.on, state.percent, state.kelvin), (True, 50, 2700))
        self.assertEqual((limits.min_kelvin, limits.max_kelvin), (2202, 6535))
        self.assertTrue(limits.temperature)
        self.assertTrue(limits.color)

    def test_a_white_only_bulb_offers_no_temperature_and_no_colour(self):
        _, limits = lights.read({"state": "on", "attributes": WHITE_ONLY})
        self.assertFalse(limits.temperature)
        self.assertFalse(limits.color)

    def test_a_light_that_is_off_reports_no_brightness(self):
        state, _ = lights.read({"state": "off", "attributes": {"supported_color_modes": ["color_temp"]}})
        self.assertEqual((state.on, state.percent), (False, None))


class LevelTests(unittest.TestCase):
    def test_named_levels_sit_on_the_house_scale(self):
        self.assertEqual(lights.LEVELS["max"].percent, 100)
        self.assertEqual(lights.LEVELS["dim"].percent, 30)
        self.assertEqual(lights.LEVELS["min"].percent, 1)
        self.assertEqual(lights.LEVELS["night"].percent, 1)

    def test_a_mood_carries_its_colour_and_a_plain_level_does_not(self):
        current = lights.State(True, 80, 5000)
        limits = lights.Limits()
        cosy = lights.resolve(lights.Change(level="cosy"), current, limits)
        self.assertEqual((cosy.percent, cosy.kelvin), (20, 2202))
        # A plain level moves brightness only, so the room keeps the colour it had.
        dim = lights.resolve(lights.Change(level="dim"), current, limits)
        self.assertEqual((dim.percent, dim.kelvin), (30, None))

    def test_nothing_goes_below_the_house_floor(self):
        self.assertEqual(lights.resolve(lights.Change(percent=.4), lights.State(True, 60), lights.Limits()).percent, 1)
        self.assertEqual(lights.resolve(lights.Change(level="min"), lights.State(True, 60), lights.Limits()).percent, 1)

    def test_a_percentage_is_kept_and_clamped(self):
        limits = lights.Limits()
        self.assertEqual(lights.resolve(lights.Change(percent=45), lights.State(True, 10), limits).percent, 45)
        self.assertEqual(lights.resolve(lights.Change(percent=120), lights.State(True, 10), limits).percent, 100)


class RelativeTests(unittest.TestCase):
    def test_a_step_scales_what_the_lamp_already_has(self):
        limits = lights.Limits()
        self.assertEqual(lights.resolve(lights.Change(relative="down"), lights.State(True, 100), limits).percent, 75)
        self.assertEqual(lights.resolve(lights.Change(relative="a_little_down"), lights.State(True, 40), limits).percent, 34)
        self.assertEqual(lights.resolve(lights.Change(relative="much_up"), lights.State(True, 20), limits).percent, 36)

    def test_a_step_never_switches_the_lamp_off(self):
        limits = lights.Limits()
        for step in lights.RELATIVE:
            with self.subTest(step=step):
                self.assertGreaterEqual(
                    lights.resolve(lights.Change(relative=step), lights.State(True, 2), limits).percent, 1)
        self.assertEqual(lights.resolve(lights.Change(relative="much_down"), lights.State(True, 2), limits).percent, 1)

    def test_a_step_on_an_unlit_lamp_starts_from_the_top(self):
        self.assertEqual(
            lights.resolve(lights.Change(relative="down"), lights.State(False), lights.Limits()).percent, 75)

    def test_the_ceiling_holds(self):
        self.assertEqual(lights.resolve(lights.Change(relative="much_up"), lights.State(True, 90), lights.Limits()).percent, 100)


class WarmthTests(unittest.TestCase):
    def test_warmth_is_clamped_to_what_the_bulb_can_do(self):
        limits = lights.Limits(min_kelvin=2202, max_kelvin=6535)
        warmest = lights.resolve(lights.Change(warmth="warmest"), lights.State(True, 50, 4000), limits)
        self.assertEqual(warmest.kelvin, 2202)
        coolest = lights.resolve(lights.Change(warmth="coolest"), lights.State(True, 50, 4000), limits)
        self.assertEqual(coolest.kelvin, 6535)

    def test_warmer_steps_down_from_where_the_lamp_is(self):
        limits = lights.Limits()
        self.assertEqual(lights.resolve(lights.Change(warmth_step="warmer"), lights.State(True, 50, 3000), limits).kelvin, 2500)
        self.assertEqual(lights.resolve(lights.Change(warmth_step="cooler"), lights.State(True, 50, 3000), limits).kelvin, 3500)

    def test_a_step_from_an_unknown_temperature_starts_at_its_own_end(self):
        limits = lights.Limits(min_kelvin=2202, max_kelvin=6535)
        warmer = lights.resolve(lights.Change(warmth_step="warmer"), lights.State(True, 50), limits)
        self.assertEqual(warmer.kelvin, 2202)
        cooler = lights.resolve(lights.Change(warmth_step="cooler"), lights.State(True, 50), limits)
        self.assertEqual(cooler.kelvin, 6535)

    def test_a_lamp_with_no_temperature_is_not_given_one(self):
        state = lights.resolve(lights.Change(warmth="warm"), lights.State(True, 50), lights.Limits(temperature=False))
        self.assertIsNone(state.kelvin)


class ColourTests(unittest.TestCase):
    def test_a_colour_replaces_the_white_point(self):
        state = lights.resolve(lights.Change(color="red"), lights.State(True, 40, 3000), lights.Limits())
        self.assertEqual((state.color, state.kelvin, state.percent), ("red", None, None))

    def test_a_colour_the_bulb_cannot_show_is_dropped(self):
        state = lights.resolve(lights.Change(color="red"), lights.State(True, 40), lights.Limits(color=False))
        self.assertEqual((state.color, state.percent, state.on), (None, None, True))


class ServiceTests(unittest.TestCase):
    def test_only_the_axes_that_were_asked_for_are_sent(self):
        data = lights.service_data(lights.State(True, 30, None))
        self.assertEqual(set(data), {"brightness_pct", "transition"})
        data = lights.service_data(lights.State(True, 30, 2400))
        self.assertEqual((data["brightness_pct"], data["color_temp_kelvin"]), (30, 2400))
        self.assertEqual(lights.service_data(lights.State(True, None, None, "blue")), {"transition": .4, "color_name": "blue"})

    def test_an_off_request_sends_no_attributes(self):
        off = lights.resolve(lights.Change(on=False), lights.State(True, 50, 2400), lights.Limits())
        self.assertEqual(off, lights.State(False))
        self.assertEqual(lights.service_data(off), {"transition": .4})


class MatchTests(unittest.TestCase):
    def test_brightness_is_compared_within_what_the_lamp_reports(self):
        self.assertTrue(lights.matches(lights.State(True, 40), lights.State(True, 41)))
        self.assertFalse(lights.matches(lights.State(True, 40), lights.State(True, 60)))

    def test_temperature_is_compared_within_a_step(self):
        self.assertTrue(lights.matches(lights.State(True, 40, 2400), lights.State(True, 40, 2440)))
        self.assertFalse(lights.matches(lights.State(True, 40, 2400), lights.State(True, 40, 3000)))

    def test_off_matches_off_and_nothing_else(self):
        self.assertTrue(lights.matches(lights.State(False), lights.State(False)))
        self.assertFalse(lights.matches(lights.State(False), lights.State(True, 50)))


class SpokenTests(unittest.TestCase):
    def test_a_state_reads_as_one_clause(self):
        self.assertEqual(lights.describe(lights.State(False)), "is off")
        self.assertEqual(lights.describe(lights.State(True, 20, 2202)), "is on at 20 percent, candlelight")
        self.assertEqual(lights.describe(lights.State(True, 100, 6000)), "is on at 100 percent, cool white")
        self.assertEqual(lights.describe(lights.State(True, 40, None, "red")), "is on at 40 percent, red")
        self.assertEqual(lights.describe(lights.State(True)), "is on")

    def test_a_white_point_is_named_by_its_band(self):
        for kelvin, word in ((2000, "candlelight"), (2299, "candlelight"), (2400, "warm white"),
                             (2900, "soft white"), (3000, "soft white"), (3600, "neutral white"),
                             (4500, "cool white"), (6000, "cool white")):
            with self.subTest(kelvin=kelvin):
                self.assertEqual(lights.warmth_word(kelvin), word)

    def test_a_step_inside_one_band_says_which_way_it_went(self):
        self.assertEqual(lights.describe(lights.State(True, 50, 3100), previous_kelvin=3400),
                         "is on at 50 percent, a bit warmer now")
        self.assertEqual(lights.describe(lights.State(True, 50, 3400), previous_kelvin=3100),
                         "is on at 50 percent, a bit cooler now")
        # A step into another band names that band instead.
        self.assertEqual(lights.describe(lights.State(True, 50, 2400), previous_kelvin=3000),
                         "is on at 50 percent, warm white")
        # Nothing moved, so nothing says it did.
        self.assertEqual(lights.describe(lights.State(True, 50, 3000), previous_kelvin=3000),
                         "is on at 50 percent, soft white")


class ConfirmationTests(unittest.TestCase):
    def test_a_confirmation_is_said_five_ways_and_then_starts_again(self):
        clause = lights.describe(lights.State(True, 40, 2700))
        said = [lights.confirmation("Office Lamp", clause, count) for count in range(6)]
        self.assertEqual(len(set(said[:5])), 5, said)
        self.assertEqual(said[5], said[0])
        for reply in said:
            self.assertTrue(reply.endswith("."), reply)
            self.assertIn("Office Lamp", reply)
            self.assertIn("40 percent", reply)

    def test_the_contraction_needs_a_singular_name_and_an_is(self):
        off = lights.describe(lights.State(False))
        self.assertEqual(lights.confirmation("Office Lamp", off, count=4), "Office Lamp's off.")
        # A name that already ends in an s keeps the plain sentence instead.
        self.assertEqual(lights.confirmation("Kids lights", off, count=4), "Kids lights is off.")

    def test_a_refusal_and_a_plain_sentence_are_unchanged(self):
        self.assertEqual(lights.confirmation("Office Lamp", "is on at 40 percent", count=0),
                         "Office Lamp is on at 40 percent.")


class JustificationTests(unittest.TestCase):
    def test_brightness_words_justify_a_level(self):
        self.assertIn("brightness", lights.justified("make the living room cosier"))
        self.assertIn("brightness", lights.justified("bathroom at minimum"))
        self.assertIn("brightness", lights.justified("turn it down"))

    def test_a_colour_needs_a_colour_word(self):
        self.assertNotIn("color", lights.justified("make the living room cosier"))
        self.assertIn("color", lights.justified("make the hallway red"))

    def test_a_mood_justifies_both_axes_and_a_plain_level_does_not(self):
        self.assertEqual(lights.justified("make it cosy"), {"brightness", "warmth"})
        self.assertEqual(lights.justified("dim the office"), {"brightness"})

    def test_an_unrelated_request_justifies_nothing(self):
        self.assertEqual(lights.justified("what is the weather tomorrow"), set())

    def test_naming_a_lamp_does_not_justify_a_level(self):
        # Asking for power is not asking for a brightness, so nothing may pick one.
        self.assertEqual(lights.justified("turn on the office ceiling light"), {"power"})


def allowed(field) -> set[str]:
    """The names a ``Literal`` argument accepts, with its ``| None`` stripped."""
    for argument in get_args(field.annotation):
        if get_args(argument):
            return set(get_args(argument))
    raise AssertionError(f"no literal in {field.annotation}")


class ArgumentTests(unittest.TestCase):
    def test_the_tool_names_match_the_house_levels(self):
        fields = home_control.LightControlArguments.model_fields
        self.assertEqual(allowed(fields["level"]), set(lights.LEVELS))
        self.assertEqual(allowed(fields["relative"]), set(lights.RELATIVE))
        self.assertEqual(allowed(fields["warmth"]), set(lights.WARMTH))
        self.assertEqual(allowed(fields["color"]), set(lights.COLOURS))

    def test_the_relative_names_are_not_a_subset_of_the_levels(self):
        # A level and a step are different requests: "dim" is a place, "dimmer" is a move.
        self.assertFalse(set(lights.RELATIVE) & set(lights.LEVELS))


def test_every_axis_is_optional_and_a_level_alone_is_a_set():
    """An argument model that required every axis would make every call spell them all out."""
    fields = home_control.LightControlArguments.model_fields
    assert fields["action"].default == "set"
    for name, field in fields.items():
        if name not in {"action", "entity_id"}:
            assert field.default is None, name
    assert Literal  # imported for the annotation check above


class ReviewRegressionTests(unittest.TestCase):
    def test_a_percent_sign_justifies_brightness(self):
        self.assertIn("brightness", lights.justified("set the kitchen to 50%"))

    def test_every_word_the_router_accepts_justifies_its_axes(self):
        for word, level in lights.LEVEL_WORDS.items():
            with self.subTest(word=word):
                axes = lights.justified(f"set the office to {word}")
                self.assertIn("brightness", axes)
                if lights.LEVELS[level].kelvin is not None:
                    self.assertIn("warmth", axes)
        for word in lights.WARMTH_NAMES:
            with self.subTest(word=word):
                self.assertIn("warmth", lights.justified(f"set the office to {word}"))

    def test_zero_percent_is_off(self):
        self.assertFalse(lights.resolve(lights.Change(percent=0), lights.State(True, 60), lights.Limits()).on)

    def test_a_step_up_from_the_floor_is_visible(self):
        self.assertGreaterEqual(
            lights.resolve(lights.Change(relative="up"), lights.State(True, 1), lights.Limits()).percent, 6)

    def test_an_amount_step_adds_points(self):
        self.assertEqual(lights.resolve(lights.Change(step=20), lights.State(True, 40), lights.Limits()).percent, 60)
        self.assertEqual(lights.resolve(lights.Change(step=-50), lights.State(True, 40), lights.Limits()).percent, 1)

    def test_a_reported_hue_names_the_colour(self):
        self.assertEqual(lights.colour_of({"color_mode": "hs", "hs_color": [238, 90]}), "blue")
        self.assertEqual(lights.colour_of({"color_mode": "hs", "hs_color": [10, 5]}), "white")
        self.assertIsNone(lights.colour_of({"color_mode": "color_temp", "hs_color": [30, 50]}))

    def test_a_colour_is_claimed_only_when_reported(self):
        wanted = lights.State(True, None, None, "red")
        self.assertIsNone(lights.confirmed_colour(wanted, lights.State(True)))
        self.assertEqual(lights.confirmed_colour(wanted, lights.State(True, color="red")), "red")
        self.assertFalse(lights.matches(wanted, lights.State(True, color="blue")))

    def test_a_colour_on_a_white_bulb_is_unsupported(self):
        self.assertEqual(lights.unsupported(lights.Change(color="red"), lights.Limits(color=False)), {"color"})
        self.assertEqual(lights.unsupported(lights.Change(level="cosy"), lights.Limits(temperature=False)), set())
