"""Call one PostgreSQL function with bound parameters and a bounded row count.

Every argument is declared once, turned into a typed ``ToolArguments`` model and
passed to the database as a bind parameter. Values are never interpolated into
the statement: only validated identifiers reach the SQL text, and the row count
is capped by a bound ``LIMIT``. A declared write tool must name one string
argument as its policy target, and a supplied engine is asked for the function
before the tool is built.
"""

import asyncio
from collections.abc import Sequence
from datetime import date, datetime, time
from decimal import Decimal
from pathlib import Path
import re
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field, StringConstraints, create_model, model_validator
from sqlalchemy import TextClause, text
from sqlalchemy.ext.asyncio import AsyncEngine

from ..registry import Role, Tool, ToolArguments, ToolOutput

IDENTIFIER = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")
TOOL_ID = re.compile(r"^[a-z0-9_]+(?:\.[a-z0-9_]+)*$")
KINDS = {"string": str, "integer": int, "number": float, "boolean": bool}
RESERVED = frozenset({"row_limit"})
DEFAULT_MAX_LENGTH = 4096
MAX_LIMIT = 500
MAX_TIMEOUT = 60.0
EXISTS = text("""
    SELECT count(*)
    FROM pg_proc AS p
    JOIN pg_namespace AS n ON n.oid = p.pronamespace
    WHERE p.proname::text = CAST(:name AS text)
      AND n.nspname = ANY (current_schemas(false))
      AND (CAST(:schema AS text) IS NULL OR n.nspname::text = CAST(:schema AS text))
""")


class SqlFunctionError(ValueError):
    """Raised when a function or its argument spec cannot be used safely."""


class SqlParameter(BaseModel):
    """One declared argument of the called function."""

    name: Annotated[str, StringConstraints(pattern=IDENTIFIER.pattern, max_length=63)]
    type: Literal["string", "integer", "number", "boolean"] = "string"
    required: bool = True
    max_length: int | None = Field(default=None, ge=1, le=8192)
    minimum: float | None = None
    maximum: float | None = None

    @model_validator(mode="after")
    def _check_bounds(self) -> "SqlParameter":
        if self.max_length is not None and self.type != "string":
            raise ValueError("max_length applies to a string argument only")
        if self.type not in {"integer", "number"} and (self.minimum is not None or self.maximum is not None):
            raise ValueError("bounds apply to a number or integer argument only")
        if self.minimum is not None and self.maximum is not None and self.minimum > self.maximum:
            raise ValueError("minimum must not exceed maximum")
        return self


def qualified_name(function: str) -> tuple[str | None, str]:
    """Split and validate ``function`` or ``schema.function``."""

    if not isinstance(function, str):
        raise SqlFunctionError("The function name must be a string")
    parts = function.split(".")
    if not 1 <= len(parts) <= 2 or not all(IDENTIFIER.fullmatch(part) for part in parts):
        raise SqlFunctionError(f"Invalid function name: {function!r}")
    return (parts[0], parts[1]) if len(parts) == 2 else (None, parts[0])


def function_statement(function: str, parameters: Sequence[SqlParameter]) -> str:
    """Build the parameterized SELECT for one validated function and argument list."""

    schema, name = qualified_name(function)
    target = f"{schema}.{name}" if schema else name
    binds = ", ".join(f":{parameter.name}" for parameter in parameters)
    return f"SELECT * FROM {target}({binds}) AS result LIMIT :row_limit"


def _annotation(parameter: SqlParameter) -> Any:
    if parameter.type == "string":
        return Annotated[str, StringConstraints(max_length=parameter.max_length or DEFAULT_MAX_LENGTH)]
    kind = KINDS[parameter.type]
    limits = {}
    if parameter.minimum is not None:
        limits["ge"] = parameter.minimum
    if parameter.maximum is not None:
        limits["le"] = parameter.maximum
    return Annotated[kind, Field(**limits)] if limits else kind


