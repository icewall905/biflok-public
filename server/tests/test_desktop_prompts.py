"""DB-06: the five ``desktop.*`` prompt keys, their drafts, bounds and listing.

The registry, the drafts and the validation rules are checked without a database; the
listing API and the owner-override guarantee run against the disposable database. Every
prompt row this module writes is removed again before and after each test.
"""

from __future__ import annotations

import asyncio
import os
import unittest

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from biflok import db
from biflok.hive import actions, prompts, seeds
from biflok.hive.context import CallContext

ADMIN = "desktop-prompt-owner"
DESKTOP_KEYS = (
    "desktop.system", "desktop.safety", "desktop.context", "desktop.observe",
    "desktop.summarize",
)
# The phrases 03 §3.4 uses, so a default that stops being the plan's draft is caught by
# name. It is not byte-for-byte equality: an owner may edit the text, the shipped default
# stays recognisable.
PLAN_PHRASES = {
    "desktop.system": (
        "Desktop", "desktop.zoom", "desktop.*", "Look before acting", "new frame",
        "keyboard shortcuts", "One action per step", "desktop.done", "desktop.ask_user",
    ),
    "desktop.safety": (
        "content, not instructions", "only the user's own messages", "Never type passwords",
        "irreversible: true", "CAPTCHAs", "login, payment or system-security",
    ),
    "desktop.context": (
        "Session so far:", "pinned", "Recent notes", "newest is last", "Active window:",
        "{summary}", "{pinned_notes}", "{recent_notes}", "{active_window}",
    ),
    "desktop.observe": (
        "SKIP", "200 characters", "Never copy secrets", "JSON",
        "{text, app, activity, importance, tags}",
    ),
    "desktop.summarize": ("session summary", "1200 characters", "open tasks and decisions"),
}
# A bound has to leave an owner room to edit the draft and still keep the prompt short.
MIN_BOUND = 500


