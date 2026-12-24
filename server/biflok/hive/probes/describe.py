"""Field and rate descriptors for the built-in probe kinds.

The console editor and the blueprint picker render a probe form from these descriptors
instead of hard-coding each kind's fields. ``probe.kinds`` returns the full list and the
probe blueprints embed a small ``{kind, fields}`` template built from the same helpers.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from . import KINDS

FIELD_KINDS = frozenset({"text", "url", "number", "select"})


def field(
    name: str,
    label: str,
    kind: str,
    *,
    options: Iterable[str] | None = None,
) -> dict[str, Any]:
    """One form field descriptor: ``{name, label, kind}`` plus ``options`` for a select."""
    if kind not in FIELD_KINDS:
        raise ValueError(f"Unknown probe field kind {kind!r}")
    descriptor: dict[str, Any] = {"name": name, "label": label, "kind": kind}
    if options is not None:
        descriptor["options"] = list(options)
    return descriptor


def _fields(*items: dict[str, Any]) -> tuple[dict[str, Any], ...]:
    return tuple(items)


KIND_FIELDS: dict[str, tuple[dict[str, Any], ...]] = {
    "http": _fields(
        field("url", "URL", "url"),
        field(
            "mode", "Check", "select",
            options=["status", "hash", "selector", "json_path", "regex"],
        ),
        field("selector", "CSS selector", "text"),
        field("json_path", "JSON path", "text"),
        field("pattern", "Regex pattern", "text"),
    ),
    "rss": _fields(
        field("url", "Feed URL", "url"),
    ),
    "github_release": _fields(
        field("repo", "Repository", "text"),
        field("include_prereleases", "Include prereleases", "select", options=["false", "true"]),
    ),
    "pypi": _fields(
        field("package", "Package", "text"),
    ),
    "npm": _fields(
        field("package", "Package", "text"),
    ),
    "docker_tag": _fields(
        field("image", "Docker image (namespace/name)", "text"),
        field("tag_pattern", "Tag pattern", "text"),
    ),
    "ha_state": _fields(
        field("entity_id", "Home Assistant entity id", "text"),
        field("attribute", "Attribute (optional)", "text"),
    ),
    "syndex": _fields(
        field("query", "Query", "select", options=["incidents", "health"]),
        field("filter", "Filter (optional)", "text"),
    ),
}


def copy_fields(fields: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """A JSON-ready copy of field descriptors (options lists copied too)."""
    copied: list[dict[str, Any]] = []
    for item in fields:
        descriptor = dict(item)
        if "options" in descriptor:
            descriptor["options"] = list(descriptor["options"])
        copied.append(descriptor)
    return copied


def fields_for(kind: str) -> list[dict[str, Any]]:
    """The field descriptors for one built-in probe kind (empty for an unknown kind)."""
    return copy_fields(KIND_FIELDS.get(kind, ()))


def template(kind: str, names: Iterable[str], **fixed: Any) -> dict[str, Any]:
    """A blueprint probe template with the named kind fields and any fixed values."""
    wanted = list(names)
    by_name = {item["name"]: item for item in KIND_FIELDS.get(kind, ())}
    fields = [by_name[name] for name in wanted if name in by_name]
    data: dict[str, Any] = {"kind": kind}
    data.update(fixed)
    data["fields"] = copy_fields(fields)
    return data


def describe_kinds() -> list[dict[str, Any]]:
    """Every registered probe kind with its form fields and rate limit."""
    described: list[dict[str, Any]] = []
    for name, kind in KINDS.items():
        rate = kind.rate
        described.append({
            "name": name,
            "fields": fields_for(name),
            "rate": {
                "calls": rate.calls,
                "per_seconds": rate.per_seconds,
                "scope": rate.scope,
            },
        })
    return described


__all__ = [
    "FIELD_KINDS",
    "KIND_FIELDS",
    "copy_fields",
    "describe_kinds",
    "field",
    "fields_for",
    "template",
]