def _arguments(parameters: Sequence[SqlParameter]) -> type[ToolArguments]:
    definitions: dict[str, Any] = {}
    for parameter in parameters:
        if not IDENTIFIER.fullmatch(parameter.name):
            raise SqlFunctionError(f"Invalid argument name: {parameter.name!r}")
        if parameter.name in definitions:
            raise SqlFunctionError(f"Duplicate argument: {parameter.name}")
        if parameter.name in RESERVED:
            raise SqlFunctionError(f"Reserved argument name: {parameter.name}")
        definitions[parameter.name] = (_annotation(parameter), ... if parameter.required else None)
    return create_model("SqlFunctionArguments", __base__=ToolArguments, **definitions)


def _jsonable(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    if isinstance(value, (UUID, Decimal, Path)):
        return str(value)
    if isinstance(value, (bytes, bytearray, memoryview)):
        return bytes(value).hex()
    return value


async def _exists(engine: AsyncEngine, function: str) -> None:
    schema, name = qualified_name(function)
    async with engine.connect() as connection:
        found = await connection.scalar(EXISTS, {"name": name, "schema": schema})
    if not found:
        raise SqlFunctionError(f"The function does not exist: {function}")


async def build_sql_function_tool(
    *,
    tool_id: str,
    description: str,
    function: str,
    parameters: Sequence[SqlParameter] = (),
    engine: AsyncEngine | None = None,
    limit: int = 50,
    timeout: float = 5.0,
    access: Literal["read", "write"] = "read",
    target_field: str | None = None,
    confirmation: bool = False,
    roles: frozenset[Role] = frozenset({"anonymous", "child", "adult"}),
) -> Tool:
    """Validate the declaration and return a tool that calls the function once.

    A write tool reports ``verified=True`` when its statement completes, and a
    supplied engine is asked for the function before the tool is returned.
    """

    if not isinstance(tool_id, str) or len(tool_id) > 96 or not TOOL_ID.fullmatch(tool_id):
        raise SqlFunctionError(f"Invalid tool id: {tool_id!r}")
    if not isinstance(description, str) or not description.strip() or len(description) > 300:
        raise SqlFunctionError("The description must be 1 to 300 characters")
    statement = function_statement(function, list(parameters))
    if isinstance(limit, bool) or not 1 <= limit <= MAX_LIMIT:
        raise SqlFunctionError(f"The limit must be between 1 and {MAX_LIMIT}")
    if not 0 < timeout <= MAX_TIMEOUT:
        raise SqlFunctionError(f"The timeout must be between 0 and {MAX_TIMEOUT} seconds")
    model = _arguments(list(parameters))
    if access == "write":
        if target_field is None:
            raise SqlFunctionError("A write function needs an explicit target field")
        if target_field not in model.model_fields:
            raise SqlFunctionError(f"The target field is not a declared argument: {target_field}")
        declared = next(parameter for parameter in parameters if parameter.name == target_field)
        if declared.type != "string":
            raise SqlFunctionError(f"The target field must be a string argument: {target_field}")
    elif access != "read":
        raise SqlFunctionError(f"Invalid access: {access!r}")
    elif target_field is not None:
        raise SqlFunctionError("A read function cannot declare a target field")
    if engine is not None:
        await _exists(engine, function)

    prepared: TextClause = text(statement)
    names = [parameter.name for parameter in parameters]

    async def handler(arguments: ToolArguments) -> ToolOutput:
        if engine is None:
            raise SqlFunctionError("A database engine is required to call the function")
        values = arguments.model_dump()
        binds: dict[str, Any] = {name: values[name] for name in names}
        binds["row_limit"] = limit
        async with asyncio.timeout(timeout):
            async with engine.connect() as connection:
                rows = [dict(row) for row in (await connection.execute(prepared, binds)).mappings().all()]
        return ToolOutput({"rows": [_jsonable(row) for row in rows]}, verified=True if access == "write" else None)

    return Tool(tool_id, description.strip(), model, handler, access, roles,
                target_field=target_field, confirmation=confirmation)
