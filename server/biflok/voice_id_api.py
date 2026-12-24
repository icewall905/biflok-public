"""Console routes for enrolling voices and managing the ones already enrolled.

Starting and stopping a round goes through Home Assistant, so the satellite keeps guiding
the person through the samples. Listing voices, deleting one sample and anything else the
backend owns go straight to it. The backend token is read from the settings table, sealed
by the deployment's box, and never leaves this module.
"""

import logging
from typing import Annotated, Any, Awaitable, Callable

import httpx
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import text

from . import home_control, voice_id
from .admin import Admin
from .settings_store import (
    VOICE_ID_KEY,
    HomeAssistantSettings,
    SecretStorageUnavailable,
    VoiceIdSettings,
    VoiceIdUpdate,
    public_voice_id_value,
    read_home_assistant,
    read_voice_id,
    save_voice_id,
)

logger = logging.getLogger("biflok.voice_id_api")

router = APIRouter(prefix="/admin/api/voice-id")
# The fields a round of samples reports, and those a voice summary keeps.
ROUND_FIELDS = ("speaker", "name", "satellite", "done", "count", "total", "target")
SUMMARY_FIELDS = ("id", "name", "threshold", "samples", "recordings", "seconds")
Key = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9_-]{0,63}$")]
# A speaker id is the backend's own: lowercase, 32 characters, and nothing that could reach
# another endpoint, so a route checks it before any upstream call is made.
SpeakerId = Annotated[str, StringConstraints(pattern=r"^[a-z0-9_]{1,32}$")]
Sample = Annotated[int, Field(ge=0)]
Satellite = Annotated[str, StringConstraints(pattern=r"^assist_satellite\.[a-z0-9_]+$")]
HomeReader = Callable[[httpx.AsyncClient], Awaitable[Any]]
BackendReader = Callable[[voice_id.Backend], Awaitable[Any]]


class Enrollment(BaseModel):
    """One round of samples: whose voice, how many, and which satellite speaks."""

    model_config = ConfigDict(extra="forbid")

    person_key: Key
    count: Annotated[int, Field(ge=1, le=50)] = 10
    satellite: Satellite


class Calibration(BaseModel):
    """A calibration run, which only moves the thresholds when it is told to."""

    model_config = ConfigDict(extra="forbid")

    apply: bool = False


def public_row(row: dict) -> dict:
    """One stored settings row as the console reads it, never with its token."""
    return public_voice_id_value(row.get("value"), row.get("updated_at"), row.get("updated_by"))


def summary_of(row: dict, person: dict | None = None) -> dict:
    """One voice as the console lists it, with the Biflok person it speaks for."""
    return {**{field: row.get(field) for field in SUMMARY_FIELDS}, "person": person}


async def settings_row(engine) -> dict:
    """The stored Voice ID row, with who saved it and when."""
    async with engine.connect() as connection:
        row = (await connection.execute(text("""
            SELECT value, updated_at, updated_by FROM settings WHERE key = :key
        """), {"key": VOICE_ID_KEY})).mappings().one_or_none()
    return dict(row) if row is not None else {"value": None, "updated_at": None, "updated_by": None}


async def person_name(connection, key: str) -> str:
    """The display name the enrollment is spoken under; a person who is gone is a 404."""
    name = await connection.scalar(text("""
        SELECT display_name FROM people WHERE key = :key AND enabled
    """), {"key": key})
    if not isinstance(name, str):
        raise HTTPException(404, "Person not found.")
    return name


async def speaker_for(connection, person_key: str) -> str:
    """The voice a person already owns, or the one their key derives."""
    existing = await connection.scalar(text("""
        SELECT value FROM person_identities
        WHERE person_key = :key AND kind = 'speaker_id' ORDER BY value LIMIT 1
    """), {"key": person_key})
    return existing if isinstance(existing, str) and existing else voice_id.speaker_id_for(person_key)


async def remember_voice(connection, person_key: str, speaker: str) -> None:
    """Link the voice to its person once, unless the backend already belongs to somebody."""
    await connection.execute(text("""
        INSERT INTO person_identities (person_key, kind, value, trust)
        VALUES (:key, 'speaker_id', :value, 'recognized') ON CONFLICT DO NOTHING
    """), {"key": person_key, "value": speaker})


