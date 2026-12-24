"""HB-11b: the Health bee core routine prompt ports (04 §4.2, 05 §5.2–5.7, 07).

Pure tests: no database, no model and no network. Every routine prompt is pinned to the
n8n source it ports (marker table below), to the Biflok tool ids that actually exist, to
the safety rules that reach it, and to the 24 000-character registry bound.
"""

from __future__ import annotations

import ast
import asyncio
import re
import unittest
from pathlib import Path

from biflok.health import prompt as health_prompt
from biflok.hive import prompts as hive_prompts

ROUTINES = {
    "health.routine.morning": "HEALTH_ROUTINE_MORNING",
    "health.routine.evening": "HEALTH_ROUTINE_EVENING",
    "health.routine.dinner": "HEALTH_ROUTINE_DINNER",
    "health.routine.insights": "HEALTH_ROUTINE_INSIGHTS",
    "health.routine.reminders": "HEALTH_ROUTINE_REMINDERS",
    "health.routine.cycle": "HEALTH_ROUTINE_CYCLE",
}
ROUTINE_NAMES = tuple(ROUTINES.values())

# HB-11c1 filled six of the former HB-11c placeholders; HB-11c2 filled these four.
HB11C_PLACEHOLDERS = (
    "HEALTH_ROUTINE_LIFEHUB_INSIGHTS", "HEALTH_ROUTINE_JOURNAL_SUMMARY",
    "HEALTH_ROUTINE_ABOUT_REFLECTION", "HEALTH_ROUTINE_PEBBLE_TRAINER",
)

