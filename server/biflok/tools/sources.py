"""Load provider definitions from the database into ordinary registry tools."""

from datetime import datetime
import json
from typing import Annotated, Literal, Mapping, Sequence

import httpx
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, TypeAdapter, model_validator
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from .providers.http_openapi import OpenApiError, build_tools
from .providers.mcp_client import McpServer, RemoteName, ServerName, build_mcp_tools
from .providers.sql_function import SqlFunctionError, SqlParameter, build_sql_function_tool
from .registry import Tool

NAME = r"^[a-z0-9][a-z0-9_]{0,47}$"
MAX_SPEC_BYTES = 262144
SourceName = Annotated[str, StringConstraints(pattern=NAME, max_length=48)]


class OpenApiDefinition(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["openapi"]
    spec: dict
    base_url: Annotated[str, StringConstraints(min_length=1, max_length=2048)]
    operations: list[Annotated[str, StringConstraints(max_length=128)]] = Field(default_factory=list, max_length=64)
    target_fields: dict[str, Annotated[str, StringConstraints(max_length=64)]] = Field(default_factory=dict, max_length=64)
    prefix: Annotated[str, StringConstraints(pattern=r"^[a-z0-9_]{1,32}$")] | None = None
    confirmation: bool = False
    timeout: float = Field(default=10, gt=0, le=60)

    @model_validator(mode="after")
    def check_size(self) -> "OpenApiDefinition":
        if len(json.dumps(self.spec, separators=(",", ":"))) > MAX_SPEC_BYTES:
            raise ValueError(f"The OpenAPI document must be at most {MAX_SPEC_BYTES} bytes")
        return self


class SqlDefinition(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["sql"]
    tool_id: Annotated[str, StringConstraints(pattern=r"^[a-z0-9_]+(?:\.[a-z0-9_]+)*$", max_length=96)]
    description: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
    function: Annotated[str, StringConstraints(max_length=127)]
    parameters: list[SqlParameter] = Field(default_factory=list, max_length=32)
    access: Literal["read", "write"] = "read"
    target_field: Annotated[str, StringConstraints(max_length=64)] | None = None
    limit: int = Field(default=50, ge=1, le=500)
    timeout: float = Field(default=5, gt=0, le=30)
    confirmation: bool = False
    roles: list[Literal["anonymous", "child", "adult"]] = Field(
        default_factory=lambda: ["child", "adult"], min_length=1, max_length=3,
    )


class McpDefinition(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["mcp"]
    server: ServerName
    tools: list[RemoteName] = Field(min_length=1, max_length=64)
    roles: list[Literal["child", "adult"]] = Field(default_factory=lambda: ["adult"], min_length=1, max_length=2)
    tool_roles: dict[RemoteName, Annotated[list[Literal["child", "adult"]], Field(min_length=1, max_length=2)]] = (
        Field(default_factory=dict, max_length=64)
    )

    @model_validator(mode="after")
    def unique_tools(self) -> "McpDefinition":
        if len(set(self.tools)) != len(self.tools):
            raise ValueError("MCP tool names must be unique")
        for name, roles in self.tool_roles.items():
            if name not in self.tools or not set(roles) <= set(self.roles):
                raise ValueError("Per-tool roles must narrow the source roles for a selected tool")
        return self


Definition = Annotated[OpenApiDefinition | SqlDefinition | McpDefinition, Field(discriminator="kind")]


class ToolSource(BaseModel):
    id: int
    name: str
    enabled: bool
    definition: Definition
    created_at: datetime
    updated_at: datetime


def parse_definition(raw: dict) -> Definition:
    return TypeAdapter(Definition).validate_python(raw)


async def list_sources(engine: AsyncEngine) -> list[ToolSource]:
    async with engine.connect() as connection:
        rows = await connection.execute(text("""
            SELECT id, name, enabled, definition, created_at, updated_at
            FROM tool_sources ORDER BY name
        """))
        return [ToolSource.model_validate(row) for row in rows.mappings()]


async def save_source(
    engine: AsyncEngine, name: str, definition: Definition, *, enabled: bool = True,
    create_only: bool = False, expected_updated_at: datetime | None = None,
) -> ToolSource | None:
    params = {
        "name": name, "enabled": enabled, "create_only": create_only,
        "definition": json.dumps(definition.model_dump(mode="json")),
        "expected_updated_at": expected_updated_at,
    }
    async with engine.begin() as connection:
        if expected_updated_at is not None:
            statement = text("""
                UPDATE tool_sources SET enabled = :enabled,
                    definition = CAST(:definition AS jsonb), updated_at = clock_timestamp()
                WHERE name = :name AND updated_at = :expected_updated_at
                RETURNING id, name, enabled, definition, created_at, updated_at
            """)
        else:
            statement = text("""
            INSERT INTO tool_sources (name, enabled, definition)
            VALUES (:name, :enabled, CAST(:definition AS jsonb))
            ON CONFLICT (name) DO UPDATE SET
                enabled = EXCLUDED.enabled,
                definition = EXCLUDED.definition,
                updated_at = clock_timestamp()
            WHERE NOT :create_only
            RETURNING id, name, enabled, definition, created_at, updated_at
            """)
        row = (await connection.execute(statement, params)).mappings().one_or_none()
        return ToolSource.model_validate(row) if row is not None else None


async def delete_source(engine: AsyncEngine, name: str, *, expected_updated_at: datetime | None = None) -> bool:
    async with engine.begin() as connection:
        deleted = await connection.scalar(
            text("""
                DELETE FROM tool_sources
                WHERE name = :name AND (CAST(:expected_updated_at AS timestamptz) IS NULL
                    OR updated_at = :expected_updated_at)
                RETURNING id
            """), {"name": name, "expected_updated_at": expected_updated_at},
        )
        return deleted is not None


async def tools_from_sources(
    sources: Sequence[ToolSource], *, engine: AsyncEngine | None, client: httpx.AsyncClient,
    mcp_servers: Mapping[str, McpServer] | None = None,
) -> tuple[list[Tool], list[dict]]:
    """Build enabled sources in name order; a broken source is reported, not fatal."""
    tools: list[Tool] = []
    errors: list[dict] = []
    taken = {tool.id for tool in tools}
    for source in sources:
        if not source.enabled:
            continue
        try:
            if isinstance(source.definition, OpenApiDefinition):
                built = build_tools(
                    source.definition.spec, client=client, base_url=source.definition.base_url,
                    operations=source.definition.operations or None,
                    target_fields=source.definition.target_fields or None,
                    taken=taken, prefix=source.definition.prefix,
                    confirmation=source.definition.confirmation, timeout=source.definition.timeout,
                )
            elif isinstance(source.definition, McpDefinition):
                definition = source.definition
                server = mcp_servers.get(definition.server) if mcp_servers else None
                if server is None:
                    raise ValueError("MCP server is not configured in the deployment")
                built = await build_mcp_tools(
                    source.name, server, definition.tools, frozenset(definition.roles),
                    tool_roles={name: frozenset(roles) for name, roles in definition.tool_roles.items()},
                )
            else:
                definition = source.definition
                built = [await build_sql_function_tool(
                    tool_id=definition.tool_id, description=definition.description,
                    function=definition.function, parameters=definition.parameters,
                    engine=engine, limit=definition.limit, timeout=definition.timeout,
                    access=definition.access, target_field=definition.target_field,
                    confirmation=definition.confirmation, roles=frozenset(definition.roles),
                )]
            if any(tool.id in taken for tool in built):
                raise ValueError("A tool ID is already registered by another source")
        except (OpenApiError, SqlFunctionError, ValueError) as error:
            errors.append({"source": source.name, "error": str(error)})
            continue
        tools.extend(built)
        taken.update(tool.id for tool in built)
    return tools, errors


async def load_tools(
    engine: AsyncEngine, client: httpx.AsyncClient,
    mcp_servers: Mapping[str, McpServer] | None = None,
) -> tuple[list[Tool], list[dict]]:
    return await tools_from_sources(await list_sources(engine), engine=engine, client=client, mcp_servers=mcp_servers)
