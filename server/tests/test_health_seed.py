"""HB-10: the Health bee Hale, its tool pack, prompt keys and idempotent seeding.

The seed constants and prompt registry are checked without a database; the seeding
inserts the bee row and pack against the disposable test database and proves a second
seed changes neither rows nor counts. Every row this module writes is removed again.
"""

from __future__ import annotations

import asyncio
import os
import unittest
from typing import get_args

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from biflok import db, standing_task_settings
from biflok.health import prompt as health_prompt
from biflok.hive import prompts, schema as hive_schema, seeds
from biflok.hive.runner import effective_limits, grant_covers

HEALTH_ID = "health"
HEALTH_PACK = "health"
EXPECTED_GRANTS = [
    "health.*", "pantry.*", "web_search", "web.fetch", "notify.decide",
    "weather", "calendar.agenda", "calendar.search", "recipes.scale",
    "mcp.tilbud.*",
]
HEALTH_PROMPT_KEYS = {
    "health.rules.logging": "HEALTH_RULES_LOGGING",
    "health.rules.planning": "HEALTH_RULES_PLANNING",
    "health.rules.training": "HEALTH_RULES_TRAINING",
    "health.rules.wellness": "HEALTH_RULES_WELLNESS",
    "health.rules.cycle": "HEALTH_RULES_CYCLE",
    "health.rules.onboarding": "HEALTH_RULES_ONBOARDING",
    "health.note_taker": "HEALTH_NOTE_TAKER",
    "health.photo": "HEALTH_PHOTO",
    "health.routine.morning": "HEALTH_ROUTINE_MORNING",
    "health.routine.evening": "HEALTH_ROUTINE_EVENING",
    "health.routine.dinner": "HEALTH_ROUTINE_DINNER",
    "health.routine.insights": "HEALTH_ROUTINE_INSIGHTS",
    "health.routine.reminders": "HEALTH_ROUTINE_REMINDERS",
    "health.routine.cycle": "HEALTH_ROUTINE_CYCLE",
    "health.routine.track_guard": "HEALTH_ROUTINE_TRACK_GUARD",
    "health.routine.weekly": "HEALTH_ROUTINE_WEEKLY",
    "health.routine.lifehub_insights": "HEALTH_ROUTINE_LIFEHUB_INSIGHTS",
    "health.routine.journal_summary": "HEALTH_ROUTINE_JOURNAL_SUMMARY",
    "health.routine.about_reflection": "HEALTH_ROUTINE_ABOUT_REFLECTION",
    "health.routine.meal_week": "HEALTH_ROUTINE_MEAL_WEEK",
    "health.routine.pebble_trainer": "HEALTH_ROUTINE_PEBBLE_TRAINER",
    "health.principle_draft": "HEALTH_PRINCIPLE_DRAFT",
}


def covered(grants: list[str], tool_id: str) -> bool:
    return any(grant_covers(grant, tool_id) for grant in grants)


class HealthPackSeedTests(unittest.TestCase):
    """The seeded pack grants the exact health families and no house or hive write."""

    def setUp(self) -> None:
        self.pack = next(item for item in seeds.TOOL_PACK_SEEDS if item["id"] == HEALTH_PACK)

    def test_the_pack_grants_the_exact_expected_tools(self):
        self.assertEqual(list(self.pack["grants"]), EXPECTED_GRANTS)
        for tool_id in ("health.food_log", "pantry.recipe_to_shopping", "web_search",
                        "web.fetch", "notify.decide", "weather", "calendar.agenda",
                        "calendar.search", "recipes.scale"):
            self.assertTrue(covered(EXPECTED_GRANTS, tool_id), tool_id)
        self.assertTrue(str(self.pack["name"]).strip())
        self.assertTrue(str(self.pack["description"]).strip())

    def test_the_pack_grants_no_home_assistant_or_hive_write_tool(self):
        for grant in self.pack["grants"]:
            self.assertFalse(
                grant == "ha.*" or grant.startswith("ha.")
                or grant == "hive.*" or grant.startswith("hive."),
                grant,
            )
        for tool_id in ("ha.state", "ha.find", "ha.history", "camera.snapshot",
                        "hive.write", "hive.tools.catalog", "calendar.create",
                        "calendar.update", "calendar.delete", "reminders.create",
                        "board.post", "notify.send"):
            self.assertFalse(covered(self.pack["grants"], tool_id), tool_id)


