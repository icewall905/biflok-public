"""The Desktop bee's settings: one section of the encrypted settings store.

The console edits these keys at ``/admin/api/settings/desktop``. The session loop and the
observer read them through :func:`read`, and the ``welcome`` message advertises the step cap,
the observe cadence and the confirmation list.

A stored value outside its bounds is clamped on the way out, for the same reason
``memory_v2_settings`` clamps: a hand edit of the settings row, or a value left behind by an
older release, must never stop a turn.
"""

from datetime import datetime
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from ..settings_store import timestamp, write_settings_row

KEY = "desktop"
SECTION = "desktop"

# The bounds a stored or posted number is held to, shared by the model and the clamp below.
MIN_STEPS, MAX_STEPS = 1, 60
MIN_OBSERVE_SECONDS, MAX_OBSERVE_SECONDS = 10, 300
# A tool name is a short grant name such as ``desktop.type_submit`` or ``web_search``.
MAX_TOOLS = 64
MAX_TOOL_NAME = 64
BOUNDS: dict[str, tuple[int, int]] = {
    "max_steps": (MIN_STEPS, MAX_STEPS),
    "observe_min_seconds": (MIN_OBSERVE_SECONDS, MAX_OBSERVE_SECONDS),
}
SWITCHES = ("enabled", "retain_turn_text", "remote_enabled", "allow_server_writes")
LISTS = ("confirm_tools", "allowed_server_tools")

ToolName = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_TOOL_NAME),
]


class DesktopSettings(BaseModel):
    """What the Desktop bee may do, how far it may go and how much of the screen it keeps."""

    model_config = ConfigDict(extra="forbid")

    # The kill switch for the whole feature: off refuses every desktop session.
    enabled: bool = True
    # Steps the model may take in one turn; the loop ends the turn at this cap.
    max_steps: int = Field(default=25, ge=MIN_STEPS, le=MAX_STEPS)
    # The observer's cadence: one note at most this often, whatever the client sends.
    observe_min_seconds: int = Field(default=20, ge=MIN_OBSERVE_SECONDS, le=MAX_OBSERVE_SECONDS)
    # The desktop tools the user has to confirm before the client runs them.
    confirm_tools: list[ToolName] = Field(
        default_factory=lambda: ["desktop.type_submit"], max_length=MAX_TOOLS,
    )
    # Server-side tools the owner gave the bee (exact ids or ``prefix.*``), on top of its pack.
    allowed_server_tools: list[ToolName] = Field(default_factory=list, max_length=MAX_TOOLS)
    # Off: only read tools from that list. On: write tools too (reminders, lists, notes...).
    # A write that needs a confirmation is still refused, because a desktop turn has no
    # confirmation step for server tools; the model is told so and can say it.
    allow_server_writes: bool = False
    # Kept off by default: a trace holds typed text only when the owner asks for it.
    retain_turn_text: bool = False
    # The kill switch for phone remote control (android-app-plan/03 §3.4); each PC opts in too.
    remote_enabled: bool = True


def _tool_names(value: Any) -> list[str] | None:
    """A stored tool list as clean names, or ``None`` when it is not a list at all."""
    if not isinstance(value, list):
        return None
    names: list[str] = []
    for item in value:
        if not isinstance(item, str):
            continue
        name = item.strip()
        if name and len(name) <= MAX_TOOL_NAME and name not in names:
            names.append(name)
    return names[:MAX_TOOLS]


def from_value(value: Any) -> DesktopSettings:
    """A stored section as the settings a session uses, ignoring and clamping anything else.

    Unknown keys are dropped, numbers are clamped into their bounds (an unreadable one keeps
    its field's default), tool lists are cleaned and a section that still does not validate
    falls back to the defaults: a settings row is never a reason for a session to fail.
    """
    stored = value if isinstance(value, dict) else {}
    known = set(DesktopSettings.model_fields)
    values: dict[str, Any] = {name: stored[name] for name in stored if name in known}
    for name, (low, high) in BOUNDS.items():
        if name not in values:
            continue
        number = values[name]
        if isinstance(number, bool) or not isinstance(number, (int, float)):
            values.pop(name)
        else:
            values[name] = min(max(int(number), low), high)
    for name in LISTS:
        if name not in values:
            continue
        tools = _tool_names(values[name])
        # A list of nothing but junk keeps the field's default rather than quietly emptying
        # the confirmation list; an owner's own empty list stays empty.
        if tools is None or (not tools and values[name]):
            values.pop(name)
        else:
            values[name] = tools
    for name in SWITCHES:
        if name in values and not isinstance(values[name], bool):
            values.pop(name)
    try:
        return DesktopSettings.model_validate(values)
    except ValidationError:
        return DesktopSettings()


def public_value(
    value: dict | None, updated_at: datetime | None = None, updated_by: str | None = None,
) -> dict:
    """Describe the saved section for the console, with its defaults filled in."""
    return {**from_value(value).model_dump(), "updated_at": timestamp(updated_at),
            "updated_by": updated_by}


async def public(engine: AsyncEngine) -> dict:
    """The console's view of the saved section, read straight from the row."""
    async with engine.connect() as connection:
        row = (await connection.execute(text("""
            SELECT value, updated_at, updated_by FROM settings WHERE key = :key
        """), {"key": KEY})).mappings().one_or_none()
    if row is None:
        return public_value(None)
    return public_value(row["value"], row["updated_at"], row["updated_by"])


async def read(engine: AsyncEngine) -> DesktopSettings:
    """The settings a session uses: the stored section, or its defaults where nothing is saved."""
    async with engine.connect() as connection:
        value = await connection.scalar(text("SELECT value FROM settings WHERE key = :key"),
                                       {"key": KEY})
    return from_value(value)


async def save(engine: AsyncEngine, author: str, data: DesktopSettings) -> dict:
    """Store the section and the revision that says who changed it."""
    async with engine.begin() as connection:
        saved = await write_settings_row(connection, author, KEY, SECTION, data.model_dump())
    return public_value(saved["value"], saved["updated_at"], saved["updated_by"])
