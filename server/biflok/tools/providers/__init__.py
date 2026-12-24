"""Provider adapters that turn an external surface into typed, policy-checked tools.

Skills load reviewed instructions and triggers; the OpenAPI adapter builds HTTP
tools from selected operations; the SQL adapter calls one PostgreSQL function
with bound parameters. The MCP client provider is still pending: the ``mcp``
package is not installed, so no MCP server is imported or discovered here.
"""

from .http_openapi import OpenApiError, build_tools, load_spec
from .skills import Skill, SkillCatalog, SkillError, load_skill, parse_frontmatter
from .sql_function import (
    SqlFunctionError,
    SqlParameter,
    build_sql_function_tool,
    function_statement,
    qualified_name,
)

__all__ = [
    "OpenApiError",
    "Skill",
    "SkillCatalog",
    "SkillError",
    "SqlFunctionError",
    "SqlParameter",
    "build_sql_function_tool",
    "build_tools",
    "function_statement",
    "load_skill",
    "load_spec",
    "parse_frontmatter",
    "qualified_name",
]
