"""Exercise an MCP source through the SDK and the shared Biflok executor."""

from datetime import datetime, timezone
import os
from pathlib import Path
import sys
import unittest
from uuid import uuid4

import httpx

from biflok.tools.execution import Budget, Executor
from biflok.tools.ledger import MemoryLedger
from biflok.tools.policy import Actor, Approvals, Context
from biflok.tools.providers.mcp_client import McpServer, argument_model
from biflok.tools.registry import Registry
from biflok.tools.sources import ToolSource, tools_from_sources


class McpProviderTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.client = httpx.AsyncClient()
        self.addAsyncCleanup(self.client.aclose)
        self.server = McpServer(
            transport="stdio", command=sys.executable,
            args=[str(Path(__file__).with_name("fixtures") / "mcp_read_server.py")],
            read_tools=["fixture_lookup", "fixture_write", "absent"], timeout=8,
        )

    async def load(self, selected):
        now = datetime.now(timezone.utc)
        source = ToolSource(
            id=1, name="fixture", enabled=True, created_at=now, updated_at=now,
            definition={"kind": "mcp", "server": "fixture", "tools": selected},
        )
        return await tools_from_sources(
            [source], engine=None, client=self.client, mcp_servers={"fixture": self.server},
        )

    async def test_stdio_read_through_registry_and_executor(self):
        tools, errors = await self.load(["fixture_lookup"])
        self.assertEqual(errors, [])
        registry = Registry(tools)
        name = "mcp.fixture.fixture_lookup"
        self.assertEqual(registry.describe()[0]["parameters"]["properties"]["item"]["type"], "integer")
        executor = Executor(registry, MemoryLedger(), Approvals(b"fixture"), deadline=8)
        adult = Context(uuid4(), Actor("fixture", "adult"))
        guest = Context(uuid4(), Actor(None))
        denied = await executor.invoke(name, {"item": 7}, guest, Budget())
        self.assertEqual(denied.reason, "role_forbidden")
        invalid = await executor.invoke(name, {"item": "7"}, adult, Budget())
        self.assertEqual(invalid.reason, "invalid_arguments")
        allowed = await executor.invoke(name, {"item": 7}, adult, Budget())
        self.assertEqual((allowed.status, allowed.data), ("read", {"structured": {"item": 7}}))

    @unittest.skipUnless(os.getenv("BIFLOK_MCP_TEST_HOST"), "requires isolated MCP HTTP fixtures")
    async def test_http_transports(self):
        for transport, hostname, path in (
            ("streamable-http", os.environ["BIFLOK_MCP_TEST_HOST"], "mcp"),
            ("sse", os.environ["BIFLOK_MCP_TEST_SSE_HOST"], "sse"),
        ):
            with self.subTest(transport=transport):
                self.server = McpServer(
                    transport=transport, url=f"http://{hostname}:8000/{path}",
                    read_tools=["fixture_lookup"],
                )
                tools, errors = await self.load(["fixture_lookup"])
                self.assertEqual(errors, [])
                tool = tools[0]
                result = await tool.handler(tool.arguments.model_validate({"item": 9}))
                self.assertEqual(result.data, {"structured": {"item": 9}})

    async def test_discovery_only_registers_approved_advertised_read_tools(self):
        for selected, message in (
            (["unapproved"], "deployment has not approved"),
            (["absent"], "did not advertise"),
            (["fixture_lookup", "fixture_write"], "readOnlyHint"),
        ):
            with self.subTest(selected=selected):
                tools, errors = await self.load(selected)
                self.assertEqual(tools, [])
                self.assertEqual(errors[0]["source"], "fixture")
                self.assertIn(message, errors[0]["error"])

    def test_local_schema_references_are_preserved(self):
        schema = {
            "type": "object",
            "properties": {"item": {"$ref": "#/$defs/Item"}},
            "$defs": {"Item": {"type": "string", "minLength": 1}},
        }
        model = argument_model(schema)
        self.assertEqual(model.model_json_schema(), schema)
        self.assertEqual(model.model_validate({"item": "fixture"}).model_dump(), {"item": "fixture"})
