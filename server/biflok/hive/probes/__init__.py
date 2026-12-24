"""Probe registry and shared probe types."""

from __future__ import annotations

from .base import Change, Observation, ProbeContext, ProbeKind
from .rate import ProbeDeferred, RateLimit, RATE_LIMITER, TokenBucket, check, reset

KINDS: dict[str, ProbeKind] = {}


def register(kind: ProbeKind) -> ProbeKind:
    """Register one probe kind under its ``name`` (later kinds replace an earlier one)."""
    KINDS[kind.name] = kind
    return kind


def get(name: str) -> ProbeKind | None:
    return KINDS.get(name)


# Register the built-in probe kinds when the probes package is imported. The import sits
# after the registry helpers above so the kinds package can call ``register``.
from . import kinds as _kinds  # noqa: E402,F401


__all__ = [
    "Change",
    "KINDS",
    "Observation",
    "ProbeContext",
    "ProbeDeferred",
    "ProbeKind",
    "RATE_LIMITER",
    "RateLimit",
    "TokenBucket",
    "check",
    "get",
    "register",
    "reset",
]
