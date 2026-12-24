"""Synthetic coverage for the skills, OpenAPI and SQL function providers."""

from contextlib import asynccontextmanager
import copy
from dataclasses import replace
import json
import os
from pathlib import Path
import tempfile
import unittest
from uuid import uuid4

import httpx
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from biflok.db import database_url
from biflok.tools.execution import Budget, Executor
from biflok.tools.ledger import MemoryLedger
from biflok.tools.policy import Actor, Approvals, Context
from biflok.tools.providers import (
    OpenApiError,
    SkillCatalog,
    SkillError,
    SqlFunctionError,
    SqlParameter,
    build_sql_function_tool,
    build_tools,
    load_spec,
    parse_frontmatter,
)
from biflok.tools.registry import Registry, ToolOutput

SKILLS = Path(__file__).resolve().parent / "fixtures" / "skills"
SPEC = {
    "openapi": "3.0.3",
    "info": {"title": "Fixture API", "version": "1.0.0"},
    "paths": {
        "/items/{item_id}": {
            "get": {
                "operationId": "items.read",
                "summary": "Read one item",
                "parameters": [
                    {"name": "item_id", "in": "path", "required": True,
                     "schema": {"type": "string", "pattern": "^[a-z0-9-]{1,32}$"}},
                    {"name": "verbose", "in": "query", "schema": {"type": "boolean"}},
                    {"name": "tags", "in": "query",
                     "schema": {"type": "array", "items": {"type": "string"}, "maxItems": 3}},
                ],
                "responses": {"200": {"description": "One item"}},
            }
        },
        "/items/{item_id}/labels": {
            "post": {
                "operationId": "items.label",
                "summary": "Label one item",
                "parameters": [
                    {"name": "item_id", "in": "path", "required": True, "schema": {"type": "string"}},
                ],
                "requestBody": {
                    "required": True,
                    "content": {"application/json": {"schema": {
                        "type": "object",
                        "required": ["label"],
                        "properties": {
                            "label": {"type": "string", "maxLength": 40},
                            "priority": {"type": "integer", "minimum": 1, "maximum": 5},
                            "mode": {"type": "string", "enum": ["fast", "safe"]},
                            "note": {"type": "string", "nullable": True},
                        },
                    }}},
                },
                "responses": {"201": {"description": "Labelled"}},
            }
        },
    },
}
TARGETS = {"items.label": "item_id"}


def probe_spec(*parameters: dict) -> dict:
    return {
        "openapi": "3.0.3",
        "info": {"title": "Probe", "version": "1"},
        "paths": {"/probe": {"get": {"operationId": "probe.read", "parameters": list(parameters)}}},
    }


def body_spec(body: dict) -> dict:
    return {
        "openapi": "3.0.3",
        "info": {"title": "Probe", "version": "1"},
        "paths": {"/probe": {"post": {"operationId": "probe.write", "requestBody": body}}},
    }


