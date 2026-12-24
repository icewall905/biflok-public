"""Disposable MCP server for client transport and policy checks."""

import sys
from typing import TypedDict

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

server = FastMCP("Biflok fixtures", host="0.0.0.0", stateless_http=True, json_response=True)


class Item(TypedDict):
    item: int


@server.tool(annotations=ToolAnnotations(readOnlyHint=True))
def fixture_lookup(item: int) -> Item:
    return {"item": item}


@server.tool()
def fixture_write() -> str:
    raise AssertionError("This tool must never be invoked")


if __name__ == "__main__":
    server.run(transport=sys.argv[1] if len(sys.argv) > 1 else "stdio")
