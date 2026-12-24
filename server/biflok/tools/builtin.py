"""Bounded arithmetic and read-only state tools."""

import ast
from collections.abc import Callable
import math
import operator
from typing import Annotated

from pydantic import Field, StringConstraints

from .registry import Tool, ToolArguments, ToolOutput

Entity = Annotated[str, StringConstraints(pattern=r"^[a-z0-9_]+\.[a-z0-9_]+$", max_length=255)]
LightEntity = Annotated[str, StringConstraints(pattern=r"^light\.[a-z0-9_]+$", max_length=255)]


class EntityArguments(ToolArguments):
    entity_id: Entity


class LightArguments(ToolArguments):
    entity_id: LightEntity


class BrightnessArguments(LightArguments):
    percent: int | float = Field(ge=0, le=100)


class CalculatorArguments(ToolArguments):
    expression: str = Field(min_length=1, max_length=160)


OPERATORS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
             ast.Div: operator.truediv, ast.Mod: operator.mod, ast.FloorDiv: operator.floordiv,
             ast.Pow: operator.pow}
# A power is worked out only for a small exponent, so "9 ** 9 ** 9" is refused, not computed.
MAX_EXPONENT = 64


def _root(value: float, degree: float = 2) -> float:
    if value < 0 and degree % 2 == 1:
        return -((-value) ** (1 / degree))
    return math.sqrt(value) if degree == 2 else value ** (1 / degree)


FUNCTIONS = {
    "sqrt": math.sqrt, "cbrt": lambda value: _root(value, 3), "root": _root,
    "abs": abs, "round": lambda value, digits=0: round(value, int(digits)),
    "floor": math.floor, "ceil": math.ceil,
    "log": lambda value, base=10: math.log10(value) if base == 10 else math.log(value, base), "log10": math.log10, "log2": math.log2,
    "ln": math.log, "exp": math.exp,
    "sin": math.sin, "cos": math.cos, "tan": math.tan,
    "asin": math.asin, "acos": math.acos, "atan": math.atan,
    "radians": math.radians, "degrees": math.degrees,
    "min": min, "max": max, "hypot": math.hypot,
}
CONSTANTS = {"pi": math.pi, "e": math.e, "tau": math.tau}


def calculate(expression: str) -> float:
    parsed = ast.parse(expression.strip(), mode="eval")
    if sum(1 for _ in ast.walk(parsed)) > 48:
        raise ValueError("Too many arithmetic operations")

    def numeric(node: ast.expr) -> float:
        try:
            return checked(node)
        except (ArithmeticError, TypeError) as error:
            # sqrt(-1), log(0) and 1/0 have no answer to give, not a crash to report.
            raise ValueError(f"No real answer: {error}") from None

    def checked(node: ast.expr) -> float:
        if isinstance(node, ast.Constant) and type(node.value) in (int, float):
            result = float(node.value)
        elif isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
            result = numeric(node.operand) * (-1 if isinstance(node.op, ast.USub) else 1)
        elif isinstance(node, ast.BinOp) and type(node.op) in OPERATORS:
            left, right = numeric(node.left), numeric(node.right)
            if isinstance(node.op, ast.Pow) and abs(right) > MAX_EXPONENT:
                raise ValueError("The exponent is too large")
            if isinstance(node.op, ast.Pow) and left < 0 and not right.is_integer():
                raise ValueError("A negative number has no real fractional power")
            result = float(OPERATORS[type(node.op)](left, right))
        elif isinstance(node, ast.Name) and node.id.casefold() in CONSTANTS:
            result = CONSTANTS[node.id.casefold()]
        elif (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                and node.func.id.casefold() in FUNCTIONS and not node.keywords and 1 <= len(node.args) <= 4):
            result = float(FUNCTIONS[node.func.id.casefold()](*(numeric(arg) for arg in node.args)))
        else:
            raise ValueError("Unsupported arithmetic expression")
        if not math.isfinite(result) or abs(result) > 1e15:
            raise ValueError("Arithmetic result is outside the supported range")
        return result

    # Twelve significant digits: 7.348 * 7.348 is 53.993104, not 53.993103999999995.
    return float(f"{numeric(parsed.body):.12g}")


def read_tools(get_state: Callable[[str], dict | None]) -> list[Tool]:
    async def calculator(arguments: CalculatorArguments) -> ToolOutput:
        return ToolOutput({"value": calculate(arguments.expression)})

    async def read_entity(arguments: EntityArguments) -> ToolOutput:
        state = get_state(arguments.entity_id)
        if state is None:
            raise LookupError("Entity unavailable")
        return ToolOutput(state)

    return [
        Tool("calculator.evaluate", "Evaluate arithmetic: + - * / // % **, sqrt, cbrt, root(x, n), abs, round, floor, ceil, log (base 10 or log(x, b)), ln, exp, sin/cos/tan in radians, min, max, hypot, pi, e", CalculatorArguments, calculator, "read"),
        Tool("ha.state", "Read a state from the selected snapshot", EntityArguments, read_entity, "read",
             target_field="entity_id"),
    ]