class SkillTests(unittest.TestCase):
    def setUp(self):
        self.catalog = SkillCatalog.load(SKILLS / "valid")

    def test_loads_skills_with_triggers_tools_and_resources(self):
        self.assertEqual([skill.name for skill in self.catalog.skills], ["garden-log", "recipe-scale"])
        garden, recipe = self.catalog.skills
        self.assertEqual([trigger.pattern for trigger in garden.triggers],
                         [r"\b(planted|sowed|watered)\b", "garden bed"])
        self.assertEqual(garden.tools, ("notes.append", "notes.read"))
        self.assertEqual(garden.resources, ("references/checklist.md",))
        self.assertTrue(garden.instructions.startswith("Record what changed"))
        self.assertNotIn("nothing in this folder", garden.instructions)
        self.assertEqual((recipe.triggers, recipe.tools, recipe.resources), ((), ("notes.append",), ()))

    def test_match_ranks_by_trigger_hits_and_fragments_respect_the_limit(self):
        self.assertEqual([skill.name for skill in self.catalog.match("I watered the garden bed")], ["garden-log"])
        self.assertEqual(self.catalog.match("Scale this recipe for six"), [])
        self.assertEqual(self.catalog.fragments("Scale this recipe for six"), [])
        fragment = self.catalog.fragments("I planted beans")[0]
        self.assertTrue(fragment.startswith("Record what changed"))
        with tempfile.TemporaryDirectory() as root:
            for index in range(4):
                folder = Path(root) / f"skill-{index}"
                folder.mkdir()
                (folder / "SKILL.md").write_text(
                    f"---\nname: skill-{index}\ndescription: Fixture {index}\ntriggers: [garden]\n---\n\n"
                    f"Instruction {index}\n",
                    encoding="utf-8",
                )
            catalog = SkillCatalog.load(root)
            self.assertEqual(catalog.fragments("garden", limit=2), ["Instruction 0", "Instruction 1"])
            self.assertEqual(len(catalog.fragments("garden")), 3)

    def test_describe_is_an_admin_listing_without_instructions(self):
        listing = self.catalog.describe()
        self.assertEqual(sorted(listing[0]),
                         ["description", "instructions_length", "name", "resources", "tools", "triggers"])
        self.assertEqual(listing[0]["triggers"], [r"\b(planted|sowed|watered)\b", "garden bed"])
        self.assertEqual(listing[1]["triggers"], [])

    def test_frontmatter_parses_only_the_supported_forms(self):
        values, body = parse_frontmatter(
            '---\nname: sample\ndescription: One line\ntriggers: [a, "b, c"]\n'
            "tools:\n  - notes.append\n  - notes.read\n---\n\nDo the thing.\n"
        )
        self.assertEqual(values, {
            "name": "sample", "description": "One line",
            "triggers": ["a", "b, c"], "tools": ["notes.append", "notes.read"],
        })
        self.assertEqual(body, "Do the thing.")

    def test_frontmatter_rejects_the_rest_of_yaml(self):
        cases = {
            "---\ndescription: |\n  text\n---\nbody": "unsupported value form",
            "---\ndescription:\n  author: fixture\n---\nbody": "nested values are not supported",
            "---\ndescription: {a: b}\n---\nbody": "unsupported value form",
            "---\ndescription: [a, b\n---\nbody": "unterminated list",
            "---\ndescription: one\ndescription: two\n---\nbody": "duplicate key",
            '---\ndescription: "open\n---\nbody': "unterminated quote",
            "---\ndescription: one\n\nbody": "missing the closing",
            "description: one\n---\nbody": "missing the opening",
        }
        for text, message in cases.items():
            with self.subTest(text=text), self.assertRaises(SkillError) as raised:
                parse_frontmatter(text)
            self.assertIn(message, str(raised.exception))

    def test_a_malformed_fixture_is_refused_with_a_line(self):
        with self.assertRaises(SkillError) as raised:
            SkillCatalog.load(SKILLS / "malformed")
        self.assertIn("nested values are not supported", str(raised.exception))
        self.assertIn("SKILL.md: line 4", str(raised.exception))

    def test_skill_validation_covers_names_lengths_triggers_and_keys(self):
        cases = (
            ("name: Garden Log\ndescription: Fixture", "invalid name"),
            (f"name: sample\ndescription: {'x' * 1025}", "longer than 1024 characters"),
            ('name: sample\ndescription: Fixture\ntriggers: ["("]', "invalid trigger"),
            ("name: sample\ndescription: Fixture\nauthor: me", "unsupported key 'author'"),
            ("name: sample\ndescription: Fixture\ntriggers: plain", "'triggers' must be a list"),
        )
        for frontmatter, message in cases:
            with self.subTest(message=message), tempfile.TemporaryDirectory() as root:
                folder = Path(root) / "sample"
                folder.mkdir()
                (folder / "SKILL.md").write_text(f"---\n{frontmatter}\n---\n\nBody\n", encoding="utf-8")
                with self.assertRaises(SkillError) as raised:
                    SkillCatalog.load(root)
                self.assertIn(message, str(raised.exception))

    def test_an_empty_root_is_refused(self):
        with tempfile.TemporaryDirectory() as root, self.assertRaises(SkillError) as raised:
            SkillCatalog.load(root)
        self.assertIn("no skill folder", str(raised.exception))


