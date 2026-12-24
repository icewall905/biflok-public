"""Pure action identity and ledger reconciliation for the colony dispatcher."""

from hashlib import sha256
from typing import Any
from uuid import UUID

from ..tools.ledger import Status
from .schema import ProposalStatus, compact_json


def action_id(*, mission_id: UUID, proposal_id: UUID) -> str:
    """Keep the same ledger key for this immutable proposal across attempts."""
    return sha256(compact_json(["colony-action-v1", str(mission_id), str(proposal_id)])).hexdigest()


def approval_fingerprint(
    *,
    session_id: str,
    owner_key: str,
    mission_id: UUID,
    proposal_id: UUID,
    tool_id: str,
    target: str,
    arguments: dict[str, Any],
) -> str:
    """Bind the existing short-lived approval proof to one canonical action."""
    return sha256(compact_json([
        "colony-approval-v1", session_id, owner_key, str(mission_id), str(proposal_id),
        tool_id, target, arguments,
    ])).hexdigest()


def claim_eligible(
    *,
    proposal_status: ProposalStatus,
    ledger_status: Status | None,
    planning: bool,
    execution: bool,
    live_actions: bool,
    approved_now: bool,
) -> bool:
    """Preflight only. The runtime must still win the unique durable claim."""
    return (
        proposal_status == "awaiting_approval"
        and ledger_status is None
        and planning
        and execution
        and live_actions
        and approved_now
    )


def reconcile_proposal(
    proposal_status: ProposalStatus, *, ledger_status: Status | None,
) -> ProposalStatus:
    """Reflect a canonical outcome without treating an incomplete effect as retriable."""
    if proposal_status not in ("proposed", "awaiting_approval"):
        return proposal_status
    if ledger_status == "applied":
        return "applied"
    if ledger_status in ("unverified", "refused", "uncertain"):
        return "uncertain"
    return proposal_status
