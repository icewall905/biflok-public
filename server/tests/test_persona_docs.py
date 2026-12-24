"""The operator page, held against the code it describes.

Nobody reads the store to find out what a ceiling is: they read `docs/evolving-persona.md`. A
ceiling that moves in the code and not in the page is worse than no page at all, so every fact
below is read from the module that owns it, and the page has to name it with the words the code
uses. The checks are about what the page says, not how it is laid out.
"""

from pathlib import Path
import unittest

from biflok import persona_guardrails, persona_reflection, persona_self, persona_vocab
from biflok.tools.self_tools import SELF_TOOL_IDS

PAGE = Path(__file__).resolve().parents[2] / "docs" / "evolving-persona.md"
REFUSAL = persona_vocab.GUARD_REFUSAL
LIMITS = persona_vocab.SECTION_LIMITS


def row(ceiling: str, value: int) -> str:
    """One ceiling as the page's table writes it, with the spacing left loose."""
    return rf"\|\s*{ceiling}\s*\|\s*{value}\s*\|"


class OperatorPageTests(unittest.TestCase):
    def setUp(self):
        self.page = PAGE.read_text()

    def test_the_page_is_long_enough_to_be_the_page(self):
        # A stub that names nothing would pass every check below for the wrong reason.
        self.assertGreater(len(self.page), 4000)

    def test_it_names_both_modes(self):
        for mode in persona_self.MODES:
            with self.subTest(mode=mode):
                self.assertIn(mode, self.page)

    def test_it_names_every_section(self):
        for section in persona_vocab.SECTIONS:
            with self.subTest(section=section):
                self.assertIn(section, self.page)

    def test_it_names_every_self_tool(self):
        for tool in sorted(SELF_TOOL_IDS):
            with self.subTest(tool=tool):
                self.assertIn(tool, self.page)

    def test_it_states_the_guard_refusal_verbatim(self):
        # The sentence an operator will hear quoted back at them has to be the one the store says.
        self.assertIn(REFUSAL, self.page)

    def test_it_places_the_rules_after_the_self(self):
        # The page has to say that the guardrails are appended, in that order, or the one rule of
        # the mode reads as a feature of the self rather than as what outranks it.
        for phrase in ("GUARDRAILS", "SELF_GUIDANCE", "after the self"):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, self.page)
        self.assertIn(Path(persona_guardrails.__file__).name, self.page)

    def test_it_states_every_ceiling_the_store_enforces(self):
        ceilings = {
            "Traits per section": LIMITS.per_section,
            "Traits per assistant": LIMITS.per_assistant,
            "Characters per trait": LIMITS.per_text,
            "Changes on one turn": persona_vocab.TURN_EDITS,
            "Changes in a day": persona_vocab.DAY_EDITS,
            "Changes from one night's reflection": persona_vocab.REFLECTION_EDITS,
        }
        for ceiling, value in ceilings.items():
            with self.subTest(ceiling=ceiling):
                self.assertRegex(self.page, row(ceiling, value))

    def test_it_names_the_sections_a_child_may_grow(self):
        for section in sorted(persona_vocab.CHILD_SECTIONS):
            with self.subTest(section=section):
                self.assertIn(section, self.page)

    def test_it_names_the_reflection_setting_and_its_stamp(self):
        for key in (persona_reflection.KEY, persona_reflection.STATE_KEY):
            with self.subTest(key=key):
                self.assertIn(key, self.page)
        # Off, and at the hour the worker sleeps through, until somebody says otherwise.
        self.assertIn(f'"enabled": false, "hour": {persona_reflection.DEFAULT_HOUR}', self.page)

    def test_it_says_switching_back_keeps_the_self(self):
        # The card's promise to an operator: turning evolution off is reversible, and nothing is
        # lost by standing still for a while.
        self.assertIn("Nothing is deleted", self.page)
        self.assertIn("switching back to evolving", self.page)

    def test_it_sends_an_operator_to_the_timeline_for_what_has_lapsed(self):
        # The console reads the same list a turn does, so a retired trait and a mood that has run
        # out are not in it. The page sent an operator to a panel that would not show them.
        self.assertIn("active and still valid", self.page)
        self.assertNotIn("the console still shows it", self.page)
        self.assertNotIn("nothing in the console loses a trait", self.page)

    def test_it_does_not_claim_an_event_names_its_turn(self):
        # The column is there and nothing fills it: a turn's trace is written after its reply.
        self.assertIn("turn_id", self.page)
        self.assertNotIn("the reason and the turn", self.page)


if __name__ == "__main__":
    unittest.main()
