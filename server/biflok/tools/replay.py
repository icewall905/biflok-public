"""Use routed intents to test policy against disposable, in-memory tools."""

from dataclasses import replace
import secrets
from uuid import uuid4

from pydantic import BaseModel, Field

from ..routing.engine import RouteResult, Router, RoutingInput
from .execution import Budget, Decision, Executor
from .fixtures import FIXTURE_TARGETS, PRINCIPAL, ROUTE_TO_TOOL, FixtureProviders
from .ledger import MemoryLedger
from .policy import Actor, Approvals, Context, action_key
from .registry import Role


class ReplayRequest(BaseModel):
    utterance: str = Field(max_length=8192)
    role: Role = "anonymous"
    trusted_identity: bool = True
    allow_writes: bool = False
    allow_target: bool = True
    deny_target: bool = False
    confirm: bool = False
    attempts: int = Field(default=1, ge=1, le=3)
    # The satellite the voice spoke at, and the household-control switch, which are the two
    # things that let a voice nobody named work the room in the live pipeline.
    satellite: str | None = Field(default=None, max_length=255)
    household_control: bool = True


def actor_for(principal: str | None, request: ReplayRequest) -> str | None:
    """Who acts, read the way ``pipeline.actor_id`` reads a live turn.

    A person the fixture knows acts as themselves. A voice nobody named acts for the satellite
    it stands at, while household control is on: that is the id the ledger records live, and
    without it a room's own lamp write would have nobody to attribute it to. A caller with no
    name and no satellite keeps no id, so the executor refuses the write instead.
    """
    if principal is not None:
        return principal
    return f"household:{request.satellite}" if request.satellite and request.household_control else None


class ReplayResult(BaseModel):
    route: RouteResult
    decisions: list[Decision]
    proposed_tool: str | None = None
    provider_writes: int


async def replay(request: ReplayRequest) -> ReplayResult:
    fixture = FixtureProviders()
    claimed_user = PRINCIPAL if request.role != "anonymous" else None
    principal = claimed_user if request.trusted_identity else None
    route = await Router(fixture.catalog()).route(
        RoutingInput(text=request.utterance, area="fixture", user_id=claimed_user,
                     satellite_id=request.satellite),
        trusted_user_id=principal,
    )
    candidate = route.candidate
    if candidate is None:
        return ReplayResult(route=route, decisions=[], provider_writes=0)
    name = ROUTE_TO_TOOL.get(candidate.operation)
    target = candidate.target or FIXTURE_TARGETS.get(candidate.operation)
    if name is None or target is None:
        return ReplayResult(route=route, decisions=[], provider_writes=0)

    registry = fixture.registry()
    payload = dict(candidate.parameters)
    # A context-target write names the person asking, not an entity, so it takes no target.
    if "entity_id" in registry.tools[name].arguments.model_fields:
        payload = {"entity_id": target, **payload}
    approvals = Approvals(secrets.token_bytes(32))
    context = Context(
        uuid4(), Actor(actor_for(principal, request), request.role),
        allow_writes=request.allow_writes,
        allowed_targets=frozenset({target}) if request.allow_target else frozenset(),
        denied_targets=frozenset({target}) if request.deny_target else frozenset(),
    )
    if request.confirm:
        context = replace(context, confirmation=approvals.issue(action_key(context, name, payload)))
    executor = Executor(registry, MemoryLedger(), approvals)
    budget = Budget()
    decisions = [await executor.invoke(name, payload, context, budget) for _ in range(request.attempts)]
    return ReplayResult(route=route, proposed_tool=name, decisions=decisions, provider_writes=fixture.writes)
