"""Health bee (Hale): models first (HB-02), then store, client, routines and the API.

The package holds the deterministic code around the HealthHub connection and the
routine worker, as ``health-bee-plan/README.md`` decides. This module re-exports the
shapes in :mod:`models` so callers import from ``biflok.health`` and do not depend on
file layout; later tickets add ``store``, ``client``, ``routines`` and ``api`` beside it.
"""

from . import models
from .models import (
    INSIGHT_TABS,
    MAX_ACTIVE_PRINCIPLES,
    MAX_DOCUMENT_BYTES,
    MAX_PRINCIPLE_RULES,
    ROUTINE_CONFIG,
    ROUTINE_DEFAULTS,
    ActivePrincipleInput,
    ActivePrinciplesUpdate,
    FactCreate,
    FactUpdate,
    GoalCreate,
    GoalUpdate,
    HealthDocument,
    HealthFact,
    HealthGoal,
    HealthPrinciple,
    HealthProfile,
    HealthRoutine,
    KnowledgeChunk,
    PersonPrinciple,
    PrincipleCreate,
    PrincipleDraftRequest,
    PrincipleRule,
    PrincipleSource,
    PrincipleUpdate,
    ProfileUpdate,
    RoutineDefault,
    RoutineRun,
    RoutineRunRequest,
    RoutineUpdate,
    parse_routine_config,
)
