"""Resolve canonical ``BIFLOK_*`` environment settings."""

from collections.abc import Mapping

PREFIX = "BIFLOK_"


def resolve_setting(source: Mapping[str, str], suffix: str, default: str | None = None) -> str | None:
    """Return one canonical ``BIFLOK_<SUFFIX>`` value, or the supplied default."""
    return source.get(PREFIX + suffix, default)


def resolve_environment(source: Mapping[str, str], *, warn: bool = False) -> dict[str, str]:
    """Return a copy of the process environment; retired prefix families are not read."""
    return dict(source)
