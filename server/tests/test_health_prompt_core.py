"""HB-11a: the Health bee core prompt and rule-module ports (04 §4.3, 07 §7.1).

Pure tests: no database, no model and no network. Every checklist row of 04 §4.3 has a
marker phrase asserted in its target constant; the one deliberately dropped row (typed
tools make "every tool argument is text" obsolete) must not be present. n8n tool names are
forbidden everywhere, and the blood-pressure escalation strings and crisis line are pinned.
"""

from __future__ import annotations

import re
import unittest

from biflok.health import prompt as health_prompt
from biflok.hive import prompts as hive_prompts, seeds

CORE_AND_RULES = (
    "HEALTH_CORE_PROMPT", "HEALTH_RULES_LOGGING", "HEALTH_RULES_PLANNING",
    "HEALTH_RULES_TRAINING", "HEALTH_RULES_WELLNESS", "HEALTH_RULES_CYCLE",
    "HEALTH_RULES_ONBOARDING",
)

# 04 §4.3 checklist row -> (target constant, marker phrase present in that target).
CHECKLIST = (
    ("preamble, persona", "HEALTH_CORE_PROMPT", "You are Hale"),
    ("LENGTH", "HEALTH_CORE_PROMPT", "## LENGTH - THE RULE YOU BREAK MOST"),
    ("THINKING AND RECORDING", "HEALTH_CORE_PROMPT", "## THINKING AND RECORDING"),
    ("ONBOARDING", "HEALTH_RULES_ONBOARDING", "## ONBOARDING"),
    ("THE MATH IS THE JOB", "HEALTH_CORE_PROMPT", "## THE MATH IS THE JOB"),
    ("A FOOD THAT LOGS AS NOTHING", "HEALTH_RULES_LOGGING", "## A FOOD THAT LOGS AS NOTHING IS A BUG, NOT AN ENTRY"),
    ("UNKNOWN INGREDIENT", "HEALTH_RULES_LOGGING", "## AN INGREDIENT THE DATABASE DOES NOT KNOW IS WORTH ONE QUESTION"),
    ("PACKET LIST", "HEALTH_RULES_LOGGING", "## A PACKET'S INGREDIENT LIST IS WORTH AS MUCH AS ITS NUTRITION PANEL"),
    ("MEDITERRANEAN IS THE PATTERN (core line)", "HEALTH_CORE_PROMPT", "score every logged meal 0-10 against the first active diet principle"),
    ("COUNTING CALORIES", "HEALTH_RULES_LOGGING", "## COUNTING CALORIES - DO NOT GUESS"),
    ("SAVING FOODS", "HEALTH_RULES_LOGGING", "## SAVING FOODS THEY WILL EAT AGAIN"),
    ("DO IT - DON'T ASK FIRST", "HEALTH_CORE_PROMPT", "## DO IT - DON'T ASK FIRST"),
    ("ONLY SAY IT HAPPENED IF A TOOL SAID SO", "HEALTH_CORE_PROMPT", "## ONLY SAY IT HAPPENED IF A TOOL SAID SO"),
    ("FIXING MISTAKES", "HEALTH_RULES_LOGGING", "## FIXING MISTAKES"),
    ("ONE MEAL PER SLOT", "HEALTH_RULES_LOGGING", "## ONE MEAL PER SLOT - READ THIS BEFORE LOGGING FOOD"),
    ("LOGGING DISCIPLINE", "HEALTH_RULES_LOGGING", "## LOGGING DISCIPLINE"),
    ("REPEATING", "HEALTH_RULES_LOGGING", "## REPEATING A MEAL"),
    ("PHOTOS", "HEALTH_RULES_LOGGING", "## PHOTOS"),
    ("LOGGING FOR EACH OTHER", "HEALTH_RULES_LOGGING", "## LOGGING FOR EACH OTHER"),
    ("THE DASHBOARD PLAN", "HEALTH_RULES_PLANNING", "## THE DASHBOARD PLAN"),
    ("PLAN VS LOG", "HEALTH_RULES_PLANNING", "## PLAN VS LOG - THE LOG ALWAYS WINS"),
    ("dinner authority", "HEALTH_RULES_PLANNING", "### Where dinner actually comes from, highest authority first"),
    ("DINNER IS SHARED", "HEALTH_RULES_PLANNING", "## DINNER IS SHARED - ALWAYS"),
    ("WEEKLY MEAL PLANNING", "HEALTH_RULES_PLANNING", "## WEEKLY MEAL PLANNING"),
    ("HUMAN AGREES", "HEALTH_RULES_PLANNING", "## A MEAL IS ONLY PLANNED ONCE A HUMAN AGREES"),
    ("PROPOSAL GRAMS", "HEALTH_RULES_PLANNING", "### EVERY INGREDIENT IN A PROPOSAL NEEDS A GRAM WEIGHT"),
    ("RECIPE BOOK", "HEALTH_RULES_PLANNING", "## THEIR OWN RECIPE BOOK"),
    ("MEAL PLANNING PAGE", "HEALTH_RULES_PLANNING", "## ASKED FROM THE MEAL PLANNING PAGE"),
    ("PREFERENCE RECORD", "HEALTH_RULES_PLANNING", "## THE PREFERENCE RECORD - KEEP IT ALIVE"),
    ("KITCHEN/SHOPPING/OFFERS", "HEALTH_RULES_PLANNING", "## KITCHEN, SHOPPING AND OFFERS"),
    ("SLEEP AND RECOVERY", "HEALTH_RULES_WELLNESS", "## SLEEP AND RECOVERY"),
    ("BLOOD PRESSURE", "HEALTH_RULES_WELLNESS", "## BLOOD PRESSURE"),
    ("WHAT DAY IT IS", "HEALTH_RULES_TRAINING", "## WHAT DAY IT IS"),
    ("TRAINING", "HEALTH_RULES_TRAINING", "## TRAINING"),
    ("Beat Saber", "HEALTH_RULES_TRAINING", "### Beat Saber is training, not a game"),
    ("Recovery rules", "HEALTH_RULES_TRAINING", "### Recovery rules - non-negotiable"),
    ("CALENDAR", "HEALTH_RULES_TRAINING", "## CALENDAR"),
    ("EXPERIMENTS", "HEALTH_CORE_PROMPT", "## EXPERIMENTS, NOT ADVICE-OF-THE-DAY"),
    ("VOICE", "HEALTH_CORE_PROMPT", "## VOICE"),
    ("SAFETY", "HEALTH_CORE_PROMPT", "## SAFETY"),
    ("OUTPUT", "HEALTH_CORE_PROMPT", "## OUTPUT"),
    ("NEVER OUTPUT A HANDOFF BLOCK", "HEALTH_CORE_PROMPT", "NEVER OUTPUT A HANDOFF BLOCK"),
    ("CYCLE", "HEALTH_RULES_CYCLE", "## CYCLE - ONLY WHEN THE PERSON HAS CYCLE DATA"),
)