async def forget_voice(connection, speaker: str) -> None:
    """Drop the link from a voice to its person, keeping both otherwise."""
    await connection.execute(text("""
        DELETE FROM person_identities WHERE kind = 'speaker_id' AND value = :value
    """), {"value": speaker})


async def voice_people(connection) -> dict[str, dict]:
    """The person each enrolled voice belongs to, by speaker id."""
    rows = (await connection.execute(text("""
        SELECT i.value, p.key, p.display_name FROM person_identities i
        JOIN people p ON p.key = i.person_key
        WHERE i.kind = 'speaker_id' AND p.enabled ORDER BY i.value
    """))).mappings()
    return {row["value"]: {"key": row["key"], "display_name": row["display_name"]} for row in rows}


async def people_with_voice(connection) -> list[dict]:
    """Every enabled person, with the voice they enrolled or none yet."""
    rows = (await connection.execute(text("""
        SELECT p.key, p.display_name, (SELECT i.value FROM person_identities i
            WHERE i.person_key = p.key AND i.kind = 'speaker_id' ORDER BY i.value LIMIT 1) AS speaker_id
        FROM people p WHERE p.enabled ORDER BY lower(p.display_name), p.key
    """))).mappings()
    return [dict(row) for row in rows]


def home_client(state, stored: HomeAssistantSettings):
    """A Home Assistant client for the saved connection, with a test's own transport."""
    return home_control.client_for(stored, transport=getattr(state, "voice_id_transport", None))


def speaker_backend(state, stored: VoiceIdSettings) -> voice_id.Backend:
    """The speaker ID backend as this console saved it, with a test's own transport."""
    token = stored.token.get_secret_value() if stored.token is not None else None
    return voice_id.Backend(stored.backend_url or "", token,
                            transport=getattr(state, "voice_id_backend_transport", None))


async def home_connection(state) -> HomeAssistantSettings:
    """The saved Home Assistant connection, or the 409 that says to save one first."""
    try:
        stored = await read_home_assistant(state.db, state.secret_box)
    except SecretStorageUnavailable as error:
        raise HTTPException(409, error.message) from None
    if not stored.url or not stored.token:
        raise HTTPException(409, "Save the Home Assistant URL and access token first.")
    return stored


async def voice_connection(state) -> VoiceIdSettings:
    """The saved speaker ID connection, or the 409 that says to save one first."""
    try:
        stored = await read_voice_id(state.db, state.secret_box)
    except SecretStorageUnavailable as error:
        raise HTTPException(409, error.message) from None
    if not stored.backend_url or not stored.token:
        raise HTTPException(409, "Save the speaker ID backend URL and access token first.")
    return stored


async def connections(state) -> tuple[HomeAssistantSettings, VoiceIdSettings]:
    """Both saved connections, because a round crosses the two."""
    return await home_connection(state), await voice_connection(state)


def enrollment_device(stored: VoiceIdSettings) -> str:
    """The Speaker ID device a round is started from."""
    if not stored.device_id:
        raise HTTPException(409, "Choose the Speaker ID device first.")
    return stored.device_id


async def with_home(state, stored: HomeAssistantSettings, action: HomeReader) -> Any:
    """Run one Home Assistant exchange, with the console's 502 when it does not answer."""
    try:
        async with home_client(state, stored) as client:
            return await action(client)
    except voice_id.VoiceIdError as error:
        raise HTTPException(502, str(error)) from None


async def with_backend(state, stored: VoiceIdSettings, action: BackendReader) -> Any:
    """Run one round of backend calls, with the console's 502 when it does not answer."""
    try:
        return await action(speaker_backend(state, stored))
    except voice_id.VoiceIdError as error:
        raise HTTPException(502, str(error)) from None


async def round_status(state, home: HomeAssistantSettings, voice: VoiceIdSettings, device: str) -> dict:
    """The round the enrollment sensor reports, with the backend's record filling a gap.

    The sensor is the state machine the page polls: while it is idle there is no round, so
    every field is empty. While it records, a count the sensor leaves out is taken from the
    backend, which keeps its own copy of the same round.
    """
    sensor = await with_home(state, home, lambda client: voice_id.status(client, device))
    if sensor.get("state") != "recording":
        return {"state": "idle", **{field: None for field in ROUND_FIELDS}}
    current = {"state": "recording", **{field: sensor.get(field) for field in ROUND_FIELDS}}
    try:
        info = await speaker_backend(state, voice).info()
    except voice_id.VoiceIdError:
        return current
    enrollment = info.get("enrollment")
    if isinstance(enrollment, dict):
        current.update({field: current[field] if current[field] is not None else enrollment.get(field)
                        for field in ROUND_FIELDS})
    return current


