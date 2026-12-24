"""Tool source definitions and the registry they produce."""

from datetime import datetime, timezone
import os
from types import SimpleNamespace
import unittest
from uuid import uuid4
import httpx

from biflok import pipeline
from biflok.bridge import BridgeCache
from biflok.config import Backend, Settings
from biflok.conversation import Turn
from biflok.routing.catalog import Catalog
from biflok.routing.engine import Router
from biflok.tools.registry import Registry, Tool, ToolArguments, ToolOutput
from biflok.tools.sources import (
    MAX_SPEC_BYTES, OpenApiDefinition, SqlDefinition, ToolSource, parse_definition, tools_from_sources,
)
from disposable import console_admin

SPEC = {
    "openapi": "3.0.3",
    "info": {"title": "Fixture API", "version": "1.0.0"},
    "paths": {
        "/items/{item_id}": {
            "get": {
                "operationId": "items.read",
                "parameters": [
                    {"name": "item_id", "in": "path", "required": True,
                     "schema": {"type": "string", "pattern": "^[a-z0-9-]{1,32}$"}},
                ],
                "responses": {"200": {"description": "One item"}},
            },
        },
        "/items/{item_id}/labels": {
            "post": {
                "operationId": "items.label",
                "parameters": [
                    {"name": "item_id", "in": "path", "required": True, "schema": {"type": "string"}},
                ],
                "requestBody": {
                    "required": True,
                    "content": {"application/json": {"schema": {
                        "type": "object", "required": ["label"],
                        "properties": {"label": {"type": "string", "maxLength": 40}},
                    }}},
                },
                "responses": {"201": {"description": "Labelled"}},
            },
        },
    },
}


def source(name: str, definition, *, enabled: bool = True) -> ToolSource:
    now = datetime.now(timezone.utc)
    return ToolSource(id=1, name=name, enabled=enabled, definition=definition, created_at=now, updated_at=now)


def openapi(**overrides) -> OpenApiDefinition:
    values = {"kind": "openapi", "spec": SPEC, "base_url": "https://fixture.invalid/api",
              "target_fields": {"items.label": "item_id"}}
    values.update(overrides)
    return OpenApiDefinition(**values)


class SourceToolTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.client = httpx.AsyncClient(transport=httpx.MockTransport(
            lambda request: httpx.Response(200, json={}),
        ))
        self.addAsyncCleanup(self.client.aclose)

    async def test_an_enabled_source_builds_its_tools(self):
        tools, errors = await tools_from_sources([source("fixture", openapi())], engine=None, client=self.client)
        self.assertEqual(errors, [])
        self.assertEqual({tool.id for tool in tools}, {"items.read", "items.label"})
        self.assertEqual(next(tool for tool in tools if tool.id == "items.label").access, "write")

    async def test_a_disabled_source_is_skipped(self):
        tools, errors = await tools_from_sources(
            [source("fixture", openapi(), enabled=False)], engine=None, client=self.client,
        )
        self.assertEqual((tools, errors), ([], []))

    async def test_a_broken_source_is_reported_without_stopping_the_rest(self):
        broken = openapi(base_url="ftp://fixture.invalid/api")
        tools, errors = await tools_from_sources(
            [source("broken", broken), source("fixture", openapi())], engine=None, client=self.client,
        )
        self.assertEqual([entry["source"] for entry in errors], ["broken"])
        self.assertIn("http", errors[0]["error"])
        self.assertEqual({tool.id for tool in tools}, {"items.read", "items.label"})

    async def test_a_duplicate_tool_id_is_reported_not_raised(self):
        tools, errors = await tools_from_sources(
            [source("first", openapi()), source("second", openapi())], engine=None, client=self.client,
        )
        self.assertEqual(len(tools), 2)
        self.assertEqual([entry["source"] for entry in errors], ["second"])

    async def test_a_sql_source_builds_without_a_database(self):
        definition = SqlDefinition(
            kind="sql", tool_id="fixture.count", description="Count fixture rows",
            function="fixture_count", parameters=[{"name": "since"}],
        )
        tools, errors = await tools_from_sources([source("sql_fixture", definition)], engine=None, client=self.client)
        self.assertEqual(errors, [])
        self.assertEqual([tool.id for tool in tools], ["fixture.count"])
        self.assertEqual(tools[0].access, "read")

    async def test_a_write_sql_source_needs_a_target(self):
        definition = SqlDefinition(
            kind="sql", tool_id="fixture.write", description="Write fixture rows",
            function="fixture_write", access="write",
        )
        tools, errors = await tools_from_sources([source("sql_fixture", definition)], engine=None, client=self.client)
        self.assertEqual(tools, [])
        self.assertEqual([entry["source"] for entry in errors], ["sql_fixture"])


