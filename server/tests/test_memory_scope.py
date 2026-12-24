"""Namespaced imported scopes must work anywhere the Memory page uses them."""

import unittest
from unittest.mock import patch

import httpx

from biflok import auth
from biflok.api import create_app


class MemoryScopeTests(unittest.IsolatedAsyncioTestCase):
    async def test_namespaced_scope_reaches_memory_queries(self):
        app = create_app()
        app.state.db = None
        app.dependency_overrides[auth.require_admin] = lambda: {"username": "fixture", "role": "admin"}
        async with (
            httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://biflok.test") as client,
        ):
            with (
                patch("biflok.workbench.data.memory_page", return_value=[]) as browse,
                patch("biflok.admin.MemoryStore.events", return_value=[]) as events,
            ):
                scope = {"person": "person:fixture"}
                self.assertEqual((await client.get("/admin/api/workbench/memories", params=scope)).status_code, 200)
                self.assertEqual((await client.get("/admin/api/memory-events", params=scope)).status_code, 200)
                self.assertEqual(browse.call_args.args[1], "person:fixture")
                self.assertEqual(events.call_args.args[0], "person:fixture")
                invalid = {"person": "person::fixture"}
                self.assertEqual((await client.get("/admin/api/workbench/memories", params=invalid)).status_code, 422)
                self.assertEqual((await client.get("/admin/api/memory-events", params=invalid)).status_code, 422)
