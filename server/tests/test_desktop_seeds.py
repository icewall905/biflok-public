"""DB-06: the ``desktop`` tool pack and the Desktop built-in agent.

The seed constants are checked without a database; the seeding, the reseed and the
owner-edit guarantee run against the disposable database. Every row this module writes is
removed again, so the rest of the suite finds the database as it was.
"""

from __future__ import annotations

import os
import unittest

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from biflok import db
from biflok.hive import prompts, schema as hive_schema, seeds
from biflok.hive.actions import VIRTUAL_WRITE_TOOLS
from biflok.hive.context import CallContext
from biflok.hive.runner import grant_covers
from biflok.hive.schema import BeeDef

DESKTOP_PACK = "desktop"
DESKTOP_AGENT = "desktop"
OWNER = "desktop-seed-owner"
# ``web_search`` and ``web.fetch`` are the research pack's own grants; the rest is the read
# half of the memory pack (``memory.*``, ``lists.*``, ``conversation.*`` also grant writes),
# copied as the exact tool ids the household registries already use.
EXPECTED_GRANTS = [
    "desktop.*", "web_search", "web.fetch", "memory.recall", "conversation.search",
    "lists.show",
]
READ_TOOL_IDS = ("web_search", "web.fetch", "memory.recall", "conversation.search", "lists.show")
DESKTOP_TOOL_IDS = ("desktop.click", "desktop.type", "desktop.done", "desktop.ask_user")
# Grant families the pack must never carry (03 §3.2): Home Assistant, camera, the hive's
# own writes, the board and notification channels.
FORBIDDEN_FAMILIES = ("ha.", "camera.", "hive.", "board.", "notify.")
# Concrete ids those families name, plus the two Home Assistant write tools, so a pattern is
# checked against what it would actually reach.
FORBIDDEN_TOOL_IDS = (
    "light_control", "ha.script", "ha.state", "hive.write", "board.read", "board.post",
    "board.reply", "notify.decide", "notify.send",
)


def covered(grants: list[str], tool_id: str) -> bool:
    """Whether any grant pattern reaches ``tool_id``, through the runner's own matching."""
    return any(grant_covers(grant, tool_id) for grant in grants)


class DesktopPackSeedTests(unittest.TestCase):
    """The seeded pack: the desktop tools plus read tools that already exist, nothing else."""

    def setUp(self) -> None:
        self.pack = next(item for item in seeds.TOOL_PACK_SEEDS if item["id"] == DESKTOP_PACK)

    def test_the_pack_grants_the_desktop_tools_and_the_existing_read_tools(self):
        self.assertEqual(list(self.pack["grants"]), EXPECTED_GRANTS)
        for tool_id in DESKTOP_TOOL_IDS + READ_TOOL_IDS:
            self.assertTrue(covered(EXPECTED_GRANTS, tool_id), tool_id)
        self.assertTrue(str(self.pack["name"]).strip())
        self.assertTrue(str(self.pack["description"]).strip())

    def test_the_pack_names_no_home_assistant_hive_board_or_notification_grant(self):
        for grant in self.pack["grants"]:
            for family in FORBIDDEN_FAMILIES:
                self.assertFalse(
                    grant == f"{family}*" or grant.startswith(family),
                    f"{grant!r} reaches {family}*",
                )
        for tool_id in FORBIDDEN_TOOL_IDS:
            self.assertFalse(covered(self.pack["grants"], tool_id), tool_id)

    def test_no_household_write_tool_in_the_catalogue_is_granted(self):
        # The catalogue's own write list (buttons, lists, reminders, mail, board, MCP…):
        # a screen-reading bee may not reach any of them.
        for tool_id in sorted(VIRTUAL_WRITE_TOOLS):
            self.assertFalse(covered(self.pack["grants"], tool_id), tool_id)

    def test_the_desktop_family_is_a_reserved_grant_so_a_bee_edit_accepts_it(self):
        # No household registry ever binds a ``desktop.*`` tool (DB-08 keeps them out), so
        # the pattern is reserved the way ``probe.*`` is: schema validation accepts it and
        # the bee it names still resolves.
        self.assertTrue(hive_schema.is_reserved_future_grant("desktop.*"))
        saved = BeeDef.model_validate(
            {
                "id": "desktop-grants", "name": "Desktop Grants", "role": "custom",
                "description": "Synthetic desktop grant bee.", "tool_grants": ["desktop.*"],
            },
            context=hive_schema.HiveContext(known_tools=set()),
        )
        self.assertEqual(saved.tool_grants, ["desktop.*"])