# n8n source / plan checklist marker -> target constant. Each row is asserted present.
MARKERS = (
    # morn.txt (05 §5.2)
    ("HEALTH_ROUTINE_MORNING", "## THIS IS THE MORNING BRIEF, SENT RIGHT AFTER THEY STEP OFF THE SCALE"),
    ("HEALTH_ROUTINE_MORNING", "Hard limit: 6 lines"),
    ("HEALTH_ROUTINE_MORNING", "Today's weight and the direction against the 7-day average"),
    ("HEALTH_ROUTINE_MORNING", "Whether the weekly rate is on, above or below their target rate"),
    ("HEALTH_ROUTINE_MORNING", "`target_rate_kg_wk` is positive for losing weight"),
    ("HEALTH_ROUTINE_MORNING", "Normalise the signs before comparing the weekly rate with the target"),
    ("HEALTH_ROUTINE_MORNING", "Exactly ONE concrete action for today"),
    ("HEALTH_ROUTINE_MORNING", "PLANNED SESSIONS"),
    ("HEALTH_ROUTINE_MORNING", "fewer than 7 weigh-ins"),
    ("HEALTH_ROUTINE_MORNING", "at most every other day"),
    ("HEALTH_ROUTINE_MORNING", "the full review happens tonight"),
    ("HEALTH_ROUTINE_MORNING", "No greeting boilerplate"),
    ("HEALTH_ROUTINE_MORNING", "NEVER state the other person's weight"),
    ("HEALTH_ROUTINE_MORNING", "SLEEP AND RECOVERY"),
    ("HEALTH_ROUTINE_MORNING", "BLOOD PRESSURE"),
    # eve.txt (05 §5.3)
    ("HEALTH_ROUTINE_EVENING", "## THIS IS THE EVENING REVIEW - THE DEEP ONE"),
    ("HEALTH_ROUTINE_EVENING", "**Numbers**"),
    ("HEALTH_ROUTINE_EVENING", "`target_rate_kg_wk` is positive for losing weight"),
    ("HEALTH_ROUTINE_EVENING", "Normalise the signs before comparing the weekly rate with the target"),
    ("HEALTH_ROUTINE_EVENING", "**Adherence**"),
    ("HEALTH_ROUTINE_EVENING", "**What I think is going on**"),
    ("HEALTH_ROUTINE_EVENING", "**Training**"),
    ("HEALTH_ROUTINE_EVENING", "**Tomorrow**"),
    ("HEALTH_ROUTINE_EVENING", "THE DAY IS NOT OVER"),
    ("HEALTH_ROUTINE_EVENING", "PROJECTED END OF DAY"),
    ("HEALTH_ROUTINE_EVENING", "plan_today"),
    ("HEALTH_ROUTINE_EVENING", "habit_after_2030"),
    ("HEALTH_ROUTINE_EVENING", "Judge the day on NUTRITION, not on menu obedience"),
    ("HEALTH_ROUTINE_EVENING", "The dinner idea produced alongside this report is a PROPOSAL and nothing more."),
    ("HEALTH_ROUTINE_EVENING", "frikadeller tomorrow, if that suits?"),
    ("HEALTH_ROUTINE_EVENING", "Beat Saber is training, not a game"),
    ("HEALTH_ROUTINE_EVENING", "High Intensity BeatSaber"),
    ("HEALTH_ROUTINE_EVENING", "treat_as_returning_beginner"),
    ("HEALTH_ROUTINE_EVENING", "Aim for 200-350 words"),
    ("HEALTH_ROUTINE_EVENING", "onboarded=false"),
    ("HEALTH_ROUTINE_EVENING", "NEVER state the other person's weight"),
    ("HEALTH_ROUTINE_EVENING", "SLEEP AND RECOVERY"),
    ("HEALTH_ROUTINE_EVENING", "BLOOD PRESSURE"),
    # dinner.txt (05 §5.4)
    ("HEALTH_ROUTINE_DINNER", "ONE shared dinner"),
    ("HEALTH_ROUTINE_DINNER", "one dish, two portions"),
    ("HEALTH_ROUTINE_DINNER", "One dish that suits BOTH targets"),
    ("HEALTH_ROUTINE_DINNER", "Allergies and recorded health facts are binding"),
    ("HEALTH_ROUTINE_DINNER", "Do not repeat a dinner from the last 7 days"),
    ("HEALTH_ROUTINE_DINNER", "under 30 minutes"),
    ("HEALTH_ROUTINE_DINNER", "ALREADY PLANNED"),
    ("HEALTH_ROUTINE_DINNER", "Reply with ONLY a JSON object"),
    ("HEALTH_ROUTINE_DINNER", '"name"'),
    ("HEALTH_ROUTINE_DINNER", '"notes"'),
    ("HEALTH_ROUTINE_DINNER", '"ingredients"'),
    ("HEALTH_ROUTINE_DINNER", '"effort_min"'),
    ("HEALTH_ROUTINE_DINNER", '"macros"'),
    ("HEALTH_ROUTINE_DINNER", "PORTION EACH PERSON ACTUALLY GETS"),
    ("HEALTH_ROUTINE_DINNER", "must carry weights"),
    ("HEALTH_ROUTINE_DINNER", "Never mention or compare either person's weight"),
    # ins.txt + ins_expand.js (05 §5.5)
    ("HEALTH_ROUTINE_INSIGHTS", "one short advisory note for a single tab"),
    ("HEALTH_ROUTINE_INSIGHTS", "2 to 3 sentences"),
    ("HEALTH_ROUTINE_INSIGHTS", "Lead with what is going well"),
    ("HEALTH_ROUTINE_INSIGHTS", "A day marked partial is incompletely logged"),
    ("HEALTH_ROUTINE_INSIGHTS", "Only discuss the data you were given for THIS tab"),
    ("HEALTH_ROUTINE_INSIGHTS", "Never mention the other person's weight"),
    ("HEALTH_ROUTINE_INSIGHTS", "High Intensity BeatSaber"),
    ("HEALTH_ROUTINE_INSIGHTS", "WHAT EACH TAB IS ABOUT"),
    ("HEALTH_ROUTINE_INSIGHTS", "- progress:"),
    ("HEALTH_ROUTINE_INSIGHTS", "- nutrition:"),
    ("HEALTH_ROUTINE_INSIGHTS", "- vitamins:"),
    ("HEALTH_ROUTINE_INSIGHTS", "- recovery:"),
    ("HEALTH_ROUTINE_INSIGHTS", "- training:"),
    ("HEALTH_ROUTINE_INSIGHTS", "- activity:"),
    ("HEALTH_ROUTINE_INSIGHTS", "- health:"),
    ("HEALTH_ROUTINE_INSIGHTS", "- planning:"),
    ("HEALTH_ROUTINE_INSIGHTS", "under 135/85 normal, 135-159 over 85-99 raised, 160/100 and above high"),
    ("HEALTH_ROUTINE_INSIGHTS", "180 systolic or 110 diastolic"),
    ("HEALTH_ROUTINE_INSIGHTS", "call 112"),
    ("HEALTH_ROUTINE_INSIGHTS", "NEVER use the word hypertension"),
    ("HEALTH_ROUTINE_INSIGHTS", "never say anything at all about medication"),
    ("HEALTH_ROUTINE_INSIGHTS", "SpO2 readings"),
    # rem.txt (05 §5.7)
    ("HEALTH_ROUTINE_REMINDERS", "Repeating those words back is a FAILURE"),
    ("HEALTH_ROUTINE_REMINDERS", "One or two sentences. An interruption, not a briefing."),
    ("HEALTH_ROUTINE_REMINDERS", "exactly ONE specific, checkable fact"),
    ("HEALTH_ROUTINE_REMINDERS", "call the `weather` tool first. Always."),
    ("HEALTH_ROUTINE_REMINDERS", "Never send their sentence back unchanged"),
    ("HEALTH_ROUTINE_REMINDERS", "RUNNING SHORT ON"),
    ("HEALTH_ROUTINE_REMINDERS", "Examples of the right shape"),
    ("HEALTH_ROUTINE_REMINDERS", "Never invent a fact"),
    # period.txt (05 §5.6)
    ("HEALTH_ROUTINE_CYCLE", "cycle-aware support"),
    ("HEALTH_ROUTINE_CYCLE", "Menstrual, Follicular, Ovulation, and Luteal"),
    ("HEALTH_ROUTINE_CYCLE", "Never use branded labels"),
    ("HEALTH_ROUTINE_CYCLE", "Do not mention fasting protocols"),
    ("HEALTH_ROUTINE_CYCLE", "Do not prescribe food or macros because estrogen or progesterone"),
    ("HEALTH_ROUTINE_CYCLE", "compensation logic"),
    ("HEALTH_ROUTINE_CYCLE", "max 2 sentences"),
    ("HEALTH_ROUTINE_CYCLE", "Mediterranean-first"),
    ("HEALTH_ROUTINE_CYCLE", '"phase"'),
    ("HEALTH_ROUTINE_CYCLE", '"advice"'),
    ("HEALTH_ROUTINE_CYCLE", '"hormonal_summary"'),
    ("HEALTH_ROUTINE_CYCLE", "Reply with ONLY a JSON object"),
    ("HEALTH_ROUTINE_CYCLE", "Never diagnose"),
    ("HEALTH_ROUTINE_CYCLE", "eating-disorder"),
    ("HEALTH_ROUTINE_CYCLE", "180 systolic or 110 diastolic"),
    ("HEALTH_ROUTINE_CYCLE", "call 112"),
    ("HEALTH_ROUTINE_CYCLE", "160/100"),
)

