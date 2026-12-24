"""The ``http`` probe kind: status, body hash, HTML selector, JSON path or regex."""

from __future__ import annotations

from dataclasses import dataclass, field
from hashlib import sha256
from html.parser import HTMLParser
import json
import re
from typing import Any

import httpx

from ...schema import ProbeSpec
from ..base import Change, Observation, ProbeContext
from ..rate import RateLimit
from .common import safe_get, shown, truncated

VOID_TAGS = frozenset({
    "area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta",
    "param", "source", "track", "wbr",
})
SKIP_TEXT_TAGS = frozenset({"script", "style", "noscript", "template", "svg", "iframe"})
_SIMPLE_SELECTOR = re.compile(
    r"^(?P<tag>[a-zA-Z][a-zA-Z0-9-]*|\*)?(?P<rest>(?:[#.][A-Za-z0-9_-]+)*)$"
)
_SIMPLE_PART = re.compile(r"([#.])([A-Za-z0-9_-]+)")


@dataclass
class _Node:
    tag: str
    attrs: dict[str, str]
    parent: _Node | None = None
    children: list[_Node] = field(default_factory=list)
    text_parts: list[str] = field(default_factory=list)

    def text(self) -> str:
        chunks = list(self.text_parts)
        for child in self.children:
            chunks.append(child.text())
        return " ".join(" ".join(chunks).split())


