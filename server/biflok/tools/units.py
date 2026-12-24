"""Convert measurements with explicit units."""

from typing import Annotated, Literal

from pydantic import Field

from .registry import Tool, ToolArguments, ToolOutput

Unit = Literal["mm", "cm", "m", "km", "in", "ft", "yd", "mi", "g", "kg", "oz", "lb",
               "ml", "l", "us_fl_oz", "us_cup", "us_gal", "celsius", "fahrenheit", "kelvin"]

# Each unit is an affine transform into the base unit of its dimension.
UNITS = {
    "mm": ("length", 0.001, 0), "cm": ("length", 0.01, 0), "m": ("length", 1, 0),
    "km": ("length", 1000, 0), "in": ("length", 0.0254, 0), "ft": ("length", 0.3048, 0),
    "yd": ("length", 0.9144, 0), "mi": ("length", 1609.344, 0),
    "g": ("mass", 0.001, 0), "kg": ("mass", 1, 0), "oz": ("mass", 0.028349523125, 0),
    "lb": ("mass", 0.45359237, 0),
    "ml": ("volume", 0.001, 0), "l": ("volume", 1, 0), "us_fl_oz": ("volume", 0.0295735295625, 0),
    "us_cup": ("volume", 0.2365882365, 0), "us_gal": ("volume", 3.785411784, 0),
    "celsius": ("temperature", 1, 0), "fahrenheit": ("temperature", 5 / 9, -32 * 5 / 9),
    "kelvin": ("temperature", 1, -273.15),
}


class ConvertArguments(ToolArguments):
    value: Annotated[float, Field(allow_inf_nan=False, ge=-1e15, le=1e15)]
    from_unit: Unit
    to_unit: Unit


def unit_conversion() -> Tool:
    async def convert(arguments: ConvertArguments) -> ToolOutput:
        source, factor, offset = UNITS[arguments.from_unit]
        target, divisor, adjustment = UNITS[arguments.to_unit]
        if source != target:
            return ToolOutput({"error": "Choose units that measure the same quantity."}, verified=False)
        converted = (arguments.value * factor + offset - adjustment) / divisor
        return ToolOutput({"value": float(f"{converted:.12g}"), "unit": arguments.to_unit})

    return Tool(
        "units.convert", "Convert between length, mass, volume or temperature units.",
        ConvertArguments, convert, "read",
        keywords=("convert", "conversion", "unit conversion", "fahrenheit", "celsius", "kelvin",
                  "metric", "imperial", "how many pounds", "how many kilos", "how many feet",
                  "how many miles", "how many liters", "how many grams", "how many ounces",
                  "how many cups", "how many tablespoons", "how many teaspoons", "how many inches",
                  "how many yards", "how many meters", "how many kilometers", "how many stone",
                  "how many gallons", "how many pints", "how many milliliters", "kg", "lbs", "oz",
                  "cm", "mm", "km", "ft", "inch", "inches", "in celsius", "in fahrenheit", "in kilos",
                  "in pounds", "in meters", "in feet", "in liters", "in gallons"),
    )
