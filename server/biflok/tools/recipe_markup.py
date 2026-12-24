"""Extract common Schema.org Recipe JSON-LD from public HTML."""

from html import unescape
from html.parser import HTMLParser
import json


class RecipeScripts(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.scripts: list[str] = []
        self.parts: list[str] | None = None

    def handle_starttag(self, tag, attrs):
        if tag == "script" and (dict(attrs).get("type") or "").lower() == "application/ld+json":
            self.parts = []

    def handle_data(self, data):
        if self.parts is not None:
            self.parts.append(data)

    def handle_endtag(self, tag):
        if tag == "script" and self.parts is not None:
            self.scripts.append("".join(self.parts))
            self.parts = None


def entries(value: object) -> list:
    return value if isinstance(value, list) else [value]


def recipe_nodes(value: object, depth: int = 0):
    if depth >= 12:
        return
    for node in entries(value):
        if isinstance(node, dict):
            if any(kind in ("Recipe", "https://schema.org/Recipe", "http://schema.org/Recipe")
                   for kind in entries(node.get("@type"))):
                yield node
            if "@graph" in node:
                yield from recipe_nodes(node["@graph"], depth + 1)


def clean(value: object) -> str:
    return " ".join(unescape(value).split()) if isinstance(value, str) else ""


def instructions(value: object, depth: int = 0):
    if depth >= 12:
        return
    for item in entries(value):
        if isinstance(item, dict):
            children = item.get("itemListElement")
            item = item.get("text") or item.get("name")
            if children is not None:
                if label := clean(item):
                    yield label
                yield from instructions(children, depth + 1)
                continue
        if line := clean(item):
            yield line


def recipe_text(page: str) -> str:
    parser = RecipeScripts()
    parser.feed(page)
    parser.close()
    recipes = []
    for script in parser.scripts:
        try:
            value = json.loads(script)
        except (ValueError, RecursionError):
            continue
        for recipe in recipe_nodes(value):
            ingredients = [line for item in entries(recipe.get("recipeIngredient")) if (line := clean(item))]
            if not ingredients:
                continue
            fields = ["Recipe: " + (clean(recipe.get("name")) or "Untitled")]
            yields = [str(item) if type(item) is int and item > 0 else clean(item)
                      for item in entries(recipe.get("recipeYield"))]
            if yield_text := ", ".join(filter(None, yields)):
                fields.append(f"Yield: {yield_text}")
            for key, label in (("prepTime", "Prep time"), ("cookTime", "Cook time"), ("totalTime", "Total time")):
                if text := clean(recipe.get(key)):
                    fields.append(f"{label}: {text}")
            fields.append("Ingredients:")
            fields.extend(f"- {line}" for line in ingredients)
            if steps := list(instructions(recipe.get("recipeInstructions"))):
                fields.extend(["Instructions:", *(f"- {line}" for line in steps)])
            recipes.append("\n".join(fields))
    return "\n\n".join(recipes)