class HealthAgentSeedTests(unittest.TestCase):
    """The health bee row and budget the plan describes."""

    def setUp(self) -> None:
        self.entry = next(item for item in seeds.AGENT_SEEDS if item["id"] == HEALTH_ID)

    def test_the_bee_row_matches_the_plan(self):
        entry = self.entry
        self.assertEqual(entry["name"], "Hale")
        self.assertEqual((entry["role"], entry["mascot"]), ("keeper", "keeper"))
        self.assertIn(entry["accent"], get_args(hive_schema.Accent))
        self.assertEqual(entry["accent"], "teal")
        self.assertIn(entry["role"], get_args(hive_schema.BeeRole))
        self.assertIn(entry["mascot"], get_args(hive_schema.BeeMascot))
        self.assertEqual(entry["pack"], HEALTH_PACK)
        self.assertIs(entry["board"], False)
        self.assertEqual(entry["tagline"],
                         "Keeps you on track with food, training, sleep and health.")
        self.assertEqual(entry["description"], (
            "Your health partner. Logs food and training, reads your watch and scale, plans "
            "meals with you, and coaches by the principles you choose."
        ))
        self.assertEqual(entry["skills"],
                         ["Food & nutrition", "Training & recovery", "Staying on track"])
        self.assertEqual(entry["model_role"], "primary")
        self.assertEqual(entry["prompt"], health_prompt.HEALTH_CORE_PROMPT)
        self.assertLessEqual(len(entry["prompt"]), hive_schema.MAX_PROMPT_CHARS)

    def test_the_seed_row_passes_the_bee_schema(self):
        entry = self.entry
        body = {
            "id": entry["id"], "name": entry["name"], "role": entry["role"],
            "kind": "builtin", "mascot": entry["mascot"], "accent": entry["accent"],
            "description": entry["description"], "skills": list(entry["skills"]),
            "prompt": entry["prompt"], "model_role": entry["model_role"],
            "tool_grants": [], "budget": dict(entry["budget"]), "tool_pack": entry["pack"],
            "seeded_from": entry["id"], "enabled": True, "rev": 1, "tagline": entry["tagline"],
        }
        saved = hive_schema.BeeDef.model_validate(body)
        self.assertEqual(saved.prompt, health_prompt.HEALTH_CORE_PROMPT)
        self.assertEqual(saved.tool_pack, HEALTH_PACK)
        self.assertEqual(saved.budget.model_dump(), seeds.HEALTH_BUDGET)
        self.assertIs(saved.kind, "builtin")

    def test_the_budget_fits_the_standing_task_caps_without_being_clamped(self):
        budget = self.entry["budget"]
        self.assertEqual(budget, seeds.HEALTH_BUDGET)
        self.assertEqual(budget, {
            "max_seconds": 180, "max_output_tokens": 4096, "max_tool_calls": 20,
        })
        self.assertEqual(hive_schema.Budget.model_validate(budget).model_dump(), budget)
        limits = effective_limits(standing_task_settings.StandingTaskLimits(), budget, None)
        self.assertEqual(limits.model_dump(), budget)
        self.assertEqual(limits.max_seconds, 180)
        self.assertLessEqual(limits.max_seconds, hive_schema.MAX_SECONDS)
        self.assertLessEqual(limits.max_output_tokens, hive_schema.MAX_OUTPUT_TOKENS)
        self.assertLessEqual(limits.max_tool_calls, hive_schema.MAX_TOOL_CALLS)

    def test_every_health_prompt_key_resolves_with_a_24k_bound_and_no_core_key(self):
        self.assertNotIn("health.core", prompts.keys())
        health_keys = {key for key in prompts.keys() if key.startswith("health.")}
        self.assertEqual(health_keys, set(HEALTH_PROMPT_KEYS))
        for key, attribute in HEALTH_PROMPT_KEYS.items():
            spec = prompts.SPECS[key]
            self.assertEqual(spec.module, "biflok.health.prompt")
            self.assertEqual(spec.attribute, attribute)
            self.assertEqual(spec.max_length, 24_000)
            self.assertEqual(spec.max_length, prompts.HEALTH_PROMPT_CHARS)
            default = prompts.default(key)
            self.assertEqual(default, getattr(health_prompt, attribute))
            self.assertEqual(prompts.cached(key), default)
            self.assertEqual(asyncio.run(prompts.get(key)), default)
            self.assertEqual(asyncio.run(prompts.get(key, None)), default)
            self.assertTrue(default.strip())
            self.assertLessEqual(len(default), 24_000)


