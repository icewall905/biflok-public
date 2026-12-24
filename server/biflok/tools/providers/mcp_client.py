"""Discover and call operator-approved read tools through the MCP Python SDK."""

import asyncio
from contextlib import AsyncExitStack, asynccontextmanager
import json
import os
from pathlib import Path
from typing import Annotated, Literal, Mapping

import httpx
from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError
from mcp import ClientSession, StdioServerParameters, stdio_client
from mcp.client.sse import sse_client
from mcp.client.streamable_http import streamable_http_client
from mcp.types import TextContent
from pydantic import (
    AnyHttpUrl, BaseModel, ConfigDict, Field, SecretStr, StringConstraints, model_validator,
)
from referencing import Registry as SchemaRegistry

from ..registry import Role, Tool, ToolArguments, ToolOutput

ServerName = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9_]{0,31}$")]
RemoteName = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{1,96}$")]
MAX_SCHEMA_BYTES = 16_384
MAX_RESULT_BYTES = 32_768


class McpError(ValueError):
    """A safe message for the source list and tool executor."""


class McpServer(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    transport: Literal["streamable-http", "sse", "stdio"]
    url: AnyHttpUrl | None = None
    command: str | None = None
    args: list[str] = Field(default_factory=list, max_length=32)
    headers: dict[str, SecretStr] = Field(default_factory=dict, max_length=16)
    read_tools: frozenset[RemoteName] = Field(min_length=1, max_length=64)
    timeout: float = Field(default=5, gt=0, le=15)

    @model_validator(mode="after")
    def check_transport(self) -> "McpServer":
        if self.transport == "stdio":
            if not self.command or not Path(self.command).is_absolute() or self.url or self.headers:
                raise ValueError("stdio needs an absolute command path, arguments and no HTTP settings")
        else:
            if self.url is None or self.url.username or self.url.password or self.url.query or self.url.fragment:
                raise ValueError("An HTTP transport needs a URL without user info, query or fragment")
            if self.command is not None or self.args:
                raise ValueError("An HTTP transport cannot launch a command")
            if self.headers and self.url.scheme != "https":
                raise ValueError("MCP authentication headers require HTTPS")
        return self


@asynccontextmanager
async def session(server: McpServer):
    async with AsyncExitStack() as stack:
        if server.transport == "stdio":
            log = stack.enter_context(open(os.devnull, "w"))
            streams = await stack.enter_async_context(stdio_client(
                StdioServerParameters(command=server.command, args=server.args), errlog=log,
            ))
        else:
            headers = {name: secret.get_secret_value() for name, secret in server.headers.items()}
            if server.transport == "sse":
                streams = await stack.enter_async_context(sse_client(
                    str(server.url), headers=headers,
                    httpx_client_factory=lambda **kwargs: httpx.AsyncClient(trust_env=False, **kwargs),
                ))
            else:
                client = await stack.enter_async_context(httpx.AsyncClient(
                    headers=headers, trust_env=False, timeout=server.timeout,
                ))
                streams = await stack.enter_async_context(streamable_http_client(str(server.url), http_client=client))
        connection = await stack.enter_async_context(ClientSession(*streams[:2]))
        await connection.initialize()
        yield connection


def argument_model(schema: dict) -> type[ToolArguments]:
    if schema.get("type") != "object" or len(json.dumps(schema).encode()) > MAX_SCHEMA_BYTES:
        raise McpError("An MCP tool needs an object input schema of at most 16 KiB")
    try:
        Draft202012Validator.check_schema(schema)
    except SchemaError:
        raise McpError("Invalid MCP input schema") from None
    validator = Draft202012Validator(schema, registry=SchemaRegistry())

    class McpArguments(ToolArguments):
        model_config = ConfigDict(extra="allow")

        @model_validator(mode="before")
        @classmethod
        def validate_remote_schema(cls, value):
            try:
                valid = validator.is_valid(value)
            except Exception:
                raise ValueError("Unusable MCP input schema") from None
            if not valid:
                raise ValueError("Arguments do not match the MCP input schema")
            return value

        @classmethod
        def model_json_schema(cls, **kwargs):
            return schema.copy()

    return McpArguments


async def discover(server: McpServer, names: list[str]):
    found = {}
    cursor = None
    if not set(names) <= server.read_tools:
        raise McpError("The deployment has not approved every selected tool")
    try:
        async with asyncio.timeout(server.timeout), session(server) as connection:
            for _ in range(16):
                result = await connection.list_tools(cursor=cursor)
                for tool in result.tools:
                    if tool.name in names:
                        if tool.name in found:
                            raise McpError("MCP discovery returned a duplicate tool")
                        found[tool.name] = tool
                cursor = result.nextCursor
                if cursor is None:
                    break
            else:
                raise McpError("MCP discovery exceeded 16 pages")
    except Exception:
        # Transport errors can include credentials or remote response bodies.
        raise McpError("MCP discovery failed or timed out") from None
    if any(name not in found for name in names):
        raise McpError("MCP server did not advertise every selected tool")
    if any(not tool.annotations or tool.annotations.readOnlyHint is not True for tool in found.values()):
        raise McpError("Selected MCP tools must advertise readOnlyHint")
    return found


def call_read_tool(server: McpServer, name: str):
    async def handler(arguments: ToolArguments) -> ToolOutput:
        async with asyncio.timeout(server.timeout), session(server) as connection:
            result = await connection.call_tool(name, arguments.model_dump(mode="json"))
        if result.isError:
            raise McpError("MCP read tool reported an error")
        data = {"structured": result.structuredContent} if result.structuredContent is not None else {
            "text": [item.text for item in result.content if isinstance(item, TextContent)],
        }
        if len(json.dumps(data).encode()) > MAX_RESULT_BYTES:
            raise McpError("MCP read result exceeded 32 KiB")
        return ToolOutput(data)
    return handler


async def build_mcp_tools(
    source: str, server: McpServer, names: list[str], roles: frozenset[Role],
    *, tool_roles: Mapping[str, frozenset[Role]] | None = None,
) -> list[Tool]:
    remote = await discover(server, names)
    return [
        Tool(
            id=f"mcp.{source}.{name}",
            description=(remote[name].description or name)[:500],
            arguments=argument_model(remote[name].inputSchema),
            handler=call_read_tool(server, name),
            access="read",
            roles=(tool_roles or {}).get(name, roles),
        )
        for name in names
    ]
