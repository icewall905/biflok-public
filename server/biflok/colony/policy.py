"""Pure checks for colony identity, provider routing and evidence (SOL-14)."""

from typing import Literal
from uuid import UUID

from ..identity import Principal
from .schema import compact_json

DataClass = Literal["public", "owner_private", "restricted"]
ProviderClass = Literal["unapproved", "local_approved", "public_only_approved"]
EvidenceSource = Literal["public_search", "public_fetch"]
MAX_EVIDENCE_BYTES = 4096


def may_admit(principal: Principal | None) -> bool:
    """Check a principal freshly resolved from an enabled console profile."""
    return (
        principal is not None
        and bool(principal.person_key)
        and principal.source == "console_user"
        and principal.trust == "verified"
        and principal.kind == "adult"
        and not principal.shared
        and not principal.sticky
    )


def may_access(principal: Principal | None, *, owner_key: str) -> bool:
    """Apply the same identity gate to an owner-scoped mission."""
    return principal is not None and principal.person_key == owner_key and may_admit(principal)


def provider_allows(data_class: DataClass, provider_class: ProviderClass) -> bool:
    """Only public input is eligible in the first executable candidate."""
    return data_class == "public" and provider_class in ("local_approved", "public_only_approved")


def evidence_message(
    *,
    mission_id: UUID,
    evidence_mission_id: UUID,
    evidence_id: UUID,
    source: EvidenceSource,
    text: str,
) -> str:
    """Encode one server-attributed public result as inert JSON data."""
    if (
        not isinstance(mission_id, UUID)
        or not isinstance(evidence_mission_id, UUID)
        or not isinstance(evidence_id, UUID)
        or mission_id != evidence_mission_id
        or not isinstance(source, str)
        or source not in ("public_search", "public_fetch")
        or not isinstance(text, str)
    ):
        raise ValueError("Invalid colony evidence")
    try:
        size = len(text.encode("utf-8"))
    except UnicodeEncodeError:
        raise ValueError("Invalid colony evidence") from None
    if not 1 <= size <= MAX_EVIDENCE_BYTES:
        raise ValueError("Invalid colony evidence")
    return compact_json({
        "kind": "evidence",
        "evidence_id": str(evidence_id),
        "source": source,
        "text": text,
    }).decode("utf-8")
