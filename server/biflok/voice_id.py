"""Talk to the Speaker ID integration in Home Assistant and to the backend behind it.

Starting and stopping enrollments goes through Home Assistant, so the satellite keeps
guiding the person through the samples. Listing voices and removing a single sample go
straight to the wyoming-speaker-id HTTP API, which Home Assistant does not proxy.
"""

import json
import re
from typing import Any
from urllib.parse import quote

import httpx

from . import home_control

DOMAIN = "speaker_id"
SATELLITE = "assist_satellite."
# The services this console calls, each of them asking Home Assistant for a response.
SERVICES = frozenset({
    "start_enrollment", "stop_enrollment", "add_last_sample", "delete_speaker", "reset_speaker",
    "set_speaker", "list_speakers", "calibrate", "rebuild_voiceprints",
})
# The enrollment sensor is the device entity that offers these two states as its options.
ENROLLMENT_STATES = ("idle", "recording")
# Home Assistant's own identifier for a device, which the templates are given.
DEVICE = re.compile(r"[a-z0-9_-]{1,64}")
SPEAKER_ID = re.compile(r"[^a-z0-9_]+")

# The devices that own a Speaker ID entity, read in one template call: Biflok has no
# WebSocket registry client, so the template route is the one Home Assistant offers it.
DEVICES = (
    "[{% for e in integration_entities('speaker_id') %}{% set d = device_id(e) %}"
    "{\"id\": {{ d | tojson }}, \"name\": {{ ((d and device_attr(d, 'name')) or '') | tojson }}}"
    "{% if not loop.last %},{% endif %}{% endfor %}]"
)
# Each satellite's area, read in one template call for the same reason.
SATELLITE_AREAS = (
    "[{% for s in states.assist_satellite %}"
    "{\"entity_id\": {{ s.entity_id | tojson }}, \"area\": {{ (area_name(s.entity_id) or '') | tojson }}}"
    "{% if not loop.last %},{% endif %}{% endfor %}]"
)
TEXT_FIELDS = ("speaker", "name", "satellite")
NUMBER_FIELDS = ("done", "count", "total", "target")


class VoiceIdError(Exception):
    """Something did not answer, or answered with something this console cannot use."""


def _label(value: Any) -> str | None:
    """A name or a state from Home Assistant, as text, or nothing when it is blank."""
    return value.strip() or None if isinstance(value, str) else None


def _number(value: Any) -> int | None:
    """A whole number from Home Assistant, which may print its counts as text."""
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _mapping(answer: Any) -> dict:
    """A JSON object the backend was expected to return."""
    if not isinstance(answer, dict):
        raise VoiceIdError("The speaker ID backend answered with something unreadable.")
    return answer


def enrollment_template(device_id: str) -> str:
    """The template that reads one device's enrollment sensor: its state and its round."""
    return (
        "{% set wanted = ['idle', 'recording'] %}"
        "[{% for e in device_entities('" + device_id + "') if state_attr(e, 'options') == wanted %}"
        "{\"entity_id\": {{ e | tojson }}, \"state\": {{ states(e) | tojson }}"
        "{% for field in ['speaker', 'name', 'satellite', 'done', 'count', 'total', 'target'] %}"
        ", \"{{ field }}\": {{ state_attr(e, field) | tojson }}"
        "{% endfor %}}{% if not loop.last %},{% endif %}{% endfor %}]"
    )


def speaker_id_for(text: str) -> str:
    """The speaker ID the integration derives from a person: lowercase, at most 32 characters."""
    return SPEAKER_ID.sub("_", text.lower()).strip("_")[:32] or "person"


async def _template(client: httpx.AsyncClient, template: str) -> Any:
    """Render one Home Assistant template and read the JSON it printed."""
    try:
        response = await client.post("/api/template", json={"template": template})
    except httpx.HTTPError:
        raise VoiceIdError("Could not reach Home Assistant.") from None
    if not response.is_success:
        raise VoiceIdError(f"Home Assistant answered {response.status_code} for a template.")
    try:
        return json.loads(response.text)
    except ValueError:
        raise VoiceIdError("Home Assistant answered with something unreadable.") from None


async def devices(client: httpx.AsyncClient) -> list[dict]:
    """The Home Assistant devices that own a Speaker ID entity, by name."""
    rows = await _template(client, DEVICES)
    found: dict[str, str] = {}
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict):
            continue
        device = row.get("id")
        if not isinstance(device, str) or not device:
            continue
        found.setdefault(device, _label(row.get("name")) or device)
    return [{"id": device, "name": name}
            for device, name in sorted(found.items(), key=lambda item: (item[1].casefold(), item[0]))]


async def satellites(client: httpx.AsyncClient) -> list[dict]:
    """The Assist satellites a voice can be enrolled on, each with the area it sits in."""
    try:
        rows = await home_control.entities(client)
    except (httpx.HTTPError, ValueError):
        raise VoiceIdError("Could not read the Home Assistant entity list.") from None
    areas = await _template(client, SATELLITE_AREAS)
    found = {row.get("entity_id"): _label(row.get("area")) for row in areas if isinstance(row, dict)}
    return [
        {"entity_id": entity.id, "name": entity.name, "area": found.get(entity.id)}
        for entity in rows if entity.id.startswith(SATELLITE)
    ]