@unittest.skipUnless(
    os.getenv("POSTGRES_DB") == "biflok_tool_test", "requires the disposable test database",
)
class HealthSeedDatabaseTests(unittest.IsolatedAsyncioTestCase):
    """Seeding through ``seed_agents`` against the disposable database."""

    async def asyncSetUp(self) -> None:
        self.engine = create_async_engine(db.database_url())
        self.addAsyncCleanup(self.engine.dispose)
        await self.remove_health_rows()
        self.addAsyncCleanup(self.remove_health_rows)

    async def remove_health_rows(self) -> None:
        async with self.engine.begin() as connection:
            await connection.execute(text(
                "DELETE FROM automations WHERE bee_id = :bee OR slug = :slug"
            ), {"bee": HEALTH_ID, "slug": f"board-turn-{HEALTH_ID}"})
            await connection.execute(text(
                "DELETE FROM definition_revisions WHERE "
                "(kind IN ('bee', 'pack') AND ref IN (:bee, :pack)) "
                "OR (kind = 'prompt' AND ref LIKE :prefix)"
            ), {"bee": HEALTH_ID, "pack": HEALTH_PACK, "prefix": "health.%"})
            await connection.execute(text(
                "DELETE FROM bees WHERE id = :id"), {"id": HEALTH_ID})
            await connection.execute(text(
                "DELETE FROM tool_packs WHERE id = :id"), {"id": HEALTH_PACK})
            await connection.execute(text(
                "DELETE FROM prompt_overrides WHERE key LIKE :prefix"), {"prefix": "health.%"})
        prompts.invalidate()

    async def bee(self) -> dict | None:
        async with self.engine.connect() as connection:
            row = (await connection.execute(text(
                f"SELECT {seeds.BEE_SEED_COLUMNS} FROM bees WHERE id = :id"
            ), {"id": HEALTH_ID})).mappings().first()
        return dict(row) if row is not None else None

    async def pack(self) -> dict | None:
        async with self.engine.connect() as connection:
            row = (await connection.execute(text(
                "SELECT id, name, description, grants, seeded_from, rev "
                "FROM tool_packs WHERE id = :id"
            ), {"id": HEALTH_PACK})).mappings().first()
        return dict(row) if row is not None else None

    async def snapshot(self) -> dict:
        async with self.engine.connect() as connection:
            bee = (await connection.execute(text(
                f"SELECT {seeds.BEE_SEED_COLUMNS} FROM bees WHERE id = :id"
            ), {"id": HEALTH_ID})).mappings().first()
            pack = (await connection.execute(text(
                "SELECT id, name, description, grants, seeded_from, rev "
                "FROM tool_packs WHERE id = :id"
            ), {"id": HEALTH_PACK})).mappings().first()
            revisions = (await connection.execute(text("""
                SELECT kind, ref, rev, op, author_kind, author_ref, via, body
                FROM definition_revisions
                WHERE (kind IN ('bee', 'pack') AND ref IN (:bee, :pack))
                   OR (kind = 'prompt' AND ref LIKE :prefix)
                ORDER BY kind, ref, rev
            """), {"bee": HEALTH_ID, "pack": HEALTH_PACK, "prefix": "health.%"})).mappings().all()
            overrides = (await connection.execute(text(
                "SELECT key, body, rev FROM prompt_overrides WHERE key LIKE :prefix ORDER BY key"
            ), {"prefix": "health.%"})).mappings().all()
            counts = [
                await connection.scalar(text(f"SELECT count(*) FROM {table}"))
                for table in ("bees", "tool_packs", "automations", "definition_revisions",
                              "prompt_overrides")
            ]
        return {
            "bee": dict(bee) if bee is not None else None,
            "pack": dict(pack) if pack is not None else None,
            "revisions": [dict(row) for row in revisions],
            "overrides": [dict(row) for row in overrides],
            "counts": counts,
        }

    async def test_seeding_inserts_the_bee_and_pack_and_is_idempotent(self):
        await seeds.seed_agents(self.engine)

        bee = await self.bee()
        self.assertIsNotNone(bee)
        self.assertEqual(bee["id"], HEALTH_ID)
        self.assertEqual((bee["name"], bee["role"], bee["mascot"]), ("Hale", "keeper", "keeper"))
        self.assertEqual((bee["kind"], bee["accent"]), ("builtin", "teal"))
        self.assertIn(bee["accent"], get_args(hive_schema.Accent))
        self.assertEqual(bee["description"], (
            "Your health partner. Logs food and training, reads your watch and scale, plans "
            "meals with you, and coaches by the principles you choose."
        ))
        self.assertEqual(bee["skills"],
                         ["Food & nutrition", "Training & recovery", "Staying on track"])
        self.assertEqual(bee["prompt"], health_prompt.HEALTH_CORE_PROMPT)
        self.assertEqual(bee["model_role"], "primary")
        self.assertEqual(bee["budget"], seeds.HEALTH_BUDGET)
        self.assertEqual(list(bee["tool_grants"]), [])
        self.assertEqual((bee["tool_pack"], bee["seeded_from"], bee["rev"]), (HEALTH_PACK, HEALTH_ID, 1))
        self.assertTrue(bee["enabled"])
        self.assertIsNone(bee["owner_person"])
        self.assertEqual(bee["tagline"],
                         "Keeps you on track with food, training, sleep and health.")

        pack = await self.pack()
        self.assertIsNotNone(pack)
        self.assertEqual(list(pack["grants"]), EXPECTED_GRANTS)
        self.assertEqual((pack["seeded_from"], pack["rev"]), (HEALTH_PACK, 1))
        self.assertTrue(pack["name"].strip() and pack["description"].strip())

        listed = {row["key"]: row for row in await prompts.list_prompts(self.engine)}
        self.assertNotIn("health.core", listed)
        for key, attribute in HEALTH_PROMPT_KEYS.items():
            row = listed[key]
            self.assertEqual(row["max_length"], 24_000)
            self.assertEqual(row["default"], getattr(health_prompt, attribute))
            self.assertIsNone(row["override"])
            self.assertEqual(await prompts.get(key, self.engine),
                             getattr(health_prompt, attribute))

        before = await self.snapshot()
        self.assertEqual(before["overrides"], [])
        self.assertEqual(await seeds.seed_agents(self.engine), 0)
        self.assertEqual(await self.snapshot(), before)
        self.assertEqual(await seeds.seed_agents(self.engine), 0)
        self.assertEqual(await self.snapshot(), before)


if __name__ == "__main__":  # pragma: no cover - convenience only
    unittest.main()
