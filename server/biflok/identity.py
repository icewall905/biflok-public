"""Resolve a turn using identities assigned by a console administrator."""

from dataclasses import dataclass, replace
from hashlib import sha256
import logging
import re
from typing import Literal

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

logger = logging.getLogger("biflok.identity")

Trust = Literal["verified", "recognized", "probable", "household", "unknown"]
# The trusts that name no person: a voice the household has not put a name to.
UNNAMED = frozenset({"household", "unknown"})


@dataclass(frozen=True)
class Principal:
    person_key: str | None
    trust: Trust
    source: str
    reasons: tuple[str, ...] = ()
    kind: str | None = None
    shared: bool = False
    permissions: dict | None = None
    # A guess, not a name: the voice this satellite heard a moment ago, kept as probable.
    sticky: bool = False

    @property
    def group_chat(self) -> bool:
        """A text room other people read: nothing private or acting on the home is offered.

        A shared satellite is different: it is a household speaker in the person's own home,
        where reminders and device control are the point.
        """
        return self.shared and self.source == "matrix"

    def allows(self, operation: str, *, house_control: bool = False) -> bool:
        """What this identity may do, as the tool policy will rule on it.

        A tool is only offered when the policy would not refuse it, so the two agree: the
        policy binds a write that is not the house's own — a lock, a door, a delete, a
        message — to a person, and lets anybody in the room work a lamp or a speaker.
        """
        defaults = {
            "memory": self.trust in {"verified", "recognized"},
            "schedule": self.trust in {"verified", "recognized"},
            # Test phase (8 Dec 2026): only Biflok's saved Home Assistant blocklist limits
            # devices. Per-person permission rules can still switch writes off.
            "device_writes": house_control or self.kind in {"adult", "child"},
        }
        configured = (self.permissions or {}).get(self.trust, {})
        return bool(configured.get(operation, defaults[operation])) and defaults[operation]


def choose(turn, matches: dict[str, dict]) -> Principal:
    shared = bool(turn.satellite_id)
    speaker = turn.speaker
    user = matches.get("ha_user")
    voice = matches.get("speaker_id") if speaker and speaker.status != "unknown" else None
    if user:
        reasons = ("conflict",) if voice and voice["key"] != user["key"] else ()
        return Principal(user["key"], "verified", "ha_user", reasons, user["kind"], shared, user.get("rules"))
    if voice and speaker:
        return Principal(voice["key"], speaker.status, "speaker_id", (), voice["kind"], shared, voice.get("rules"))
    if not shared and (device := matches.get("device")):
        return Principal(device["key"], "recognized", "device", (), device["kind"], False, device.get("rules"))
    return Principal(None, "household" if shared else "unknown", "satellite" if shared else "none",
                     ("no mapped identity",), shared=shared)


async def resolve(turn, state, *, authenticated_ha: bool = False) -> Principal:
    parameters = {
        "user": turn.user_id if authenticated_ha else None,
        "speaker": turn.speaker.id if authenticated_ha and turn.speaker else None,
        "device": turn.device_id if authenticated_ha and not turn.satellite_id else None,
    }
    if state.db is None or not any(parameters.values()):
        return choose(turn, {})
    try:
        await observe(turn, state)
    except Exception:
        logger.exception("Could not record the heard identity")
    async with state.db.connect() as connection:
        rows = (await connection.execute(text("""
            SELECT i.kind AS identity_kind, p.key, p.kind, perm.rules
            FROM person_identities i JOIN people p ON p.key = i.person_key
            LEFT JOIN person_permissions perm ON perm.person_key = p.key
            WHERE p.enabled AND (
                (i.kind = 'ha_user' AND i.trust = 'verified' AND i.value = :user)
                OR (i.kind = 'speaker_id' AND i.trust = 'recognized' AND i.value = :speaker)
                OR (i.kind = 'device' AND i.trust = 'default' AND i.value = :device)
            )
        """), parameters)).mappings()
        return choose(turn, {row["identity_kind"]: dict(row) for row in rows})


