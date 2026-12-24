"""The ``ha_state`` probe kind: read one Home Assistant state or attribute, read-only."""

from __future__ import annotations

from typing import Any
from urllib.parse import quote

import httpx

from .... import lists
from ...schema import ProbeSpec
from ..base import Change, Observation, ProbeContext
from ..rate import RateLimit
from .common import shown, truncated


def _display(value: Any) -> str:
    if isinstance(value, str):
        return value
    return shown(value, 100)


class HaStateKind:
    name = "ha_state"
    spec = ProbeSpec
    rate = RateLimit(calls=60, per_seconds=3600, scope="host")

    async def fetch(self, spec: ProbeSpec, http: httpx.AsyncClient, ctx: ProbeContext) -> Observation:
        assert spec.entity_id is not None
        engine = ctx.engine or getattr(ctx.state, "db", None)
        box = ctx.secret_box or getattr(ctx.state, "secret_box", None)
        if engine is None:
            raise LookupError("The Home Assistant connection is not available.")
        connection = await lists.read_connection(engine, box)
        transport = (
            ctx.extra.get("transport")
            or getattr(ctx.state, "ha_transport", None)
            or getattr(ctx.state, "list_transport", None)
        )
        async with lists.client_for(connection, transport=transport) as client:
            try:
                response = await client.get("/api/states/" + quote(spec.entity_id, safe=""))
                if response.status_code == 404:
                    raise LookupError("Home Assistant does not have that entity.")
                response.raise_for_status()
                row = response.json()
            except LookupError:
                raise
            except (httpx.HTTPError, ValueError):
                raise LookupError("Home Assistant did not answer for that entity.") from None
        if not isinstance(row, dict):
            raise LookupError("Home Assistant answered with something unreadable.")
        attributes = row.get("attributes")
        if not isinstance(attributes, dict):
            attributes = {}
        if spec.attribute:
            value = attributes.get(spec.attribute)
            observation = Observation(
                value={"attribute": spec.attribute, "value": value},
                display=f"{spec.entity_id} {spec.attribute}: {truncated(_display(value), 140)}",
            )
        else:
            state = row.get("state")
            observation = Observation(
                value={"state": state},
                display=f"{spec.entity_id}: {truncated(_display(state), 140)}",
            )
        return observation

    def compare(
        self, before: dict[str, Any] | None, after: dict[str, Any], spec: ProbeSpec,
    ) -> Change | None:
        entity = spec.entity_id or "entity"
        if spec.attribute:
            previous = before.get("value") if before is not None else None
            current = after.get("value")
            if before is not None and previous == current:
                return None
            summary = f"{entity} {spec.attribute}: {_display(previous)} → {_display(current)}"
        else:
            previous = before.get("state") if before is not None else None
            current = after.get("state")
            if before is not None and previous == current:
                return None
            summary = f"{entity}: {_display(previous)} → {_display(current)}"
        return Change(
            before=dict(before) if before is not None else None,
            after=after,
            summary=summary,
        )


KIND = HaStateKind()

__all__ = ["KIND", "HaStateKind"]