class OpenApiTests(unittest.IsolatedAsyncioTestCase):
    async def build(self, responder, spec=None, **options):
        self.client = httpx.AsyncClient(transport=httpx.MockTransport(responder))
        self.addAsyncCleanup(self.client.aclose)
        tools = build_tools(
            spec or SPEC, client=self.client, base_url="https://fixture.invalid/api",
            target_fields=TARGETS, **options,
        )
        return {tool.id: tool for tool in tools}

    def offline(self, responder=lambda request: httpx.Response(200, json={})):
        client = httpx.AsyncClient(transport=httpx.MockTransport(responder))
        self.addAsyncCleanup(client.aclose)
        return client

    async def test_a_read_operation_binds_path_and_query_parameters(self):
        seen = {}

        def responder(request):
            seen["method"], seen["url"], seen["content"] = request.method, str(request.url), request.content
            return httpx.Response(200, json={"state": "ok"})

        tools = await self.build(responder)
        tool = tools["items.read"]
        self.assertEqual((tool.access, tool.target_field), ("read", None))
        self.assertEqual(tool.description, "Read one item")
        output = await tool.handler(tool.arguments.model_validate(
            {"item_id": "abc-1", "verbose": True, "tags": ["a", "b"]}))
        self.assertEqual((output.data, output.verified), ({"state": "ok"}, None))
        self.assertEqual(seen["method"], "GET")
        self.assertEqual(seen["url"], "https://fixture.invalid/api/items/abc-1?verbose=true&tags=a&tags=b")
        self.assertEqual(seen["content"], b"")
        plain = await tool.handler(tool.arguments.model_validate({"item_id": "abc-1"}))
        self.assertEqual(seen["url"], "https://fixture.invalid/api/items/abc-1")
        self.assertEqual(plain, ToolOutput({"state": "ok"}))

    async def test_generated_arguments_enforce_the_declared_schema(self):
        tools = await self.build(lambda request: httpx.Response(200, json={}))
        write, read = tools["items.label"], tools["items.read"]
        self.assertEqual(set(write.arguments.model_fields), {"item_id", "label", "priority", "mode", "note"})
        self.assertEqual(write.arguments.model_fields["label"].is_required(), True)
        self.assertEqual(write.arguments.model_fields["note"].is_required(), False)
        invalid = (
            {"item_id": "abc", "label": "x" * 41},
            {"item_id": "abc", "label": "ok", "priority": 6},
            {"item_id": "abc", "label": "ok", "priority": 0},
            {"item_id": "abc", "label": "ok", "mode": "turbo"},
            {"item_id": "abc"},
            {"item_id": "abc", "label": "ok", "extra": 1},
            {"item_id": "abc", "label": "ok", "priority": "2"},
            {"item_id": 7, "label": "ok"},
        )
        for values in invalid:
            with self.subTest(values=values), self.assertRaises(ValidationError):
                write.arguments.model_validate(values)
        self.assertIsNotNone(write.arguments.model_validate({"item_id": "abc", "label": "ok", "note": None}))
        for values in ({"item_id": "ABC"}, {"item_id": "abc", "tags": ["a", "b", "c", "d"]},
                       {"item_id": "abc", "verbose": "true"}):
            with self.subTest(values=values), self.assertRaises(ValidationError):
                read.arguments.model_validate(values)

    async def test_a_write_operation_sends_a_json_body_and_verifies_success(self):
        seen = {}

        def responder(request):
            seen["method"], seen["url"] = request.method, str(request.url)
            seen["body"] = json.loads(request.content)
            return httpx.Response(201, json={"id": "abc", "status": "labelled"})

        tools = await self.build(responder)
        tool = tools["items.label"]
        self.assertEqual((tool.access, tool.target_field), ("write", "item_id"))
        output = await tool.handler(tool.arguments.model_validate(
            {"item_id": "abc", "label": "urgent", "priority": 2, "mode": "safe"}))
        self.assertEqual(output.data, {"id": "abc", "status": "labelled"})
        self.assertIs(output.verified, True)
        self.assertEqual(seen["method"], "POST")
        self.assertEqual(seen["url"], "https://fixture.invalid/api/items/abc/labels")
        self.assertEqual(seen["body"], {"label": "urgent", "priority": 2, "mode": "safe"})

    async def test_a_failed_write_is_reported_as_unverified(self):
        tools = await self.build(lambda request: httpx.Response(503, text="unavailable"))
        tool = tools["items.label"]
        output = await tool.handler(tool.arguments.model_validate({"item_id": "abc", "label": "urgent"}))
        self.assertEqual(output, ToolOutput({"status": 503}, verified=False))

    async def test_writes_need_an_explicit_string_target_field(self):
        client = self.offline()
        cases = (
            (None, "needs an explicit target field"),
            ({"items.label": "missing"}, "not an argument"),
            ({"items.label": "priority"}, "must be a string"),
        )
        for target_fields, message in cases:
            with self.subTest(message=message), self.assertRaises(OpenApiError) as raised:
                build_tools(SPEC, client=client, base_url="https://fixture.invalid/api", target_fields=target_fields)
            self.assertIn(message, str(raised.exception))
        tools = build_tools(SPEC, client=client, base_url="https://fixture.invalid/api",
                            target_fields={"items.label": "label"})
        self.assertEqual({tool.id: tool.target_field for tool in tools}, {"items.read": None, "items.label": "label"})

    async def test_built_tools_register_and_dispatch_through_the_shared_contract(self):
        tools = await self.build(lambda request: httpx.Response(201, json={"status": "labelled"}))
        registry = Registry(list(tools.values()))
        listing = {item["id"]: item for item in registry.describe()}
        self.assertEqual((listing["items.read"]["access"], listing["items.label"]["access"]), ("read", "write"))
        self.assertIn("label", listing["items.label"]["parameters"]["properties"])
        executor = Executor(registry, MemoryLedger(), Approvals(b"provider-fixture"))
        context = Context(uuid4(), Actor("fixture-adult", "adult"), True, frozenset({"abc"}))
        values = {"item_id": "abc", "label": "urgent"}
        denied = await executor.invoke("items.label", values, replace(context, allow_writes=False), Budget())
        self.assertEqual((denied.status, denied.reason), ("denied", "writes_disabled"))
        outside = replace(context, allowed_targets=frozenset({"other"}))
        self.assertEqual((await executor.invoke("items.label", values, outside, Budget())).reason, "target_forbidden")
        applied = await executor.invoke("items.label", values, context, Budget())
        self.assertEqual((applied.status, applied.verified, applied.target), ("applied", True, "abc"))
        repeated = await executor.invoke("items.label", values, context, Budget())
        self.assertEqual((repeated.status, repeated.reason), ("duplicate", "applied"))

    async def test_the_response_body_is_capped(self):
        tools = await self.build(lambda request: httpx.Response(200, json={"padding": "x" * 2048}),
                                 max_response_bytes=1024)
        tool = tools["items.read"]
        with self.assertRaises(OpenApiError) as raised:
            await tool.handler(tool.arguments.model_validate({"item_id": "abc"}))
        self.assertIn("larger than 1024 bytes", str(raised.exception))

    async def test_base_urls_with_credentials_or_other_schemes_are_refused(self):
        client = self.offline()
        for base_url in ("ftp://fixture.invalid", "https://user:secret@fixture.invalid",
                         "https://fixture.invalid/api?key=secret", "fixture.invalid/api", ""):
            with self.subTest(base_url=base_url), self.assertRaises(OpenApiError):
                build_tools(SPEC, client=client, base_url=base_url, target_fields=TARGETS)

    async def test_taken_and_duplicate_operation_ids_are_refused(self):
        client = self.offline()
        with self.assertRaises(OpenApiError) as raised:
            build_tools(SPEC, client=client, base_url="https://fixture.invalid", target_fields=TARGETS,
                        taken={"items.read"})
        self.assertIn("already taken", str(raised.exception))
        duplicate = copy.deepcopy(SPEC)
        duplicate["paths"]["/items/{item_id}/copy"] = {"get": {"operationId": "items.read", "parameters": []}}
        with self.assertRaises(OpenApiError) as raised:
            build_tools(duplicate, client=client, base_url="https://fixture.invalid", target_fields=TARGETS)
        self.assertIn("already taken", str(raised.exception))
        with self.assertRaises(OpenApiError) as raised:
            build_tools(SPEC, client=client, base_url="https://fixture.invalid", target_fields=TARGETS,
                        operations=["items.absent"])
        self.assertIn("Unknown operation id", str(raised.exception))

    async def test_a_prefix_namespaces_the_selected_operations(self):
        client = self.offline()
        tools = build_tools(SPEC, client=client, base_url="https://fixture.invalid/", prefix="fixture",
                            target_fields={"items.label": "item_id"}, operations=["items.read"])
        self.assertEqual([(tool.id, tool.access) for tool in tools], [("fixture.items.read", "read")])

    async def test_unsupported_parameters_and_bodies_are_rejected_explicitly(self):
        client = self.offline()
        cases = (
            (probe_spec({"name": "Authorization", "in": "header", "schema": {"type": "string"}}), "not supported"),
            (probe_spec({"$ref": "#/components/parameters/Token"}), "inline parameters"),
            (probe_spec({"name": "value", "in": "query", "schema": {"type": "object"}}), "unsupported type"),
            (probe_spec({"name": "value", "in": "query",
                         "schema": {"type": "array", "items": {"type": "integer"}}}), "arrays of strings"),
            (probe_spec({"name": "value", "in": "query",
                         "schema": {"type": "string", "format": "uuid"}}), "unsupported keyword 'format'"),
            (probe_spec({"name": "value", "in": "query",
                         "schema": {"$ref": "#/components/schemas/Value"}}), "$ref schemas"),
            (probe_spec({"name": "value", "in": "query",
                         "schema": {"type": "string", "enum": [1, 2]}}), "enum values must be str"),
            (body_spec({"$ref": "#/components/requestBodies/Thing"}), "inline request body"),
            (body_spec({"content": {"application/x-www-form-urlencoded": {
                "schema": {"type": "object"}}}}), "must be application/json"),
            (body_spec({"content": {"application/json": {"schema": {"type": "string"}}}}), "object schema"),
        )
        for spec, message in cases:
            with self.subTest(message=message), self.assertRaises(OpenApiError) as raised:
                build_tools(spec, client=client, base_url="https://fixture.invalid")
            self.assertIn(message, str(raised.exception))

    async def test_the_document_must_be_openapi_three(self):
        for document in ({"openapi": "2.0", "paths": {"/probe": {}}},
                         {"openapi": "3.0.3", "paths": {}},
                         {"openapi": "3.0.3"}):
            with self.subTest(document=document), self.assertRaises(OpenApiError):
                load_spec(document)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "api.json"
            path.write_text(json.dumps(SPEC), encoding="utf-8")
            self.assertEqual(load_spec(path), SPEC)
            broken = Path(folder) / "broken.json"
            broken.write_text("{", encoding="utf-8")
            with self.assertRaises(OpenApiError):
                load_spec(broken)