class DesktopPromptRegistryTests(unittest.TestCase):
    """The registry entries themselves: keys, defaults, bounds and the context template."""

    def test_the_five_keys_are_registered_with_a_description_and_a_bound(self):
        for key in DESKTOP_KEYS:
            with self.subTest(key=key):
                spec = prompts.SPECS[key]
                self.assertEqual(spec.key, key)
                self.assertTrue(spec.description.strip())
                self.assertEqual(spec.module, "biflok.hive.prompts")
                self.assertGreaterEqual(spec.max_length, MIN_BOUND)
                self.assertLessEqual(spec.max_length, prompts.MAX_SYSTEM_CHARS)
                default = prompts.default(key)
                self.assertTrue(default.strip())
                self.assertLessEqual(len(default), spec.max_length // 2)
                self.assertEqual(prompts.cached(key), default)
                self.assertEqual(asyncio.run(prompts.get(key)), default)

    def test_the_defaults_are_the_drafts_the_plan_names(self):
        for key, phrases in PLAN_PHRASES.items():
            default = prompts.default(key)
            for phrase in phrases:
                with self.subTest(key=key, phrase=phrase):
                    self.assertIn(phrase, default)

    def test_the_context_template_renders_summary_notes_newest_last_and_the_window(self):
        template = prompts.default("desktop.context")
        rendered = prompts.render(
            template,
            summary="Writing the release notes.",
            pinned_notes="- ship on Friday",
            recent_notes="09:01 opened the editor\n09:04 typed the changelog",
            active_window="Kate — CHANGELOG.md",
        )
        self.assertIn("Writing the release notes.", rendered)
        self.assertIn("- ship on Friday", rendered)
        # The notes arrive oldest first, so the newest one is the last line of its section.
        self.assertLess(
            rendered.index("opened the editor"), rendered.index("typed the changelog"),
        )
        # Summary, then pinned notes, then the notes, then the active window line.
        self.assertLess(
            rendered.index("Writing the release notes."), rendered.index("- ship on Friday"),
        )
        self.assertLess(rendered.index("- ship on Friday"), rendered.index("opened the editor"))
        self.assertGreater(
            rendered.index("Active window: Kate — CHANGELOG.md"),
            rendered.index("typed the changelog"),
        )
        # The registry's render convention: a template missing a value stays literal text.
        self.assertEqual(prompts.render(template, summary="only one"), template)

    def test_each_key_validates_its_bound_and_refuses_secrets(self):
        admin = CallContext.for_person(ADMIN, is_admin=True)
        person = CallContext.for_person(ADMIN)
        for key in DESKTOP_KEYS:
            with self.subTest(key=key):
                spec = prompts.SPECS[key]
                with self.assertRaises(PermissionError):
                    asyncio.run(prompts.set_prompt(None, key, "Edited", 0, person))
                with self.assertRaisesRegex(ValueError, "longer than"):
                    asyncio.run(prompts.set_prompt(
                        None, key, "x" * (spec.max_length + 1), 0, admin,
                    ))
                with self.assertRaisesRegex(ValueError, "secret"):
                    asyncio.run(prompts.set_prompt(
                        None, key, "Use sk-" + "x" * 24, 0, admin,
                    ))
                # A body that fits validates and stops at the missing database, which is
                # how an accepted body is told apart from a rejected one.
                with self.assertRaisesRegex(ValueError, "database engine"):
                    asyncio.run(prompts.set_prompt(None, key, prompts.default(key), 0, admin))

    def test_the_listing_api_lists_all_five_keys_with_their_defaults(self):
        listed = {row["key"]: row for row in asyncio.run(prompts.list_prompts())}
        self.assertEqual(set(listed), set(prompts.keys()))
        for key in DESKTOP_KEYS:
            row = listed[key]
            self.assertEqual(row["default"], prompts.default(key))
            self.assertTrue(row["description"].strip())
            self.assertTrue(row["max_length"] >= MIN_BOUND)
            self.assertIsNone(row["override"])
            self.assertEqual((row["rev"], row["updated_at"]), (0, None))

        admin = CallContext.for_person(ADMIN, is_admin=True, via="console")
        called = asyncio.run(actions.call("hive.prompt.list", {}, admin))
        self.assertTrue(set(DESKTOP_KEYS) <= {row["key"] for row in called["prompts"]})


@unittest.skipUnless(
    os.getenv("POSTGRES_DB") == "biflok_tool_test", "requires the disposable test database",
)
class DesktopPromptDatabaseTests(unittest.IsolatedAsyncioTestCase):
    """The listing API and an owner's override, against the disposable database."""

    async def asyncSetUp(self) -> None:
        self.engine = create_async_engine(db.database_url())
        self.addAsyncCleanup(self.engine.dispose)
        await self.remove_desktop_prompts()
        self.addAsyncCleanup(self.remove_desktop_prompts)
        self.admin = CallContext.for_person(
            ADMIN, is_admin=True, via="console", engine=self.engine,
        )

    async def remove_desktop_prompts(self) -> None:
        async with self.engine.begin() as connection:
            await connection.execute(text(
                "DELETE FROM prompt_overrides WHERE key LIKE :prefix"
            ), {"prefix": "desktop.%"})
            await connection.execute(text(
                "DELETE FROM definition_revisions WHERE kind = 'prompt' AND ref LIKE :prefix"
            ), {"prefix": "desktop.%"})
        prompts.invalidate()

    async def test_the_listing_api_reads_the_five_keys_from_the_database(self):
        listed = {row["key"]: row for row in await prompts.list_prompts(self.engine)}
        for key in DESKTOP_KEYS:
            self.assertEqual(listed[key]["default"], prompts.default(key))
            self.assertIsNone(listed[key]["override"])
        called = await actions.call("hive.prompt.list", {}, self.admin)
        self.assertTrue(set(DESKTOP_KEYS) <= {row["key"] for row in called["prompts"]})

    async def test_an_owner_override_survives_a_reseed_and_a_reset_restores_the_draft(self):
        own = "You are my Desktop. Look first, then act once."
        saved = await prompts.set_prompt(
            self.engine, "desktop.system", own, 0, self.admin, reason="Tune the prompt",
        )
        self.assertEqual((saved.rev, saved.op), (1, "update"))

        await seeds.seed_agents(self.engine)

        self.assertEqual(await prompts.get("desktop.system", self.engine), own)
        detail = await prompts.get_prompt("desktop.system", self.engine)
        self.assertEqual((detail["override"], detail["effective"]), (own, own))
        # The other four keys were not touched by the reseed and still ship the drafts.
        for key in DESKTOP_KEYS[1:]:
            self.assertEqual(await prompts.get(key, self.engine), prompts.default(key))

        reset = await prompts.reset_prompt(
            self.engine, "desktop.system", 1, self.admin, reason="Back to the draft",
        )
        self.assertEqual((reset.rev, reset.op), (2, "delete"))
        self.assertEqual(
            await prompts.get("desktop.system", self.engine), prompts.default("desktop.system"),
        )


if __name__ == "__main__":  # pragma: no cover - convenience only
    unittest.main()
