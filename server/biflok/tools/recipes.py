"""Scale structured ingredient quantities using exact arithmetic."""

from fractions import Fraction
from typing import Annotated

from pydantic import Field, StringConstraints, model_validator

from .registry import Tool, ToolArguments, ToolOutput

Quantity = Annotated[str, StringConstraints(
    max_length=24, pattern=r"^(?:[0-9]+(?:[.,][0-9]+)?|(?:[0-9]+ )?[0-9]+/[0-9]+)$",
)]


def quantity(value: str) -> Fraction:
    whole, separator, remainder = value.partition(" ")
    try:
        if separator:
            part = Fraction(remainder)
            if part >= 1:
                raise ValueError("A mixed quantity needs a proper fractional part.")
            return Fraction(whole) + part
        return Fraction(value.replace(",", "."))
    except ZeroDivisionError as exc:
        raise ValueError("A quantity denominator must be greater than zero.") from exc


class Ingredient(ToolArguments):
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)] = Field(
        description="Ingredient with its original unit, e.g. 'cups flour'. "
        "For unscaled lines provide the full text, e.g. 'salt to taste' or '1 (400 g) can for garnish'.",
    )
    amount: Quantity | None = Field(default=None, description="Leading quantity, e.g. '2', '0.5' or '1 1/2'.")
    upper_amount: Quantity | None = Field(default=None, description="Upper end of a quantity range.")

    @model_validator(mode="after")
    def validate_quantity(self) -> "Ingredient":
        if self.amount is None:
            if self.upper_amount is not None:
                raise ValueError("A range needs a lower amount.")
        else:
            lower = quantity(self.amount)
            if self.upper_amount is not None and quantity(self.upper_amount) < lower:
                raise ValueError("The upper amount must be at least the lower amount.")
        return self


class ScaleArguments(ToolArguments):
    original_servings: Annotated[int, Field(ge=1, le=1000)]
    target_servings: Annotated[int, Field(ge=1, le=1000)]
    ingredients: Annotated[list[Ingredient], Field(min_length=1, max_length=12)]


def display(value: Fraction) -> str:
    whole, remainder = divmod(value.numerator, value.denominator)
    if not remainder:
        return str(whole)
    part = f"{remainder}/{value.denominator}"
    return f"{whole} {part}" if whole else part


def recipe_scale() -> Tool:
    async def scale(arguments: ScaleArguments) -> ToolOutput:
        factor = Fraction(arguments.target_servings, arguments.original_servings)
        ingredients = []
        for ingredient in arguments.ingredients:
            if ingredient.amount is None:
                ingredients.append({"text": ingredient.text, "scaled": False})
                continue
            amount = display(quantity(ingredient.amount) * factor)
            if ingredient.upper_amount is not None:
                upper = display(quantity(ingredient.upper_amount) * factor)
                amount = f"{amount}–{upper}"
            ingredients.append({"text": f"{amount} {ingredient.text}", "scaled": True})
        return ToolOutput({"servings": arguments.target_servings, "ingredients": ingredients})

    return Tool(
        "recipes.scale",
        "Scale supplied recipe ingredients between serving counts using exact fractions. "
        "Ask for missing serving counts. Split longer ingredient lists into batches of up to 12. "
        "Scale the outer count in package quantities and keep the package size in the ingredient text. "
        "Keep amounts such as 'to taste' and unclear quantities as complete unscaled lines. "
        "Leave cooking time, oven temperature and equipment instructions as given.",
        ScaleArguments, scale, "read",
        keywords=("scale this recipe", "scale the recipe", "scale a recipe", "double this recipe",
                  "double the recipe", "halve this recipe", "halve the recipe", "servings", "double the ingredients",
                  "halve the ingredients", "make this for",
                  "skalér opskriften", "skaler opskriften", "portioner", "fordobl opskriften", "halvér opskriften"),
    )