class DesktopAgentSeedTests(unittest.TestCase):
    """The built-in agent the seed inserts, as 03 §3.2 describes it."""

    def setUp(self) -> None:
        self.agent = next(item for item in seeds.AGENT_SEEDS if item["id"] == DESKTOP_AGENT)
        self.body = {
            "id": self.agent["id"],
            "name": self.agent["name"],
            "role": self.agent["role"],
            "kind": "builtin",
            "mascot": self.agent["mascot"],
            "accent": self.agent["accent"],
            "description": self.agent["description"],
            "skills": list(self.agent["skills"]),
            "prompt": self.agent["prompt"],
            "model_role": self.agent["model_role"],
            "tool_grants": [],
            "budget": dict(self.agent["budget"]),
            "tool_pack": self.agent["pack"],
            "tagline": self.agent["tagline"],
            "seeded_from": self.agent["id"],
            "owner_person": None,
            "enabled": True,
            "rev": 1,
        }

    def test_the_agent_is_the_desktop_bee_the_plan_describes(self):
        self.assertEqual(self.agent["name"], "Desktop")
        self.assertEqual(self.agent["role"], "worker")
        self.assertEqual(self.agent["mascot"], "worker")
        self.assertEqual(self.agent["pack"], DESKTOP_PACK)
        self.assertEqual(self.agent["tagline"], "Looks at your screen and lends a hand")
        self.assertEqual(self.agent["model_role"], "vision")

    def test_the_budget_is_thirty_two_calls_five_minutes_and_8192_output_tokens(self):
        self.assertEqual(self.agent["budget"], {
            "max_seconds": 300, "max_output_tokens": 8192, "max_tool_calls": 32,
        })
        self.assertEqual(seeds.DESKTOP_AGENT_BUDGET, self.agent["budget"])

    def test_the_seed_body_passes_the_bee_schema(self):
        saved = BeeDef.model_validate(self.body)
        self.assertEqual(saved.budget.model_dump(), self.agent["budget"])
        self.assertEqual(saved.model_role, "vision")
        self.assertEqual(saved.tool_pack, DESKTOP_PACK)
        self.assertEqual(saved.tool_grants, [])


