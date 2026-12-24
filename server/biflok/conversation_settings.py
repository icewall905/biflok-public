"""Saved conversation defaults for the local deployment."""

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import text

from .assistants import PROFILE_ID
from .settings_store import OptionalToken, SecretBox, timestamp, write_settings_row

KEY = "conversation"
Person = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)]


class QuietHours(BaseModel):
    """The window a household keeps to itself, as local times on the clock."""

    model_config = ConfigDict(extra="forbid")

    start: Annotated[str, StringConstraints(pattern=r"^([01][0-9]|2[0-3]):[0-5][0-9]$")] = "22:00"
    end: Annotated[str, StringConstraints(pattern=r"^([01][0-9]|2[0-3]):[0-5][0-9]$")] = "07:00"


class ConversationSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mixed_home_control: bool = False
    lab_assistant: Literal["biflok"] | Annotated[str, StringConstraints(pattern=PROFILE_ID)] = "biflok"
    weather_city: Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=100)] | None = None
    weather_language: Annotated[str, StringConstraints(pattern=r"^[a-z]{2}(?:_[a-z]{2})?$")] = "en"
    weather_units: Literal["metric", "imperial", "standard"] = "metric"
    history_turns: int = Field(default=10, ge=0, le=20)
    lab_memory_person: Person | None = None
    lab_memory_limit: int = Field(default=5, ge=1, le=10)
    # Seconds a voice satellite waits for the reply before a spoken hold update; 0 = never.
    hold_after_seconds: float = Field(default=4.0, ge=0, le=20)
    # Seconds into a voice look-up before a short fixed "Checking the forecast." is said,
    # unless the answer has already begun; 0 = never. Device commands never get one.
    acknowledge_after_seconds: float = Field(
        default=0.2, ge=0, le=5, json_schema_extra={"x-biflok-versioned": True})
    # A voice turn still working this long says it will get back to the person and carries
    # on in the background. Home Assistant's client gives up at 25 seconds.
    handoff_after_seconds: float = Field(default=20, ge=8, le=24)
    # The longest a turn may work: a handed-off voice turn, a console or a Matrix turn.
    background_max_seconds: int = Field(default=300, ge=30, le=1800)
    # A voice at a satellite may run music, lights and announcements without being recognised.
    household_control: bool = True

    # The noise gate. A classifier verdict under this floor is not trusted; on voice the
    # turn is then silent rather than handed to the generalist.
    classifier_min_confidence: float = Field(default=0.55, ge=0.3, le=0.9)
    # How likely the classifier must find a turn addressed to the assistant before the gate
    # lets it through, with the TV playing and without.
    addressed_threshold: float = Field(default=0.5, ge=0.2, le=0.9)
    media_addressed_threshold: float = Field(default=0.7, ge=0.3, le=0.95)
    # Tool rounds an unrecognised voice gets in one turn; it never spawns subagents. A
    # probable speaker gets the normal rounds. Three lets a read, a follow-up read and an
    # answer fit (turns 2008, 2062, 2101).
    voice_unidentified_tool_rounds: int = Field(default=3, ge=0, le=8)
    # A yes or a no at the same satellite may confirm the pending change without a name.
    confirm_same_place_unidentified: bool = True
    # How long a recognised speaker stays the presumed speaker in that room.
    presumed_identity_seconds: int = Field(default=90, ge=0, le=300)
    # Satellite id to the area ids whose audio it hears; empty means its own room.
    ambient_areas: dict[
        Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)],
        list[Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)]],
    ] = Field(default_factory=dict)
    # The listener waits this long for a follow-up while media is playing in the room.
    followup_window_media_seconds: int = Field(default=5, ge=0, le=30)
    # Satellites that keep listening for a few seconds after every answer, not only a question.
    # Their firmware has to close the window itself: Home Assistant would listen for 15 s.
    followup_satellites: list[
        Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)]
    ] = Field(default_factory=lambda: [
        "assist_satellite.office_office_assistant_assist_satellite",
        "assist_satellite.kitchen_speaker_assist_satellite",
        "assist_satellite.bathroom_bathroom_assistant_assist_satellite",
    ], max_length=16,
              json_schema_extra={"x-biflok-versioned": True})
    quiet_hours: QuietHours | None = None
    # Where a room timer nobody answered at its own speaker is asked next, all at once:
    # Home Assistant area ids or assist_satellite entity ids. Quiet hours hold these back.
    room_timer_fallback_speakers: list[
        Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128,
                                         pattern=r"^(?:assist_satellite\.)?[a-z0-9_]+$")]
    ] = Field(default_factory=lambda: ["living_room", "bathroom", "bedroom"], max_length=16,
              json_schema_extra={"x-biflok-versioned": True})
    # A soft chirp tells the room the assistant heard and chose to stay quiet.
    gate_earcon: bool = False
    daily_fun_fact: bool = False
    speculative_prefill: bool = False


class ConversationUpdate(ConversationSettings):
    weather_key: OptionalToken = None
    clear_weather_key: bool = False


async def get(engine) -> tuple[ConversationSettings, str | None]:
    if engine is None:
        return ConversationSettings(), None
    async with engine.connect() as connection:
        value = await connection.scalar(text("SELECT value FROM settings WHERE key = :key"), {"key": KEY})
    values = dict(value or {})
    key = values.pop("weather_key", None)
    return ConversationSettings.model_validate(values), key


def public_value(
    value: dict | None, updated_at: datetime | None = None, updated_by: str | None = None,
) -> dict:
    """Describe the saved defaults for the console, without the weather key itself."""
    values = dict(value or {})
    key = values.pop("weather_key", None)
    return {**ConversationSettings.model_validate(values).model_dump(), "has_weather_key": bool(key),
            "updated_at": timestamp(updated_at), "updated_by": updated_by}


async def public(engine) -> dict:
    """The console's view of the saved section, read straight from the row."""
    async with engine.connect() as connection:
        row = (await connection.execute(text("""
            SELECT value, updated_at, updated_by FROM settings WHERE key = :key
        """), {"key": KEY})).mappings().one_or_none()
    if row is None:
        return public_value(None)
    return public_value(row["value"], row["updated_at"], row["updated_by"])


async def save(engine, author: str, data: ConversationUpdate, box: SecretBox) -> dict:
    async with engine.begin() as connection:
        # The fixed transaction lock also serializes the first write, before a row exists.
        await connection.execute(text("SELECT pg_advisory_xact_lock(hashtext(:key))"), {"key": KEY})
        previous = await connection.scalar(text("SELECT value FROM settings WHERE key = :key"), {"key": KEY})
        key = (previous or {}).get("weather_key")
        if data.clear_weather_key:
            key = None
        elif data.weather_key is not None:
            key = box.encrypt(data.weather_key.get_secret_value())
        values = data.model_dump(exclude={"weather_key", "clear_weather_key"})
        saved = await write_settings_row(connection, author, KEY, KEY, {**values, "weather_key": key})
    return public_value(saved["value"], saved["updated_at"], saved["updated_by"])
