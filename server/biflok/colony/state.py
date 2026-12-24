"""Pure lifecycle decisions for a mission and its current plan (SOL-11)."""

from collections.abc import Sequence
from datetime import datetime, timedelta

from .schema import ASSIGNMENT_TERMINAL, MISSION_TERMINAL, AssignmentStatus, MissionStatus


def assignment_readiness(
    status: AssignmentStatus,
    dependencies: Sequence[AssignmentStatus],
    *,
    cancelled: bool = False,
    expired: bool = False,
    retry_due: bool = False,
) -> AssignmentStatus:
    if status in ASSIGNMENT_TERMINAL or status == "running":
        return status
    if cancelled:
        return "cancelled"
    if expired:
        return "timed_out"
    if any(item in ASSIGNMENT_TERMINAL and item != "succeeded" for item in dependencies):
        return "blocked"
    if status == "retryable" and not retry_due:
        return status
    if all(item == "succeeded" for item in dependencies):
        return "ready"
    return "queued"


def mission_completion(
    status: MissionStatus,
    assignments: Sequence[tuple[bool, AssignmentStatus]],
    *,
    cancelled: bool = False,
    expired: bool = False,
    has_usable_finding: bool = False,
) -> MissionStatus:
    if status in MISSION_TERMINAL:
        return status
    if any(item == "running" for _, item in assignments):
        return "running"
    if cancelled:
        return "cancelled"
    if expired:
        return "timed_out"
    if status == "awaiting_approval" or not assignments:
        return status
    if any(item not in ASSIGNMENT_TERMINAL for _, item in assignments):
        return status
    required = [item for is_required, item in assignments if is_required]
    if not required:
        return "failed"
    if all(item == "succeeded" for item in required):
        return "succeeded"
    return "partial" if has_usable_finding else "failed"


def retry_ready_at(*, failed_attempt: int, now: datetime, deadline_at: datetime) -> datetime | None:
    if failed_attempt not in (1, 2):
        return None
    ready = now + timedelta(seconds=1 if failed_attempt == 1 else 3)
    return ready if ready < deadline_at else None
