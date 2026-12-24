"""In-process token buckets for probe rate limits (G14).

Buckets are keyed by ``(kind, host)`` for per-host limits and by ``(kind, "*")`` for global
limits. Exceeding a bucket raises :class:`ProbeDeferred`; the runner records the tick as a
skipped run with that reason instead of calling the probe or the model.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal
import time


@dataclass(frozen=True)
class RateLimit:
    """How many calls one probe kind may make per window for a host or globally."""

    calls: int
    per_seconds: float
    scope: Literal["host", "global"] = "host"

    def __post_init__(self) -> None:
        if self.calls < 1:
            raise ValueError("A probe rate limit needs at least one call")
        if self.per_seconds <= 0:
            raise ValueError("A probe rate limit needs a positive window")


class ProbeDeferred(Exception):
    """The probe was skipped because its rate bucket has no token right now."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class TokenBucket:
    """A small in-process token bucket with an injectable clock for tests."""

    def __init__(self, clock: Callable[[], float] | None = None) -> None:
        self._clock = clock or time.monotonic
        self._buckets: dict[tuple[str, str], tuple[float, float]] = {}

    @staticmethod
    def _key(rate: RateLimit, kind: str, host: str) -> tuple[str, str]:
        return kind, "*" if rate.scope == "global" else (host or "*")

    def check(
        self, rate: RateLimit, kind: str, host: str = "", *, now: float | None = None,
    ) -> None:
        current = self._clock() if now is None else float(now)
        key = self._key(rate, kind, host)
        tokens, last = self._buckets.get(key, (float(rate.calls), current))
        elapsed = max(0.0, current - last)
        tokens = min(float(rate.calls), tokens + elapsed * rate.calls / rate.per_seconds)
        if tokens < 1.0:
            self._buckets[key] = (tokens, current)
            wait = (1.0 - tokens) * rate.per_seconds / rate.calls
            raise ProbeDeferred(
                f"Probe {kind!r} is rate limited; retry in about {max(1, round(wait))} seconds."
            )
        self._buckets[key] = (tokens - 1.0, current)

    def reset(self, kind: str | None = None, host: str | None = None) -> None:
        if kind is None:
            self._buckets.clear()
            return
        for key in [item for item in self._buckets if item[0] == kind]:
            if host is None or key[1] in {host, "*"}:
                self._buckets.pop(key, None)


RATE_LIMITER = TokenBucket()


def check(rate: RateLimit, kind: str, host: str = "", *, now: float | None = None) -> None:
    """Consume one token for this probe kind/host or raise :class:`ProbeDeferred`."""
    RATE_LIMITER.check(rate, kind, host, now=now)


def reset(kind: str | None = None, host: str | None = None) -> None:
    """Clear rate buckets (used by tests between cases)."""
    RATE_LIMITER.reset(kind, host)