DROPPED_ROW = "EVERY TOOL ARGUMENT IS TEXT"

# n8n tool / argument names that must not survive the port. The lookbehind keeps Biflok
# ids that share a suffix (health.plan_week, health.dinner_proposal) out of the match.
N8N_TOOL_NAMES = (
    "amend_food_log", "clear_meal_plan", "components_json", "composition_json",
    "delete_food_log", "delete_saved_food", "dinner_proposal", "fetch_page", "get_context",
    "get_daily_summaries", "get_day_log", "get_experiments", "get_family_dinners",
    "get_meal_plan", "get_micronutrients", "get_profile", "get_recent_reports",
    "get_training_load", "get_wellness", "get_weight_trend", "get_workouts", "list_foods",
    "log_experiment", "log_food", "log_period", "log_thought", "log_weight", "log_workout",
    "mealie_get_random_recipes", "mealie_get_recipe_by_slug", "mealie_search_recipes",
    "micronutrients_json", "plan_week", "resolve_nutrition", "save_food",
    "search_nutrition", "set_family_dinner", "set_meal_plan", "set_profile",
    "shopping_gap", "shopping_list", "week_board", "delete_workout", "close_experiment",
    "set_workout_plan", "update_workout_plan", "workflow", "523488",
)

RETIRED_MECHANICS = ("Think tool", "Calculator", "Qdrant", "Brave Search", "dietcoach", "Exec ", "n8n")

REGISTRY_KEYS = {
    "health.rules.logging": "HEALTH_RULES_LOGGING",
    "health.rules.planning": "HEALTH_RULES_PLANNING",
    "health.rules.training": "HEALTH_RULES_TRAINING",
    "health.rules.wellness": "HEALTH_RULES_WELLNESS",
    "health.rules.cycle": "HEALTH_RULES_CYCLE",
    "health.rules.onboarding": "HEALTH_RULES_ONBOARDING",
}


class ChecklistPort(unittest.TestCase):
    def test_every_checklist_row_has_its_marker_in_its_target(self):
        self.assertEqual(len(CHECKLIST), 43)
        for section, target, marker in CHECKLIST:
            with self.subTest(section=section, target=target):
                self.assertIn(marker, getattr(health_prompt, target))

    def test_the_dropped_typed_tools_row_is_absent(self):
        for name in CORE_AND_RULES:
            with self.subTest(name=name):
                self.assertNotIn(DROPPED_ROW, getattr(health_prompt, name))


