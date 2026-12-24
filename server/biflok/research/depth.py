"""Depth presets for deep research: query, source, model and time caps."""

from __future__ import annotations

from dataclasses import dataclass

MAX_SUB_QUESTIONS = 6
MAX_QUERIES = 12


@dataclass(frozen=True)
class Preset:
    queries: int
    sources_fetched: int
    sources_used: int
    model_calls: int
    seconds: float


DEPTHS: dict[str, Preset] = {
    "quick": Preset(queries=3, sources_fetched=5, sources_used=3, model_calls=10, seconds=90),
    "normal": Preset(queries=6, sources_fetched=12, sources_used=8, model_calls=25, seconds=300),
    "deep": Preset(queries=12, sources_fetched=30, sources_used=20, model_calls=60, seconds=900),
}


def preset(depth: str) -> Preset:
    try:
        return DEPTHS[depth]
    except KeyError:
        raise ValueError(f"Unknown research depth {depth!r}") from None
