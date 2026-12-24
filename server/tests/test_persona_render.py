"""What an assistant's evolving self looks like once it is written into its prompt."""

import ast
from dataclasses import dataclass
from datetime import datetime
import inspect
import unittest

from biflok import persona_render


@dataclass
class Row:
    """One `assistant_self` row, carrying only the attributes the renderer reads."""

    id: int
    section: str
    text: str
    weight: float = 0.5
    about_person: str | None = None
    assistant_id: str = "mycroft"
    source: str = "seed"
    valid_until: datetime | None = None


def self_of(*rows: Row) -> list[Row]:
    return list(rows)


class EmptySelfTests(unittest.TestCase):
    def test_an_empty_self_is_just_the_name(self):
        self.assertEqual(persona_render.render_self("Mycroft", [], None), "You are Mycroft.")

    def test_a_row_with_no_words_is_left_out_rather_than_rendered_as_a_heading(self):
        self.assertEqual(
            persona_render.render_self("Mycroft", self_of(Row(1, "quirk", "   ")), None),
            "You are Mycroft.",
        )


class OrderTests(unittest.TestCase):
    def test_the_self_reads_in_the_order_of_the_sections_it_is_made_of(self):
        rows = self_of(
            Row(1, "identity", "you are warm, quick-witted and quietly unflappable", 0.9),
            Row(2, "voice", "short sentences, dry", 0.6),
            Row(3, "quirk", "hums while thinking", 0.4),
            Row(4, "like", "jazz", 0.7),
            Row(5, "dislike", "Mondays"),
            Row(6, "opinion", "tea beats coffee"),
            Row(7, "habit", "reads last thing at night"),
            Row(8, "backstory", "grew up in a lighthouse"),
            Row(9, "relationship", "calls her boss", 0.8, about_person="mila"),
            Row(10, "mood", "a little tired today", 0.3),
        )
        self.assertEqual(
            persona_render.render_self("Mycroft", rows, "mila"),
            "\n".join(
                (
                    "You are Mycroft. Warm, quick-witted and quietly unflappable.",
                    "How you speak: Short sentences, dry.",
                    "Your quirks: Hums while thinking.",
                    "You like: Jazz.",
                    "You dislike: Mondays.",
                    "Your opinions: Tea beats coffee.",
                    "Your habits: Reads last thing at night.",
                    "Your story so far: Grew up in a lighthouse.",
                    "With Mila: Calls her boss.",
                    "Lately: A little tired today.",
                )
            ),
        )

    def test_a_heavier_row_within_a_section_comes_first(self):
        rows = self_of(Row(1, "like", "jazz", 0.2), Row(2, "like", "dinosaurs", 0.9))
        self.assertIn("You like: Dinosaurs. Jazz.", persona_render.render_self("Mycroft", rows, None))

    def test_the_same_self_renders_the_same_however_the_rows_arrive(self):
        # The prompt prefix caches, so the store's row order must not reach the prompt.
        rows = self_of(
            Row(3, "like", "jazz", 0.7),
            Row(1, "identity", "you are warm", 0.5),
            Row(2, "voice", "dry", 0.5),
            Row(4, "like", "dinosaurs", 0.7),
            Row(5, "mood", "tired", 0.5),
        )
        self.assertEqual(
            persona_render.render_self("Mycroft", rows, None),
            persona_render.render_self("Mycroft", list(reversed(rows)), None),
        )
        self.assertEqual(
            persona_render.render_self("Mycroft", rows, None),
            persona_render.render_self("Mycroft", rows[2:] + rows[:2], None),
        )

    def test_rows_that_weigh_the_same_keep_the_order_they_were_written_in(self):
        rows = self_of(Row(1, "like", "jazz"), Row(2, "like", "dinosaurs"))
        self.assertIn("You like: Jazz. Dinosaurs.", persona_render.render_self("Mycroft", rows, None))
        self.assertIn(
            "You like: Jazz. Dinosaurs.",
            persona_render.render_self("Mycroft", list(reversed(rows)), None),
        )


class SpeakerTests(unittest.TestCase):
    # Two relationship rows, one about each of two people in the house.
    ROWS = self_of(
        Row(1, "relationship", "you call her boss", 0.8, about_person="mila"),
        Row(2, "relationship", "you argue about football", 0.8, about_person="johan"),
    )

    def test_a_relationship_is_read_only_to_the_person_it_is_about(self):
        rendered = persona_render.render_self("Mycroft", self.ROWS, "mila")
        self.assertIn("With Mila: You call her boss.", rendered)
        self.assertNotIn("football", rendered)
        self.assertNotIn("Johan", rendered)

    def test_nobody_identified_means_no_relationships_at_all(self):
        # Whoever is in the room, the self is not a place to talk about other people.
        rendered = persona_render.render_self("Mycroft", self.ROWS, None)
        self.assertEqual(rendered, "You are Mycroft.")

    def test_a_key_with_two_words_reads_as_a_name(self):
        rows = self_of(Row(1, "relationship", "you are patient with him", 0.5, about_person="old-mate"))
        self.assertIn(
            "With Old Mate: You are patient with him.",
            persona_render.render_self("Mycroft", rows, "old-mate"),
        )

    def test_the_rest_of_the_self_is_rendered_whatever_the_speaker(self):
        rows = self_of(
            Row(1, "voice", "dry", 0.5),
            Row(2, "relationship", "you call her boss", 0.8, about_person="mila"),
        )
        rendered = persona_render.render_self("Mycroft", rows, "johan")
        self.assertIn("How you speak: Dry.", rendered)
        self.assertNotIn("With ", rendered)