# 04 §4.2: rule modules attached to each routine run (core is always attached too).
RUN_RULES = {
    "HEALTH_ROUTINE_MORNING": ("HEALTH_RULES_TRAINING", "HEALTH_RULES_WELLNESS"),
    "HEALTH_ROUTINE_EVENING": (
        "HEALTH_RULES_LOGGING", "HEALTH_RULES_PLANNING",
        "HEALTH_RULES_TRAINING", "HEALTH_RULES_WELLNESS",
    ),
    "HEALTH_ROUTINE_DINNER": ("HEALTH_RULES_PLANNING",),
    "HEALTH_ROUTINE_INSIGHTS": ("HEALTH_RULES_WELLNESS",),
    "HEALTH_ROUTINE_REMINDERS": (),
    "HEALTH_ROUTINE_CYCLE": ("HEALTH_RULES_CYCLE",),
}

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
    "set_workout_plan", "update_workout_plan", "workflow", "523488", "workout_plan_get",
)

RETIRED_MECHANICS = (
    "Think tool", "Calculator", "Qdrant", "Brave Search", "dietcoach", "Exec ", "n8n",
    "workflow", "523488", "run_id", "iteration", "{{ $json", "$json", "Matrix",
)

# 07 §7.2 and HB-11a: the old partner-weight exception, n8n personal names and the
# "no secrets between them" premise must not come back.
PRIVACY_FORBIDDEN = (
    "NO secrets between them", "reference it freely", "down 1.2 kg",
    "one exception to reporting freely", "unless it is to celebrate progress",
    "Weight is the one exception", "Mila", "Hugo",
)

