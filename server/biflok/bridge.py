"""Authenticated read-only Home Assistant state snapshots."""

import asyncio
from hmac import compare_digest
from typing import Annotated, Literal

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, Field, StringConstraints, ValidationError

router = APIRouter()

EntityID = Annotated[str, StringConstraints(pattern=r"^[a-z0-9_]+\.[a-z0-9_]+$", max_length=255)]


class EntityState(BaseModel):
    state: str = Field(max_length=255)
    area_id: str | None = Field(default=None, max_length=128)


class Snapshot(BaseModel):
    type: Literal["snapshot"]
    bridge_id: str = Field(pattern=r"^[a-zA-Z0-9_-]+$", max_length=80)
    states: dict[EntityID, EntityState] = Field(max_length=256)


class BridgeCache:
    def __init__(self) -> None:
        self.active_connections = 0
        self.snapshots: dict[str, tuple[object, dict[str, EntityState]]] = {}

    def read(self, bridge_id: str) -> dict[str, EntityState]:
        bridge = self.snapshots.get(bridge_id)
        return dict(bridge[1]) if bridge else {}

    def states(self) -> dict[str, EntityState]:
        """Every entity every bridge reports, one copy of each.

        A turn that did not come from a satellite names no bridge, and still has to know
        what the house is doing; the snapshots are one Home Assistant in practice.
        """
        return {entity_id: entity for _, states in self.snapshots.values()
                for entity_id, entity in states.items()}

    def sizes(self) -> dict[str, int]:
        return {key: len(value[1]) for key, value in self.snapshots.items()}


@router.websocket("/v1/bridge")
async def receive_bridge(socket: WebSocket) -> None:
    state = socket.app.state
    expected = state.settings.api_key.get_secret_value().encode()
    scheme, _, key = socket.headers.get("authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not compare_digest(key.encode(), expected):
        await socket.close(code=1008)
        return
    cache: BridgeCache = state.bridge
    if cache.active_connections >= 32:
        await socket.close(code=1013)
        return
    cache.active_connections += 1
    identity = object()
    bridge_id = None
    try:
        await socket.accept()
        while True:
            async with asyncio.timeout(45):
                raw = await socket.receive_text()
            if len(raw.encode()) > 262144:
                await socket.close(code=1009)
                return
            snapshot = Snapshot.model_validate_json(raw)
            if bridge_id is None:
                bridge_id = snapshot.bridge_id
            elif snapshot.bridge_id != bridge_id or cache.snapshots.get(bridge_id, (None,))[0] is not identity:
                await socket.close(code=1008)
                return
            cache.snapshots[bridge_id] = (identity, snapshot.states)
            await socket.send_json({"type": "ack"})
    except WebSocketDisconnect:
        pass
    except (ValidationError, KeyError, TimeoutError):
        await socket.close(code=1008)
    finally:
        cache.active_connections -= 1
        if bridge_id is not None and cache.snapshots.get(bridge_id, (None,))[0] is identity:
            del cache.snapshots[bridge_id]
