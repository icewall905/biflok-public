"""Named tool packs: seeded, editable bundles of bee tool grants.

A bee's effective grants are the union of its pack's grants and its own extra
``tool_grants`` (see :func:`biflok.hive.bees.effective_grants`). Pack writes are
``definition_revisions`` rows of kind ``pack`` with optimistic ``base_rev``.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from . import revisions
from .context import CallContext
from .revisions import Author, Conflict, Saved
from .schema import MAX_DESCRIPTION_CHARS, MAX_NAME_CHARS, MAX_TOOLS
from .schema import _validate_grant_pattern, _validate_unique, reject_secrets

PACK_FIELDS = "id, name, description, grants, seeded_from, rev, created_at, updated_at"
ROLE_FIELDS = "id, name, mascot, accent, default_prompt"


class PackNotFound(LookupError):
    pass


class PackConflict(ValueError):
    """Raised when the pack row moved while a revision write was in flight."""


class PackPatch(BaseModel):
    """A partial tool pack update; unset fields keep their stored value."""

    model_config = ConfigDict(extra="forbid")

    name: str | None = None
    description: str | None = None
    grants: list[str] | None = Field(default=None, max_length=MAX_TOOLS)

    @field_validator("name")
    @classmethod
    def _name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not 1 <= len(cleaned) <= MAX_NAME_CHARS:
            raise ValueError(f"A pack name must be 1..{MAX_NAME_CHARS} characters")
        return cleaned

    @field_validator("description")
    @classmethod
    def _description(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not 1 <= len(cleaned) <= MAX_DESCRIPTION_CHARS:
            raise ValueError(f"A pack description must be 1..{MAX_DESCRIPTION_CHARS} characters")
        return cleaned

    @field_validator("grants")
    @classmethod
    def _grants(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        patterns = [_validate_grant_pattern(item) for item in value]
        return _validate_unique(patterns, "Tool grants")

    @model_validator(mode="after")
    def _validate(self) -> PackPatch:
        for name in self.model_fields_set:
            if getattr(self, name) is None:
                raise ValueError(f"{name} may not be null")
        provided = self.model_dump(exclude_unset=True, mode="python")
        reject_secrets(provided, label="pack")
        return self


def pack_view(row: Mapping[str, Any]) -> dict[str, Any]:
    """The public shape of one pack row."""
    return {
        "id": str(row["id"]),
        "name": str(row["name"]),
        "description": str(row["description"]),
        "grants": list(row["grants"] or []),
        "rev": int(row["rev"]),
        "seeded": row.get("seeded_from") is not None,
    }


def pack_body(row: Mapping[str, Any], rev: int) -> dict[str, Any]:
    """The full definition stored in a ``definition_revisions`` body."""
    return {
        "id": str(row["id"]),
        "name": str(row["name"]),
        "description": str(row["description"]),
        "grants": list(row["grants"] or []),
        "seeded_from": row.get("seeded_from"),
        "rev": rev,
    }


async def fetch_pack_map(connection: Any) -> dict[str, dict[str, Any]]:
    """Every tool pack keyed by id, from an open connection."""
    rows = (await connection.execute(text(
        f"SELECT {PACK_FIELDS} FROM tool_packs ORDER BY id"
    ))).mappings().all()
    return {str(row["id"]): dict(row) for row in rows}


async def get_role(engine: AsyncEngine, role_id: str) -> dict[str, Any] | None:
    """One role template row, or None when the role id is unknown."""
    async with engine.connect() as connection:
        row = (await connection.execute(text(
            f"SELECT {ROLE_FIELDS} FROM bee_roles WHERE id = :id"
        ), {"id": role_id})).mappings().first()
    return dict(row) if row is not None else None


async def list_packs(engine: AsyncEngine) -> list[dict[str, Any]]:
    async with engine.connect() as connection:
        rows = (await connection.execute(text(
            f"SELECT {PACK_FIELDS} FROM tool_packs ORDER BY id"
        ))).mappings().all()
    return [pack_view(row) for row in rows]


async def get_pack(engine: AsyncEngine, pack_id: str) -> dict[str, Any] | None:
    async with engine.connect() as connection:
        row = (await connection.execute(text(
            f"SELECT {PACK_FIELDS} FROM tool_packs WHERE id = :id"
        ), {"id": pack_id})).mappings().first()
    return pack_view(row) if row is not None else None


async def _load_row(engine: AsyncEngine, pack_id: str) -> dict[str, Any] | None:
    async with engine.connect() as connection:
        row = (await connection.execute(text(
            f"SELECT {PACK_FIELDS} FROM tool_packs WHERE id = :id"
        ), {"id": pack_id})).mappings().first()
    return dict(row) if row is not None else None


async def _ensure_revision(engine: AsyncEngine, row: Mapping[str, Any]) -> None:
    stored_rev = int(row["rev"])
    existing = await revisions.get_rev(engine, "pack", str(row["id"]), stored_rev)
    if existing is not None:
        return
    await revisions.save(
        engine, "pack", str(row["id"]), pack_body(row, stored_rev),
        stored_rev - 1, Author("system", "migration"), "migration",
        reason="Backfill tool pack revision from its row", op="seed",
    )


async def update_pack(
    engine: AsyncEngine,
    pack_id: str,
    patch: PackPatch | Mapping[str, Any],
    base_rev: int,
    context: CallContext,
    reason: str | None = None,
) -> Saved | Conflict:
    """Apply a partial pack patch, write a ``pack`` revision and bump the row."""
    row = await _load_row(engine, pack_id)
    if row is None:
        raise PackNotFound(f"Tool pack {pack_id!r} not found")
    update = patch if isinstance(patch, PackPatch) else PackPatch.model_validate(patch)
    changes = update.model_dump(exclude_unset=True, mode="python")
    merged = {
        "id": str(row["id"]),
        "name": changes.get("name", row["name"]),
        "description": changes.get("description", row["description"]),
        "grants": list(changes.get("grants", row["grants"] or [])),
        "seeded_from": row.get("seeded_from"),
    }
    if int(row["rev"]) == base_rev:
        await _ensure_revision(engine, row)
    body = {**merged, "rev": base_rev + 1}
    saved = await revisions.save(
        engine, "pack", pack_id, body, base_rev, context.author, context.via,
        reason=reason, turn_id=context.turn_id, op="update",
    )
    if isinstance(saved, Conflict):
        return saved
    async with engine.begin() as connection:
        updated = await connection.scalar(text("""
            UPDATE tool_packs SET name = :name, description = :description,
                grants = :grants, rev = :rev, updated_at = now()
            WHERE id = :id AND rev = :base_rev
            RETURNING id
        """), {
            "id": pack_id, "name": merged["name"], "description": merged["description"],
            "grants": list(merged["grants"]), "rev": saved.rev, "base_rev": base_rev,
        })
    if updated is None:
        raise PackConflict(f"Tool pack {pack_id!r} changed while it was being saved")
    return saved