class BudgetTests(unittest.TestCase):
    def test_the_default_budget_is_the_two_thousand_characters_of_the_plan(self):
        self.assertEqual(persona_render.BUDGET, 2000)

    def test_a_self_over_its_budget_loses_its_lightest_rows_first(self):
        heavy = Row(1, "like", "jazz", 0.9)
        light = Row(2, "quirk", "hums while thinking", 0.1)
        whole = persona_render.render_self("Mycroft", self_of(heavy, light), None)
        kept = persona_render.render_self("Mycroft", self_of(heavy), None)
        self.assertNotEqual(whole, kept)

        trimmed = persona_render.render_self("Mycroft", self_of(heavy, light), None, budget=len(kept))
        self.assertEqual(trimmed, kept)
        self.assertLessEqual(len(trimmed), len(kept))

    def test_identity_is_never_dropped_even_when_it_alone_is_over_budget(self):
        rows = self_of(
            Row(1, "identity", "you are warm, quick-witted and quietly unflappable", 0.01),
            Row(2, "like", "jazz", 0.9),
        )
        rendered = persona_render.render_self("Mycroft", rows, None, budget=10)
        self.assertIn("Warm, quick-witted and quietly unflappable.", rendered)
        self.assertNotIn("jazz", rendered)
        # Identity is worth more than the budget: the self is long rather than nameless.
        self.assertGreater(len(rendered), 10)

    def test_the_newest_of_two_rows_that_weigh_alike_goes_first(self):
        old = Row(1, "quirk", "hums while thinking", 0.5)
        new = Row(2, "quirk", "taps the table", 0.5)
        kept = persona_render.render_self("Mycroft", self_of(old), None)
        self.assertEqual(
            persona_render.render_self("Mycroft", self_of(old, new), None, budget=len(kept)), kept,
        )

    def test_a_later_section_goes_before_an_earlier_one_when_they_weigh_alike(self):
        # Moods pass and likes stay, so the passing part of the self is the part that goes.
        like = Row(1, "like", "jazz", 0.5)
        mood = Row(2, "mood", "a little tired today", 0.5)
        kept = persona_render.render_self("Mycroft", self_of(like), None)
        self.assertEqual(
            persona_render.render_self("Mycroft", self_of(like, mood), None, budget=len(kept)), kept,
        )

    def test_another_person_s_rows_are_never_what_pays_for_the_budget(self):
        rows = self_of(
            Row(1, "relationship", "you argue about football", 0.1, about_person="johan"),
            Row(2, "like", "jazz", 0.9),
        )
        rendered = persona_render.render_self("Mycroft", rows, "mila", budget=1000)
        self.assertEqual(rendered, persona_render.render_self("Mycroft", self_of(rows[1]), None))


class TextTests(unittest.TestCase):
    def test_a_row_is_rendered_as_one_plain_sentence(self):
        rows = self_of(
            Row(1, "voice", "  flat and dry,\nwith a little mumble  ", 0.5),
            Row(2, "habit", "reads last thing at night.", 0.5),
        )
        self.assertEqual(
            persona_render.render_self("Mycroft", rows, None),
            "You are Mycroft.\nHow you speak: Flat and dry, with a little mumble.\n"
            "Your habits: Reads last thing at night.",
        )

    def test_an_identity_row_continues_the_name_instead_of_repeating_it(self):
        rows = self_of(Row(1, "identity", "you are warm and quiet"), Row(2, "identity", "you're fond of order"))
        self.assertEqual(
            persona_render.render_self("Mycroft", rows, None), "You are Mycroft. Warm and quiet. Fond of order."
        )


class ImportTests(unittest.TestCase):
    def test_the_renderer_reads_the_vocabulary_and_nothing_else_of_the_server(self):
        # It is called while a prompt is built, so it must not drag the turn machinery in.
        tree = ast.parse(inspect.getsource(persona_render))
        own = set()
        relative = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                own.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                if node.level:
                    relative.add(node.module or "")
                else:
                    own.add(node.module or "")
        self.assertEqual({name.split(".")[0] for name in own} & {"biflok"}, set())
        self.assertEqual(relative, {"persona_vocab"})