async def enrolled_speaker(state, voice: VoiceIdSettings, speaker: str) -> dict:
    """One voice as the backend now reports it, with its person, or the 404 that says it is gone."""
    rows = await with_backend(state, voice, lambda client: client.speakers())
    found = next((row for row in rows if row.get("id") == speaker), None)
    if found is None:
        raise HTTPException(404, "That voice is not in the backend.")
    async with state.db.connect() as connection:
        mapped = await voice_people(connection)
    return summary_of(found, mapped.get(speaker))


@router.get("/settings")
async def get_settings(request: Request, user: Admin) -> dict:
    """The saved backend URL and device, and whether a token is stored."""
    return public_row(await settings_row(request.app.state.db))


@router.put("/settings")
async def put_settings(data: VoiceIdUpdate, request: Request, user: Admin) -> dict:
    """Save the backend URL, its token and the Speaker ID device; an absent token keeps the stored one."""
    state = request.app.state
    try:
        saved = await save_voice_id(state.db, user["username"], data, state.secret_box)
    except SecretStorageUnavailable as error:
        raise HTTPException(409, error.message) from None
    logger.info("Voice ID settings saved by %s", user["username"])
    return saved


@router.post("/settings/test")
async def test_settings(request: Request, user: Admin) -> dict:
    """Ask the backend and Home Assistant to identify themselves, changing nothing."""
    state = request.app.state
    home, voice = await connections(state)
    backend_view: dict[str, Any]
    home_view: dict[str, Any]
    try:
        info = await speaker_backend(state, voice).info()
        version = info.get("version") if isinstance(info.get("version"), str) else None
        speakers = info.get("speakers") if isinstance(info.get("speakers"), int) else None
        backend_view = {"ok": True, "version": version, "speakers": speakers, "error": None}
    except voice_id.VoiceIdError as error:
        backend_view = {"ok": False, "version": None, "speakers": None, "error": str(error)}
    try:
        async with home_client(state, home) as client:
            await voice_id.call(client, "list_speakers")
        home_view = {"ok": True, "error": None}
    except voice_id.VoiceIdError as error:
        home_view = {"ok": False, "error": str(error)}
    return {"backend": backend_view, "home_assistant": home_view}


@router.get("/devices")
async def devices(request: Request, user: Admin) -> dict:
    """The Home Assistant devices that can enroll a voice."""
    state = request.app.state
    home = await home_connection(state)
    return {"devices": await with_home(state, home, voice_id.devices)}


@router.get("/satellites")
async def satellites(request: Request, user: Admin) -> dict:
    """The Assist satellites a voice can be enrolled on, and the room each one speaks in."""
    state = request.app.state
    home = await home_connection(state)
    return {"satellites": await with_home(state, home, voice_id.satellites)}


@router.get("/speakers")
async def speakers(request: Request, user: Admin) -> dict:
    """Every voice in the backend with the person it belongs to, and every person."""
    state = request.app.state
    voice = await voice_connection(state)
    rows = await with_backend(state, voice, lambda client: client.speakers())
    async with state.db.connect() as connection:
        mapped = await voice_people(connection)
        people = await people_with_voice(connection)
    return {"speakers": [summary_of(row, mapped.get(row.get("id"))) for row in rows], "people": people}


@router.get("/status")
async def get_status(request: Request, user: Admin) -> dict:
    """How far the round the satellite is running has got."""
    state = request.app.state
    home, voice = await connections(state)
    return await round_status(state, home, voice, enrollment_device(voice))