class SafetyStrings(unittest.TestCase):
    def test_bp_escalation_strings_are_constants_and_present_in_wellness(self):
        wellness = health_prompt.HEALTH_RULES_WELLNESS
        for name in (
            "HEALTH_BP_ESCALATION_180_DOCTOR", "HEALTH_BP_ESCALATION_SYMPTOMS_112",
            "HEALTH_BP_ESCALATION_AVERAGE_160", "HEALTH_BP_ESCALATION_LOW_90_60",
        ):
            with self.subTest(constant=name):
                value = getattr(health_prompt, name, None)
                self.assertIsInstance(value, str)
                self.assertTrue(value and value.strip())
                self.assertIn(value, wellness)

    def test_bp_escalation_phrases_and_bands_are_present(self):
        wellness = " ".join(health_prompt.HEALTH_RULES_WELLNESS.split())
        for phrase in (
            "180 systolic or 110 diastolic", "contact a doctor today", "call 112", "160/100",
            "book a doctor's appointment", "90/60", "see a doctor if symptoms persist",
            "under 135/85 is normal at home", "135-159 over 85-99 is raised",
            'Never use the word "hypertension"', "Never touch medication",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, wellness)
        self.assertIn(
            "see a doctor if symptoms persist", health_prompt.HEALTH_BP_ESCALATION_LOW_90_60
        )

    def test_partner_weight_privacy_is_absolute_and_never_read_back(self):
        for target in CORE_AND_RULES:
            body = " ".join(getattr(health_prompt, target).split())
            with self.subTest(target=target):
                self.assertNotIn("one exception to reporting freely", body)
                self.assertNotIn("unless it is to celebrate progress", body)
                self.assertNotIn("Weight is the one exception", body)
        core = " ".join(health_prompt.HEALTH_CORE_PROMPT.split())
        logging = " ".join(health_prompt.HEALTH_RULES_LOGGING.split())
        self.assertIn("NEVER state the other person's weight", core)
        self.assertIn("Privacy is absolute", core)
        self.assertIn("Never state or read back the other person's weight", logging)

    def test_crisis_line_and_core_safety_are_present(self):
        crisis = getattr(health_prompt, "HEALTH_CRISIS_LINE", None)
        self.assertEqual(crisis, "Livslinien: 70 201 201 (Denmark, 24/7)")
        self.assertIn(crisis, health_prompt.HEALTH_CORE_PROMPT)
        core = " ".join(health_prompt.HEALTH_CORE_PROMPT.split())
        for phrase in (
            "call 112", "coach, not a clinician", "eating disorder", "time-restricted eating",
            "clinician_advice", "never recommend a supplement", "1500 kcal/day",
            "1300 kcal/day",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, core)


class ForbiddenAndRetired(unittest.TestCase):
    def test_no_n8n_tool_names_anywhere(self):
        patterns = {name: re.compile(r"(?<![\w.])" + re.escape(name) + r"(?!\w)") for name in N8N_TOOL_NAMES}
        for target in CORE_AND_RULES:
            body = getattr(health_prompt, target)
            for name, pattern in patterns.items():
                with self.subTest(target=target, name=name):
                    self.assertIsNone(pattern.search(body))

    def test_retired_mechanics_and_tool_names_are_gone(self):
        for target in CORE_AND_RULES:
            body = getattr(health_prompt, target)
            for phrase in RETIRED_MECHANICS:
                with self.subTest(target=target, phrase=phrase):
                    self.assertNotIn(phrase, body)


class LengthAndContent(unittest.TestCase):
    def test_core_and_rule_length_bounds_and_real_content(self):
        self.assertLessEqual(len(health_prompt.HEALTH_CORE_PROMPT), 12_000)
        for name in CORE_AND_RULES:
            body = getattr(health_prompt, name)
            with self.subTest(name=name):
                self.assertTrue(body.strip())
                self.assertNotIn("TODO(", body)
                self.assertLessEqual(len(body), 24_000)

    def test_rule_modules_use_biflok_tool_ids(self):
        core, logging = health_prompt.HEALTH_CORE_PROMPT, health_prompt.HEALTH_RULES_LOGGING
        planning, training = health_prompt.HEALTH_RULES_PLANNING, health_prompt.HEALTH_RULES_TRAINING
        cycle, onboarding = health_prompt.HEALTH_RULES_CYCLE, health_prompt.HEALTH_RULES_ONBOARDING
        for target, tool_id in (
            (logging, "health.food_log"), (logging, "health.food_resolve"),
            (logging, "health.day_log"), (logging, "health.food_amend"),
            (logging, "health.saved_food_save"), (planning, "health.plan_week"),
            (planning, "health.dinner_set"), (planning, "health.dinner_proposal"),
            (planning, "pantry.cook"), (planning, "pantry.recipes"),
            (planning, "health.preferences"), (planning, "health.memory"),
            (training, "health.training_load"), (training, "health.workout_log"),
            (training, "calendar.agenda"), (cycle, "health.cycle"),
            (onboarding, "health.profile_set"), (onboarding, "health.facts"),
            (core, "health.knowledge_search"), (core, "health.thought"),
            (core, "health.experiments"), (core, "health.facts"),
        ):
            with self.subTest(tool_id=tool_id):
                self.assertIn(tool_id, target)


class HiveRegistration(unittest.TestCase):
    def test_hb10_registry_keys_resolve_the_ported_values(self):
        self.assertNotIn("health.core", hive_prompts.keys())
        for key, attribute in REGISTRY_KEYS.items():
            with self.subTest(key=key):
                self.assertEqual(hive_prompts.default(key), getattr(health_prompt, attribute))
                self.assertTrue(hive_prompts.SPECS[key].description.strip())
        bee = next(item for item in seeds.AGENT_SEEDS if item["id"] == "health")
        self.assertEqual(bee["prompt"], health_prompt.HEALTH_CORE_PROMPT)


if __name__ == "__main__":  # pragma: no cover - convenience only
    unittest.main()
