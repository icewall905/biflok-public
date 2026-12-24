"""Administrative registry editing and account-scoped personal data."""

from datetime import date
from hashlib import sha256
import json
import re
from typing import Annotated, Literal
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx
from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import AwareDatetime, BaseModel, BeforeValidator, ConfigDict, Field, StringConstraints, field_validator, model_validator
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from . import lists, notify, reach
from .accounts import (
    CANNOT_TEST, TESTABLE_KINDS, AccountChange, AccountDraft, AccountStore, NewAccount,
    check_connection,
)
from .admin import Admin, User, Username
from .auth import invite_account
from .colony import retention
from .memory import SOURCE_TURN, NewMemory, record_event
from .notify import (
    delivery_plan, http_account, matrix_account, matrix_mode, read_notifications, send_gotify,
    send_matrix, send_matrix_dm, send_notification, send_ntfy,
)
from .people_import import import_people
from .rules import NewRule, RuleChange, RuleKind, RuleStatus, RuleStore, RuleText
from .settings_store import SecretStorageUnavailable, public_home_assistant_sections, read_home_assistant

router = APIRouter(prefix="/admin/api/people")
Key = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9_-]{0,63}$")]
Label = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)]
TimeOfDay = Annotated[str, StringConstraints(pattern=r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")]
PersonRuleID = Annotated[int, Field(ge=1, le=2**63 - 1)]


class Profile(BaseModel):
    model_config = ConfigDict(extra="forbid")
    display_name: Label
    kind: Literal["adult", "child", "guest"] = "guest"
    birthday: date | None = None
    language: str | None = Field(default=None, max_length=35)
    timezone: Label = "UTC"
    gender: Literal["female", "male", "nonbinary"] | None = None
    enabled: bool = True

    @field_validator("timezone")
    @classmethod
    def validate_timezone(cls, value):
        try:
            ZoneInfo(value)
        except (ValueError, ZoneInfoNotFoundError) as exc:
            raise ValueError("Choose a valid timezone") from exc
        return value


class CreateProfile(Profile):
    key: Key


class UpdateProfile(Profile):
    updated_at: AwareDatetime


class Identity(BaseModel):
    kind: Literal["ha_user", "ha_person", "speaker_id", "device", "matrix", "console_user"]
    value: Label

    @model_validator(mode="after")
    def ha_user_is_an_id(self):
        # A Home Assistant user is matched by its 32-character ID; a name typed here (as
        # "hugo" once was) matches no caller and silently drops the person's tools.
        if self.kind == "ha_user" and not re.fullmatch(r"[0-9a-f]{32}", self.value):
            raise ValueError("A Home Assistant user is its 32-character user ID, as in Settings → People → Users.")
        if self.kind == "ha_person" and not re.fullmatch(r"person\.[a-z0-9_]+", self.value):
            raise ValueError("A Home Assistant person is an entity ID such as person.hugo.")
        return self

    @property
    def trust(self):
        return {"ha_user": "verified", "console_user": "verified", "device": "default"}.get(
            self.kind, "recognized"
        )


class Identities(BaseModel):
    updated_at: AwareDatetime
    identities: list[Identity] = Field(max_length=100)


async def require_person_access(connection, key: str, user: dict, *, update_profile: bool = False) -> None:
    if user["role"] == "admin":
        return
    profile_lock = "NO KEY UPDATE" if update_profile else "SHARE"
    allowed = await connection.scalar(text(f"""
        SELECT p.key FROM people p JOIN person_identities i ON i.person_key = p.key
        WHERE i.kind = 'console_user' AND i.trust = 'verified' AND i.value = :username
            AND p.key = :key AND p.enabled
        FOR {profile_lock} OF p FOR SHARE OF i
    """), {"key": key, "username": user["username"]})
    if allowed is None:
        raise HTTPException(403, "You can only access your own profile.")


async def is_own_person(connection, key: str, user: dict) -> bool:
    """True when the signed-in console user is this person (the admin role does not count)."""
    return bool(await connection.scalar(text("""
        SELECT 1 FROM person_identities
        WHERE kind = 'console_user' AND trust = 'verified' AND value = :username AND person_key = :key
    """), {"key": key, "username": user["username"]}))


async def profile(connection, key: str) -> dict:
    row = (await connection.execute(text("SELECT * FROM people WHERE key = :key"), {"key": key})).mappings().first()
    if row is None:
        raise HTTPException(404, "Person not found")
    return dict(row)


@router.get("")
async def list_people(request: Request, user: Admin):
    async with request.app.state.db.connect() as connection:
        rows = (await connection.execute(text("""
            SELECT p.*, extract(year FROM age(
                    (now() AT TIME ZONE p.timezone)::date, p.birthday
                ))::integer AS age,
                (SELECT count(*) FROM memories m WHERE m.person = p.key
                    AND m.scope = 'person' AND m.status = 'active' AND m.deleted_at IS NULL) AS memory_count,
                (SELECT count(*) FROM memories m WHERE m.person = p.key
                    AND m.scope = 'person' AND m.status = 'pending') AS pending_count,
                ARRAY(SELECT DISTINCT i.kind FROM person_identities i WHERE i.person_key = p.key
                    AND i.kind IN ('ha_user', 'speaker_id', 'device') ORDER BY i.kind) AS identity_kinds,
                (SELECT messages::jsonb #>> '{context,satellite_id}' FROM turns
                    WHERE messages::jsonb #>> '{context,principal,person_key}' = p.key
                        AND messages::jsonb #>> '{context,satellite_id}' IS NOT NULL
                    ORDER BY id DESC LIMIT 1) AS last_seen_satellite
            FROM people p ORDER BY lower(display_name), key
        """))).mappings()
        return [dict(row) for row in rows]


@router.post("", status_code=201)
async def add_person(data: CreateProfile, request: Request, user: Admin):
    if data.key == "household":
        raise HTTPException(422, "Household is a reserved key")
    async with request.app.state.db.begin() as connection:
        key = await connection.scalar(text("""
            INSERT INTO people (key, display_name, kind, birthday, language, timezone, gender, enabled)
            VALUES (:key, :display_name, :kind, :birthday, :language, :timezone, :gender, :enabled)
            ON CONFLICT DO NOTHING RETURNING key
        """), data.model_dump())
        if key is None:
            raise HTTPException(409, "That key is already in use")
        return await profile(connection, key)


@router.post("/import")
async def import_legacy(request: Request, user: Admin):
    state = request.app.state
    count = await import_people(state.db, state.router.catalog.people, state.settings.tool_adults)
    return {"eligible_profiles": count}


HEARD = """
    SELECT h.kind, h.value, h.label, h.ha_person, h.first_seen_at, h.last_seen_at AS seen_at,
        h.turn_count, h.last_status, h.last_satellite_id, h.last_area_id, h.dismissed,
        p.key AS person_key, p.display_name, p.kind AS person_kind
    FROM heard_identities h
    LEFT JOIN person_identities i ON i.kind = h.kind AND i.value = h.value
    LEFT JOIN people p ON p.key = i.person_key
"""


@router.get("/unmapped-identities")
async def unmapped_identities(request: Request, user: Admin):
    async with request.app.state.db.connect() as connection:
        rows = (await connection.execute(text(
            HEARD + " WHERE i.value IS NULL AND NOT h.dismissed ORDER BY h.last_seen_at DESC LIMIT 100"
        ))).mappings()
        return [dict(row) for row in rows]


@router.get("/heard")
async def heard(request: Request, user: Admin):
    """Everyone and everything Biflok has heard from, newest first."""
    async with request.app.state.db.connect() as connection:
        rows = (await connection.execute(text(HEARD + " ORDER BY h.last_seen_at DESC LIMIT 500"))).mappings()
        return [dict(row) for row in rows]


class HeardChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["ha_user", "speaker_id", "device"]
    value: Label
    person_key: Key | None = None
    create: CreateProfile | None = None
    dismissed: bool | None = None


@router.post("/heard")
async def change_heard(data: HeardChange, request: Request, user: Admin):
    """Link a heard identity to a person, create one for it, unlink it, or hide it."""
    if data.person_key and data.create:
        raise HTTPException(422, "Choose a person or create one, not both")
    identity = Identity(kind=data.kind, value=data.value)
    try:
        async with request.app.state.db.begin() as connection:
            found = await connection.scalar(text("""
                SELECT 1 FROM heard_identities WHERE kind = :kind AND value = :value FOR UPDATE
            """), {"kind": data.kind, "value": data.value})
            if found is None:
                raise HTTPException(404, "Biflok has not heard that identity")
            if data.dismissed is not None:
                await connection.execute(text("""
                    UPDATE heard_identities SET dismissed = :dismissed WHERE kind = :kind AND value = :value
                """), {"kind": data.kind, "value": data.value, "dismissed": data.dismissed})
            target = data.person_key
            if data.create:
                target = await connection.scalar(text("""
                    INSERT INTO people (key, display_name, kind, birthday, language, timezone, gender, enabled)
                    VALUES (:key, :display_name, :kind, :birthday, :language, :timezone, :gender, :enabled)
                    ON CONFLICT DO NOTHING RETURNING key
                """), data.create.model_dump())
                if target is None:
                    raise HTTPException(409, "That key is already in use")
            if target or data.dismissed is None:
                previous = await connection.scalar(text("""
                    DELETE FROM person_identities WHERE kind = :kind AND value = :value RETURNING person_key
                """), {"kind": data.kind, "value": data.value})
                if target:
                    await profile(connection, target)
                    await connection.execute(text("""
                        INSERT INTO person_identities (person_key, kind, value, trust)
                        VALUES (:key, :kind, :value, :trust)
                    """), {"key": target, **identity.model_dump(), "trust": identity.trust})
                await connection.execute(text("""
                    UPDATE people SET updated_at = clock_timestamp() WHERE key IN (:a, :b)
                """), {"a": previous or "", "b": target or ""})
    except IntegrityError as exc:
        raise HTTPException(409, "That identity could not be linked") from exc
    return {"ok": True}


@router.get("/memory-inbox")
async def memory_inbox(request: Request, user: Admin):
    async with request.app.state.db.connect() as connection:
        rows = (await connection.execute(text(f"""
            SELECT m.id, m.person, m.scope, p.display_name, m.content, m.status, m.source,
                m.source_turn_id, m.sensitivity, m.updated_at,
                {SOURCE_TURN.replace("memories.", "m.")}
            FROM memories m LEFT JOIN people p ON p.key = m.person AND m.scope = 'person'
            WHERE m.deleted_at IS NULL AND (
                m.status = 'pending' OR m.scope = 'household'
                OR (m.source = 'learned' AND m.status = 'active' AND m.updated_at >= now() - interval '7 days')
            )
            ORDER BY (m.status = 'pending') DESC, m.updated_at DESC LIMIT 200
        """))).mappings()
        return [dict(row) for row in rows]


@router.get("/{key}")
async def get_person(key: Key, request: Request, user: Admin):
    async with request.app.state.db.connect() as connection:
        return await profile(connection, key)


@router.put("/{key}")
async def update_person(key: Key, data: UpdateProfile, request: Request, user: Admin):
    async with request.app.state.db.begin() as connection:
        changed = await connection.scalar(text("""
            UPDATE people SET display_name = :display_name, kind = :kind, birthday = :birthday,
                language = :language, timezone = :timezone, gender = :gender, enabled = :enabled,
                updated_at = clock_timestamp()
            WHERE key = :key AND updated_at = :updated_at RETURNING key
        """), {"key": key, **data.model_dump()})
        result = await profile(connection, key)
        if changed is None:
            raise HTTPException(409, "Reload this profile before saving")
        return result


class PersonInvite(BaseModel):
    """A sign-in name for this person; the person key is the default name."""

    model_config = ConfigDict(extra="forbid")
    username: Username | None = None
    role: Literal["viewer", "admin"] = "viewer"


@router.post("/{key}/invite", status_code=201)
async def invite_person_login(
    key: Key, request: Request, user: Admin, data: PersonInvite | None = None,
):
    """Invite a person to sign in, linked to them before the link is ever used."""
    async with request.app.state.db.connect() as connection:
        await profile(connection, key)
    draft = data or PersonInvite()
    return await invite_account(request.app.state.db, draft.username or key, draft.role, person_key=key)


@router.get("/{key}/identities")
async def get_identities(key: Key, request: Request, user: Admin):
    async with request.app.state.db.connect() as connection:
        row = (await connection.execute(text("""
            SELECT p.updated_at, COALESCE(
                jsonb_agg(jsonb_build_object('kind', i.kind, 'value', i.value, 'trust', i.trust)
                    ORDER BY i.kind, i.value) FILTER (WHERE i.kind IS NOT NULL), '[]'
            ) AS identities
            FROM people p LEFT JOIN person_identities i ON i.person_key = p.key
            WHERE p.key = :key GROUP BY p.key
        """), {"key": key})).mappings().first()
        if row is None:
            raise HTTPException(404, "Person not found")
        return dict(row)


@router.put("/{key}/identities")
async def put_identities(key: Key, data: Identities, request: Request, user: Admin):
    if len({(item.kind, item.value) for item in data.identities}) != len(data.identities):
        raise HTTPException(422, "Each identity can appear only once")
    try:
        async with request.app.state.db.begin() as connection:
            revision = await connection.scalar(text("""
                UPDATE people SET updated_at = clock_timestamp()
                WHERE key = :key AND updated_at = :updated_at RETURNING updated_at
            """), {"key": key, "updated_at": data.updated_at})
            if revision is None:
                await profile(connection, key)
                raise HTTPException(409, "Reload these identities before saving")
            await connection.execute(text("DELETE FROM person_identities WHERE person_key = :key"), {"key": key})
            if data.identities:
                await connection.execute(text("""
                    INSERT INTO person_identities (person_key, kind, value, trust)
                    VALUES (:key, :kind, :value, :trust)
                """), [{"key": key, **item.model_dump(), "trust": item.trust} for item in data.identities])
    except IntegrityError as exc:
        raise HTTPException(409, "An identity already belongs to another person") from exc
    return {"updated_at": revision, "identities": [
        {**item.model_dump(), "trust": item.trust} for item in data.identities
    ]}


@router.get("/{key}/memories")
async def get_memories(key: Key, request: Request, user: User,
                       status: Literal["active", "pending", "rejected", "forgotten"] | None = None,
                       query: Annotated[str, StringConstraints(max_length=128)] = ""):
    async with request.app.state.db.connect() as connection:
        await require_person_access(connection, key, user)
        if key != "household":
            await profile(connection, key)
        # A forgotten memory is gone from every list but Audit; asking for status
        # "forgotten" by name still finds it.
        rows = (await connection.execute(text(f"""
            SELECT id, category, content, status, confidence, source, source_turn_id, sensitivity, updated_at,
                {SOURCE_TURN}
            FROM memories
            WHERE ((:key = 'household' AND scope = 'household')
                   OR (:key <> 'household' AND scope = 'person' AND person = :key))
                AND (CASE WHEN CAST(:status AS text) IS NULL THEN status <> 'forgotten' ELSE status = :status END)
                AND strpos(lower(content), lower(:query)) > 0
            ORDER BY updated_at DESC, id DESC LIMIT 200
        """), {"key": key, "status": status, "query": query})).mappings()
        return [dict(row) for row in rows]


@router.post("/{key}/memories", status_code=201)
async def add_person_memory(key: Key, data: NewMemory, request: Request, user: User):
    """Save a note for one person, or one the whole household shares."""
    household = key == "household"
    async with request.app.state.db.begin() as connection:
        await require_person_access(connection, key, user)
        if not household:
            await profile(connection, key)
        memory_id = await connection.scalar(text("""
            INSERT INTO memories (person, scope, category, content, importance, sensitivity)
            VALUES (:key, :scope, :category, :content, :importance, :sensitivity)
            RETURNING id
        """), {
            "key": key,
            "scope": "household" if household else "person",
            # A household memory is recalled for everyone, so it must stay normal;
            # a personal note is private to its owner.
            "sensitivity": "normal" if household else "private",
            **data.model_dump(),
        })
        await record_event(connection, person=key, kind="remember", memory_id=memory_id,
                           detail={"category": data.category, "embedded": False})
    return {"id": memory_id}


class MemoryChange(BaseModel):
    memory_id: int = Field(ge=1, le=2**63 - 1)
    updated_at: AwareDatetime


@router.post("/{key}/memories/{action}")
async def change_memory(key: Key, action: Literal["approve", "reject", "forget", "restore"],
                        data: MemoryChange, request: Request, user: User):
    source, target = {
        "approve": ("pending", "active"), "reject": ("pending", "rejected"),
        "forget": ("active", "forgotten"), "restore": ("forgotten", "active"),
    }[action]
    async with request.app.state.db.begin() as connection:
        await require_person_access(connection, key, user)
        changed = await connection.scalar(text("""
            UPDATE memories SET status = :target, updated_at = clock_timestamp(),
                deleted_at = CASE WHEN :target = 'forgotten' THEN now() END
            WHERE id = :id AND updated_at = :revision AND status = :source
                AND ((:key = 'household' AND scope = 'household')
                     OR (:key <> 'household' AND scope = 'person' AND person = :key))
            RETURNING id
        """), {"key": key, "id": data.memory_id, "revision": data.updated_at,
                "source": source, "target": target})
        if changed is None:
            raise HTTPException(409, "Reload this memory before saving")
    return {"id": changed, "status": target}


class NewPersonRule(BaseModel):
    """One line the person says about themselves, in their own words."""

    model_config = ConfigDict(extra="forbid")
    kind: RuleKind
    text: RuleText
    # When it stops holding; None holds for good.
    valid_until: AwareDatetime | None = None


@router.get("/{key}/rules")
async def get_rules(key: Key, request: Request, user: User,
                    kind: RuleKind | None = None, status: RuleStatus | None = None):
    """Everything this person told Biflok to keep in mind, newest first."""
    async with request.app.state.db.connect() as connection:
        await require_person_access(connection, key, user)
        await profile(connection, key)
    return [rule.model_dump(mode="json") for rule in await RuleStore(request.app.state.db).list(
        key, kinds=[kind] if kind else None, statuses=[status] if status else None,
    )]


@router.post("/{key}/rules", status_code=201)
async def add_person_rule(key: Key, data: NewPersonRule, request: Request, user: User):
    """Add a rule the person stated themselves: active, explicit and certain."""
    async with request.app.state.db.connect() as connection:
        await require_person_access(connection, key, user)
        await profile(connection, key)
    rule = await RuleStore(request.app.state.db).create(NewRule(
        person_key=key, kind=data.kind, text=data.text, source="explicit", confidence=1,
        status="active", source_turn_id=None, valid_until=data.valid_until,
    ))
    return rule.model_dump(mode="json")


@router.put("/{key}/rules/{rule_id}")
async def edit_person_rule(key: Key, rule_id: PersonRuleID, data: RuleChange, request: Request,
                           user: User):
    """Edit or retire one of the person's own rules; nothing is overwritten silently."""
    # valid_until may be sent as null on purpose: that clears the end.
    if not data.model_fields_set:
        raise HTTPException(422, "Give at least one field to change")
    store = RuleStore(request.app.state.db)
    async with request.app.state.db.connect() as connection:
        await require_person_access(connection, key, user)
        await profile(connection, key)
        if await store.get(rule_id, person_key=key) is None:
            raise HTTPException(404, "Rule not found")
    rule = await store.update(rule_id, data, person_key=key)
    if rule is None:
        raise HTTPException(404, "Rule not found")
    return rule.model_dump(mode="json")


@router.delete("/{key}/rules/{rule_id}", status_code=204)
async def delete_person_rule(key: Key, rule_id: PersonRuleID, request: Request, user: User):
    async with request.app.state.db.connect() as connection:
        await require_person_access(connection, key, user)
        await profile(connection, key)
    if not await RuleStore(request.app.state.db).delete(rule_id, person_key=key):
        raise HTTPException(404, "Rule not found")


class TrustRules(BaseModel):
    model_config = ConfigDict(extra="forbid")
    memory: bool
    schedule: bool
    device_writes: bool


class PermissionUpdate(BaseModel):
    updated_at: AwareDatetime
    recognized: TrustRules
    verified: TrustRules


@router.get("/{key}/permissions")
async def get_permissions(key: Key, request: Request, user: Admin):
    async with request.app.state.db.connect() as connection:
        person = await profile(connection, key)
        rules = await connection.scalar(text("SELECT rules FROM person_permissions WHERE person_key = :key"), {"key": key})
        return {"updated_at": person["updated_at"], **(rules or {
            "recognized": {"memory": True, "schedule": True, "device_writes": True},
            "verified": {"memory": True, "schedule": True, "device_writes": True},
        })}


@router.put("/{key}/permissions")
async def put_permissions(key: Key, data: PermissionUpdate, request: Request, user: Admin):
    rules = data.model_dump_json(exclude={"updated_at"})
    async with request.app.state.db.begin() as connection:
        revision = await connection.scalar(text("""
            UPDATE people SET updated_at = clock_timestamp()
            WHERE key = :key AND updated_at = :updated_at RETURNING updated_at
        """), {"key": key, "updated_at": data.updated_at})
        if revision is None:
            await profile(connection, key)
            raise HTTPException(409, "Reload these permissions before saving")
        await connection.execute(text("""
            INSERT INTO person_permissions (person_key, rules) VALUES (:key, CAST(:rules AS jsonb))
            ON CONFLICT (person_key) DO UPDATE SET rules = excluded.rules
        """), {"key": key, "rules": rules})
        return {**data.model_dump(), "updated_at": revision}


class QuietHours(BaseModel):
    start: Annotated[str, StringConstraints(pattern=r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")]
    end: Annotated[str, StringConstraints(pattern=r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")]


def blank_entity(value):
    """Treat an empty presence field as no gate at all."""
    if isinstance(value, str):
        return value.strip() or None
    return value


PresenceEntity = Annotated[
    Annotated[str, StringConstraints(pattern=r"^[a-z0-9_]+\.[a-z0-9_]+$", max_length=120)] | None,
    BeforeValidator(blank_entity),
]


class Channel(BaseModel):
    kind: Literal["ha_notify", "matrix", "speaker_area", "ntfy", "gotify", "desktop"]
    target: Label
    priority: int = Field(ge=0, le=1000)
    quiet_hours: QuietHours | None = None
    enabled: bool = True
    presence_entity: PresenceEntity = None

    @field_validator("target")
    @classmethod
    def validate_target(cls, value, info):
        kind = info.data.get("kind")
        if kind == "ha_notify" and not re.fullmatch(r"[a-z0-9_]+", value):
            raise ValueError("Enter the Home Assistant notify service name without the notify prefix")
        if kind == "ntfy" and not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", value):
            raise ValueError("An Ntfy topic is 1 to 64 letters, digits, dashes or underscores")
        if kind == "matrix" and matrix_mode(value) is None:
            raise ValueError("Enter a Matrix room id such as !home:matrix.example, a room alias "
                             "such as #home:matrix.example, or your Matrix ID such as @you:matrix.example")
        return value


class Channels(BaseModel):
    updated_at: AwareDatetime
    channels: list[Channel] = Field(max_length=25)


@router.get("/{key}/channels")
async def get_channels(key: Key, request: Request, user: User):
    async with request.app.state.db.connect() as connection:
        await require_person_access(connection, key, user)
        person = await profile(connection, key)
        rows = (await connection.execute(text("""
            SELECT kind, target, priority, quiet_hours, enabled, presence_entity FROM person_channels
            WHERE person_key = :key ORDER BY priority, kind, target
        """), {"key": key})).mappings()
        channels = [dict(row) for row in rows]
    for channel in channels:
        # Whether a Matrix row names a room to post in, or a person the bot writes to.
        channel["mode"] = matrix_mode(str(channel["target"])) if channel["kind"] == "matrix" else None
    return {"updated_at": person["updated_at"], "channels": channels,
            "notify_enabled": (await read_notifications(request.app.state.db)).enabled}


@router.get("/{key}/channels/plan")
async def get_channels_plan(key: Key, request: Request, user: User) -> dict:
    """Where this person's reminders would go, in the order delivery would try them."""
    async with request.app.state.db.connect() as connection:
        await require_person_access(connection, key, user)
        await profile(connection, key)
    return await delivery_plan(request.app.state.db, request.app.state.secret_box, key)


class ReachPlanUpdate(BaseModel):
    updated_at: AwareDatetime
    rules: dict[reach.Purpose, reach.ReachRule] = Field(default_factory=dict)


@router.get("/{key}/reach-plan")
async def get_reach_plan(key: Key, request: Request, user: User) -> dict:
    """For each kind of message, where to reach this person and when to try the next place."""
    async with request.app.state.db.connect() as connection:
        await require_person_access(connection, key, user)
        person = await profile(connection, key)
        value = await connection.scalar(text("""
            SELECT value FROM person_preferences WHERE person_key = :key AND key = :field
        """), {"key": key, "field": reach.KEY})
    return {"updated_at": person["updated_at"], **reach.public(reach.parse(value))}


@router.put("/{key}/reach-plan")
async def put_reach_plan(key: Key, data: ReachPlanUpdate, request: Request, user: User) -> dict:
    plan = reach.ReachPlan(rules=data.rules)
    async with request.app.state.db.begin() as connection:
        await require_person_access(connection, key, user, update_profile=True)
        revision = await connection.scalar(text("""
            UPDATE people SET updated_at = clock_timestamp()
            WHERE key = :key AND updated_at = :updated_at RETURNING updated_at
        """), {"key": key, "updated_at": data.updated_at})
        if revision is None:
            await profile(connection, key)
            raise HTTPException(409, "Reload this reach plan before saving")
        if plan.rules:
            await connection.execute(text("""
                INSERT INTO person_preferences (person_key, key, value, source, confidence)
                VALUES (:key, :field, CAST(:value AS jsonb), 'explicit', 1)
                ON CONFLICT (person_key, key) DO UPDATE SET value = excluded.value, source = 'explicit',
                    confidence = 1, source_turn_id = NULL, updated_at = clock_timestamp()
            """), {"key": key, "field": reach.KEY, "value": plan.model_dump_json()})
        else:
            await connection.execute(text(
                "DELETE FROM person_preferences WHERE person_key = :key AND key = :field"
            ), {"key": key, "field": reach.KEY})
    return {"updated_at": revision, **reach.public(plan)}


@router.put("/{key}/channels")
async def put_channels(key: Key, data: Channels, request: Request, user: User):
    if len({(channel.kind, channel.target) for channel in data.channels}) != len(data.channels):
        raise HTTPException(422, "Each channel can appear only once")
    async with request.app.state.db.begin() as connection:
        await require_person_access(connection, key, user, update_profile=True)
        revision = await connection.scalar(text("""
            UPDATE people SET updated_at = clock_timestamp()
            WHERE key = :key AND updated_at = :updated_at RETURNING updated_at
        """), {"key": key, "updated_at": data.updated_at})
        if revision is None:
            await profile(connection, key)
            raise HTTPException(409, "Reload these channels before saving")
        if user["role"] != "admin":
            # A person may reorder, pause, quiet or remove their channels, and add their
            # own Matrix room, but only an administrator points them at a phone or speaker.
            approved = {(row.kind, row.target) for row in await connection.execute(text("""
                SELECT kind, target FROM person_channels WHERE person_key = :key
            """), {"key": key})}
            added = {(channel.kind, channel.target) for channel in data.channels
                     if channel.kind in {"ha_notify", "speaker_area"}} - approved
            if added:
                raise HTTPException(403, "Ask an administrator to add a new phone or speaker channel")
        await connection.execute(text("DELETE FROM person_channels WHERE person_key = :key"), {"key": key})
        if data.channels:
            await connection.execute(text("""
                INSERT INTO person_channels
                    (person_key, kind, target, priority, quiet_hours, enabled, presence_entity)
                VALUES (:key, :kind, :target, :priority, CAST(:quiet_hours AS jsonb), :enabled,
                    :presence_entity)
            """), [{
                **channel.model_dump(exclude={"quiet_hours"}), "key": key,
                "quiet_hours": channel.quiet_hours.model_dump_json() if channel.quiet_hours else None,
            } for channel in data.channels])
        return {"updated_at": revision, "channels": data.channels}


class BriefSchedule(BaseModel):
    enabled: bool = False
    time: TimeOfDay = "07:00"


class DigestSchedule(BriefSchedule):
    time: TimeOfDay = "18:00"
    weekday: int = Field(default=6, ge=0, le=6)


class PreferenceValues(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reply_length: Literal["short", "normal", "detailed"] | None = None
    units: Literal["metric", "imperial", "standard"] | None = None
    language: Annotated[Label, StringConstraints(max_length=35)] | None = None
    tone: Label | None = None
    wake_greeting: Label | None = None
    news_topics: list[Label] | None = Field(default=None, max_length=20)
    music_taste: list[Label] | None = Field(default=None, max_length=20)
    diet: list[Label] | None = Field(default=None, max_length=20)
    morning_brief: BriefSchedule | None = None
    weekly_digest: DigestSchedule | None = None
    routine_suggestions: bool | None = None
    morning_time: TimeOfDay | None = None
    evening_time: TimeOfDay | None = None
    night_time: TimeOfDay | None = None
    assistant_name: Label | None = None
    announce_name: Label | None = None
    formality: Literal["casual", "neutral", "formal"] | None = None
    emoji: bool | None = None
    default_channel: Literal["phone", "speaker", "matrix", "console", "desktop"] | None = None
    speaker_fallback_all: bool | None = None
    brief_sections: list[Label] | None = Field(default=None, max_length=20)
    default_list: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1,
                                                   max_length=lists.MAX_LIST_NAME)] | None = None

    @field_validator("default_list")
    @classmethod
    def validate_default_list(cls, value):
        if value is not None and not lists.is_list_name(value):
            raise ValueError("Name a Home Assistant list as todo.<name>, or say shopping or tasks")
        return value


class PreferenceUpdate(BaseModel):
    updated_at: AwareDatetime
    values: PreferenceValues


@router.get("/{key}/preferences")
async def get_preferences(key: Key, request: Request, user: User):
    async with request.app.state.db.connect() as connection:
        await require_person_access(connection, key, user)
        person = await profile(connection, key)
        rows = (await connection.execute(text("""
            SELECT key, value, source, confidence, source_turn_id, updated_at
            FROM person_preferences WHERE person_key = :key ORDER BY key
        """), {"key": key})).mappings()
        return {"updated_at": person["updated_at"], "preferences": [dict(row) for row in rows]}


@router.put("/{key}/preferences")
async def put_preferences(key: Key, data: PreferenceUpdate, request: Request, user: User):
    values = data.values.model_dump(exclude_unset=True)
    if user["role"] != "admin" and values.keys() & {"morning_brief", "weekly_digest", "routine_suggestions"}:
        raise HTTPException(403, "Ask an administrator to change proactive delivery settings.")
    async with request.app.state.db.begin() as connection:
        await require_person_access(connection, key, user, update_profile=True)
        revision = await connection.scalar(text("""
            UPDATE people SET updated_at = clock_timestamp()
            WHERE key = :key AND updated_at = :updated_at RETURNING updated_at
        """), {"key": key, "updated_at": data.updated_at})
        if revision is None:
            await profile(connection, key)
            raise HTTPException(409, "Reload these preferences before saving")
        for field, value in values.items():
            if value is None:
                await connection.execute(text("DELETE FROM person_preferences WHERE person_key = :key AND key = :field"),
                                         {"key": key, "field": field})
            else:
                await connection.execute(text("""
                    INSERT INTO person_preferences (person_key, key, value, source, confidence)
                    VALUES (:key, :field, CAST(:value AS jsonb), 'explicit', 1)
                    ON CONFLICT (person_key, key) DO UPDATE SET value = excluded.value, source = 'explicit',
                        confidence = 1, source_turn_id = NULL, updated_at = clock_timestamp()
                """), {"key": key, "field": field, "value": json.dumps(value)})
        return {"updated_at": revision}


@router.get("/{key}/jobs")
async def get_person_jobs(key: Key, request: Request, user: User, history: bool = False):
    async with request.app.state.db.connect() as connection:
        await require_person_access(connection, key, user)
        await profile(connection, key)
        rows = (await connection.execute(text("""
            SELECT id, kind, message, status, due_at, notify_status, delivered_at, notified_at,
                   acknowledged_at, speaker_prompt_until, speaker_fallback_at,
                   NULLIF(split_part(notify_channel, ':', 1), '') AS notify_kind
            FROM jobs
            WHERE person_key = :key
              AND (NOT :history OR (
                   kind IN ('reminder', 'timer')
                   AND (due_at <= now() OR status IN ('delivered', 'cancelled'))
              ))
            ORDER BY CASE WHEN :history THEN COALESCE(delivered_at, due_at) ELSE due_at END DESC, id DESC
            LIMIT :limit
        """), {"key": key, "history": history, "limit": 20 if history else 100})).mappings()
        return [dict(row) for row in rows]

@router.get("/{key}/activity")
async def person_activity(key: Key, request: Request, user: User):
    async with request.app.state.db.connect() as connection:
        await require_person_access(connection, key, user)
        await profile(connection, key)
        rows = (await connection.execute(text("""
            SELECT id, turn_id, created_at, source, outcome,
                messages::jsonb #>> '{context,principal,trust}' AS trust,
                messages::jsonb #>> '{context,satellite_id}' AS satellite
            FROM turns WHERE messages::jsonb #>> '{context,principal,person_key}' = :key
            ORDER BY id DESC LIMIT 50
        """), {"key": key})).mappings()
        return [dict(row) for row in rows]


TURN_TIMELINE = """
    'turn' AS kind, t.id, t.created_at AS at, t.thread_key, t.channel, t.source,
    t.user_text, t.reply_text, t.outbound_kind, t.episode_id
"""
EPISODE_TIMELINE = """
    'episode' AS kind, e.id, COALESCE(e.ended_at, e.created_at) AS at, e.thread_key,
    e.title, e.summary, e.turn_count, e.channels
"""


async def timeline(connection, key: str, *, before: AwareDatetime | None, limit: int,
                   thread: str | None = None) -> list[dict]:
    """The person's conversation turns and episodes, newest first.

    ``thread`` narrows the turns to one thread prefix; the episodes stay the person's own,
    because only personal threads are summarized.
    """
    params = {"key": key, "before": before, "limit": limit}
    turns_filter = "t.person_key = :key"
    if thread is not None:
        turns_filter = "starts_with(t.thread_key, :thread)"
        params["thread"] = thread
    turns = (await connection.execute(text(f"""
        SELECT {TURN_TIMELINE} FROM conversation_turns t
        WHERE {turns_filter} AND (CAST(:before AS timestamptz) IS NULL OR t.created_at < :before)
        ORDER BY t.created_at DESC LIMIT :limit
    """), params)).mappings()
    episodes = (await connection.execute(text(f"""
        SELECT {EPISODE_TIMELINE} FROM episodes e
        WHERE e.person_key = :key
            AND (CAST(:before AS timestamptz) IS NULL OR COALESCE(e.ended_at, e.created_at) < :before)
        ORDER BY COALESCE(e.ended_at, e.created_at) DESC LIMIT :limit
    """), params)).mappings()
    rows = [dict(row) for row in turns] + [dict(row) for row in episodes]
    rows.sort(key=lambda row: row["at"], reverse=True)
    return rows[:limit]


@router.get("/{key}/timeline")
async def person_timeline(key: Key, request: Request, user: User,
                          before: AwareDatetime | None = None,
                          limit: Annotated[int, Query(ge=1, le=200)] = 50) -> list[dict]:
    """Everything Biflok remembers of this person's conversations, newest first."""
    async with request.app.state.db.connect() as connection:
        await require_person_access(connection, key, user)
        await profile(connection, key)
        return await timeline(connection, key, before=before, limit=limit)


@router.get("/{key}/export")
async def export_person(key: Key, request: Request, user: Admin):
    engine = request.app.state.db
    async with engine.begin() as connection:
        await connection.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        result = {"profile": await profile(connection, key)}
        for section, statement in (
            ("identities", "SELECT kind, value, trust FROM person_identities WHERE person_key = :key ORDER BY kind, value"),
            ("channels", "SELECT kind, target, priority, quiet_hours, enabled, presence_entity FROM person_channels WHERE person_key = :key ORDER BY priority"),
            ("permissions", "SELECT rules FROM person_permissions WHERE person_key = :key"),
            ("preferences", "SELECT key, value, source, confidence, source_turn_id, updated_at FROM person_preferences WHERE person_key = :key"),
            ("memories", """
                SELECT id, content, status, sensitivity, category, source, source_turn_id, confidence, updated_at
                FROM memories WHERE person = :key AND scope = 'person' ORDER BY id
            """),
            ("jobs", "SELECT id, kind, message, due_at, status FROM jobs WHERE person_key = :key ORDER BY id"),
            ("schedules", "SELECT * FROM schedules WHERE person_key = :key ORDER BY id"),
            ("watches", """
                SELECT COALESCE(legacy_watch_id, id) AS id, person_key, title, instruction,
                    schedule_id, tools, condition, match_hint, state, last_run_at, last_result,
                    CASE WHEN status = 'needs_you' THEN 'failed' ELSE status END AS status,
                    expires_at, max_runs, runs, created_at, updated_at
                FROM automations WHERE kind = 'watch' AND person_key = :key ORDER BY id
            """),
            ("watch_runs", """
                SELECT r.id, COALESCE(a.legacy_watch_id, a.id) AS watch_id, r.started_at,
                    r.duration_ms, r.outcome, r.summary, r.changed, r.trace_turn_id,
                    NULL::timestamptz AS occurrence
                FROM automation_runs r JOIN automations a ON a.id = r.automation_id
                WHERE a.kind = 'watch' AND a.person_key = :key ORDER BY r.id
            """),
            ("packages", "SELECT * FROM packages WHERE person_key = :key ORDER BY id"),
            ("person_rules", "SELECT * FROM person_rules WHERE person_key = :key ORDER BY id"),
            ("person_accounts", """
                SELECT id, kind, label, config, enabled, verified_at, created_at, updated_at
                FROM person_accounts WHERE person_key = :key ORDER BY id
            """),
            ("conversation_turns", """
                SELECT id, turn_id, created_at, assistant_id, trust, sticky, thread_key, channel,
                    source, satellite_id, device_id, area_id, room_id, conversation_id, user_text,
                    reply_text, kind, outbound_kind, recallable, episode_id
                FROM conversation_turns WHERE person_key = :key ORDER BY id
            """),
            ("episodes", """
                SELECT id, assistant_id, thread_key, started_at, ended_at, turn_count, channels,
                    title, summary, keywords, open_loops, importance, recallable, status, created_at
                FROM episodes WHERE person_key = :key ORDER BY id
            """),
            ("open_loops", """
                SELECT id, assistant_id, episode_id, text, due_after, expires_at, status,
                    surfaced_at, created_at
                FROM open_loops WHERE person_key = :key ORDER BY id
            """),
        ):
            rows = (await connection.execute(text(statement), {"key": key})).mappings()
            result[section] = [dict(row) for row in rows]
        # A mission is a projection rather than a statement: the colony module owns which of its
        # fields may leave the household, and reads them in this same read-only transaction.
        result["colony_missions"] = await retention.export_missions(connection, owner_key=key)
        return result


class MemoryEdit(MemoryChange):
    content: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]
    category: Literal["fact", "preference", "event", "routine"]
    sensitivity: Literal["normal", "private"]


@router.put("/{key}/memories")
async def edit_person_memory(key: Key, data: MemoryEdit, request: Request, user: User):
    async with request.app.state.db.begin() as connection:
        await require_person_access(connection, key, user)
        found = await connection.scalar(text("""
            UPDATE memories SET content = :content, category = :category, sensitivity = :sensitivity,
                embedding = NULL, updated_at = clock_timestamp(), source = 'explicit', confidence = 1
            WHERE id = :memory_id AND updated_at = :updated_at AND status IN ('active', 'pending')
                AND ((:key = 'household' AND scope = 'household')
                     OR (:key <> 'household' AND scope = 'person' AND person = :key))
            RETURNING id
        """), {"key": key, **data.model_dump()})
        if found is None:
            raise HTTPException(409, "Reload this memory before saving")
        return {"id": found}


class ChannelTest(BaseModel):
    kind: Literal["ha_notify", "matrix", "speaker_area", "ntfy", "gotify", "desktop"] = "ha_notify"
    target: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)]


@router.post("/{key}/channels/test")
async def test_person_channel(key: Key, data: ChannelTest, request: Request, user: User):
    state = request.app.state
    async with state.db.connect() as connection:
        await require_person_access(connection, key, user)
    notifications = await read_notifications(state.db)
    if not notifications.enabled:
        raise HTTPException(409, "Notifications are switched off")
    route = None
    if data.kind == notify.SPEAKER:
        person = await notify.person_channels(state.db, key)
        candidates = notify.channel_routes(person["channels"], person["local_time"]) if person else []
        route = next((candidate for candidate in candidates
                      if candidate.kind == notify.SPEAKER and candidate.target == data.target), None)
        if route is None:
            raise HTTPException(404, "Save and enable this channel before testing")
        if route.quiet:
            raise HTTPException(409, "This speaker channel is in quiet hours")
        if route.target.startswith(notify.MEDIA_PLAYER) and notifications.tts_entity is None:
            raise HTTPException(409, "Set a TTS entity in notification settings first")
    channel = data.target
    if route is None:
        async with state.db.connect() as connection:
            channel = await connection.scalar(text("""
                SELECT c.target FROM person_channels c JOIN people p ON p.key = c.person_key
                WHERE p.enabled AND c.enabled AND c.person_key = :key
                    AND c.kind = :kind AND c.target = :target
            """), {"key": key, "kind": data.kind, "target": data.target})
        if channel is None:
            raise HTTPException(404, "Save and enable this channel before testing")
    if data.kind == notify.DESKTOP:
        from .desktop import notices as desktop_notices
        if not await desktop_notices.reachable(state.db, key):
            raise HTTPException(409, notify.DESKTOP_OFFLINE)
        await desktop_notices.queue(state.db, key, "Biflok",
                                    "This is a test notification from Biflok.")
        return {"status": "sent"}
    if data.kind == "matrix":
        test_id = f"test-{uuid4().hex}"
        message = "This is a test notification from Biflok."
        if matrix_mode(channel) == "dm":
            status, error = await send_matrix_dm(state.db, state.secret_box, channel, test_id, message)
            if status == "skipped":
                raise HTTPException(409, error)
        else:
            account = await matrix_account(state.db, state.secret_box, key)
            if account is None:
                raise HTTPException(409, "Add an enabled Matrix account for this person first")
            result = await send_matrix(*account, channel, test_id, message)
            status, error = result.status, result.error
        if status != "sent":
            raise HTTPException(502, error)
        return {"status": status}
    if data.kind in {"ntfy", "gotify"}:
        account = await http_account(state.db, state.secret_box, key, data.kind)
        if account is None:
            raise HTTPException(409, f"Add an enabled {data.kind.capitalize()} account for this person first")
        url, token = account
        status, error = (await send_ntfy(url, token, channel, "Biflok test", "This is a test notification.")
                         if data.kind == "ntfy" else
                         await send_gotify(url, token, "Biflok test", "This is a test notification."))
        if status != "sent":
            raise HTTPException(502, error)
        return {"status": status}
    try:
        settings = await read_home_assistant(state.db, state.secret_box)
    except SecretStorageUnavailable:
        raise HTTPException(409, "The Home Assistant connection is unavailable") from None
    if settings.url is None or settings.token is None:
        raise HTTPException(409, "Set up the Home Assistant connection first")
    async with httpx.AsyncClient(base_url=settings.url, verify=settings.verify_tls,
                                 headers={"Authorization": f"Bearer {settings.token.get_secret_value()}"},
                                 timeout=httpx.Timeout(10, connect=5), trust_env=False) as client:
        if route is None:
            status, error = await send_notification(client, channel, "Biflok test", "This is a test notification.")
        else:
            _, policy = await public_home_assistant_sections(state.db)
            status, error = await notify.test_speaker_channel(
                client, route, notifications.tts_entity, set(policy["blocklist"]),
            )
    if status == "skipped":
        raise HTTPException(409, error)
    if status != "sent":
        raise HTTPException(502, error)
    return {"status": status}


PersonAccountID = Annotated[int, Field(ge=1, le=2**63 - 1)]


def account_store(request: Request) -> AccountStore:
    """The store that seals this deployment's account secrets with its own box."""
    return AccountStore(request.app.state.db, request.app.state.secret_box)


# A mail account opens a private mailbox, so only its owner may see or change it; an admin
# manages every other kind of account for the household, never this one.
MAIL_NOT_YOURS = "Only this person can connect or change their own mail account."


async def _refuse_foreign_mail(request: Request, key: str, account_id: int, user: dict) -> None:
    """Answer someone else's mail account as missing, for an admin too."""
    account = await account_store(request).get(account_id, person_key=key)
    if account is not None and account.kind == "imap":
        async with request.app.state.db.connect() as connection:
            if not await is_own_person(connection, key, user):
                raise HTTPException(404, "Account not found")


@router.get("/{key}/accounts")
async def get_accounts(key: Key, request: Request, user: User):
    """The services this person connected, without any secret or ciphertext."""
    async with request.app.state.db.connect() as connection:
        await require_person_access(connection, key, user)
        await profile(connection, key)
        own = await is_own_person(connection, key, user)
    return [account.model_dump(mode="json") for account in await account_store(request).list(key)
            if own or account.kind != "imap"]


@router.post("/{key}/accounts", status_code=201)
async def add_account(key: Key, data: AccountDraft, request: Request, user: User):
    """Connect one account for this person; its secret is sealed and never echoed."""
    async with request.app.state.db.connect() as connection:
        await require_person_access(connection, key, user)
        await profile(connection, key)
        if data.kind == "imap" and not await is_own_person(connection, key, user):
            raise HTTPException(403, MAIL_NOT_YOURS)
    try:
        account = await account_store(request).create(NewAccount(person_key=key, **data.model_dump()))
    except SecretStorageUnavailable as error:
        raise HTTPException(503, error.message) from None
    except ValueError as error:
        raise HTTPException(422, str(error)) from None
    except IntegrityError as exc:
        raise HTTPException(409, "That label is already used for this kind of account") from exc
    return account.model_dump(mode="json")


@router.put("/{key}/accounts/{account_id}")
async def update_account(key: Key, account_id: PersonAccountID, data: AccountChange, request: Request,
                         user: User):
    """Change one account; an absent or blank secret keeps the stored one."""
    if not data.model_fields_set:
        raise HTTPException(422, "Give at least one field to change")
    emptied = sorted(field for field in data.model_fields_set
                     if field != "secret" and getattr(data, field) is None)
    if emptied:
        raise HTTPException(422, f"{emptied[0]} cannot be left empty")
    async with request.app.state.db.connect() as connection:
        await require_person_access(connection, key, user)
        await profile(connection, key)
    await _refuse_foreign_mail(request, key, account_id, user)
    try:
        account = await account_store(request).update(account_id, data, person_key=key)
    except SecretStorageUnavailable as error:
        raise HTTPException(503, error.message) from None
    except ValueError as error:
        raise HTTPException(422, str(error)) from None
    except IntegrityError as exc:
        raise HTTPException(409, "That label is already used for this kind of account") from exc
    if account is None:
        raise HTTPException(404, "Account not found")
    return account.model_dump(mode="json")


@router.delete("/{key}/accounts/{account_id}", status_code=204)
async def delete_account(key: Key, account_id: PersonAccountID, request: Request, user: User) -> None:
    async with request.app.state.db.connect() as connection:
        await require_person_access(connection, key, user)
        await profile(connection, key)
    await _refuse_foreign_mail(request, key, account_id, user)
    if not await account_store(request).delete(account_id, person_key=key):
        raise HTTPException(404, "Account not found")


@router.post("/{key}/accounts/{account_id}/test")
async def test_account(key: Key, account_id: PersonAccountID, request: Request, user: User) -> dict:
    """Reach the connected service with the stored secret, and keep the moment it worked."""
    state = request.app.state
    async with state.db.connect() as connection:
        await require_person_access(connection, key, user)
        await profile(connection, key)
    await _refuse_foreign_mail(request, key, account_id, user)
    store = account_store(request)
    account = await store.get(account_id, person_key=key)
    if account is None:
        raise HTTPException(404, "Account not found")
    if account.kind not in TESTABLE_KINDS:
        raise HTTPException(422, CANNOT_TEST)
    try:
        secret = await store.secret(account_id, person_key=key)
    except SecretStorageUnavailable as error:
        raise HTTPException(503, error.message) from None
    # A test hands the check its own transport here, the way it replaces state.client.
    result = await check_connection(account.kind, account.config, secret,
                                    transport=getattr(state, "account_transport", None))
    if not result["ok"]:
        raise HTTPException(502, result["message"])
    if account.kind == "matrix":
        await store.adopt_matrix(account_id, user_id=result.get("user_id"),
                                 token=result.get("access_token"), person_key=key)
    verified = await store.verify(account_id, person_key=key)
    return {"ok": True, "message": result["message"],
            "account": (verified or account).model_dump(mode="json")}


class Erasure(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirm: Key
    updated_at: AwareDatetime


@router.delete("/{key}")
async def erase_person(key: Key, data: Erasure, request: Request, user: Admin):
    if data.confirm != key:
        raise HTTPException(422, "Type the profile key to confirm erasure")
    async with request.app.state.db.begin() as connection:
        found = await connection.scalar(text("""
            SELECT key FROM people WHERE key = :key AND updated_at = :expected FOR UPDATE
        """), {"key": key, "expected": data.updated_at})
        if found is None:
            await profile(connection, key)
            raise HTTPException(409, "Reload this profile before erasing it")
        params = {"key": key}
        await connection.execute(text("DELETE FROM memory_learning_queue WHERE person_key = :key"), params)
        await connection.execute(text("""
            DELETE FROM memory_events WHERE person = :key AND (
                memory_id IS NULL OR memory_id IN (SELECT id FROM memories WHERE person = :key AND scope = 'person')
            )
        """), params)
        await connection.execute(text("DELETE FROM memories WHERE person = :key AND scope = 'person'"), params)
        await connection.execute(text("DELETE FROM jobs WHERE person_key = :key OR owner = :key"), params)
        await connection.execute(text("DELETE FROM tool_actions WHERE actor_id = :key"), params)
        await connection.execute(text("""
            DELETE FROM turns WHERE messages::jsonb #>> '{context,principal,person_key}' = :key
        """), params)
        await connection.execute(text("DELETE FROM conversation_turns WHERE person_key = :key"), params)
        await connection.execute(text("DELETE FROM open_loops WHERE person_key = :key"), params)
        await connection.execute(text("DELETE FROM episodes WHERE person_key = :key"), params)
        await connection.execute(text("""
            UPDATE settings SET value = jsonb_set(value, '{targets}', (value->'targets') - CAST(:key AS text))
            WHERE key = 'notifications' AND (value->'targets') ? :key
        """), params)
        await connection.execute(text("DELETE FROM people WHERE key = :key"), params)
        audit = {"key_hash": sha256(key.encode()).hexdigest()}
        await connection.execute(text("""
            INSERT INTO settings_revisions (author, section, snapshot)
            VALUES (:author, 'person_erasure', CAST(:audit AS jsonb))
        """), {"author": user["username"], "audit": json.dumps(audit)})
    request.app.state.recent_turns.forget_person(key)
    if continuity := getattr(request.app.state, "continuity", None):
        continuity.forget(key)
    return {"erased": True}