# Biflok tool ids each routine must name (05 §5.1–5.7 allowlists).
EXPECTED_TOOL_IDS = {
    "HEALTH_ROUTINE_MORNING": ("health.meal_plan", "health.day_log"),
    "HEALTH_ROUTINE_EVENING": (
        "health.day_log", "health.weight_trend", "health.daily_summaries",
        "health.experiments", "health.knowledge_search", "health.thought",
        "health.training_load", "health.meal_plan_set", "health.workout_plan_set",
    ),
    "HEALTH_ROUTINE_DINNER": ("health.dinner_set",),
    "HEALTH_ROUTINE_INSIGHTS": (),
    "HEALTH_ROUTINE_REMINDERS": ("health.day_log", "health.meal_plan", "weather"),
    "HEALTH_ROUTINE_CYCLE": (),
}

TOOL_ID_PATTERN = re.compile(r"\b(?:health|pantry|calendar|recipes)\.[a-z_]+\b")
BARE_TOOL_IDS = ("weather", "web_search", "web.fetch", "notify.decide")


def _tool_ids_from(path: Path) -> set[str]:
    """Collect literal tool ids registered with tool/hub_tool/local/write/Tool calls."""
    tree = ast.parse(path.read_text())
    found: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not node.args:
            continue
        func = node.func
        name = (
            func.id if isinstance(func, ast.Name)
            else func.attr if isinstance(func, ast.Attribute)
            else None
        )
        first = node.args[0]
        if name in {"tool", "hub_tool", "local", "write", "Tool"} and isinstance(
            first, ast.Constant
        ) and isinstance(first.value, str) and re.fullmatch(
            r"[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)?", first.value
        ):
            found.add(first.value)
    return found


def _known_tool_ids() -> set[str]:
    tools_dir = Path(__file__).resolve().parents[1] / "biflok" / "tools"
    return _tool_ids_from(tools_dir / "health.py") | _tool_ids_from(tools_dir / "weather.py")


class MarkerPort(unittest.TestCase):
    def test_every_routine_marker_is_in_its_target(self):
        self.assertEqual(len(MARKERS), 101)
        for target, marker in MARKERS:
            with self.subTest(target=target, marker=marker):
                self.assertIn(marker, getattr(health_prompt, target))

    def test_each_routine_has_real_content_and_no_placeholder(self):
        for name in ROUTINE_NAMES:
            body = getattr(health_prompt, name)
            with self.subTest(name=name):
                self.assertGreater(len(body.strip()), 1500)
                self.assertNotIn("TODO(", body)
                self.assertNotIn("TODO(HB-11b)", body)
                self.assertLessEqual(len(body), 24_000)


class BiflokToolIds(unittest.TestCase):
    def test_referenced_health_tool_ids_exist_in_tools_health(self):
        known = _known_tool_ids()
        self.assertIn("health.day_log", known)
        self.assertIn("health.workout_plan_set", known)
        for name in ROUTINE_NAMES:
            body = getattr(health_prompt, name)
            referenced = set(TOOL_ID_PATTERN.findall(body))
            for tool_id in sorted(referenced):
                with self.subTest(name=name, tool_id=tool_id):
                    self.assertIn(tool_id, known)

    def test_expected_tool_ids_are_referenced_and_known(self):
        known = _known_tool_ids()
        for name, expected in EXPECTED_TOOL_IDS.items():
            body = getattr(health_prompt, name)
            for tool_id in expected:
                with self.subTest(name=name, tool_id=tool_id):
                    self.assertIn(tool_id, body)
                    if "." in tool_id or tool_id in BARE_TOOL_IDS:
                        self.assertIn(tool_id, known)


class ForbiddenAndRetired(unittest.TestCase):
    def test_no_n8n_tool_names_anywhere(self):
        patterns = {
            name: re.compile(r"(?<![\w.])" + re.escape(name) + r"(?!\w)")
            for name in N8N_TOOL_NAMES
        }
        for target in ROUTINE_NAMES:
            body = getattr(health_prompt, target)
            for name, pattern in patterns.items():
                with self.subTest(target=target, name=name):
                    self.assertIsNone(pattern.search(body))

    def test_retired_mechanics_and_workflow_references_are_gone(self):
        for target in ROUTINE_NAMES:
            body = getattr(health_prompt, target)
            for phrase in RETIRED_MECHANICS:
                with self.subTest(target=target, phrase=phrase):
                    self.assertNotIn(phrase, body)

    def test_partner_weight_exceptions_and_n8n_names_are_gone(self):
        for target in ROUTINE_NAMES:
            body = getattr(health_prompt, target)
            for phrase in PRIVACY_FORBIDDEN:
                with self.subTest(target=target, phrase=phrase):
                    self.assertNotIn(phrase, body)


