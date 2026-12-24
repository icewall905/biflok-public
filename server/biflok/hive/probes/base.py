"""Probe engine foundations: observations, changes and the kind protocol.

A probe is a model-free first stage of an automation. Each concrete kind says how to
fetch one observation, how to compare it with the stored one and what rate limit applies.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol

import httpx
from pydantic import BaseModel

from .rate import RateLimit


@dataclass(frozen=True)
class Observation:
    """One probe reading: the canonical value and a one-line description for people."""

    value: dict[str, Any]
    display: str


@dataclass(frozen=True)
class Change:
    """A meaningful difference between the stored value and the new observation."""

    before: dict[str, Any] | None
    after: dict[str, Any]
    summary: str


@dataclass
class ProbeContext:
    """What a probe fetch may consult, besides the HTTP client it is handed.

    Concrete kinds must never embed credentials: settings-store keys are referenced by name
    and resolved through the runtime's state/settings/secret box.
    """

    state: Any = None
    automation: Any = None
    person_key: str | None = None
    engine: Any = None
    settings: Any = None
    secret_box: Any = None
    now: datetime | None = None
    extra: dict[str, Any] = field(default_factory=dict)


class ProbeKind(Protocol):
    """One registered probe kind: its definition model, rate limit and pure hooks."""

    name: str
    spec: type[BaseModel]
    rate: RateLimit

    async def fetch(
        self, spec: Any, http: httpx.AsyncClient, ctx: ProbeContext,
    ) -> Observation: ...

    def compare(
        self, before: dict[str, Any] | None, after: dict[str, Any], spec: Any,
    ) -> Change | None: ...