async def presume(state, principal: Principal, turn, *, seconds: int) -> Principal:
    """The voice this satellite heard a moment ago, standing in for the speaker it lost.

    Recognition drops in the middle of a conversation, and a lamp or a track should not need
    a name the room gave a moment earlier. The person heard here within ``seconds`` stands in
    as a guess, logged as ``trust=presumed``: ``Principal.allows`` keeps a guessed voice to the
    house itself, so memory, the calendar, mail and messages stay behind a name. A voice the
    satellite recognised, a speaker it is unsure of, another satellite and a turn with no
    speaker at all all come back exactly as they resolved.
    """
    speaker = getattr(turn, "speaker", None)
    if seconds <= 0 or not getattr(turn, "satellite_id", None) or principal.trust not in UNNAMED \
            or speaker is None or speaker.status != "unknown" or getattr(state, "db", None) is None:
        return principal
    try:
        async with state.db.connect() as connection:
            row = (await connection.execute(text("""
                SELECT t.person_key, p.kind
                FROM conversation_turns t LEFT JOIN people p ON p.key = t.person_key
                WHERE t.satellite_id = :satellite AND t.person_key IS NOT NULL
                    AND t.trust IN ('recognized', 'verified') AND t.kind = 'exchange'
                    AND t.created_at > now() - make_interval(secs => :seconds)
                ORDER BY t.created_at DESC
                LIMIT 1
            """), {"satellite": turn.satellite_id, "seconds": seconds})).mappings().first()
    except SQLAlchemyError:
        logger.warning("Could not read who this satellite heard a moment ago", exc_info=True)
        return principal
    if row is None:
        return principal
    # The transcript keeps the trust vocabulary the table allows, so the presumption is a
    # probable match, which already carries no memory and no schedule.
    return replace(
        principal, person_key=row["person_key"], trust="probable", kind=row["kind"], sticky=True,
        shared=True, reasons=principal.reasons + (f"the voice heard here within {seconds} s",),
    )


def person_key(value: str) -> str | None:
    key = re.sub(r"[^a-z0-9_-]+", "-", value.lower()).strip("-_")[:64]
    return key if key and key != "household" and re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", key) else None


# A child's request is a child's on every route: the fallback that reaches a generalist with
# no persona of its own, the probation lane that takes the tools away, and a tired evening
# all still hand a parent's decision to a parent.
CHILD_SAFETY = (
    "The person asking is a child. Anything that is a parent's call — sweets, bedtime, more "
    "screen time, the door — is handed over to a parent in your own voice, never granted or "
    "refused, and a child pushing a boundary still gets an answer, never silence."
)


def child_guard(principal) -> str:
    """The rule a recognised child's turn carries, however the turn was answered."""
    return CHILD_SAFETY if principal is not None and principal.kind == "child" else ""


async def observe(turn, state) -> None:
    """Record who Biflok heard and give a recognized voice its own profile.

    Only callers authenticated as the Home Assistant integration reach this. A
    recognized voice ID with no profile gets a guest profile named after the
    voice, unless an administrator dismissed that voice or erased that profile.
    Guests get memories and preferences but no scheduling or device writes until
    an administrator changes their kind.
    """
    speaker = turn.speaker if turn.speaker and turn.speaker.status != "unknown" and turn.speaker.id else None
    rows = [{"kind": kind, "value": value, "label": label, "ha_person": ha_person, "status": status}
            for kind, value, label, ha_person, status in (
                ("speaker_id", speaker and speaker.id, speaker and speaker.name, speaker and speaker.person,
                 speaker and speaker.status),
                ("ha_user", turn.user_id, None, None, None),
                ("device", None if turn.satellite_id else turn.device_id, None, None, None),
            ) if value]
    if not rows:
        return
    async with state.db.begin() as connection:
        for row in rows:
            await connection.execute(text("""
                INSERT INTO heard_identities (kind, value, label, ha_person, last_status,
                                              last_satellite_id, last_area_id)
                VALUES (:kind, :value, :label, :ha_person, :status, :satellite, :area)
                ON CONFLICT (kind, value) DO UPDATE SET last_seen_at = now(),
                    turn_count = heard_identities.turn_count + 1,
                    label = COALESCE(EXCLUDED.label, heard_identities.label),
                    ha_person = COALESCE(EXCLUDED.ha_person, heard_identities.ha_person),
                    last_status = EXCLUDED.last_status,
                    last_satellite_id = COALESCE(EXCLUDED.last_satellite_id, heard_identities.last_satellite_id),
                    last_area_id = COALESCE(EXCLUDED.last_area_id, heard_identities.last_area_id)
            """), {**row, "satellite": turn.satellite_id, "area": turn.area_id})
        if speaker is None or speaker.status != "recognized" or not (key := person_key(speaker.id)):
            return
        claimed = await connection.scalar(text("""
            SELECT EXISTS (SELECT 1 FROM person_identities WHERE kind = 'speaker_id' AND value = :value)
                OR EXISTS (SELECT 1 FROM heard_identities WHERE kind = 'speaker_id' AND value = :value AND dismissed)
                OR EXISTS (SELECT 1 FROM settings_revisions WHERE section = 'person_erasure'
                           AND snapshot->>'key_hash' = :hash)
        """), {"value": speaker.id, "hash": sha256(key.encode()).hexdigest()})
        if claimed:
            return
        await connection.execute(text("""
            INSERT INTO people (key, display_name, kind) VALUES (:key, :name, 'guest')
            ON CONFLICT DO NOTHING
        """), {"key": key, "name": speaker.name or speaker.id.title()})
        await connection.execute(text("""
            INSERT INTO person_identities (person_key, kind, value, trust)
            VALUES (:key, 'speaker_id', :value, 'recognized') ON CONFLICT DO NOTHING
        """), {"key": key, "value": speaker.id})
        if speaker.person:
            await connection.execute(text("""
                INSERT INTO person_identities (person_key, kind, value, trust)
                VALUES (:key, 'ha_person', :value, 'recognized') ON CONFLICT DO NOTHING
            """), {"key": key, "value": speaker.person})
        logger.info("Linked voice %s to profile %s", speaker.id, key)


