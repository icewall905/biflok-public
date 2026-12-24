"""Call context for Hive actions.

Every action receives one :class:`CallContext`. It carries who is calling, which
channel they came through, the attribution fields written to revisions and, when a
database-backed action needs it, the async engine.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

from sqlalchemy import text

from .revisions import Author

Via = Literal["console", "chat", "voice", "mcp", "migration"]
AuthorKind = Literal["person", "bee", "run", "token", "system"]


@dataclass
class CallContext:
    """Who calls an action and on whose behalf."""

    person_key: str | None = None
    is_admin: bool = False
    via: Via = "console"
    author_kind: AuthorKind = "person"
    author_ref: str | None = None
    turn_id: int | None = None
    run_id: int | None = None
    token_name: str | None = None
    username: str | None = None
    engine: Any | None = None
    tool_registry: Any | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.via not in {"console", "chat", "voice", "mcp", "migration"}:
            raise ValueError(f"Unknown call channel {self.via!r}")
        if self.author_kind not in {"person", "bee", "run", "token", "system"}:
            raise ValueError(f"Unknown author kind {self.author_kind!r}")
        if self.author_ref is None:
            self.author_ref = self.person_key or self.username or "unknown"

    @property
    def author(self) -> Author:
        return Author(self.author_kind, self.author_ref or "unknown")

    @classmethod
    def for_person(
        cls,
        person_key: str | None,
        *,
        is_admin: bool = False,
        via: Via = "console",
        author_kind: AuthorKind = "person",
        author_ref: str | None = None,
        turn_id: int | None = None,
        run_id: int | None = None,
        token_name: str | None = None,
        username: str | None = None,
        engine: Any | None = None,
        tool_registry: Any | None = None,
    ) -> "CallContext":
        return cls(
            person_key=person_key, is_admin=is_admin, via=via, author_kind=author_kind,
            author_ref=author_ref or person_key, turn_id=turn_id, run_id=run_id,
            token_name=token_name, username=username, engine=engine, tool_registry=tool_registry,
        )

    @classmethod
    def for_bee(
        cls,
        bee_id: str,
        person_key: str | None,
        *,
        is_admin: bool = False,
        via: Via = "chat",
        turn_id: int | None = None,
        run_id: int | None = None,
        engine: Any | None = None,
        tool_registry: Any | None = None,
    ) -> "CallContext":
        return cls(
            person_key=person_key, is_admin=is_admin, via=via, author_kind="bee",
            author_ref=bee_id, turn_id=turn_id, run_id=run_id, engine=engine,
            tool_registry=tool_registry,
        )

    @classmethod
    async def for_console_user(
        cls,
        engine: Any,
        username: str,
        *,
        person_key: str | None = None,
        via: Via = "console",
        turn_id: int | None = None,
        tool_registry: Any | None = None,
    ) -> "CallContext":
        """Resolve a signed-in console account to its role and linked person."""
        async with engine.connect() as connection:
            row = (await connection.execute(text("""
                SELECT u.username, u.role,
                    COALESCE(i.person_key, :person_key) AS person_key
                FROM local_users u
                LEFT JOIN person_identities i
                    ON i.kind = 'console_user' AND i.value = u.username
                WHERE u.username = :username
            """), {"username": username, "person_key": person_key})).mappings().first()
        if row is None:
            raise LookupError(f"Unknown console account {username!r}")
        return cls.for_person(
            row["person_key"], is_admin=row["role"] == "admin", via=via,
            username=row["username"], engine=engine, turn_id=turn_id,
            tool_registry=tool_registry,
        )

    def can_edit_person(self, person_key: str | None) -> bool:
        """A person edits their own records; an admin edits anyone's."""
        if self.is_admin:
            return True
        return person_key is not None and self.person_key == person_key

    def can_read_household(self) -> bool:
        """Household definitions are readable by signed-in callers, read-only unless admin."""
        return self.person_key is not None or self.is_admin or self.token_name is not None

    def can_edit_household(self) -> bool:
        """Bees and prompts are household-level and changed only by an admin."""
        return self.is_admin

    def can_view_automation(self, person_key: str | None) -> bool:
        return self.is_admin or (
            self.person_key is not None and person_key == self.person_key
        )

    def can_edit_automation(self, person_key: str | None) -> bool:
        return self.can_view_automation(person_key)