@router.post("/enrollment")
async def start_enrollment(data: Enrollment, request: Request, user: Admin) -> dict:
    """Start a round of samples on one satellite, and remember whose voice it is."""
    state = request.app.state
    home, voice = await connections(state)
    device = enrollment_device(voice)
    async with state.db.begin() as connection:
        name = await person_name(connection, data.person_key)
        speaker = await speaker_for(connection, data.person_key)
    await with_home(state, home, lambda client: voice_id.call(client, "start_enrollment", {
        "speaker": speaker, "name": name, "count": data.count, "satellite": data.satellite,
    }))
    async with state.db.begin() as connection:
        await remember_voice(connection, data.person_key, speaker)
    logger.info("Voice ID enrollment started by %s for speaker %s", user["username"], speaker)
    return await round_status(state, home, voice, device)


@router.delete("/enrollment")
async def stop_enrollment(request: Request, user: Admin) -> dict:
    """Stop the round the satellite is running, whoever it was recording."""
    state = request.app.state
    home, voice = await connections(state)
    device = enrollment_device(voice)

    async def stop(client: httpx.AsyncClient) -> dict:
        sensor = await voice_id.status(client, device)
        await voice_id.call(client, "stop_enrollment", {})
        return sensor

    sensor = await with_home(state, home, stop)
    logger.info("Voice ID enrollment stopped by %s for speaker %s", user["username"], sensor.get("speaker"))
    return await round_status(state, home, voice, device)


@router.post("/speakers/{speaker}/reset")
async def reset_speaker(speaker: SpeakerId, request: Request, user: Admin) -> dict:
    """Forget a voice's samples and keep the voice, so it can be recorded again."""
    state = request.app.state
    home, voice = await connections(state)
    await with_home(state, home, lambda client: voice_id.call(client, "reset_speaker", {"speaker": speaker}))
    logger.info("Voice %s reset by %s", speaker, user["username"])
    return await enrolled_speaker(state, voice, speaker)


@router.delete("/speakers/{speaker}")
async def delete_speaker(speaker: SpeakerId, request: Request, user: Admin, unlink: bool = False) -> dict:
    """Forget a voice, and with unlink the person it was enrolled for as well."""
    state = request.app.state
    home, voice = await connections(state)
    await with_home(state, home, lambda client: voice_id.call(client, "delete_speaker", {"speaker": speaker}))
    if unlink:
        async with state.db.begin() as connection:
            await forget_voice(connection, speaker)
    logger.info("Voice %s deleted by %s%s", speaker, user["username"], " and unlinked" if unlink else "")
    return {"deleted": speaker}


@router.delete("/speakers/{speaker}/samples/{sample}")
async def delete_sample(speaker: SpeakerId, sample: Sample, request: Request, user: Admin) -> dict:
    """Remove one sample, which the backend counts from 0."""
    state = request.app.state
    voice = await voice_connection(state)
    rows = await with_backend(state, voice, lambda client: client.speakers())
    found = next((row for row in rows if row.get("id") == speaker), None)
    if found is None:
        raise HTTPException(404, "That voice is not in the backend.")
    samples = found.get("samples")
    if isinstance(samples, int) and sample >= samples:
        raise HTTPException(404, "That voice has no such sample.")
    summary = await with_backend(state, voice, lambda client: client.delete_sample(speaker, sample))
    logger.info("Sample %s of voice %s deleted by %s", sample, speaker, user["username"])
    async with state.db.connect() as connection:
        mapped = await voice_people(connection)
    return summary_of(summary, mapped.get(speaker))


@router.post("/speakers/{speaker}/samples/last")
async def add_last_sample(speaker: SpeakerId, request: Request, user: Admin) -> dict:
    """Keep the last utterance the satellite heard as one more sample."""
    state = request.app.state
    home, voice = await connections(state)
    answer = await with_home(state, home, lambda client: voice_id.call(client, "add_last_sample",
                                                                      {"speaker": speaker}))
    logger.info("Last utterance added to voice %s by %s", speaker, user["username"])
    score = answer.get("score") if isinstance(answer, dict) else None
    return {**await enrolled_speaker(state, voice, speaker), "score": score}


@router.post("/calibrate")
async def calibrate(data: Calibration, request: Request, user: Admin) -> dict:
    """Measure the voices against each other, moving no threshold unless told to."""
    state = request.app.state
    home = await home_connection(state)
    report = await with_home(state, home, lambda client: voice_id.call(client, "calibrate",
                                                                      {"apply": data.apply}))
    logger.info("Voice ID calibration run by %s%s", user["username"], " and applied" if data.apply else "")
    return report if isinstance(report, dict) else {}