class DefinitionTests(unittest.TestCase):
    def test_both_kinds_parse_and_are_discriminated(self):
        parsed = parse_definition({"kind": "openapi", "spec": SPEC, "base_url": "https://fixture.invalid"})
        self.assertIsInstance(parsed, OpenApiDefinition)
        parsed = parse_definition({
            "kind": "sql", "tool_id": "fixture.count", "description": "Count", "function": "fixture_count",
        })
        self.assertIsInstance(parsed, SqlDefinition)

    def test_an_unknown_kind_is_refused(self):
        with self.assertRaises(ValueError):
            parse_definition({"kind": "unknown", "url": "https://fixture.invalid"})

    def test_an_oversized_document_is_refused(self):
        huge = {"openapi": "3.0.3", "paths": {"x": {"padding": "y" * MAX_SPEC_BYTES}}}
        with self.assertRaises(ValueError):
            parse_definition({"kind": "openapi", "spec": huge, "base_url": "https://fixture.invalid"})

    def test_unknown_fields_are_refused(self):
        with self.assertRaises(ValueError):
            parse_definition({
                "kind": "sql", "tool_id": "fixture.count", "description": "Count",
                "function": "fixture_count", "password": "secret",
            })


class RegistryMergeTests(unittest.TestCase):
    def state(self) -> SimpleNamespace:
        return SimpleNamespace(
            router=Router(Catalog()), db=None, bridge=BridgeCache(),
            settings=Settings(api_key="fixture", primary=Backend(url="http://model.test/v1", model="fixture")),
            configured_tools=[],
        )

    @staticmethod
    def configured(tool_id: str) -> Tool:
        class Empty(ToolArguments):
            pass

        async def handler(_: Empty) -> ToolOutput:
            return ToolOutput({})

        return Tool(tool_id, "Fixture tool", Empty, handler, "read")

    def test_configured_tools_join_the_turn_registry(self):
        state = self.state()
        state.configured_tools = [self.configured("fixture.read")]
        registry = pipeline.turn_registry(state, Turn(text="hello"))
        self.assertIn("fixture.read", registry.tools)
        self.assertIn("calculator.evaluate", registry.tools)

    def test_a_configured_tool_cannot_shadow_a_builtin(self):
        state = self.state()
        state.configured_tools = [self.configured("calculator.evaluate")]
        registry = pipeline.turn_registry(state, Turn(text="hello"))
        self.assertEqual(sum(1 for tool in registry.tools if tool == "calculator.evaluate"), 1)


@unittest.skipUnless(os.getenv("POSTGRES_DB") == "biflok_tool_test", "requires the disposable test database")
class ToolSourceAdminTests(unittest.IsolatedAsyncioTestCase):
    async def test_source_registration_tracks_enabled_state_and_rejects_stale_changes(self):
        from biflok.api import create_app

        app = create_app(Settings(
            api_key="fixture", primary=Backend(url="http://fixture.test/v1", model="fixture"), secure_cookie=False,
        ))
        base = "/admin/api/tool-sources"
        name = "fixture_" + uuid4().hex
        path = f"{base}/{name}"
        definition = openapi(operations=["items.read"], prefix=name[:16]).model_dump(mode="json")
        tool_id = f"{name[:16]}.items.read"
        async with console_admin() as login, app.router.lifespan_context(app), httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://fixture.test",
        ) as client:
            self.assertEqual((await client.get(base)).status_code, 401)
            self.assertEqual((await client.post("/admin/api/login", json=login)).status_code, 200)
            try:
                options = {"create_only": "true", "enabled": "false"}
                saved = await client.put(path, params=options, json=definition)
                self.assertEqual(saved.status_code, 200, saved.text)
                self.assertFalse(saved.json()["enabled"])
                self.assertNotIn(tool_id, (await client.get(base)).json()["tools"])
                self.assertEqual((await client.put(path, params=options, json=definition)).status_code, 409)

                version = {"expected_updated_at": saved.json()["updated_at"]}
                enabled = await client.put(path, params=version, json=definition)
                self.assertEqual(enabled.status_code, 200, enabled.text)
                self.assertIn(tool_id, (await client.get(base)).json()["tools"])
                self.assertEqual((await client.put(path, params=version, json=definition)).status_code, 409)
                self.assertEqual((await client.delete(path, params=version)).status_code, 409)

                latest = {"expected_updated_at": enabled.json()["updated_at"]}
                self.assertEqual((await client.delete(path, params=latest)).status_code, 200)
                self.assertEqual((await client.put(path, params=latest, json=definition)).status_code, 409)
                self.assertNotIn(tool_id, (await client.get(base)).json()["tools"])
            finally:
                await client.delete(path)
