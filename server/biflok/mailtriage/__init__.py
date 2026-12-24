"""Mail triage (the Postmaster bee): models, constants and later the pipeline.

The package holds deterministic code around one structured model call, as
``mail-bee-plan/README.md`` decides. This module re-exports the shapes in :mod:`models` so
callers import from ``biflok.mailtriage`` and do not depend on file layout.
"""

from . import worker as _worker
from .models import (
    CATEGORIES,
    CLAIM_STALE_MINUTES,
    DEFAULT_CRITERIA,
    DEFAULT_IMPORTANT_RULES,
    DEFAULT_NOT_IMPORTANT_RULES,
    EXCERPT_CHARS,
    MAX_PER_TICK,
    Classification,
    Decision,
    ExtractedMail,
    ItemDetail,
    ItemSummary,
    Overview,
    Profile,
    ProfileCreate,
    ProfileUpdate,
    Rule,
    TestResult,
)


async def run(engine, stopping, state) -> None:
    """Start the Postmaster's background loop (MT-16); see :func:`worker.run`."""
    await _worker.run(engine, stopping, state)


__all__ = [
    "CATEGORIES",
    "CLAIM_STALE_MINUTES",
    "DEFAULT_CRITERIA",
    "DEFAULT_IMPORTANT_RULES",
    "DEFAULT_NOT_IMPORTANT_RULES",
    "EXCERPT_CHARS",
    "MAX_PER_TICK",
    "Classification",
    "Decision",
    "ExtractedMail",
    "ItemDetail",
    "ItemSummary",
    "Overview",
    "Profile",
    "ProfileCreate",
    "ProfileUpdate",
    "Rule",
    "TestResult",
    "run",
]
