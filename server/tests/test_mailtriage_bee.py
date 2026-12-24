"""The Postmaster bee (MT-17) seeded by ``seed_agents``.

``seed_agents`` inserts the ``postmaster`` bee once: a sentinel-role built-in with the
``teal`` accent, the primary model role, a small budget and **no tool grants and no tool
pack** — the mail-triage loop in ``biflok.mailtriage`` calls the model and acts on its
output. Seeding twice changes nothing, and an owner edit of its prompt survives a reseed.
These checks run against the disposable test database; they skip without it.
"""

from __future__ import annotations

import os
import unittest
from uuid import uuid4

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from biflok.db import database_url
from biflok.hive import actions, seeds
from biflok.hive.bees import effective_grants, seed_bees
from biflok.hive.context import CallContext
from biflok.hive.state import derive_state

POSTMASTER = "postmaster"
OWNER = "postmaster-owner"
OTHER_BEES = ("coordinator", "sentinel", "homelab", "worker", "desktop")


@unittest.skipUnless(
    os.getenv("POSTGRES_DB") == "biflok_tool_test", "requires the disposable test database",
)
class PostmasterSeedDatabaseTests(unittest.IsolatedAsyncioTestCase):
    """Seeding through ``seed_agents`` against the disposable database."""

    async def asyncSetUp(self) -> None:
        self.engine = create_async_engine(database_url())
        self.addAsyncCleanup(self.engine.dispose)
        self.owner_usernames: set[str] = set()
        await self.remove_rows()
        self.addAsyncCleanup(self.remove_rows)

    async def remove_rows(self) -> None:
        """Leave the database as this module found it, scoped to the rows it writes."""
        usernames = [OWNER, *getattr(self, "owner_usernames", ())]
        async with self.engine.begin() as connection:
            # Revisions first: the bee's own, and every automation the owner's admin seeding
            # created (the Postmaster's board turns and the household starters, seeded because
            # OWNER is an admin), matched by revision body slug or by the row's id as ref.
            await connection.execute(text("""
                DELETE FROM definition_revisions
                WHERE (kind = 'bee' AND ref = :bee)
                   OR (kind = 'automation' AND (
                       body->>'person_key' = :owner
                       OR body->>'slug' IN
                           (SELECT slug FROM automations WHERE bee_id = :bee)
                       OR ref IN (SELECT id::text FROM automations WHERE person_key = :owner)
                   ))
            """), {"bee": POSTMASTER, "owner": OWNER})
            await connection.execute(text(
                "DELETE FROM automations WHERE bee_id = :bee"), {"bee": POSTMASTER})
            await connection.execute(text(
                "DELETE FROM bees WHERE id = :id"), {"id": POSTMASTER})
            await connection.execute(text(
                "DELETE FROM person_identities WHERE person_key = :owner"), {"owner": OWNER})
            await connection.execute(text(
                "DELETE FROM local_users WHERE username = ANY(CAST(:usernames AS text[]))"
            ), {"usernames": usernames})
            await connection.execute(text(
                "DELETE FROM people WHERE key = :owner"), {"owner": OWNER})

    async def seed(self) -> int:
        await seed_bees(self.engine)
        return await seeds.seed_agents(self.engine)

    async def bee(self) -> dict | None:
        async with self.engine.connect() as connection:
            row = (await connection.execute(text(
                f"SELECT {seeds.BEE_SEED_COLUMNS} FROM bees WHERE id = :id"
            ), {"id": POSTMASTER})).mappings().first()
        return dict(row) if row is not None else None

    async def snapshot(self) -> tuple[dict | None, list[dict]]:
        """The bee and its revisions, in a comparable shape (no timestamps)."""
        async with self.engine.connect() as connection:
            bee = (await connection.execute(text(
                f"SELECT {seeds.BEE_SEED_COLUMNS} FROM bees WHERE id = :id"
            ), {"id": POSTMASTER})).mappings().first()
            revisions = (await connection.execute(text("""
                SELECT kind, ref, rev, op, author_kind, author_ref, via, body
                FROM definition_revisions WHERE kind = 'bee' AND ref = :ref ORDER BY rev
            """), {"ref": POSTMASTER})).mappings().all()
        return (
            dict(bee) if bee is not None else None,
            [dict(row) for row in revisions],
        )

    async def make_owner(self) -> CallContext:
        username = f"postmaster-{uuid4().hex[:8]}"
        self.owner_usernames.add(username)  # remove_rows deletes it with the rest
        async with self.engine.begin() as connection:
            await connection.execute(text("""
                INSERT INTO people (key, display_name, kind, enabled)
                VALUES (:key, 'Mail owner', 'adult', true)
                ON CONFLICT (key) DO NOTHING
            """), {"key": OWNER})
            await connection.execute(text("""
                INSERT INTO local_users (username, password_hash, role)
                VALUES (:username, 'fixture-hash', 'admin')
            """), {"username": username})
            await connection.execute(text("""
                INSERT INTO person_identities (person_key, kind, value, trust)
                VALUES (:key, 'console_user', :username, 'verified')
            """), {"key": OWNER, "username": username})
        return CallContext.for_person(OWNER, is_admin=True, via="console", engine=self.engine)

    async def test_the_seed_entry_is_a_sentinel_without_tools(self):
        entry = next(item for item in seeds.AGENT_SEEDS if item["id"] == POSTMASTER)
        self.assertEqual(entry["name"], "Postmaster")
        self.assertEqual(entry["role"], "sentinel")
        self.assertEqual(entry["accent"], "teal")
        self.assertEqual(entry["tagline"], "Reads new mail so you don't have to")
        self.assertEqual(entry["model_role"], "primary")
        self.assertIsNone(entry["pack"])
        self.assertFalse(entry["board"])  # no board turn automation
        self.assertNotIn("tool_grants", entry)
        self.assertLessEqual(entry["budget"]["max_tool_calls"], 8)
        self.assertNotIn(
            POSTMASTER, {item["bee_id"] for item in seeds.STARTER_AUTOMATIONS},
        )

    async def test_seeding_inserts_the_postmaster_bee_with_no_grants(self):
        await self.seed()
        bee = await self.bee()
        self.assertIsNotNone(bee)
        self.assertEqual(bee["name"], "Postmaster")
        self.assertEqual((bee["role"], bee["kind"]), ("sentinel", "builtin"))
        self.assertEqual((bee["mascot"], bee["accent"]), ("sentinel", "teal"))
        self.assertEqual(bee["tagline"], "Reads new mail so you don't have to")
        self.assertTrue(bee["description"].strip())
        self.assertTrue(bee["prompt"].strip())
        self.assertEqual(bee["model_role"], "primary")
        self.assertEqual(list(bee["tool_grants"]), [])
        self.assertIsNone(bee["tool_pack"])
        self.assertEqual(effective_grants(bee, None), [])
        self.assertEqual(bee["budget"], seeds.POSTMASTER_BUDGET)
        self.assertLessEqual(bee["budget"]["max_tool_calls"], 8)
        self.assertTrue(bee["enabled"])
        self.assertIsNone(bee["owner_person"])
        self.assertEqual((bee["seeded_from"], bee["rev"]), (POSTMASTER, 1))

        async with self.engine.connect() as connection:
            revision = (await connection.execute(text("""
                SELECT rev, op, author_kind, author_ref, via, reason
                FROM definition_revisions WHERE kind = 'bee' AND ref = :ref
            """), {"ref": POSTMASTER})).mappings().one()
            board_turns = await connection.scalar(text("""
                SELECT count(*) FROM automations WHERE slug = :slug
            """), {"slug": f"board-turn-{POSTMASTER}"})
        self.assertEqual(
            (revision["rev"], revision["op"]), (1, "seed"),
        )
        self.assertEqual(
            (revision["author_kind"], revision["author_ref"], revision["via"]),
            ("system", seeds.AGENTS_AUTHOR_REF, "migration"),
        )
        self.assertTrue(revision["reason"].strip())
        self.assertEqual(board_turns, 0)

    async def test_seeding_twice_changes_nothing(self):
        await self.seed()
        before = await self.snapshot()
        self.assertEqual(await seed_bees(self.engine), 0)
        self.assertEqual(await seeds.seed_agents(self.engine), 0)
        self.assertEqual(await self.snapshot(), before)

    async def test_owner_edit_survives_reseed(self):
        ctx = await self.make_owner()
        await self.seed()
        updated = await actions.call("hive.bee.update", {
            "id": POSTMASTER, "base_rev": 1,
            "patch": {"prompt": "My own mail triage prompt."},
            "reason": "Customise the postmaster prompt",
        }, ctx)
        self.assertEqual(updated["rev"], 2)

        self.assertEqual(await seed_bees(self.engine), 0)
        self.assertEqual(await seeds.seed_agents(self.engine), 0)
        bee = await self.bee()
        self.assertEqual(bee["prompt"], "My own mail triage prompt.")
        self.assertEqual(bee["rev"], 2)
        self.assertEqual(list(bee["tool_grants"]), [])
        self.assertIsNone(bee["tool_pack"])

    async def test_other_built_in_bees_keep_their_grants(self):
        async def grants(bee_id: str) -> list[str] | None:
            async with self.engine.connect() as connection:
                row = (await connection.execute(text("""
                    SELECT b.tool_grants, p.grants AS pack_grants
                    FROM bees b LEFT JOIN tool_packs p ON p.id = b.tool_pack
                    WHERE b.id = :id
                """), {"id": bee_id})).mappings().first()
            if row is None:
                return None
            pack = {"grants": list(row["pack_grants"])} if row["pack_grants"] else None
            return effective_grants({"tool_grants": list(row["tool_grants"] or [])}, pack)

        before = {bee_id: await grants(bee_id) for bee_id in OTHER_BEES}
        await self.seed()
        for bee_id in OTHER_BEES:
            after = await grants(bee_id)
            if before[bee_id] is None:
                self.assertTrue(after, bee_id)
            else:
                # Already there, perhaps edited by another test: seeding leaves it alone.
                self.assertEqual(after, before[bee_id], bee_id)

    async def test_idle_is_all_the_comb_shows_between_ticks(self):
        # The comb's live state (``hive.state``) is derived from runs and automations; the
        # mail-triage loop writes neither, so "working" during a tick and "idle" after is
        # not wired (MT-17 allows skipping it and noting it). A bee with nothing running or
        # waiting derives "idle".
        await self.seed()
        self.assertEqual(derive_state(), "idle")