class StubResult:
    def __init__(self, rows):
        self.rows = rows

    def mappings(self):
        return self

    def all(self):
        return self.rows


class StubConnection:
    def __init__(self, rows, exists):
        self.rows = rows
        self.exists = exists
        self.checks = 0
        self.calls = []

    async def scalar(self, statement, parameters=None):
        self.checks += 1
        return self.exists

    async def execute(self, statement, parameters=None):
        self.calls.append((str(statement), dict(parameters or {})))
        return StubResult(self.rows)


class StubEngine:
    def __init__(self, rows, *, exists=1):
        self.connection = StubConnection(rows, exists)

    @asynccontextmanager
    async def connect(self):
        yield self.connection


class SqlFunctionTests(unittest.IsolatedAsyncioTestCase):
    async def test_only_lower_case_identifiers_up_to_schema_function_are_accepted(self):
        for function in ("Bad.Name", "public.Items", "1public.items", "public.items;drop",
                         "a.b.c", "public.", "", "public.items\n", "public .items"):
            with self.subTest(function=function), self.assertRaises(SqlFunctionError):
                await build_sql_function_tool(tool_id="sql.diet", description="Diet fixture", function=function)

    async def test_arguments_are_bound_and_the_row_limit_is_applied(self):
        engine = StubEngine([{"step": 1}])
        tool = await build_sql_function_tool(
            tool_id="sql.diet", description="Record a meal", function="diet.log_meal", engine=engine, limit=25,
            parameters=[
                SqlParameter(name="person", type="string", max_length=40),
                SqlParameter(name="calories", type="integer", minimum=0, maximum=5000),
                SqlParameter(name="notes", required=False),
            ],
        )
        self.assertEqual(engine.connection.checks, 1)
        output = await tool.handler(tool.arguments.model_validate(
            {"person": "o'brien; dropped", "calories": 420}))
        self.assertEqual(output, ToolOutput({"rows": [{"step": 1}]}))
        statement, bindings = engine.connection.calls[0]
        self.assertEqual(
            statement,
            "SELECT * FROM diet.log_meal(:person, :calories, :notes) AS result LIMIT :row_limit",
        )
        self.assertEqual(bindings, {"person": "o'brien; dropped", "calories": 420, "notes": None, "row_limit": 25})
        self.assertNotIn("o'brien", statement)

    async def test_declared_types_and_limits_reach_the_argument_model(self):
        tool = await build_sql_function_tool(
            tool_id="sql.diet", description="Record a meal", function="diet.log_meal",
            parameters=[SqlParameter(name="person", type="string", max_length=4),
                        SqlParameter(name="calories", type="integer", minimum=1, maximum=5000),
                        SqlParameter(name="ratio", type="number", maximum=1.5),
                        SqlParameter(name="fresh", type="boolean")],
        )
        self.assertAlmostEqual(tool.arguments.model_validate(
            {"person": "ava", "calories": 3, "ratio": 1, "fresh": True}).ratio, 1.0)
        for values in ({"person": "ava", "calories": 0, "ratio": 1, "fresh": True},
                       {"person": "ava", "calories": 3, "ratio": 2, "fresh": True},
                       {"person": "annabel", "calories": 3, "ratio": 1, "fresh": True},
                       {"person": "ava", "calories": 3, "ratio": 1}):
            with self.subTest(values=values), self.assertRaises(ValidationError):
                tool.arguments.model_validate(values)

    async def test_a_write_function_needs_a_string_target_field(self):
        parameters = [SqlParameter(name="person", type="string"), SqlParameter(name="calories", type="integer")]
        cases = (
            ({"access": "read", "target_field": "person"}, "cannot declare a target field"),
            ({"access": "write"}, "needs an explicit target field"),
            ({"access": "write", "target_field": "missing"}, "not a declared argument"),
            ({"access": "write", "target_field": "calories"}, "must be a string argument"),
            ({"access": "admin"}, "Invalid access"),
        )
        for options, message in cases:
            with self.subTest(message=message), self.assertRaises(SqlFunctionError) as raised:
                await build_sql_function_tool(tool_id="sql.log", description="Log a meal",
                                              function="diet.log_meal", parameters=parameters, **options)
            self.assertIn(message, str(raised.exception))
        engine = StubEngine([])
        tool = await build_sql_function_tool(
            tool_id="sql.log", description="Log a meal", function="diet.log_meal", engine=engine,
            parameters=parameters, access="write", target_field="person",
        )
        output = await tool.handler(tool.arguments.model_validate({"person": "ava", "calories": 3}))
        self.assertEqual((tool.access, tool.target_field, output.verified), ("write", "person", True))

    async def test_a_missing_function_is_refused_before_the_tool_is_built(self):
        with self.assertRaises(SqlFunctionError) as raised:
            await build_sql_function_tool(tool_id="sql.absent", description="Absent",
                                          function="diet.absent", engine=StubEngine([], exists=0))
        self.assertIn("does not exist", str(raised.exception))
        tool = await build_sql_function_tool(tool_id="sql.offline", description="Offline", function="diet.offline")
        self.assertEqual((tool.access, tool.target_field), ("read", None))
        with self.assertRaises(SqlFunctionError):
            await tool.handler(tool.arguments.model_validate({}))

    async def test_duplicate_reserved_and_malformed_declarations_are_refused(self):
        cases = (
            ({"tool_id": "sql.dup", "parameters": [SqlParameter(name="a"), SqlParameter(name="a")]},
             "Duplicate argument"),
            ({"tool_id": "sql.dup", "parameters": [SqlParameter(name="row_limit")]}, "Reserved argument name"),
            ({"tool_id": "Sql.Dup"}, "Invalid tool id"),
            ({"tool_id": "sql.dup", "limit": 0}, "limit must be between"),
            ({"tool_id": "sql.dup", "timeout": 0}, "timeout must be between"),
            ({"tool_id": "sql.dup", "description": " "}, "1 to 300 characters"),
        )
        for options, message in cases:
            settings = {"description": "Fixture", "function": "diet.log_meal", **options}
            with self.subTest(message=message), self.assertRaises(SqlFunctionError) as raised:
                await build_sql_function_tool(**settings)
            self.assertIn(message, str(raised.exception))

    async def test_the_parameter_declaration_rejects_impossible_bounds(self):
        for options in ({"name": "Bad"}, {"name": "ok", "type": "integer", "max_length": 3},
                        {"name": "ok", "minimum": 5, "maximum": 1},
                        {"name": "ok", "type": "boolean", "minimum": 0},
                        {"name": "ok", "type": "date"}):
            with self.subTest(options=options), self.assertRaises(ValidationError):
                SqlParameter(**options)