async def describe(state, principal: Principal) -> dict:
    if state.db is None or principal.person_key is None:
        return {}
    async with state.db.connect() as connection:
        row = (await connection.execute(text("""
            SELECT p.display_name, extract(year FROM age(
                (now() AT TIME ZONE p.timezone)::date, p.birthday
            ))::integer AS age, p.language, p.timezone,
            COALESCE((SELECT jsonb_object_agg(key, value) FROM person_preferences
                WHERE person_key = p.key), '{}') AS preferences,
            CASE WHEN :show_reminders THEN COALESCE((
                SELECT jsonb_agg(jsonb_build_object('text', due.message, 'at', due.due_at)
                    ORDER BY due.due_at)
                FROM (SELECT j.message, j.due_at FROM jobs j
                    WHERE j.person_key = p.key AND j.kind = 'reminder' AND j.status = 'queued'
                    AND (j.due_at AT TIME ZONE p.timezone)::date = (now() AT TIME ZONE p.timezone)::date
                    ORDER BY j.due_at LIMIT 3) AS due
            ), '[]') END AS reminders_today,
            CASE WHEN :can_review THEN (
                SELECT m.content FROM memories m WHERE m.person = p.key AND m.scope = 'person'
                    AND m.status = 'pending' AND (m.sensitivity = 'normal' OR :private)
                    AND m.deleted_at IS NULL
                    AND (m.expires_at IS NULL OR m.expires_at > now())
                ORDER BY m.updated_at DESC, m.id DESC LIMIT 1
            ) END AS latest_suggestion
            FROM people p WHERE p.key = :key AND p.enabled
        """), {"key": principal.person_key,
                "show_reminders": principal.allows("schedule") and not principal.shared,
                "can_review": principal.allows("memory"), "private": not principal.shared})).mappings().first()
        if row is None:
            return {}
        result = {key: value for key, value in row.items() if value is not None}
        if principal.trust == "probable":
            result.pop("age", None)
            result["preferences"] = {
                key: value for key, value in result["preferences"].items()
                if key in {"reply_length", "language", "tone", "units"}
            }
        return result


@dataclass(frozen=True)
class PersonSettings:
    """What a tool needs to know about one person, read in a single query."""

    display_name: str
    timezone: str
    language: str | None
    preferences: dict
    channels: tuple[dict, ...]


