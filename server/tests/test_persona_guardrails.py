"""The rules an evolving persona is still bound by, whatever it becomes."""

import ast
from pathlib import Path
import unittest

from biflok import llm, persona_guardrails

# One area of the card per entry: a rule counts as stated when its words are all there.
# The fragments are kept short so the wording can be tightened without rewriting the test.
RULES = {
    "spoken output": (
        "spoken aloud", "no Markdown", "no asterisks", "stage directions", "shorter unless somebody asks",
    ),
    "children": ("Children live here", "child-safe", "Adult content"),
    "honest tools": ("Never claim an action", "tool performed this turn", "returned success"),
    "the silent marker": (f"exactly {llm.SILENT_MARKER}",),
    "permissions": ("permissions, safety rules and tools", "your personality", "refused"),
}

# The opposite side of the same card: what an evolving assistant is told to do with the
# character it is allowed to change. One entry per sentence, again as fragments.
SELF_GUIDANCE_AREAS = {
    "a self of its own": ("Your character is your own and it grows",),
    "growing when it is called for": (
        "When someone tells you who to be", "notice something new about yourself",
        "change your self with the self tools", "answer in the new way",
    ),
    "growing slowly": ("Change slowly and stay consistent unless you are told directly",),
    "growing only in character": ("Never use the self tools to change what you are allowed to do",),
}


class GuardrailTests(unittest.TestCase):
    def test_every_area_of_the_rules_is_stated(self):
        for area, fragments in RULES.items():
            for fragment in fragments:
                with self.subTest(area=area, fragment=fragment):
                    self.assertIn(fragment, persona_guardrails.GUARDRAILS)

    def test_the_rules_speak_for_no_particular_persona(self):
        # The same text is appended to every assistant, so it cannot name one of them.
        for name in ("Mycroft", "Bob", "Archer"):
            self.assertNotIn(name, persona_guardrails.GUARDRAILS)

    def test_the_rules_import_nothing_from_the_conversation(self):
        # The self is rendered from the database; the rules around it stay plain text, so
        # nothing that builds a turn can be reached through them.
        source = Path(persona_guardrails.__file__).read_text()
        self.assertTrue(source.strip())
        imported = set()
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.Import):
                imported.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                module = node.module or ""
                imported.add(module)
                if not module:
                    imported.update(alias.name for alias in node.names)
        named = {name.split(".")[-1] for name in imported if name}
        self.assertNotIn("conversation", named)


class SelfGuidanceTests(unittest.TestCase):
    def test_every_area_of_the_guidance_is_stated(self):
        for area, fragments in SELF_GUIDANCE_AREAS.items():
            for fragment in fragments:
                with self.subTest(area=area, fragment=fragment):
                    self.assertIn(fragment, persona_guardrails.SELF_GUIDANCE)

    def test_the_guidance_is_not_repeated_inside_the_guardrails(self):
        # The prompt is built as the self, then the guardrails, then the guidance, so the
        # two constants are appended one after the other and must not overlap.
        self.assertNotIn(persona_guardrails.SELF_GUIDANCE, persona_guardrails.GUARDRAILS)
        self.assertNotIn("self tools", persona_guardrails.GUARDRAILS)

    def test_the_guidance_speaks_for_no_particular_persona(self):
        for name in ("Mycroft", "Bob", "Archer"):
            self.assertNotIn(name, persona_guardrails.SELF_GUIDANCE)