class SafetyRules(unittest.TestCase):
    def _assembled(self, target: str) -> str:
        parts = [health_prompt.HEALTH_CORE_PROMPT]
        parts.extend(getattr(health_prompt, name) for name in RUN_RULES[target])
        parts.append(getattr(health_prompt, target))
        return "\n\n".join(parts)

    def test_core_safety_and_crisis_line_reach_every_routine(self):
        crisis = health_prompt.HEALTH_CRISIS_LINE
        self.assertEqual(crisis, "Livslinien: 70 201 201 (Denmark, 24/7)")
        for target in ROUTINE_NAMES:
            prompt = self._assembled(target)
            with self.subTest(target=target):
                self.assertIn(crisis, prompt)
                for phrase in (
                    "call 112", "coach, not a clinician", "eating disorder",
                    "time-restricted eating", "clinician_advice",
                    "never recommend a supplement", "1500 kcal/day", "1300 kcal/day",
                ):
                    self.assertIn(phrase, prompt)

    def test_bp_escalation_reaches_morning_evening_insights_and_cycle(self):
        for target in (
            "HEALTH_ROUTINE_MORNING", "HEALTH_ROUTINE_EVENING", "HEALTH_ROUTINE_INSIGHTS",
        ):
            prompt = self._assembled(target)
            for constant in (
                "HEALTH_BP_ESCALATION_180_DOCTOR", "HEALTH_BP_ESCALATION_SYMPTOMS_112",
                "HEALTH_BP_ESCALATION_AVERAGE_160", "HEALTH_BP_ESCALATION_LOW_90_60",
            ):
                with self.subTest(target=target, constant=constant):
                    self.assertIn(getattr(health_prompt, constant), prompt)
        morning = health_prompt.HEALTH_ROUTINE_MORNING
        evening = health_prompt.HEALTH_ROUTINE_EVENING
        for body in (morning, evening):
            self.assertIn("SLEEP AND RECOVERY and BLOOD PRESSURE rules", body)
        cycle = health_prompt.HEALTH_ROUTINE_CYCLE
        for phrase in (
            "180 systolic or 110 diastolic", "contact a doctor today", "call 112",
            "160/100", "Safety outranks cycle coaching",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, cycle)

    def test_partner_privacy_is_explicit_where_routines_use_partner_data(self):
        for target, phrase in (
            ("HEALTH_ROUTINE_MORNING", "NEVER state the other person's weight"),
            ("HEALTH_ROUTINE_EVENING", "NEVER state the other person's weight"),
            ("HEALTH_ROUTINE_INSIGHTS", "Never mention the other person's weight"),
            ("HEALTH_ROUTINE_DINNER", "Never mention or compare either person's weight"),
            ("HEALTH_ROUTINE_REMINDERS", "Never mention another person's weight or private facts"),
        ):
            with self.subTest(target=target):
                self.assertIn(phrase, getattr(health_prompt, target))
        self.assertIn(
            "Privacy is absolute", health_prompt.HEALTH_ROUTINE_MORNING
        )
        self.assertIn(
            "Privacy is absolute", health_prompt.HEALTH_ROUTINE_EVENING
        )

    def test_weight_rate_signs_are_normalised_in_morning_and_evening(self):
        for target in ("HEALTH_ROUTINE_MORNING", "HEALTH_ROUTINE_EVENING"):
            body = getattr(health_prompt, target)
            with self.subTest(target=target):
                self.assertIn(
                    "`target_rate_kg_wk` is positive for losing weight; "
                    "`delta_7d` and `delta_28d` are negative for losing.",
                    body,
                )
                self.assertIn(
                    "Normalise the signs before comparing the weekly rate with the target",
                    body,
                )
                self.assertIn("never inverted", body)

    def test_dinner_allergies_and_cycle_limits_are_pinned(self):
        dinner = health_prompt.HEALTH_ROUTINE_DINNER
        for phrase in (
            "Allergies and recorded health facts are binding",
            "This is a proposal to the humans, never a decision",
            "do not call `health.dinner_set`",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, dinner)
        cycle = health_prompt.HEALTH_ROUTINE_CYCLE
        for phrase in (
            "Never diagnose", "eating-disorder", "time-restricted eating",
            "Do not mention fasting protocols", "no hormone-driven diet prescription",
            "under 90/60",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, cycle)

    def test_insights_health_tab_keeps_home_bands_and_doctor_escalation(self):
        insights = health_prompt.HEALTH_ROUTINE_INSIGHTS
        for phrase in (
            "under 135/85 normal, 135-159 over 85-99 raised, 160/100 and above high",
            "180 systolic or 110 diastolic", "contact a doctor today",
            "160/100", "book a doctor's appointment", "call 112",
            "NEVER use the word hypertension", "never say anything at all about medication",
            "SpO2 readings", "experimental device data",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, insights)