async def person_settings(state, key: str) -> PersonSettings | None:
    """Read a person's timezone, language, preferences and enabled channels at once."""
    if state.db is None:
        return None
    async with state.db.connect() as connection:
        row = (await connection.execute(text("""
            SELECT p.display_name, p.timezone, p.language,
                COALESCE((SELECT jsonb_object_agg(key, value) FROM person_preferences
                    WHERE person_key = p.key), '{}') AS preferences,
                COALESCE((SELECT jsonb_agg(jsonb_build_object(
                        'kind', c.kind, 'target', c.target, 'priority', c.priority,
                        'quiet_hours', c.quiet_hours) ORDER BY c.priority, c.kind, c.target)
                    FROM person_channels c WHERE c.person_key = p.key AND c.enabled), '[]') AS channels
            FROM people p WHERE p.key = :key AND p.enabled
        """), {"key": key})).mappings().first()
    return PersonSettings(row["display_name"], row["timezone"], row["language"], row["preferences"],
                          tuple(row["channels"])) if row else None


async def announce_name(state, turn) -> str | None:
    """The name the house hears when this person broadcasts: their alias, else their name.

    An alias saved in the person's own profile wins, so a house of children hears "Dad asks"
    from the person the registry calls Hugo. Only a verified or recognised identity is
    named; a probable match is a guess, and a guess the whole house hears is worse than no
    name at all.
    """
    principal = getattr(turn, "_principal", None)
    if principal is None or principal.trust not in {"verified", "recognized"} \
            or principal.kind not in {"adult", "child"} or not principal.person_key:
        return None
    try:
        settings = await person_settings(state, principal.person_key)
    except SQLAlchemyError:
        settings = None
    if settings is not None:
        alias = settings.preferences.get("announce_name")
        if isinstance(alias, str) and alias.strip():
            return alias.strip()
        if settings.display_name.strip():
            return settings.display_name.strip()
    speaker = turn.speaker
    return speaker.name.strip() if speaker is not None and speaker.name and speaker.name.strip() else None


async def console_principal(state, key: str, trust: Trust) -> Principal | None:
    async with state.db.connect() as connection:
        row = (await connection.execute(text("""
            SELECT p.kind, perm.rules
            FROM people p LEFT JOIN person_permissions perm ON perm.person_key = p.key
            WHERE p.key = :key AND p.enabled
        """), {"key": key})).mappings().first()
    return Principal(key, trust, "console_lab", ("selected by administrator",),
                     row["kind"], permissions=row["rules"]) if row else None


async def matrix_principal(state, mxid: str, *, shared: bool = False) -> Principal | None:
    """Resolve the person an administrator linked to one Matrix account.

    Only a verified link answers: a homeserver account is otherwise as anonymous as a
    stranger's voice, so an unlinked sender reaches nothing.
    """
    if state.db is None:
        return None
    async with state.db.connect() as connection:
        row = (await connection.execute(text("""
            SELECT p.key, p.kind, perm.rules
            FROM person_identities i JOIN people p ON p.key = i.person_key
            LEFT JOIN person_permissions perm ON perm.person_key = p.key
            WHERE i.kind = 'matrix' AND i.trust = 'verified' AND i.value = :mxid AND p.enabled
        """), {"mxid": mxid})).mappings().first()
    return Principal(row["key"], "verified", "matrix", (), row["kind"], shared,
                     row["rules"]) if row else None


def matrix_allowlist_principal(mxid: str, *, shared: bool = False) -> Principal:
    """Answer an account an administrator listed under Settings → Matrix.

    Nobody said whose account it is, so it gets the plain assistant: no memories, no
    reminders and no device control until the account is linked to a person.
    """
    return Principal(
        None, "verified", "matrix_allowlist", (f"{mxid} is listed by an administrator",),
        None, shared,
        {"verified": {"memory": False, "schedule": False, "device_writes": False}},
    )


async def console_account(state, username: str) -> Principal | None:
    if state.db is None:
        return None
    async with state.db.connect() as connection:
        row = (await connection.execute(text("""
            SELECT p.key, p.kind, perm.rules
            FROM person_identities i JOIN people p ON p.key = i.person_key
            LEFT JOIN person_permissions perm ON perm.person_key = p.key
            WHERE i.kind = 'console_user' AND i.trust = 'verified' AND i.value = :username AND p.enabled
        """), {"username": username})).mappings().first()
    return Principal(row["key"], "verified", "console_user", (), row["kind"],
                     permissions=row["rules"]) if row else None