@unittest.skipUnless(
    os.getenv("POSTGRES_DB") == "biflok_tool_test", "requires the disposable test database",
)
class DesktopSeedDatabaseTests(unittest.IsolatedAsyncioTestCase):
    """Seeding through ``seed_agents`` against the disposable database."""

    async def asyncSetUp(self) -> None:
        self.engine = create_async_engine(db.database_url())
        self.addAsyncCleanup(self.engine.dispose)
        await self.remove_desktop_rows()
        self.addAsyncCleanup(self.remove_desktop_rows)
        self.admin = CallContext.for_person(OWNER, is_admin=True, engine=self.engine)

    async def remove_desktop_rows(self) -> None:
        """Leave the database as this module found it: no desktop pack, bee or prompt."""
        async with self.engine.begin() as connection:
            await connection.execute(text(
                "DELETE FROM automations WHERE bee_id = :bee OR slug = :slug"
            ), {"bee": DESKTOP_AGENT, "slug": f"board-turn-{DESKTOP_AGENT}"})
            await connection.execute(
                text("DELETE FROM bees WHERE id = :id"), {"id": DESKTOP_AGENT},
            )
            await connection.execute(
                text("DELETE FROM tool_packs WHERE id = :id"), {"id": DESKTOP_PACK},
            )
            await connection.execute(text("""
                DELETE FROM definition_revisions
                WHERE (kind IN ('bee', 'pack') AND ref IN (:bee, :pack))
                   OR (kind = 'prompt' AND ref LIKE :prefix)
            """), {"bee": DESKTOP_AGENT, "pack": DESKTOP_PACK, "prefix": f"{DESKTOP_PACK}.%"})
            await connection.execute(text(
                "DELETE FROM prompt_overrides WHERE key LIKE :prefix"
            ), {"prefix": f"{DESKTOP_PACK}.%"})
        prompts.invalidate()

    async def pack(self) -> dict | None:
        async with self.engine.connect() as connection:
            row = (await connection.execute(text(
                "SELECT id, name, description, grants, seeded_from, rev "
                "FROM tool_packs WHERE id = :id"
            ), {"id": DESKTOP_PACK})).mappings().first()
        return dict(row) if row is not None else None

    async def agent(self) -> dict | None:
        async with self.engine.connect() as connection:
            row = (await connection.execute(text(
                f"SELECT {seeds.BEE_SEED_COLUMNS} FROM bees WHERE id = :id"
            ), {"id": DESKTOP_AGENT})).mappings().first()
        return dict(row) if row is not None else None

    async def snapshot(self) -> dict:
        """The rows this ticket owns, in a comparable shape (no timestamps).

        Deliberately scoped to the desktop pack, the desktop bee and their revisions: the
        suite shares one disposable database with whatever else runs on this machine, so
        counts of unrelated rows are not this test's business.
        """
        async with self.engine.connect() as connection:
            pack = (await connection.execute(text(
                "SELECT id, name, description, grants, seeded_from, rev "
                "FROM tool_packs WHERE id = :id"
            ), {"id": DESKTOP_PACK})).mappings().first()
            bee = (await connection.execute(text(
                f"SELECT {seeds.BEE_SEED_COLUMNS} FROM bees WHERE id = :id"
            ), {"id": DESKTOP_AGENT})).mappings().first()
            revisions = (await connection.execute(text("""
                SELECT kind, ref, rev, op, author_kind, author_ref, via, body
                FROM definition_revisions
                WHERE kind IN ('bee', 'pack') AND ref = :ref ORDER BY kind, rev
            """), {"ref": DESKTOP_AGENT})).mappings().all()
            overrides = (await connection.execute(text(
                "SELECT key, body, rev FROM prompt_overrides WHERE key LIKE :prefix ORDER BY key"
            ), {"prefix": f"{DESKTOP_PACK}.%"})).mappings().all()
        return {
            "pack": dict(pack) if pack is not None else None,
            "bee": dict(bee) if bee is not None else None,
            "revisions": [dict(row) for row in revisions],
            "prompt_overrides": [dict(row) for row in overrides],
        }

    async def test_seeding_inserts_the_pack_and_the_agent_with_a_seed_revision(self):
        await seeds.seed_agents(self.engine)

        pack = await self.pack()
        self.assertIsNotNone(pack)
        self.assertEqual(list(pack["grants"]), EXPECTED_GRANTS)
        self.assertEqual((pack["seeded_from"], pack["rev"]), (DESKTOP_PACK, 1))

        agent = await self.agent()
        self.assertIsNotNone(agent)
        self.assertEqual(agent["name"], "Desktop")
        self.assertEqual((agent["role"], agent["mascot"]), ("worker", "worker"))
        self.assertEqual((agent["kind"], agent["tool_pack"]), ("builtin", DESKTOP_PACK))
        self.assertEqual(agent["tagline"], "Looks at your screen and lends a hand")
        self.assertEqual(agent["model_role"], "vision")
        self.assertEqual(agent["budget"], {
            "max_seconds": 300, "max_output_tokens": 8192, "max_tool_calls": 32,
        })
        self.assertEqual(list(agent["tool_grants"]), [])
        self.assertEqual((agent["seeded_from"], agent["rev"]), (DESKTOP_AGENT, 1))
        self.assertTrue(agent["enabled"])
        self.assertIsNone(agent["owner_person"])

        async with self.engine.connect() as connection:
            revisions = (await connection.execute(text("""
                SELECT kind, ref, rev, op, author_kind, author_ref, via, reason
                FROM definition_revisions WHERE ref IN (:bee, :pack) ORDER BY kind
            """), {"bee": DESKTOP_AGENT, "pack": DESKTOP_PACK})).mappings().all()
        self.assertEqual([row["kind"] for row in revisions], ["bee", "pack"])
        for row in revisions:
            self.assertEqual((row["rev"], row["op"]), (1, "seed"))
            self.assertEqual(
                (row["author_kind"], row["author_ref"], row["via"]),
                ("system", seeds.AGENTS_AUTHOR_REF, "migration"),
            )
            self.assertTrue(row["reason"].strip())

    async def test_the_seeded_pack_reaches_none_of_the_forbidden_grants(self):
        await seeds.seed_agents(self.engine)
        pack = await self.pack()
        grants = list(pack["grants"])
        self.assertEqual(grants, EXPECTED_GRANTS)
        for grant in grants:
            for family in FORBIDDEN_FAMILIES:
                self.assertFalse(
                    grant == f"{family}*" or grant.startswith(family),
                    f"{grant!r} reaches {family}*",
                )
        for tool_id in FORBIDDEN_TOOL_IDS + tuple(sorted(VIRTUAL_WRITE_TOOLS)):
            self.assertFalse(covered(grants, tool_id), tool_id)

    async def test_seeding_twice_changes_nothing(self):
        await seeds.seed_agents(self.engine)
        before = await self.snapshot()
        self.assertEqual(await seeds.seed_agents(self.engine), 0)
        self.assertEqual(await self.snapshot(), before)
        # The third pass stands for a restart: still nothing to write.
        self.assertEqual(await seeds.seed_agents(self.engine), 0)
        self.assertEqual(await self.snapshot(), before)
        self.assertEqual((await self.pack())["rev"], 1)
        self.assertEqual((await self.agent())["rev"], 1)

    async def test_an_owner_edit_to_the_pack_the_agent_and_a_prompt_survives_a_reseed(self):
        await seeds.seed_agents(self.engine)
        own_prompt = "You are my Desktop. Look first, then act once."
        saved = await prompts.set_prompt(
            self.engine, "desktop.system", own_prompt, 0, self.admin,
            reason="Tune the desktop prompt",
        )
        self.assertEqual((saved.rev, saved.op), (1, "update"))
        async with self.engine.begin() as connection:
            await connection.execute(text("""
                UPDATE bees SET name = :name, tagline = :tagline, prompt = :prompt,
                    model_role = 'primary', budget = CAST(:budget AS jsonb), rev = 2,
                    updated_at = now()
                WHERE id = :id
            """), {
                "id": DESKTOP_AGENT, "name": "My Desktop", "tagline": "Mine",
                "prompt": "Mine only.",
                "budget": '{"max_seconds": 30, "max_output_tokens": 512, "max_tool_calls": 2}',
            })
            await connection.execute(text("""
                INSERT INTO definition_revisions
                    (kind, ref, rev, body, op, author_kind, author_ref, via, reason)
                VALUES ('bee', :ref, 2, '{}'::jsonb, 'update', 'person', :author, 'console',
                    'Tune the desktop bee')
            """), {"ref": DESKTOP_AGENT, "author": OWNER})
            await connection.execute(text("""
                UPDATE tool_packs SET name = :name, grants = :grants, rev = 2,
                    updated_at = now()
                WHERE id = :id
            """), {
                "id": DESKTOP_PACK, "name": "My Desktop pack",
                "grants": ["desktop.*", "web_search"],
            })
            await connection.execute(text("""
                INSERT INTO definition_revisions
                    (kind, ref, rev, body, op, author_kind, author_ref, via, reason)
                VALUES ('pack', :ref, 2, '{}'::jsonb, 'update', 'person', :author, 'console',
                    'Narrow the desktop pack')
            """), {"ref": DESKTOP_PACK, "author": OWNER})

        self.assertEqual(await seeds.seed_agents(self.engine), 0)

        agent = await self.agent()
        self.assertEqual(agent["name"], "My Desktop")
        self.assertEqual(agent["tagline"], "Mine")
        self.assertEqual(agent["prompt"], "Mine only.")
        self.assertEqual(agent["model_role"], "primary")
        self.assertEqual(agent["budget"]["max_tool_calls"], 2)
        self.assertEqual(agent["rev"], 2)
        pack = await self.pack()
        self.assertEqual(pack["name"], "My Desktop pack")
        self.assertEqual(list(pack["grants"]), ["desktop.*", "web_search"])
        self.assertEqual(pack["rev"], 2)
        self.assertEqual(await prompts.get("desktop.system", self.engine), own_prompt)
        detail = await prompts.get_prompt("desktop.system", self.engine)
        self.assertEqual((detail["override"], detail["rev"]), (own_prompt, 1))


if __name__ == "__main__":  # pragma: no cover - convenience only
    unittest.main()
