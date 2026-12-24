"""Speak one announcement through every satellite in the house.

Mycroft's n8n workflow read every ``assist_satellite.*`` entity and called
``assist_satellite/announce`` on each in parallel. This module keeps that fan-out and the
per-room report; what is said, and who may say it, belong to
:mod:`biflok.tools.messaging`.
"""

from __future__ import annotations

from typing import Any

import asyncio

import httpx

SATELLITE = "assist_satellite."
ANNOUNCE = "/api/services/assist_satellite/announce"
STATES = "/api/states"
# A satellite Home Assistant cannot serve is not a room anybody is standing in.
UNUSABLE = frozenset({"unavailable", "unknown"})
# Beyond this a fan-out is a runaway house, so the rest are reported as not reached.
MAX_SATELLITES = 32
# Home Assistant generates the speech before it answers, and the development house took
# 5.6 s for one satellite, so the budget matches Mycroft's patience rather than a REST read.
SPEAKER_TIMEOUT = 20.0


def satellite_ids(states: Any) -> list[str]:
    """The satellites worth speaking through, once each, in a stable order."""
    found: list[str] = []
    for state in states if isinstance(states, list) else ():
        if not isinstance(state, dict):
            continue
        entity_id = state.get("entity_id")
        if not isinstance(entity_id, str) or not entity_id.startswith(SATELLITE):
            continue
        if state.get("state") in UNUSABLE:
            continue
        found.append(entity_id)
    return sorted(dict.fromkeys(found))


async def satellites(client: httpx.AsyncClient) -> list[str]:
    """Every satellite Home Assistant is willing to speak through right now."""
    response = await client.get(STATES)
    response.raise_for_status()
    return satellite_ids(response.json())


async def announce_one(
    client: httpx.AsyncClient, satellite: str, text: str, *, timeout: float = SPEAKER_TIMEOUT,
) -> dict[str, Any]:
    """Announce on one satellite; ``sent``, ``failed``, or ``uncertain`` when unconfirmed."""
    try:
        response = await client.post(
            ANNOUNCE, json={"entity_id": satellite, "message": text}, timeout=httpx.Timeout(timeout),
        )
    except httpx.ConnectError:
        return {"satellite": satellite, "status": "failed"}
    except httpx.HTTPError:
        return {"satellite": satellite, "status": "uncertain"}
    if response.is_success:
        return {"satellite": satellite, "status": "sent"}
    return {"satellite": satellite, "status": "failed" if response.is_client_error else "uncertain"}


async def announce(
    client: httpx.AsyncClient, text: str, targets: list[str], *, timeout: float = SPEAKER_TIMEOUT,
) -> list[dict[str, Any]]:
    """Announce on every target at once, so one slow room does not hold up the rest."""
    results = await asyncio.gather(
        *(announce_one(client, target, text, timeout=timeout) for target in targets),
        return_exceptions=True,
    )
    return [
        {"satellite": target, "status": "uncertain"} if isinstance(result, BaseException) else result
        for target, result in zip(targets, results, strict=True)
    ]


def summary(results: list[dict[str, Any]], text: str, *, skipped: int = 0) -> dict[str, Any]:
    """What to report about the fan-out, counting only a whole house as applied."""
    reached = [item["satellite"] for item in results if item["status"] == "sent"]
    missed = [item["satellite"] for item in results if item["status"] != "sent"]
    uncertain = sum(item["status"] == "uncertain" for item in results)
    complete = bool(reached) and not missed and not skipped
    outcome = "announced" if complete else "partial" if reached else "nobody"
    return {
        "outcome": outcome,
        "text": text,
        "speakers": len(results) + skipped,
        "speakers_reached": len(reached),
        "speakers_failed": len(missed) + skipped,
        "speakers_unconfirmed": uncertain,
        "skipped": skipped,
        "details": results,
    }
