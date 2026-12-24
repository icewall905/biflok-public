"""Persisted idempotency namespace prefixes kept unchanged across product renames.

The UUIDv5 inputs below are already stored in rows and active retries. Changing them would
break the deduplication fence and replay across builds, so they remain historical persisted
identifiers rather than active product aliases.
"""

COLONY_SHADOW = "retinue:colony-shadow:"
MATRIX_RESEARCH = "retinue:matrix-research:"
PLANNER_SNOOZE = "retinue:planner-snooze:"
WEB_RESEARCH = "retinue:web-research:"
PROACTIVE_PREFIX = "retinue"
