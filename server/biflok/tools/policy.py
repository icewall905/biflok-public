"""Policy context and short-lived approvals bound to one exact action."""

from dataclasses import dataclass
from hashlib import sha256
import hmac
import json
import re
import time
from uuid import UUID

from .registry import Role, Tool

# What a switch on the wall would do. A voice nobody named may run these in the room it
# stands in, whether or not the tool itself declares it: the other people in a house use
# the lamps and the speakers without introducing themselves, and a lock, a door, a delete
# or a message is still about a person. Which lamps a room may reach is settled before the
# policy sees the call, by the entities that room's satellite exposes.
HOUSE_CONTROL = frozenset({"light", "lights", "lamp", "lamps", "media", "music"})


@dataclass(frozen=True)
class Actor:
    id: str | None
    role: Role = "anonymous"


@dataclass(frozen=True)
class Context:
    turn_id: UUID
    actor: Actor
    allow_writes: bool = False
    allowed_targets: frozenset[str] = frozenset()
    denied_targets: frozenset[str] = frozenset()
    confirmation: str | None = None


def action_key(context: Context, tool: str, arguments: dict) -> str:
    identity = [str(context.turn_id), context.actor.id, tool, arguments]
    return sha256(json.dumps(identity, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


class Approvals:
    def __init__(self, key: bytes) -> None:
        self.key = key

    def issue(self, fingerprint: str, *, ttl: int = 45) -> str:
        expires = int(time.time()) + ttl
        signature = self.sign(fingerprint, expires)
        return f"{expires}.{signature}"

    def valid(self, token: str | None, fingerprint: str) -> bool:
        if token is None or len(token) > 85:
            return False
        timestamp, separator, signature = token.partition(".")
        if not separator or not timestamp.isascii() or not timestamp.isdigit():
            return False
        expires = int(timestamp)
        return expires >= int(time.time()) and hmac.compare_digest(
            signature.encode(), self.sign(fingerprint, expires).encode()
        )

    def sign(self, fingerprint: str, expires: int) -> str:
        return hmac.digest(self.key, f"{expires}:{fingerprint}".encode(), "sha256").hex()


def house_control(tool: Tool) -> bool:
    """Whether anybody standing in the room may run this tool, named or not."""
    return tool.house_control or bool(HOUSE_CONTROL.intersection(re.split(r"[._-]", tool.id)))


def denial(tool: Tool, target: str | None, context: Context) -> str | None:
    house = house_control(tool)
    if tool.access == "write" and not context.allow_writes:
        return "writes_disabled"
    if tool.access == "write" and not house \
            and (not context.actor.id or context.actor.role == "anonymous"):
        return "identity_required"
    if context.actor.role not in tool.roles \
            and not (house and context.actor.role == "anonymous"):
        return "role_forbidden"
    # A context target is the authenticated actor, so the server supplies it and
    # the model cannot aim the write at anyone else.
    if tool.target_field or tool.target_source == "context":
        if target is None or target in context.denied_targets:
            return "target_forbidden"
        if tool.target_source == "argument" and target not in context.allowed_targets:
            return "target_forbidden"
    return None