class _TreeBuilder(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = _Node("#document", {})
        self.nodes: list[_Node] = []
        self.stack: list[_Node] = [self.root]

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.casefold()
        attributes = {name.casefold(): value or "" for name, value in attrs}
        node = _Node(tag, attributes, parent=self.stack[-1])
        self.stack[-1].children.append(node)
        self.nodes.append(node)
        if tag not in VOID_TAGS:
            self.stack.append(node)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.casefold()
        attributes = {name.casefold(): value or "" for name, value in attrs}
        node = _Node(tag, attributes, parent=self.stack[-1])
        self.stack[-1].children.append(node)
        self.nodes.append(node)

    def handle_endtag(self, tag: str) -> None:
        tag = tag.casefold()
        if tag in VOID_TAGS:
            return
        for index in range(len(self.stack) - 1, 0, -1):
            if self.stack[index].tag == tag:
                del self.stack[index:]
                return

    def handle_data(self, data: str) -> None:
        if not self.stack:
            return
        if any(node.tag in SKIP_TEXT_TAGS for node in self.stack):
            return
        self.stack[-1].text_parts.append(data)


def _parse_simple(part: str) -> tuple[str | None, str | None, set[str]]:
    match = _SIMPLE_SELECTOR.fullmatch(part)
    if match is None:
        raise ValueError(f"Unsupported CSS selector {part!r}")
    tag = match.group("tag")
    identifier: str | None = None
    classes: set[str] = set()
    for kind, value in _SIMPLE_PART.findall(match.group("rest") or ""):
        if kind == "#":
            identifier = value
        else:
            classes.add(value)
    return (None if tag in (None, "*") else tag.casefold()), identifier, classes


def _parse_selector(selector: str) -> list[tuple[str | None, str | None, str | None, set[str]]]:
    tokens = re.findall(r">|\S+", selector.strip())
    if not tokens or tokens[0] == ">":
        raise ValueError("Unsupported CSS selector")
    parts: list[tuple[str | None, str | None, str | None, set[str]]] = []
    pending: str | None = None
    for token in tokens:
        if token == ">":
            if pending == ">" or not parts:
                raise ValueError("Unsupported CSS selector")
            pending = ">"
            continue
        tag, identifier, classes = _parse_simple(token)
        relation = None if not parts else (pending or " ")
        parts.append((relation, tag, identifier, classes))
        pending = None
    if pending == ">":
        raise ValueError("Unsupported CSS selector")
    return parts

def _matches(node: _Node, tag: str | None, identifier: str | None, classes: set[str]) -> bool:
    if node.tag == "#document":
        return False
    if tag is not None and node.tag != tag:
        return False
    if identifier is not None and node.attrs.get("id") != identifier:
        return False
    if classes:
        own = set(node.attrs.get("class", "").split())
        if not classes <= own:
            return False
    return True


def _matches_chain(
    node: _Node,
    parts: list[tuple[str | None, str | None, str | None, set[str]]],
    index: int,
) -> bool:
    relation, tag, identifier, classes = parts[index]
    if not _matches(node, tag, identifier, classes):
        return False
    if index == 0:
        return True
    parent = node.parent
    if relation == ">":
        return parent is not None and parent.tag != "#document" and _matches_chain(parent, parts, index - 1)
    while parent is not None and parent.tag != "#document":
        if _matches_chain(parent, parts, index - 1):
            return True
        parent = parent.parent
    return False


def select_text(html: str, selector: str) -> str | None:
    """Extract the first element matching a pragmatic CSS selector subset.

    Supported: tag, ``#id``, ``.class``, ``tag.class``, composite ``tag#id.a.b`` and
    descendant (space) or child (``>``) chains. Pseudo-classes and attribute selectors
    are not supported.
    """
    parts = _parse_selector(selector)
    builder = _TreeBuilder()
    builder.feed(html)
    builder.close()
    for node in builder.nodes:
        if _matches_chain(node, parts, len(parts) - 1):
            return node.text()
    return None


_JSON_TOKEN = re.compile(r"[^.\[]+|\[[^\]]*\]")


def parse_json_path(path: str) -> list[str | int]:
    """Parse dotted keys with optional numeric indexes, e.g. ``info.version`` or ``items.0.name``.

    Bracket forms are accepted too: ``items[0].name`` and ``["odd.key"]``.
    """
    text = path.strip()
    if not text:
        raise ValueError("A JSON path may not be blank")
    tokens: list[str | int] = []
    position = 0
    length = len(text)
    while position < length:
        character = text[position]
        if character == ".":
            position += 1
            if position >= length or text[position] == ".":
                raise ValueError(f"Invalid JSON path {path!r}")
            continue
        if character == "[":
            end = text.find("]", position + 1)
            if end < 0:
                raise ValueError(f"Invalid JSON path {path!r}")
            inner = text[position + 1:end].strip()
            if len(inner) >= 2 and inner[0] == inner[-1] and inner[0] in "\"'":
                tokens.append(inner[1:-1])
            else:
                try:
                    index = int(inner)
                except ValueError:
                    raise ValueError(f"Invalid JSON path {path!r}") from None
                if index < 0:
                    raise ValueError(f"Invalid JSON path {path!r}")
                tokens.append(index)
            position = end + 1
            continue
        match = _JSON_TOKEN.match(text, position)
        if match is None:
            raise ValueError(f"Invalid JSON path {path!r}")
        token = match.group(0).strip()
        if not token:
            raise ValueError(f"Invalid JSON path {path!r}")
        tokens.append(int(token) if token.isdigit() else token)
        position = match.end()
    if not tokens:
        raise ValueError(f"Invalid JSON path {path!r}")
    return tokens


def extract_json_path(data: Any, path: str) -> Any:
    current = data
    for token in parse_json_path(path):
        if isinstance(token, int):
            if isinstance(current, list):
                if token >= len(current):
                    raise LookupError(f"JSON path {path!r} was not found.")
                current = current[token]
            elif isinstance(current, dict) and str(token) in current:
                current = current[str(token)]
            else:
                raise LookupError(f"JSON path {path!r} was not found.")
        else:
            if not isinstance(current, dict) or token not in current:
                raise LookupError(f"JSON path {path!r} was not found.")
            current = current[token]
    return current


class HttpKind:
    name = "http"
    spec = ProbeSpec
    rate = RateLimit(calls=30, per_seconds=3600, scope="host")

    async def fetch(self, spec: ProbeSpec, http: httpx.AsyncClient, ctx: ProbeContext) -> Observation:
        assert spec.url is not None and spec.mode is not None
        fetched = await safe_get(
            http, spec.url, ctx=ctx, require_success=spec.mode != "status",
        )
        if spec.mode == "status":
            return Observation(
                value={"status": fetched.status_code},
                display=f"HTTP {fetched.status_code}",
            )
        if spec.mode == "hash":
            digest = sha256(fetched.body).hexdigest()
            return Observation(
                value={"sha256": digest},
                display=f"sha256 {digest[:12]}…",
            )
        if spec.mode == "selector":
            assert spec.selector is not None
            text = select_text(fetched.text, spec.selector)
            if text is None:
                raise LookupError(f"Selector {spec.selector!r} matched nothing on the page.")
            return Observation(
                value={"text": text},
                display=truncated(text, 160) or "(empty)",
            )
        if spec.mode == "json_path":
            assert spec.json_path is not None
            value = extract_json_path(fetched.json(), spec.json_path)
            return Observation(
                value={"value": value},
                display=shown(value, 160),
            )
        assert spec.pattern is not None
        try:
            pattern = re.compile(spec.pattern)
        except re.error as error:
            raise LookupError(f"Invalid regular expression: {error}") from None
        match = pattern.search(fetched.text)
        if match is None:
            value: str | None = None
            display = "no match"
        else:
            value = match.group(1) if match.groups() else match.group(0)
            display = f"match: {truncated(value or '', 140)}"
        return Observation(value={"match": value}, display=display)

    def compare(
        self, before: dict[str, Any] | None, after: dict[str, Any], spec: ProbeSpec,
    ) -> Change | None:
        if spec.mode == "status":
            previous = before.get("status") if before is not None else None
            current = after.get("status")
            if before is not None and previous == current:
                return None
            return Change(
                before=dict(before) if before is not None else None,
                after=after,
                summary=f"HTTP status: {previous} → {current}",
            )
        if spec.mode == "hash":
            previous = before.get("sha256") if before is not None else None
            current = after.get("sha256")
            if before is not None and previous == current:
                return None
            return Change(
                before=dict(before) if before is not None else None,
                after=after,
                summary=(
                    f"Body hash changed: {str(previous)[:12]} → {str(current)[:12]}"
                ),
            )
        if spec.mode == "selector":
            previous = before.get("text") if before is not None else None
            current = after.get("text")
            if before is not None and previous == current:
                return None
            return Change(
                before=dict(before) if before is not None else None,
                after=after,
                summary=f"Text changed: {shown(previous, 80)} → {shown(current, 80)}",
            )
        if spec.mode == "json_path":
            previous = before.get("value") if before is not None else None
            current = after.get("value")
            if before is not None and previous == current:
                return None
            path = spec.json_path or "value"
            return Change(
                before=dict(before) if before is not None else None,
                after=after,
                summary=f"{path}: {shown(previous)} → {shown(current)}",
            )
        previous = before.get("match") if before is not None else None
        current = after.get("match")
        if before is not None and previous == current:
            return None
        return Change(
            before=dict(before) if before is not None else None,
            after=after,
            summary=f"Match: {shown(previous)} → {shown(current)}",
        )


KIND = HttpKind()

__all__ = [
    "KIND",
    "HttpKind",
    "extract_json_path",
    "parse_json_path",
    "select_text",
]
