"""Load Agent-Skills folders as reviewed instructions and triggers.

A skill is one directory with a ``SKILL.md`` file: a small frontmatter block and
markdown instructions, plus optional resource files. This module reads that text
and lists the resource names. Script execution stays off, so a skill folder is
never imported, executed or read for anything but its frontmatter, instructions
and file names.

The frontmatter parser covers one small subset of YAML on purpose: scalars,
flow lists of scalars on the key line, and block lists of scalars indented by two
spaces. Nested mappings, block scalars, anchors and tags raise ``SkillError``
instead of being read approximately.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
import re

SKILL_FILE = "SKILL.md"
MAX_FILE_BYTES = 256 * 1024
MAX_INSTRUCTIONS = 20000
MAX_DESCRIPTION = 1024
MAX_TRIGGERS = 32
MAX_TRIGGER = 200
MAX_TOOLS = 32
MAX_RESOURCES = 200
NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
TOOL = re.compile(r"^[a-z0-9_]+(?:\.[a-z0-9_]+)*$")
KEY = re.compile(r"^([A-Za-z_][A-Za-z0-9_-]*):(.*)$")
ITEM = re.compile(r"^ {2}- (.*)$")
NESTED = re.compile(r"^[A-Za-z_][A-Za-z0-9_-]*\s*:")
FENCE = "---"
SUPPORTED_KEYS = frozenset({"name", "description", "triggers", "tools"})
UNSUPPORTED_STARTS = ("|", ">", "&", "*", "!", "{", "}", "[", "]", "@", "`", "%")
QUOTES = ("'", '"')


class SkillError(ValueError):
    """Raised when a skill folder or its frontmatter cannot be loaded safely."""


@dataclass(frozen=True)
class Skill:
    """One loaded skill, with compiled triggers and reviewed instructions."""

    name: str
    description: str
    instructions: str
    triggers: tuple[re.Pattern[str], ...] = ()
    tools: tuple[str, ...] = ()
    resources: tuple[str, ...] = ()

    def matches(self, text: str) -> int:
        return sum(1 for trigger in self.triggers if trigger.search(text))

    def describe(self) -> dict:
        return {
            "name": self.name,
            "description": self.description,
            "triggers": [trigger.pattern for trigger in self.triggers],
            "tools": list(self.tools),
            "resources": list(self.resources),
            "instructions_length": len(self.instructions),
        }


def parse_frontmatter(text: str, *, origin: str = SKILL_FILE) -> tuple[dict[str, str | list[str]], str]:
    """Split one SKILL.md into its supported frontmatter keys and instructions."""

    lines = text.splitlines()
    if not lines or lines[0].strip() != FENCE:
        raise SkillError(f"{origin}: missing the opening '{FENCE}' fence")
    end = next((index for index, line in enumerate(lines[1:], start=1) if line.strip() == FENCE), None)
    if end is None:
        raise SkillError(f"{origin}: missing the closing '{FENCE}' fence")
    return _parse_block(lines[1:end], origin), "\n".join(lines[end + 1:]).strip()


def _parse_block(lines: Iterable[str], origin: str) -> dict[str, str | list[str]]:
    values: dict[str, str | list[str]] = {}
    listing: str | None = None
    for number, line in enumerate(lines, start=2):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        item = ITEM.fullmatch(line)
        if item is not None:
            if listing is None:
                raise SkillError(f"{origin}: line {number}: list item without a key")
            current = values[listing]
            assert isinstance(current, list)
            current.append(_item(item.group(1), origin, number))
            continue
        if line[:1] in (" ", "\t"):
            raise SkillError(f"{origin}: line {number}: nested values are not supported")
        entry = KEY.fullmatch(line)
        if entry is None:
            raise SkillError(f"{origin}: line {number}: unsupported frontmatter syntax")
        key, rest = entry.group(1), entry.group(2).strip()
        if key in values:
            raise SkillError(f"{origin}: line {number}: duplicate key '{key}'")
        listing = None
        if not rest:
            values[key] = []
            listing = key
        elif rest.startswith("["):
            values[key] = _flow_list(rest, origin, number)
        else:
            values[key] = _scalar(rest, origin, number)
    return values


def _flow_list(text: str, origin: str, number: int) -> list[str]:
    if not text.endswith("]"):
        raise SkillError(f"{origin}: line {number}: unterminated list")
    inner = text[1:-1].strip()
    return [_item(part, origin, number) for part in _split(inner, origin, number)] if inner else []


def _split(text: str, origin: str, number: int) -> list[str]:
    parts: list[str] = []
    current: list[str] = []
    quote = ""
    for character in text:
        if quote:
            quote = "" if character == quote else quote
        elif character in QUOTES:
            quote = character
        elif character == ",":
            parts.append("".join(current))
            current = []
            continue
        current.append(character)
    if quote:
        raise SkillError(f"{origin}: line {number}: unterminated quote")
    parts.append("".join(current))
    return parts


def _scalar(text: str, origin: str, number: int) -> str:
    value = text.strip()
    if not value:
        raise SkillError(f"{origin}: line {number}: empty value")
    if value[0] in UNSUPPORTED_STARTS:
        raise SkillError(f"{origin}: line {number}: unsupported value form '{value[0]}'")
    return _unquote(value, origin, number)


def _item(text: str, origin: str, number: int) -> str:
    value = text.strip()
    if not value:
        raise SkillError(f"{origin}: line {number}: empty list item")
    if value[0] in UNSUPPORTED_STARTS:
        raise SkillError(f"{origin}: line {number}: unsupported list item form '{value[0]}'")
    if NESTED.match(value):
        raise SkillError(f"{origin}: line {number}: nested mappings are not supported")
    return _unquote(value, origin, number)


def _unquote(value: str, origin: str, number: int) -> str:
    if value[0] not in QUOTES:
        return value
    if len(value) < 2 or value[-1] != value[0]:
        raise SkillError(f"{origin}: line {number}: unterminated quote")
    return value[1:-1]


def _text(values: dict[str, str | list[str]], key: str, origin: str) -> str:
    value = values.get(key)
    if not isinstance(value, str) or not value.strip():
        raise SkillError(f"{origin}: '{key}' must be a single-line value")
    return value.strip()


def _listing(values: dict[str, str | list[str]], key: str, origin: str) -> list[str]:
    value = values.get(key, [])
    if isinstance(value, str) or not all(isinstance(item, str) for item in value):
        raise SkillError(f"{origin}: '{key}' must be a list")
    return value


def _triggers(values: dict[str, str | list[str]], origin: str) -> tuple[re.Pattern[str], ...]:
    items = _listing(values, "triggers", origin)
    if len(items) > MAX_TRIGGERS:
        raise SkillError(f"{origin}: at most {MAX_TRIGGERS} triggers are supported")
    compiled = []
    for item in items:
        if not item or len(item) > MAX_TRIGGER:
            raise SkillError(f"{origin}: a trigger must be 1 to {MAX_TRIGGER} characters")
        try:
            compiled.append(re.compile(item, re.IGNORECASE))
        except re.error as error:
            raise SkillError(f"{origin}: invalid trigger {item!r}: {error}") from None
    return tuple(compiled)


def _tools(values: dict[str, str | list[str]], origin: str) -> tuple[str, ...]:
    items = _listing(values, "tools", origin)
    if len(items) > MAX_TOOLS:
        raise SkillError(f"{origin}: at most {MAX_TOOLS} declared tools are supported")
    for item in items:
        if not TOOL.fullmatch(item) or len(item) > 128:
            raise SkillError(f"{origin}: invalid tool id {item!r}")
    return tuple(items)


def _resources(directory: Path) -> tuple[str, ...]:
    found = []
    for path in sorted(directory.rglob("*")):
        relative = path.relative_to(directory)
        if not path.is_file() or relative.as_posix() == SKILL_FILE:
            continue
        if any(part.startswith(".") for part in relative.parts):
            continue
        found.append(relative.as_posix())
    return tuple(found[:MAX_RESOURCES])


def load_skill(directory: str | Path) -> Skill:
    """Load one skill directory without importing or running anything it holds."""

    folder = Path(directory)
    path = folder / SKILL_FILE
    if not path.is_file():
        raise SkillError(f"{folder}: no {SKILL_FILE} file")
    size = path.stat().st_size
    if size > MAX_FILE_BYTES:
        raise SkillError(f"{path}: {SKILL_FILE} is larger than {MAX_FILE_BYTES} bytes")
    origin = path.as_posix()
    values, instructions = parse_frontmatter(path.read_text(encoding="utf-8"), origin=origin)
    unknown = sorted(set(values) - SUPPORTED_KEYS)
    if unknown:
        raise SkillError(f"{origin}: unsupported key '{unknown[0]}'")
    name = _text(values, "name", origin)
    if not NAME.fullmatch(name):
        raise SkillError(f"{origin}: invalid name {name!r}")
    description = _text(values, "description", origin)
    if len(description) > MAX_DESCRIPTION:
        raise SkillError(f"{origin}: the description is longer than {MAX_DESCRIPTION} characters")
    if not instructions:
        raise SkillError(f"{origin}: the instructions are empty")
    if len(instructions) > MAX_INSTRUCTIONS:
        raise SkillError(f"{origin}: the instructions are longer than {MAX_INSTRUCTIONS} characters")
    return Skill(
        name=name,
        description=description,
        instructions=instructions,
        triggers=_triggers(values, origin),
        tools=_tools(values, origin),
        resources=_resources(folder),
    )


@dataclass(frozen=True)
class SkillCatalog:
    """The loaded skills of one root folder, matched by their triggers."""

    skills: tuple[Skill, ...] = ()

    @classmethod
    def load(cls, root: str | Path) -> "SkillCatalog":
        directory = Path(root)
        if not directory.is_dir():
            raise SkillError(f"{directory}: the skill root is not a directory")
        skills = [
            load_skill(child)
            for child in sorted(directory.iterdir())
            if child.is_dir() and not child.name.startswith(".") and (child / SKILL_FILE).is_file()
        ]
        if not skills:
            raise SkillError(f"{directory}: no skill folder with a {SKILL_FILE} file")
        names = [skill.name for skill in skills]
        if len(set(names)) != len(names):
            raise SkillError(f"{directory}: duplicate skill names")
        return cls(tuple(sorted(skills, key=lambda skill: skill.name)))

    def match(self, text: str) -> list[Skill]:
        ranked = sorted(
            ((skill.matches(text), skill) for skill in self.skills),
            key=lambda pair: (-pair[0], pair[1].name),
        )
        return [skill for hits, skill in ranked if hits]

    def fragments(self, text: str, limit: int = 3) -> list[str]:
        if limit < 1:
            raise ValueError("The fragment limit must be positive")
        return [skill.instructions for skill in self.match(text)[:limit]]

    def describe(self) -> list[dict]:
        return [skill.describe() for skill in self.skills]
