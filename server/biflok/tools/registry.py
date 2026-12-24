"""Register only explicitly bound tools and validate all arguments."""

from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ConfigDict

Role = Literal["anonymous", "child", "adult"]


class ToolArguments(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


@dataclass(frozen=True)
class ToolOutput:
    data: dict
    verified: bool | None = None


class Refusal(str):
    """What to say instead of a confirmation question: the target could not be settled."""


@dataclass(frozen=True)
class PreparedConfirmation:
    label: str
    apply: Callable[[], Awaitable[ToolOutput]]


@dataclass(frozen=True)
class Tool:
    id: str
    description: str
    arguments: type[ToolArguments]
    handler: Callable[[ToolArguments], Awaitable[ToolOutput]]
    access: Literal["read", "write"]
    roles: frozenset[Role] = frozenset({"anonymous", "child", "adult"})
    target_field: str | None = None
    confirmation: bool = False
    target_source: Literal["argument", "context"] = "argument"
    keywords: tuple[str, ...] = ()
    confirmation_check: Callable[[ToolArguments], Awaitable[bool]] | None = None
    confirmation_label: Callable[[ToolArguments], Awaitable[str | None]] | None = None
    timeout: float | None = None
    prepare_confirmation: Callable[[ToolArguments], Awaitable[PreparedConfirmation | None]] | None = None
    # Acts on the house like a switch on the wall would (music, lights, an announcement):
    # anyone standing in a room may use it, so a voice nobody recognised is not refused.
    house_control: bool = False


class Registry:
    def __init__(self, tools: Iterable[Tool]) -> None:
        self.tools: dict[str, Tool] = {}
        for tool in tools:
            if tool.id in self.tools:
                raise ValueError(f"Duplicate tool: {tool.id}")
            if tool.target_field is not None and tool.target_field not in tool.arguments.model_fields:
                raise ValueError(f"Invalid target field for tool: {tool.id}")
            if tool.target_source == "context" and tool.target_field is not None:
                raise ValueError(f"Context target with an argument field: {tool.id}")
            if tool.access == "write" and tool.target_field is None and tool.target_source != "context":
                raise ValueError(f"Write tool missing a policy target: {tool.id}")
            self.tools[tool.id] = tool

    def describe(self) -> list[dict]:
        return [
            {"id": tool.id, "description": tool.description, "access": tool.access,
             "confirmation": tool.confirmation, "parameters": tool.arguments.model_json_schema()}
            for tool in self.tools.values()
        ]