@unittest.skipUnless(os.getenv("POSTGRES_DB") == "biflok_tool_test", "requires the disposable test database")
class SqlFunctionDatabaseTests(unittest.IsolatedAsyncioTestCase):
    FUNCTION = "public.biflok_provider_fixture"
    CREATE = text("""
        CREATE OR REPLACE FUNCTION public.biflok_provider_fixture(label text, amount integer, rows integer)
        RETURNS TABLE(step integer, label text, amount integer)
        LANGUAGE sql AS $$
            SELECT n AS step, label, amount FROM generate_series(1, least(rows, 50)) AS series(n) ORDER BY n
        $$
    """)

    async def asyncSetUp(self):
        self.engine = create_async_engine(database_url())
        self.addAsyncCleanup(self.engine.dispose)
        self.addAsyncCleanup(self.drop)
        async with self.engine.begin() as connection:
            await connection.execute(self.CREATE)

    async def drop(self):
        async with self.engine.begin() as connection:
            await connection.execute(
                text("DROP FUNCTION IF EXISTS public.biflok_provider_fixture(text, integer, integer)"))

    async def test_the_declared_function_is_called_with_bound_values(self):
        tool = await build_sql_function_tool(
            tool_id="sql.fixture", description="Fixture rows", function=self.FUNCTION,
            engine=self.engine, limit=2,
            parameters=[SqlParameter(name="label", type="string"), SqlParameter(name="amount", type="integer"),
                        SqlParameter(name="rows", type="integer", minimum=1)],
        )
        output = await tool.handler(tool.arguments.model_validate(
            {"label": "quote' --", "amount": 420, "rows": 10}))
        self.assertEqual(output.data["rows"], [
            {"step": 1, "label": "quote' --", "amount": 420},
            {"step": 2, "label": "quote' --", "amount": 420},
        ])
        with self.assertRaises(SqlFunctionError):
            await build_sql_function_tool(tool_id="sql.absent", description="Absent",
                                          function="public.biflok_absent_fixture", engine=self.engine)
