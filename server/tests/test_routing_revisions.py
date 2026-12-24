"""Verify revision persistence and concurrency against disposable PostgreSQL."""

import asyncio
import os
import unittest

import httpx

from biflok.config import Backend, Settings
from disposable import console_admin


@unittest.skipUnless(os.getenv("POSTGRES_DB") == "biflok_tool_test", "requires the disposable test database")
class RoutingRevisionTests(unittest.IsolatedAsyncioTestCase):
    async def test_admin_can_save_preview_and_restore_revisions(self):
        from biflok.api import create_app
        from biflok.bridge import EntityState

        settings = Settings(
            api_key="fixture", primary=Backend(url="http://fixture.test/v1", model="fixture"), secure_cookie=False,
        )
        base = "/admin/api"
        utterance = {"text": "Find the archive folio"}
        login = await self.enterAsyncContext(console_admin())
        app = create_app(settings)
        async with app.router.lifespan_context(app), httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://fixture.test",
        ) as client:
            response = await client.post(f"{base}/routing/preview", json=utterance)
            self.assertEqual(response.status_code, 401)
            compare_url = f"{base}/routing/compare"
            original = app.state.router.catalog.config.model_dump()
            unchanged = {"base_revision": 0, "definition": original, "turn": utterance}
            self.assertEqual((await client.post(compare_url, json=unchanged)).status_code, 401)
            validate_url = f"{base}/routing/validate"
            self.assertEqual((await client.post(validate_url, json=original)).status_code, 401)
            self.assertEqual((await client.post(f"{base}/login", json=login)).status_code, 200)
            self.assertEqual((await client.post(validate_url, json=original)).json(), original)
            invalid = {**original, "experts": {}}
            self.assertEqual((await client.post(validate_url, json=invalid)).status_code, 422)
            self.assertEqual((await client.post(compare_url, json=unchanged)).json()["changed"], [])
            catalog = app.state.router.catalog
            catalog.speakers = {"living_room": "media_player.front", "office": "media_player.office"}
            catalog.people["fixture-admin"] = "resident"
            catalog.door_people = frozenset({"resident"})
            catalog.door_targets = {"unlock": "script.fixture_unlock"}
            door = await client.post(f"{base}/routing/preview", json={
                "text": "Unlock the front door", "user_id": "fixture-admin",
            })
            self.assertEqual(door.status_code, 200)
            self.assertEqual((door.json()["reason"], door.json()["candidate"]), ("identity_required", None))
            app.state.bridge.snapshots.update({
                "first": (object(), {"media_player.office": EntityState(state="playing")}),
                "second": (object(), {"media_player.front": EntityState(state="playing")}),
            })
            for suffix, target in (("", "media_player.front"), ("?bridge_id=first", "media_player.office"),
                                   ("?bridge_id=second", "media_player.front"), ("?bridge_id=missing", None)):
                response = await client.post(f"{base}/routing/preview{suffix}", json={"text": "Pause"})
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json()["candidate"]["target"], target)
            baseline = (await client.get(f"{base}/routing/revision?revision=0")).json()
            starting = (await client.get(f"{base}/routing/revision")).json()["id"]
            revised = baseline["definition"]
            revised["experts"]["archives"] = {"description": "Find archived material", "max_iterations": 4}
            revised["capabilities"]["archives"] = {"expert": "archives", "keyword_phrases": ["archive folio"]}
            comparison = await client.post(compare_url, json={
                "base_revision": 0, "definition": revised, "turn": utterance,
            })
            self.assertEqual(comparison.status_code, 200)
            compared = comparison.json()
            self.assertEqual(compared["baseline"]["routing_revision"], 0)
            self.assertIsNone(compared["draft"]["routing_revision"])
            self.assertEqual(compared["draft"]["expert"], "archives")
            self.assertIn("expert", compared["changed"])
            self.assertEqual((await client.get(f"{base}/routing/revision")).json()["id"], starting)
            request = {"base_revision": starting, "definition": revised}
            writes = await asyncio.gather(*(
                client.post(f"{base}/routing/revisions", json=request) for _ in range(2)
            ))
            self.assertCountEqual([response.status_code for response in writes], [201, 409])
            revision = next(response.json()["id"] for response in writes if response.status_code == 201)
            preview = (await client.post(f"{base}/routing/preview", json=utterance)).json()
            self.assertEqual((preview["routing_revision"], preview["expert"]), (revision, "archives"))
            catalog = (await client.get(f"{base}/routing/catalog")).json()
            self.assertEqual((catalog["revision"], catalog["capabilities"]["archives"]), (revision, "archives"))
            history = (await client.get(f"{base}/routing/revisions")).json()
            self.assertEqual(history[0]["id"], revision)

        restarted = create_app(settings)
        async with restarted.router.lifespan_context(restarted), httpx.AsyncClient(
            transport=httpx.ASGITransport(app=restarted), base_url="http://fixture.test",
        ) as client:
            self.assertEqual((await client.post(f"{base}/login", json=login)).status_code, 200)
            latest = (await client.get(f"{base}/routing/revision")).json()
            self.assertEqual(latest["id"], revision)
            self.assertIn("archives", latest["definition"]["experts"])
            baseline = (await client.get(f"{base}/routing/revision?revision=0")).json()
            self.assertNotIn("archives", baseline["definition"]["experts"])
            restored = await client.post(f"{base}/routing/revisions", json={
                "base_revision": revision, "definition": baseline["definition"],
            })
            self.assertEqual(restored.status_code, 201)
            preview = (await client.post(f"{base}/routing/preview", json=utterance)).json()
            self.assertEqual(preview["routing_revision"], restored.json()["id"])
            self.assertNotIn("archives", preview["capabilities"])
            historical = (await client.post(f"{base}/routing/preview?revision={revision}", json=utterance)).json()
            self.assertEqual(historical["expert"], "archives")
            self.assertEqual((await client.get(f"{base}/routing/revision?revision={2**63 - 1}")).status_code, 404)