class LengthAndRegistration(unittest.TestCase):
    def test_all_six_are_within_the_24k_bound_and_all_exported(self):
        expected_all = [
            "HEALTH_CORE_PROMPT", "HEALTH_RULES_LOGGING", "HEALTH_RULES_PLANNING",
            "HEALTH_RULES_TRAINING", "HEALTH_RULES_WELLNESS", "HEALTH_RULES_CYCLE",
            "HEALTH_RULES_ONBOARDING", "HEALTH_BP_ESCALATION_180_DOCTOR",
            "HEALTH_BP_ESCALATION_SYMPTOMS_112", "HEALTH_BP_ESCALATION_AVERAGE_160",
            "HEALTH_BP_ESCALATION_LOW_90_60", "HEALTH_CRISIS_LINE", "HEALTH_NOTE_TAKER",
            "HEALTH_PHOTO", "HEALTH_PRINCIPLE_DRAFT", "HEALTH_ROUTINE_MORNING",
            "HEALTH_ROUTINE_EVENING", "HEALTH_ROUTINE_DINNER", "HEALTH_ROUTINE_INSIGHTS",
            "HEALTH_ROUTINE_REMINDERS", "HEALTH_ROUTINE_CYCLE", "HEALTH_ROUTINE_TRACK_GUARD",
            "HEALTH_ROUTINE_WEEKLY", "HEALTH_ROUTINE_LIFEHUB_INSIGHTS",
            "HEALTH_ROUTINE_JOURNAL_SUMMARY", "HEALTH_ROUTINE_ABOUT_REFLECTION",
            "HEALTH_ROUTINE_MEAL_WEEK", "HEALTH_ROUTINE_PEBBLE_TRAINER",
        ]
        self.assertEqual(list(health_prompt.__all__), expected_all)
        for name in ROUTINE_NAMES:
            with self.subTest(name=name):
                body = getattr(health_prompt, name)
                self.assertTrue(body.strip())
                self.assertLessEqual(len(body), 24_000)

    def test_hb11c_placeholders_are_filled(self):
        for name in HB11C_PLACEHOLDERS:
            with self.subTest(name=name):
                body = getattr(health_prompt, name)
                self.assertTrue(body.strip())
                self.assertNotIn("TODO(HB-11c)", body)
                self.assertFalse(body.lstrip().startswith("TODO("))
                self.assertGreater(len(body), 1500)
                self.assertLessEqual(len(body), 24_000)

    def test_hb10_registry_resolves_the_routine_values(self):
        self.assertNotIn("health.core", hive_prompts.keys())
        for key, attribute in ROUTINES.items():
            value = getattr(health_prompt, attribute)
            with self.subTest(key=key):
                spec = hive_prompts.SPECS[key]
                self.assertEqual(spec.module, "biflok.health.prompt")
                self.assertEqual(spec.attribute, attribute)
                self.assertEqual(spec.max_length, 24_000)
                self.assertTrue(spec.description.strip())
                self.assertEqual(hive_prompts.default(key), value)
                self.assertEqual(hive_prompts.cached(key), value)
                self.assertEqual(asyncio.run(hive_prompts.get(key)), value)
                self.assertEqual(asyncio.run(hive_prompts.get(key, None)), value)


if __name__ == "__main__":  # pragma: no cover - convenience only
    unittest.main()