async def status(client: httpx.AsyncClient, device_id: str) -> dict:
    """One device's enrollment sensor: the state, who is enrolling and how far the round got."""
    if not isinstance(device_id, str) or not DEVICE.fullmatch(device_id):
        raise VoiceIdError("That is not a Home Assistant device ID.")
    rows = await _template(client, enrollment_template(device_id))
    found = [row for row in rows if isinstance(row, dict) and isinstance(row.get("entity_id"), str)] \
        if isinstance(rows, list) else []
    if not found:
        raise VoiceIdError("That device has no Speaker ID enrollment sensor.")
    row = found[0]
    view: dict[str, Any] = {
        "entity_id": row["entity_id"],
        "state": row["state"] if isinstance(row.get("state"), str) else "unknown",
    }
    view.update({field: _label(row.get(field)) for field in TEXT_FIELDS})
    view.update({field: _number(row.get(field)) for field in NUMBER_FIELDS})
    return view


async def call(client: httpx.AsyncClient, service: str, data: dict | None = None) -> Any:
    """Call one Speaker ID service through Home Assistant and hand back what it responded."""
    if service not in SERVICES:
        raise VoiceIdError(f"Home Assistant has no Speaker ID service called {service}.")
    try:
        response = await client.post(f"/api/services/{DOMAIN}/{service}?return_response", json=data or {})
    except httpx.HTTPError:
        raise VoiceIdError("Could not reach Home Assistant.") from None
    if not response.is_success:
        raise VoiceIdError(f"Home Assistant answered {response.status_code} for the {service} call.")
    try:
        body = response.json()
    except ValueError:
        raise VoiceIdError("Home Assistant answered with something unreadable.") from None
    if not isinstance(body, dict):
        raise VoiceIdError("Home Assistant answered with something unreadable.")
    return body.get("service_response")


def speaker_path(speaker: str) -> str:
    """A speaker ID as one path segment, so a stray slash cannot reach another endpoint."""
    return quote(speaker, safe="")


class Backend:
    """The wyoming-speaker-id HTTP API, reached with the token the console saved."""

    def __init__(self, url: str, token: str | None, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.url = url.rstrip("/")
        self.token = token
        self._transport = transport

    async def _request(self, method: str, path: str, params: dict | None = None) -> Any:
        headers = {"Authorization": f"Bearer {self.token}"} if self.token else {}
        try:
            async with httpx.AsyncClient(
                base_url=f"{self.url}/api", headers=headers, trust_env=False,
                timeout=httpx.Timeout(10, connect=5), transport=self._transport,
            ) as client:
                response = await client.request(method, path, params=params)
        except httpx.HTTPError:
            raise VoiceIdError("Could not reach the speaker ID backend.") from None
        if not response.is_success:
            raise VoiceIdError(f"The speaker ID backend answered {response.status_code}.")
        if not response.content:
            return None
        try:
            return response.json()
        except ValueError:
            raise VoiceIdError("The speaker ID backend answered with something unreadable.") from None

    async def info(self) -> dict:
        """What the backend says about itself, including any enrollment in progress."""
        return _mapping(await self._request("GET", "/info"))

    async def speakers(self) -> list[dict]:
        """Every voice the backend holds, with its sample and second counts."""
        answer = await self._request("GET", "/speakers")
        if not isinstance(answer, list):
            raise VoiceIdError("The speaker ID backend answered with something unreadable.")
        return [row for row in answer if isinstance(row, dict)]

    async def delete_sample(self, speaker: str, sample: int) -> dict:
        """Remove one sample by its 0-based number, which the backend counts from the start."""
        if not isinstance(sample, int) or sample < 0:
            raise VoiceIdError("A sample number is a whole number from 0.")
        return _mapping(await self._request("DELETE", f"/speakers/{speaker_path(speaker)}/samples/{sample}"))

    async def reset(self, speaker: str) -> dict:
        """Forget a voice's samples and keep the voice."""
        return _mapping(await self._request("POST", f"/speakers/{speaker_path(speaker)}/reset"))

    async def delete(self, speaker: str) -> dict | None:
        """Forget a voice and everything the backend holds for it."""
        answer = await self._request("DELETE", f"/speakers/{speaker_path(speaker)}")
        return answer if isinstance(answer, dict) else None

    async def add_last(self, speaker: str) -> dict:
        """Keep the last utterance the satellite heard as another sample."""
        return _mapping(await self._request("POST", f"/speakers/{speaker_path(speaker)}/samples/last"))

    async def calibrate(self, apply: bool = False) -> dict:
        """Measure the voices against each other, and only move the thresholds when asked."""
        return _mapping(await self._request("POST", "/calibrate", {"apply": 1} if apply else None))
