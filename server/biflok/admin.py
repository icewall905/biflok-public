"""Authenticated routes for the admin console."""

import asyncio
from contextlib import asynccontextmanager
import os
import re
import secrets
from time import perf_counter
from typing import Annotated, Literal
from uuid import uuid4

import httpx
from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, SecretStr, StringConstraints, model_validator
from sqlalchemy import text

from . import (
    api_tokens,
    assistants as profiles,
    auth,
    bee_matrix,
    conversation_settings,
    db,
    explain as explainer,
    followups as followup_store,
    home_control,
    identity,
    lists as household_lists,
    memory_v2_settings,
    model_settings,
    music,
    standing_task_settings,
    locale_settings,
    telemetry,
    turn_labels as turn_label_store,
)
from .config import Settings
from .desktop import settings as desktop_settings
from .env_aliases import resolve_setting
from .conversation import Turn, model_only_prompt, run_turn, stream_turn, unavailable_switch_reply, wants_stream
from .curation import CurationSettings, public_curation, save_curation
from .integration_bundle import (
    BundleUnavailable,
    build_integration_zip,
    bundle_filename,
    bundle_root,
    integration_version,
)
from .jobs import Job, JobConflict, JobKind, JobQueue, JobStatus, NewJob, Reschedule
from .llm import ModelError, answer
from .matrix_bot import (
    BotConflict,
    MatrixUserId,
    MatrixUsername,
    public_matrix_bot,
    invite_address,
    link_matrix_identity,
    matrix_account_sign_in,
    read_matrix_bot,
    save_matrix_bot,
    sign_in,
    sign_in_and_ping,
    test_matrix_bot,
)
from .memory import Curator, Memory, MemoryEvent, MemoryStore, NewMemory
from .notify import (
    NotificationSettings,
    notify_services,
    public_notifications,
    save_notifications,
)
from .persona_seed import seed_from_prompt
from .persona_self import SelfEvent, SelfRefused, SelfStore, Trait
from .routing.catalog import (
    CATCHPHRASE_PHRASES,
    NAME_ALIASES,
    NOT_FOR_ME_PHRASES,
    PROTECTED_EXPERTS,
    REACTION_WORDS,
    STANDALONE_WORDS,
    RoutingConfig,
)
from .routing.classifier import build_classifier
from .routing.engine import RouteResult, Router, RoutingInput
from .settings_store import (
    BaseUrl,
    HomeAssistantSettings,
    HomeControlConflict,
    HomeControlSettings,
    OptionalToken,
    SecretBox,
    SecretStorageUnavailable,
    public_home_assistant_sections,
    read_home_assistant,
    recent_settings_revisions,
    save_home_assistant,
    save_home_control,
    test_home_assistant,
)
from .tools.builtin import CalculatorArguments, EntityArguments, read_tools
from .tools.execution import Budget, Decision, Executor
from .tools.ledger import MemoryLedger
from .tools.policy import Actor, Approvals, Context
from .tools.registry import Registry
from .tools.replay import ReplayRequest, ReplayResult, replay
from .tools.sources import Definition, ToolSource, delete_source, list_sources, load_tools, save_source

router = APIRouter(prefix="/admin/api")
User = Annotated[dict, Depends(auth.session_user)]
Admin = Annotated[dict, Depends(auth.require_admin)]


class Login(BaseModel):
    username: str = Field(min_length=1, max_length=128)
    password: str = Field(min_length=1, max_length=512)


Username = Annotated[str, StringConstraints(
    strip_whitespace=True, min_length=1, max_length=128, pattern=r"^[a-zA-Z0-9_.@-]+$",
)]
PersonKeyName = Annotated[str, StringConstraints(
    strip_whitespace=True, min_length=1, max_length=64, pattern=r"^[a-z0-9][a-z0-9_-]{0,63}$",
)]


class AccountInvite(BaseModel):
    username: Username
    role: Literal["viewer", "admin"]
    person_key: PersonKeyName | None = None


class AccountUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: Literal["viewer", "admin"]
    person_key: PersonKeyName | None = None


class NewApiToken(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]
    scope: Literal["full", "limited"] = "limited"
    # Reviewed optional request field (UP-43): only a full token may allow writes.
    can_write: bool = Field(default=False, json_schema_extra={"x-biflok-versioned": True})
    # Reviewed optional request field (DB-03): either kind may connect the Desktop app, and
    # the bee acts as the person a limited token is bound to.
    can_desktop: bool = Field(default=False, json_schema_extra={"x-biflok-versioned": True})

    @model_validator(mode="after")
    def full_only_can_write(self) -> "NewApiToken":
        if self.can_write and self.scope != "full":
            raise ValueError("Only a full access token may allow writes")
        return self


class AcceptInvite(BaseModel):
    token: str = Field(pattern=r"^[a-zA-Z0-9_-]{43}$")
    password: str = Field(min_length=16, max_length=512)


class Revision(BaseModel):
    base_revision: int = Field(ge=1)
    assistant_name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
    system_prompt: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=12000)]


class ProfileEdit(profiles.ProfileDraft):
    base_version: int = Field(ge=0, lt=2**31 - 1)


class FollowupNote(BaseModel):
    comment: Annotated[str, StringConstraints(strip_whitespace=True, max_length=1000)] | None = None


class TurnLabel(BaseModel):
    model_config = ConfigDict(extra="forbid")

    label: Literal["addressed", "overheard"]


class ProfilePreview(profiles.ProfileDraft):
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=8192)]


class SelfMode(BaseModel):
    """The switch between a character written once and one the assistant grows itself."""

    model_config = ConfigDict(extra="forbid")

    mode: Literal["static", "evolving"]


class NewTrait(BaseModel):
    """One line an administrator adds to an assistant's self.

    The section, the words and the weight are checked by the self's store and not here, so
    an administrator reads the refusal an assistant would get and a trait has one door only.
    """

    model_config = ConfigDict(extra="forbid")

    section: str
    text: str
    about_person: str | None = None
    weight: float = 0.5


class TraitEdit(BaseModel):
    """What an administrator changes about one trait; what is not sent is left as it was."""

    model_config = ConfigDict(extra="forbid")

    text: str | None = None
    weight: float | None = None


class SelfView(BaseModel):
    """An assistant's self as the console reads it: which mode, what it is, what changed it."""

    mode: Literal["static", "evolving"]
    traits: list[Trait]
    events: list[SelfEvent]


class RoutingRevision(BaseModel):
    base_revision: int = Field(ge=0, le=2**63 - 1)
    definition: RoutingConfig


class RoutingDraft(RoutingRevision):
    turn: RoutingInput


class RoutingComparison(BaseModel):
    baseline: RouteResult
    draft: RouteResult
    changed: list[str]


class HomeAssistantUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: BaseUrl = None
    token: OptionalToken = None
    clear_token: bool = False
    verify_tls: bool = True


class HomeAssistantTest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: BaseUrl = None
    token: OptionalToken = None
    verify_tls: bool | None = None


class MatrixBotUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: BaseUrl = None
    username: MatrixUsername = None
    token: OptionalToken = None
    clear_token: bool = False
    enabled: bool = False
    verify_tls: bool = True
    allowed: list[MatrixUserId] | None = None


class MatrixBotFromAccount(BaseModel):
    model_config = ConfigDict(extra="forbid")

    account_id: int


class MatrixBotTest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: BaseUrl = None
    username: MatrixUsername = None
    token: OptionalToken = None
    verify_tls: bool | None = None
    ping: MatrixUserId | None = None


class MatrixBotPing(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mxid: MatrixUserId


class MatrixBotInvite(BaseModel):
    model_config = ConfigDict(extra="forbid")

    address: Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=255)]
    person_key: Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9_-]{0,63}$")] | None = None


class MatrixBotRemove(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mxid: MatrixUserId


class BeeMatrixRegistration(BaseModel):
    model_config = ConfigDict(extra="forbid")

    push_url: Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^https?://[^\s?#]+$", max_length=2048)]


class BeeMatrixUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool
    greet: list[bee_matrix.PersonKey] = Field(default_factory=list, max_length=50)


class HomeControlUpdate(HomeControlSettings):
    connection_revision: str | None


RevisionID = Annotated[int, Query(ge=0, le=2**63 - 1)]


async def get_routing_revision(request: Request, revision: int | None) -> dict:
    if revision != 0:
        stored = await db.routing_revision(request.app.state.db, revision)
        if stored:
            return stored
        if revision is not None:
            raise HTTPException(404, "Routing revision not found")
    return {"id": 0, "created_at": None, "author": "system",
            "definition": request.app.state.router.catalog.config.model_dump()}


class EvaluateArithmetic(CalculatorArguments):
    kind: Literal["calculator.evaluate"]


class ReadBridgeEntity(EntityArguments):
    kind: Literal["ha.state"]
    bridge_id: str = Field(pattern=r"^[a-zA-Z0-9_-]+$", max_length=80)


@router.post("/login")
async def login(data: Login, request: Request, response: Response):
    return await auth.login(request, response, data.username, data.password)


@router.post("/logout")
async def logout(request: Request, response: Response):
    return await auth.logout(request, response)


@router.get("/session")
async def session(user: User):
    return user


@router.get("/me")
async def my_profile(request: Request, user: User):
    principal = await identity.console_account(request.app.state, user["username"])
    return {"person_key": principal.person_key if principal else None}


@router.get("/accounts")
async def accounts(request: Request, user: Admin):
    return {"accounts": await auth.list_accounts(request.app.state.db)}


@router.post("/accounts/invites", status_code=201)
async def invite_account(data: AccountInvite, request: Request, user: Admin):
    return await auth.invite_account(request.app.state.db, data.username, data.role,
                                     person_key=data.person_key)


@router.put("/accounts/{username}")
async def update_account(username: Username, data: AccountUpdate, request: Request, user: Admin):
    """Change an existing account's access, and which person it signs in as."""
    return await auth.update_account(request.app.state.db, username, role=data.role,
                                     person_key=data.person_key)


@router.post("/accounts/accept")
async def accept_invite(data: AcceptInvite, request: Request):
    return await auth.accept_invite(request, data.token, data.password)


@router.get("/tokens")
async def api_token_listing(request: Request, user: User):
    """Tokens this account created, or every token when an administrator asks."""
    return {"tokens": await api_tokens.listing(request.app.state.db, username=user["username"],
                                               is_admin=user["role"] == "admin")}


@router.post("/tokens", status_code=201)
async def create_api_token(data: NewApiToken, request: Request, user: User):
    """Create a token and return its secret once. A Basic account may only create a limited token."""
    if data.scope == "full" and user["role"] != "admin":
        raise HTTPException(403, "Only an administrator can create a full access token.")
    engine = request.app.state.db
    person = None if data.scope == "full" else await api_tokens.person_for_account(engine, user["username"])
    if data.scope == "limited" and person is None:
        raise HTTPException(409, "Link this account to a person before creating a limited token.")
    try:
        return await api_tokens.create(engine, name=data.name, scope=data.scope, person_key=person,
                                       created_by=user["username"], can_write=data.can_write,
                                       can_desktop=data.can_desktop)
    except ValueError as error:
        raise HTTPException(422, str(error)) from None


@router.delete("/tokens/{token_id}", status_code=204)
async def revoke_api_token(token_id: Annotated[int, Path(ge=1, le=2**63 - 1)], request: Request, user: User):
    """Revoke a token; its holder is refused on the next request."""
    revoked = await api_tokens.revoke(request.app.state.db, token_id, username=user["username"],
                                      is_admin=user["role"] == "admin")
    if not revoked:
        raise HTTPException(404, "Token not found")


@router.get("/dashboards")
async def dashboards(
    request: Request, user: Admin, days: Annotated[int, Query(ge=1, le=90)] = 7,
):
    engine = request.app.state.db
    return {
        "days": days,
        "turns": await telemetry.turn_summary(engine, days=days),
        "stages": await telemetry.stage_summary(engine, days=days),
        # What the noise gate did to the window's voice turns, for the Performance tiles.
        "noise": await telemetry.noise_counters(engine, hours=24 * days),
    }


@router.get("/traces")
async def traces(
    request: Request, user: Admin, limit: Annotated[int, Query(ge=1, le=100)] = 25,
    before: Annotated[int, Query(ge=1, le=2**63 - 1)] = 2**63 - 1,
    search: Annotated[str | None, Query(max_length=160)] = None,
    scope: Literal["input", "output", "tags"] = "input",
    source: Annotated[str | None, Query(pattern=r"^[a-z_]+$", max_length=32)] = None,
    silent: bool | None = None,
    route_reason: Annotated[str | None, Query(max_length=64, pattern=r"^[a-z_]+$")] = None,
    labelled: bool | None = None,
    exclude_source: Annotated[str | None, Query(pattern=r"^[a-z_]+$", max_length=32,
                                               json_schema_extra={"x-biflok-versioned": True})] = None,
):
    term = search.strip() if search else ""
    engine = request.app.state.db
    rows = await db.traces(engine, limit, before, term or None, scope, silent=silent,
                           route_reason=route_reason, labelled=labelled, source=source,
                           exclude_source=exclude_source)
    notes = await followup_store.for_traces(engine, [row["id"] for row in rows])
    for row in rows:
        row["followup"] = notes.get(row["id"])
    return rows


@router.get("/traces/{trace_id}")
async def trace_detail(
    trace_id: Annotated[int, Path(ge=1, le=2**63 - 1)], request: Request, response: Response, user: Admin,
):
    trace = await db.trace_detail(request.app.state.db, trace_id, include_messages=True)
    if trace is None:
        raise HTTPException(404, "Turn not found")
    response.headers["Cache-Control"] = "no-store"
    trace["followup"] = await followup_store.for_trace(request.app.state.db, trace_id)
    return trace


@router.get("/followups")
async def followups(
    request: Request, response: Response, user: Admin, limit: Annotated[int, Query(ge=1, le=100)] = 25,
):
    response.headers["Cache-Control"] = "no-store"
    return await followup_store.listing(request.app.state.db, limit)


@router.put("/traces/{trace_id}/followup")
async def mark_followup(
    trace_id: Annotated[int, Path(ge=1, le=2**63 - 1)], data: FollowupNote, request: Request, user: Admin,
):
    note = await followup_store.mark(request.app.state.db, trace_id, data.comment or None, user["username"])
    if note is None:
        raise HTTPException(404, "Turn not found")
    return note


@router.put("/turns/{turn_id}/label")
async def label_turn(
    turn_id: Annotated[int, Path(ge=1, le=2**63 - 1)], data: TurnLabel, request: Request, user: Admin,
):
    """Say whether a turn was addressed to the assistant or overheard, replacing its label."""
    saved = await turn_label_store.label(request.app.state.db, turn_id, data.label, user["username"])
    if saved is None:
        raise HTTPException(404, "Turn not found")
    return saved


@router.delete("/traces/{trace_id}/followup", status_code=204)
async def unmark_followup(
    trace_id: Annotated[int, Path(ge=1, le=2**63 - 1)], request: Request, user: Admin,
):
    await followup_store.unmark(request.app.state.db, trace_id)


@router.post("/traces/{trace_id}/explain")
async def explain_trace(
    trace_id: Annotated[int, Path(ge=1, le=2**63 - 1)], request: Request, response: Response, user: Admin,
):
    trace = await db.trace_detail(request.app.state.db, trace_id, include_messages=True)
    if trace is None:
        raise HTTPException(404, "Turn not found")
    trace["followup"] = await followup_store.for_trace(request.app.state.db, trace_id)
    try:
        explanation, model = await explainer.explain(
            request.app.state.client, request.app.state.settings, trace,
        )
    except ModelError:
        raise HTTPException(
            502, "The configured model could not explain this turn. Check the model settings and try again.",
        )
    response.headers["Cache-Control"] = "no-store"
    return {"explanation": explanation, "model": model}


@router.get("/revisions")
async def revisions(request: Request, user: Admin):
    return await db.recent_config(request.app.state.db)


@router.post("/revisions", status_code=201)
async def revise(data: Revision, request: Request, user: Admin):
    revision = await db.save_config(
        request.app.state.db, user["username"], data.base_revision,
        data.model_dump(exclude={"base_revision"}),
    )
    if revision is None:
        raise HTTPException(409, "The active revision changed. Reload the latest revision and retry.")
    return {"id": revision}


@router.get("/assistants")
async def assistants(request: Request, user: Admin):
    engine = request.app.state.db
    config = await db.active_config(engine)
    available = await profiles.available_assistants(engine, config["assistant_name"])
    preferences, _ = await conversation_settings.get(engine)
    return sorted(available, key=lambda profile: profile["id"] != preferences.lab_assistant)


@router.get("/assistant-designer")
async def assistant_designer(request: Request, user: Admin):
    return {"profiles": await profiles.profiles(request.app.state.db), "templates": profiles.templates()}


@router.post("/assistant-designer", status_code=201)
async def create_profile(draft: profiles.ProfileDraft, request: Request, user: Admin):
    return await profiles.save_profile(request.app.state.db, draft)


@router.put("/assistant-designer/{profile_id}")
async def update_profile(
    profile_id: Annotated[str, Path(pattern=profiles.PROFILE_ID)], edit: ProfileEdit, request: Request, user: Admin,
):
    saved = await profiles.save_profile(
        request.app.state.db, profiles.ProfileDraft(name=edit.name, system_prompt=edit.system_prompt),
        profile_id, edit.base_version,
    )
    if saved is None:
        raise HTTPException(409, "This profile changed while you were editing. Copy your instructions before reloading.")
    return saved


@router.post("/assistant-designer/preview")
async def preview_profile(draft: ProfilePreview, request: Request, user: Admin):
    if reply := unavailable_switch_reply(draft.text):
        return {"text": reply}
    state = request.app.state
    messages = [
        {"role": "system", "content": model_only_prompt(draft.system_prompt)},
        {"role": "user", "content": draft.text},
    ]
    try:
        return {"text": await answer(state.client, state.settings, messages, lambda *_: None)}
    except ModelError:
        raise HTTPException(502, "Conversation model unavailable") from None


# A self hangs off the assistant id every other route uses: the ids the designer takes,
# and the default assistant's own, which answers from the saved config instead of a
# profile row and grows a self like any other.
SelfAssistant = Literal["biflok"] | Annotated[str, StringConstraints(pattern=profiles.PROFILE_ID)]
# Traits and events are both identity columns, read back from a self just listed, so they
# are only ever named by a positive id.
TraitID = Annotated[int, Path(ge=1, le=2**63 - 1)]
EventID = Annotated[int, Path(ge=1, le=2**63 - 1)]


def self_actor(user: dict) -> str:
    """Who made an edit from the console, in the form the self's store knows its writers by.

    An ``admin:`` actor is repairing a self rather than living in it, so the store leaves it
    out of the day's ration; the name is kept on every event so the timeline still says
    whose hand it was.
    """
    return f"admin:{user['username']}"


@router.get("/assistant-designer/{assistant_id}/self")
async def read_self(assistant_id: SelfAssistant, request: Request, user: Admin) -> SelfView:
    store = SelfStore(request.app.state.db, assistant_id)
    return SelfView(mode=await store.mode(), traits=await store.list(), events=await store.events())


@router.put("/assistant-designer/{assistant_id}/self/mode")
async def switch_self_mode(
    assistant_id: SelfAssistant, switch: SelfMode, request: Request, user: Admin,
) -> SelfMode:
    mode = await SelfStore(request.app.state.db, assistant_id).set_mode(switch.mode, self_actor(user))
    # An evolving assistant with nothing to be would greet the house as a stranger, so the
    # switch to evolving fills an empty self from the prompt it used to answer with. A self
    # that has grown since is left alone: the seed only fills what is empty.
    if mode == "evolving":
        await seed_from_prompt(request.app.state, assistant_id)
    return SelfMode(mode=mode)


@router.post("/assistant-designer/{assistant_id}/self/traits", status_code=201)
async def add_self_trait(
    assistant_id: SelfAssistant, trait: NewTrait, request: Request, user: Admin,
) -> Trait:
    try:
        return await SelfStore(request.app.state.db, assistant_id).add(
            trait.section, trait.text, actor=self_actor(user), source="admin",
            about_person=trait.about_person, weight=trait.weight,
        )
    except SelfRefused as error:
        raise HTTPException(409, str(error)) from None


@router.put("/assistant-designer/{assistant_id}/self/traits/{trait_id}")
async def change_self_trait(
    assistant_id: SelfAssistant, trait_id: TraitID, edit: TraitEdit, request: Request, user: Admin,
) -> Trait:
    try:
        return await SelfStore(request.app.state.db, assistant_id).change(
            trait_id, actor=self_actor(user), text=edit.text, weight=edit.weight,
        )
    except SelfRefused as error:
        raise HTTPException(409, str(error)) from None


@router.delete("/assistant-designer/{assistant_id}/self/traits/{trait_id}")
async def retire_self_trait(
    assistant_id: SelfAssistant, trait_id: TraitID, request: Request, user: Admin,
) -> Trait:
    try:
        return await SelfStore(request.app.state.db, assistant_id).retire(
            trait_id, actor=self_actor(user), reason="Retired in the console",
        )
    except SelfRefused as error:
        raise HTTPException(409, str(error)) from None


@router.post("/assistant-designer/{assistant_id}/self/events/{event_id}/revert")
async def revert_self_event(
    assistant_id: SelfAssistant, event_id: EventID, request: Request, user: Admin,
) -> SelfEvent:
    """Take one change back; the undo is an event of its own, so it can be undone too."""
    try:
        return await SelfStore(request.app.state.db, assistant_id).revert(
            event_id, actor=self_actor(user),
        )
    except SelfRefused as error:
        raise HTTPException(409, str(error)) from None


class LabTurn(Turn):
    retain_messages: bool = False
    speak_as: Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9_-]{0,63}$")] | None = None
    speak_as_trust: Literal["verified", "recognized", "probable"] = "recognized"


@router.post("/test")
async def test_turn(turn: LabTurn, request: Request, user: Admin):
    # The lab may judge a turn in a room it describes, and only the lab may.
    turn._lab = True
    if turn.speak_as:
        turn._principal = await identity.console_principal(request.app.state, turn.speak_as, turn.speak_as_trust)
        if turn._principal is None:
            raise HTTPException(404, "Person not found")
    else:
        turn._principal = await identity.console_account(request.app.state, user["username"])
    allow_control = not turn.speak_as and (
        turn._principal is None or (
            turn._principal.kind == "adult" and turn._principal.allows("device_writes")
        )
    )
    if wants_stream(request):
        return StreamingResponse(
            await stream_turn(turn, request, source="console", allow_home_control=allow_control, retain_messages=turn.retain_messages),
            media_type="text/event-stream", headers={"X-Accel-Buffering": "no"},
        )
    reply, trace_id = await run_turn(turn, request, "console", allow_home_control=allow_control, retain_messages=turn.retain_messages)
    return {"reply": reply, "trace_id": trace_id}


def routing_words() -> dict:
    """The built-in gate words a saved revision extends, in the revision's own shape.

    The reactions and the catch-phrases are the pattern fragments the gate matches; the
    rest are plain words. A revision adds to these lists and never replaces them.
    """
    return {
        "standalone": list(STANDALONE_WORDS),
        "reactions": list(REACTION_WORDS),
        "not_for_me": list(NOT_FOR_ME_PHRASES),
        "catchphrases": list(CATCHPHRASE_PHRASES),
        "aliases": [{"heard": heard, "spoken": spoken} for heard, spoken in NAME_ALIASES],
    }


@router.get("/routing/catalog")
async def routing_catalog(request: Request, user: Admin):
    current = request.app.state.router
    revision = await get_routing_revision(request, None)
    config = RoutingConfig.model_validate(revision["definition"])
    return {
        "seed": "mycroft" if current.catalog.seed else "builtin",
        "revision": revision["id"],
        "semantic": current.semantic is not None, "classifier": current.classifier is not None,
        "experts": {
            key: {"description": expert.description, "protected": key in PROTECTED_EXPERTS,
                  "max_iterations": expert.max_iterations}
            for key, expert in config.experts.items()
        },
        "capabilities": {name: cap.expert for name, cap in config.capabilities.items()},
        "words": routing_words(),
    }


@router.get("/routing/revisions")
async def routing_revisions(
    request: Request, user: Admin,
    before: Annotated[int, Query(ge=1, le=2**63 - 1)] = 2**63 - 1,
):
    return await db.recent_routing_revisions(request.app.state.db, before)


@router.get("/routing/revision")
async def routing_revision(request: Request, user: Admin, revision: RevisionID | None = None):
    return await get_routing_revision(request, revision)


@router.post("/routing/revisions", status_code=201)
async def revise_routing(data: RoutingRevision, request: Request, user: Admin):
    revision = await db.save_routing_revision(
        request.app.state.db, user["username"], data.base_revision, data.definition.model_dump(),
    )
    if revision is None:
        raise HTTPException(409, "The active routing revision changed. Reload the latest revision and retry.")
    if live := getattr(request.app.state, "live_routing", None):
        live.invalidate()
    return {"id": revision}


def preview_router(request: Request, config: RoutingConfig) -> Router:
    current = request.app.state.router
    if config == current.catalog.config:
        return current
    classifier = None
    if current.classifier is not None:
        classifier = build_classifier(request.app.state.client, request.app.state.settings.routing_backend(), config)
    semantic = current.semantic.for_config(config) if current.semantic is not None else None
    return Router(current.catalog.with_config(config), semantic, classifier)


BridgeID = Annotated[str, Query(pattern=r"^[a-zA-Z0-9_-]+$", max_length=80)]


def preview_playback(request: Request, bridge_id: str | None) -> dict[str, str] | None:
    if bridge_id is None:
        return None
    return {
        entity_id: entity.state for entity_id, entity in request.app.state.bridge.read(bridge_id).items()
        if entity_id.startswith("media_player.")
    }


@router.post("/routing/preview")
async def routing_preview(
    turn: RoutingInput, request: Request, user: Admin, revision: RevisionID | None = None,
    bridge_id: BridgeID | None = None,
) -> RouteResult:
    snapshot = await get_routing_revision(request, revision)
    config = RoutingConfig.model_validate(snapshot["definition"])
    result = await preview_router(request, config).route(turn, playback_states=preview_playback(request, bridge_id))
    return result.model_copy(update={"routing_revision": snapshot["id"]})


@router.post("/routing/compare")
async def routing_compare(
    data: RoutingDraft, request: Request, user: Admin, bridge_id: BridgeID | None = None,
) -> RoutingComparison:
    snapshot = await get_routing_revision(request, data.base_revision)
    base_config = RoutingConfig.model_validate(snapshot["definition"])
    playback = preview_playback(request, bridge_id)
    base_router = preview_router(request, base_config)
    if data.definition == base_config:
        baseline = draft = await base_router.route(data.turn, playback_states=playback)
    else:
        draft_router = preview_router(request, data.definition)
        baseline, draft = await asyncio.gather(
            base_router.route(data.turn, playback_states=playback),
            draft_router.route(data.turn, playback_states=playback),
        )
    changed = [field for field in ("lane", "expert", "capabilities", "candidate", "reason", "room", "followup")
               if getattr(baseline, field) != getattr(draft, field)]
    return RoutingComparison(
        baseline=baseline.model_copy(update={"routing_revision": snapshot["id"]}),
        draft=draft, changed=changed,
    )


@router.post("/routing/validate")
async def validate_routing_draft(definition: RoutingConfig, user: Admin) -> RoutingConfig:
    return definition


JobID = Annotated[int, Path(ge=1, le=2**63 - 1)]
MemoryID = Annotated[int, Path(ge=1, le=2**63 - 1)]
Person = Annotated[str, Query(pattern=r"^[a-z0-9_.-]{1,64}$", max_length=64)]
MemoryPerson = Annotated[str, Query(pattern=r"^[a-z0-9_.-]+(?::[a-z0-9_.-]+)*$", max_length=128)]
CurationScope = Annotated[str | None, Query(max_length=128)]
CURATION_KEY = re.compile(r"[a-z0-9_.-]+(?::[a-z0-9_.-]+)*$")
SourceName = Annotated[str, Path(pattern=r"^[a-z0-9][a-z0-9_]{0,47}$", max_length=48)]


@router.get("/jobs")
async def jobs(
    request: Request, user: Admin,
    before: Annotated[int, Query(ge=1, le=2**63 - 1)] = 2**63 - 1,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    owner: Person | None = None,
    kind: JobKind | None = None,
    status: JobStatus | None = None,
    search: Annotated[str, Query(max_length=120)] | None = None,
) -> list[Job]:
    return await JobQueue(request.app.state.db).list(
        owner or user["username"], before=before, limit=limit, kind=kind, status=status,
        search=(search or "").strip() or None,
    )


@router.get("/jobs/summary")
async def job_summary(request: Request, user: Admin, owner: Person | None = None) -> dict[str, int]:
    return await JobQueue(request.app.state.db).summary(owner or user["username"])


@router.get("/jobs/owners")
async def job_owners(request: Request, user: Admin) -> dict:
    return {"owners": await JobQueue(request.app.state.db).owners(limit=50)}


@router.post("/jobs", status_code=201)
async def create_job(data: NewJob, request: Request, response: Response, user: Admin) -> Job:
    try:
        job, created = await JobQueue(request.app.state.db).create(user["username"], data)
    except JobConflict as error:
        raise HTTPException(409, str(error)) from None
    if not created:
        response.status_code = 200
    return job


@router.post("/jobs/{job_id}/reschedule")
async def reschedule_job(job_id: JobID, data: Reschedule, request: Request, user: Admin) -> Job:
    return await change_job(request, user, job_id, data)


@router.post("/jobs/{job_id}/cancel")
async def cancel_job(job_id: JobID, request: Request, user: Admin) -> Job:
    return await change_job(request, user, job_id)


async def change_job(request: Request, user: dict, job_id: int, data: Reschedule | None = None) -> Job:
    try:
        job = await JobQueue(request.app.state.db).change(user["username"], job_id, due_at=data.due_at if data else None)
    except JobConflict as error:
        raise HTTPException(409, str(error)) from None
    if job is None:
        raise HTTPException(404, "Job not found")
    return job


@router.get("/memories")
async def memories(
    request: Request, user: Admin, person: MemoryPerson,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> list[Memory]:
    return await MemoryStore(request.app.state.db).live(person, limit=limit)


@router.post("/memories", status_code=201)
async def create_memory(data: NewMemory, request: Request, user: Admin, person: MemoryPerson) -> Memory:
    return await MemoryStore(request.app.state.db).remember(data, person=person)


@router.delete("/memories/{memory_id}")
async def forget_memory(memory_id: MemoryID, request: Request, user: Admin, person: MemoryPerson) -> dict:
    if not await MemoryStore(request.app.state.db).forget(person, memory_id):
        raise HTTPException(404, "Memory not found")
    return {"deleted": memory_id}


def curation_scope(person: str | None) -> str | None:
    """Read whom to curate: nobody named, or a blank name, is the whole household."""
    key = (person or "").strip()
    if not key:
        return None
    if not CURATION_KEY.fullmatch(key):
        raise HTTPException(422, "Name a person with letters, digits, dots, dashes or underscores.")
    return key


@router.post("/memories/curate")
async def curate_memories(request: Request, user: Admin, person: CurationScope = None) -> dict[str, int]:
    """Curate the household's memories, or one person's when a key is named."""
    scope = curation_scope(person)
    return {"removed": await Curator(MemoryStore(request.app.state.db)).apply(scope)}


@router.get("/memory-events")
async def memory_events(
    request: Request, user: Admin, person: MemoryPerson,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
) -> list[MemoryEvent]:
    return await MemoryStore(request.app.state.db).events(person, limit)


async def refresh_tools(request: Request) -> None:
    tools, errors = await load_tools(
        request.app.state.db, request.app.state.client, request.app.state.settings.mcp_servers,
    )
    request.app.state.configured_tools = tools
    request.app.state.tool_errors = errors


@router.get("/tool-sources")
async def tool_sources(request: Request, user: Admin) -> dict:
    return {
        "sources": await list_sources(request.app.state.db),
        "tools": [tool.id for tool in request.app.state.configured_tools],
        "errors": request.app.state.tool_errors,
        "mcp_servers": {
            name: sorted(server.read_tools)
            for name, server in request.app.state.settings.mcp_servers.items()
        },
    }


@router.put("/tool-sources/{name}")
async def put_tool_source(
    name: SourceName, definition: Definition, request: Request, user: Admin,
    enabled: bool = True, create_only: bool = False, expected_updated_at: AwareDatetime | None = None,
) -> ToolSource:
    if create_only and expected_updated_at is not None:
        raise HTTPException(422, "Choose either a new source or an existing source to update.")
    async with request.app.state.tool_source_lock:
        source = await save_source(
            request.app.state.db, name, definition, enabled=enabled,
            create_only=create_only, expected_updated_at=expected_updated_at,
        )
        if source is None:
            message = "A source with that name already exists." if create_only else "This source changed. Reload it before saving."
            raise HTTPException(409, message)
        await refresh_tools(request)
    return source


@router.delete("/tool-sources/{name}")
async def remove_tool_source(
    name: SourceName, request: Request, user: Admin, expected_updated_at: AwareDatetime | None = None,
) -> dict:
    async with request.app.state.tool_source_lock:
        if not await delete_source(request.app.state.db, name, expected_updated_at=expected_updated_at):
            if expected_updated_at is not None:
                raise HTTPException(409, "This source changed. Reload it before removing.")
            raise HTTPException(404, "Tool source not found")
        await refresh_tools(request)
    return {"deleted": name}


@router.post("/tools/replay")
async def tools_replay(case: ReplayRequest, user: Admin) -> ReplayResult:
    return await replay(case)


@router.post("/tools/read")
async def tools_read(
    call: Annotated[EvaluateArithmetic | ReadBridgeEntity, Field(discriminator="kind")], request: Request, user: Admin,
) -> Decision:
    snapshot = request.app.state.bridge.read(call.bridge_id) if isinstance(call, ReadBridgeEntity) else {}

    def get_state(entity_id: str) -> dict | None:
        state = snapshot.get(entity_id)
        return state.model_dump() if state else None

    executor = Executor(Registry(read_tools(get_state)), MemoryLedger(), Approvals(secrets.token_bytes(32)))
    context = Context(uuid4(), Actor(user["username"], "adult"), allowed_targets=frozenset(snapshot))
    return await executor.invoke(call.kind, call.model_dump(exclude={"kind", "bridge_id"}), context, Budget(1))


def secret_box(request: Request) -> SecretBox:
    return request.app.state.secret_box


@router.put("/settings/models")
async def put_model_settings(data: model_settings.ModelUpdate, request: Request, user: Admin) -> dict:
    state = request.app.state
    async with state.model_settings_lock:
        try:
            saved = model_settings.update(data, state.settings, state.model_overrides,
                                          state.deployment_settings, state.secret_box)
            configured = model_settings.resolve(state.deployment_settings, saved, state.secret_box)
        except model_settings.EndpointKeyRequired as error:
            raise HTTPException(409, str(error)) from None
        except SecretStorageUnavailable as error:
            raise HTTPException(409, error.message) from None
        saved_row = await model_settings.save(state.db, user["username"], saved)
        model_settings.activate(state, configured, saved)
        state.model_settings_warning = ""
        return model_settings.public(state, saved_row["updated_at"], saved_row["updated_by"])


@router.post("/settings/models/{role}/probe")
async def probe_model(role: Literal["primary", "fallback"], request: Request, user: Admin) -> dict:
    settings = request.app.state.settings
    backend = settings.primary if role == "primary" else settings.fallback
    if backend is None:
        raise HTTPException(404, "This model backend is not configured.")
    headers = {"Authorization": f"Bearer {backend.api_key.get_secret_value()}"} if backend.api_key else {}
    started = perf_counter()
    try:
        response = await request.app.state.client.get(
            f"{str(backend.url).rstrip('/')}/models", headers=headers, timeout=5,
        )
    except httpx.TimeoutException:
        return {"ok": False, "message": "The model backend timed out."}
    except httpx.HTTPError:
        return {"ok": False, "message": "Could not reach the model backend."}
    elapsed = round((perf_counter() - started) * 1000)
    if not response.is_success:
        return {"ok": False, "message": f"The model catalog returned HTTP {response.status_code}.", "latency_ms": elapsed}
    try:
        catalog = response.json()
    except ValueError:
        catalog = None
    models = catalog.get("data") if isinstance(catalog, dict) else None
    if not isinstance(models, list):
        return {"ok": False, "message": "The backend did not return a model list.", "latency_ms": elapsed}
    listed = any(isinstance(model, dict) and model.get("id") == backend.model for model in models)
    return {
        "ok": listed, "latency_ms": elapsed,
        "message": "The configured model is listed." if listed else "The backend is reachable, but the configured model is absent.",
    }


@router.get("/settings")
async def settings_overview(request: Request, user: Admin) -> dict:
    settings = request.app.state.settings
    try:
        version = integration_version(bundle_root())
    except BundleUnavailable:
        version = None
    connection, control = await public_home_assistant_sections(request.app.state.db)
    models_updated_at, models_updated_by = await model_settings.saved_stamp(request.app.state.db)
    return {
        "home_assistant": connection,
        "home_assistant_control": control,
        "music_assistant": await music.public_music(request.app.state.db),
        "conversation": await conversation_settings.public(request.app.state.db),
        "standing_task_limits": await standing_task_settings.public(request.app.state.db),
        "locale": await locale_settings.public(request.app.state.db),
        "memory_v2": await memory_v2_settings.public(request.app.state.db),
        "desktop": await desktop_settings.public(request.app.state.db),
        "matrix": await public_matrix_bot(request.app.state.db),
        "notifications": await public_notifications(request.app.state.db),
        "curation": await public_curation(request.app.state.db),
        "biflok": {
            "api_key": settings.api_key.get_secret_value(),
            "tools_enabled": settings.tools_enabled,
        },
        "models": model_settings.public(request.app.state, models_updated_at, models_updated_by),
        "secret_storage": secret_box(request).available,
        "integration": {"download": "/admin/api/integration.zip", "version": version},
    }


def deployment_about(settings: Settings) -> dict:
    """What this deployment is and how it runs, and never a secret's own value."""
    return {
        "release": resolve_setting(os.environ, "RELEASE", "local"),
        "timezone": settings.timezone,
        "fast_path_mode": settings.fast_path_mode,
        "conversation_routing": settings.conversation_routing,
        "routing_shadow": settings.routing_shadow,
        "tool_rounds": settings.tool_rounds,
        "trace_retention_days": settings.trace_retention_days,
        "trace_retain_messages": settings.trace_retain_messages,
        "secure_cookie": settings.secure_cookie,
        "has_agent_token": settings.agent_token is not None,
        "has_curator_url": bool(resolve_setting(os.environ, "CURATOR_URL")),
        "has_secret_key": settings.secret_key is not None,
        "mcp_servers": sorted(settings.mcp_servers),
    }


@router.get("/settings/about")
async def settings_about(request: Request, user: Admin) -> dict:
    """Read-only facts about this deployment, for Monitoring › Status."""
    return deployment_about(request.app.state.settings)


@router.put("/settings/conversation")
async def put_conversation(data: conversation_settings.ConversationUpdate, request: Request, user: Admin) -> dict:
    try:
        return await conversation_settings.save(request.app.state.db, user["username"], data, secret_box(request))
    except SecretStorageUnavailable as error:
        raise HTTPException(409, error.message) from None


@router.get("/locale")
async def get_locale(request: Request, user: User) -> dict:
    """The household's formats, which every signed-in console page displays with."""
    return await locale_settings.public(request.app.state.db)


@router.put("/settings/locale")
async def put_locale(data: locale_settings.LocaleSettings, request: Request, user: Admin) -> dict:
    return await locale_settings.save(request.app.state.db, user["username"], data)


@router.put("/settings/standing-task-limits")
async def put_standing_task_limits(
    data: standing_task_settings.StandingTaskLimits, request: Request, user: Admin,
) -> dict:
    return await standing_task_settings.save(request.app.state.db, user["username"], data)


@router.get("/settings/memory-v2")
async def get_memory_v2(request: Request, user: Admin) -> dict:
    return await memory_v2_settings.public(request.app.state.db)


@router.put("/settings/memory-v2")
async def put_memory_v2(
    data: memory_v2_settings.MemoryV2Settings, request: Request, user: Admin,
) -> dict:
    return await memory_v2_settings.save(request.app.state.db, user["username"], data)


@router.get("/settings/desktop")
async def get_desktop_settings(request: Request, user: Admin) -> dict:
    """The Desktop bee's settings, with the defaults filled in where nothing is saved."""
    return await desktop_settings.public(request.app.state.db)


@router.put("/settings/desktop")
async def put_desktop_settings(
    data: desktop_settings.DesktopSettings, request: Request, user: Admin,
) -> dict:
    """Save the Desktop settings; a value outside its bounds is refused with 422."""
    return await desktop_settings.save(request.app.state.db, user["username"], data)


@router.put("/settings/home-assistant")
async def put_home_assistant(data: HomeAssistantUpdate, request: Request, user: Admin) -> dict:
    try:
        return await save_home_assistant(
            request.app.state.db, user["username"], url=data.url, token=data.token,
            clear_token=data.clear_token, verify_tls=data.verify_tls, box=secret_box(request),
        )
    except SecretStorageUnavailable:
        raise HTTPException(409, "Set BIFLOK_SECRET_KEY before storing a token.") from None


@router.put("/settings/music-assistant")
async def put_music_assistant(data: music.MusicSettings, request: Request, user: Admin) -> dict:
    return await music.save_music(request.app.state.db, user["username"], data)


@asynccontextmanager
async def music_client(request: Request):
    """A client for the saved Home Assistant connection, which speaks to Music Assistant."""
    stored = await read_home_assistant(request.app.state.db, secret_box(request))
    if not stored.url or stored.token is None:
        raise HTTPException(409, "Save the Home Assistant connection before using Music Assistant.")
    async with household_lists.client_for(stored) as client:
        yield client


async def music_player(request: Request, client: httpx.AsyncClient, wanted: str | None) -> str:
    """The player to browse from: the saved one, or whatever Music Assistant lists first."""
    if wanted is not None:
        return wanted
    saved = await music.read_music(request.app.state.db)
    if saved.player is not None:
        return saved.player
    found = await music.players(client)
    if not found:
        raise HTTPException(409, "Music Assistant reports no player to browse from.")
    return found[0]["entity_id"]


@router.get("/music/players")
async def music_players(request: Request, user: Admin) -> dict:
    async with music_client(request) as client:
        try:
            return {"players": await music.players(client)}
        except httpx.HTTPError:
            raise HTTPException(409, "Home Assistant did not answer while listing players.") from None


@router.get("/music/library")
async def music_library(
    request: Request, user: Admin, kind: Literal["playlists", "artists", "radio"] = "playlists",
    player: str | None = None,
) -> dict:
    async with music_client(request) as client:
        target = await music_player(request, client, player)
        try:
            items = await music.browse(client, target, kind)
        except httpx.HTTPError:
            raise HTTPException(409, "Music Assistant did not answer while reading the library.") from None
    return {"player": target, "kind": kind, "items": [
        {"name": item.get("title"), "uri": item.get("media_content_id"), "kind": item.get("media_class")}
        for item in items if item.get("media_content_id") and item.get("title")
    ]}


@router.get("/music/search")
async def music_search(
    request: Request, user: Admin, q: Annotated[str, StringConstraints(strip_whitespace=True,
                                                                       min_length=2, max_length=120)],
    player: str | None = None,
) -> dict:
    async with music_client(request) as client:
        target = await music_player(request, client, player)
        try:
            items = await music.search(client, target, q)
        except httpx.HTTPError:
            raise HTTPException(409, "Music Assistant did not answer while searching.") from None
    return {"player": target, "items": [
        {"name": item.get("title"), "uri": item.get("media_content_id"), "kind": item.get("media_class")}
        for item in items if item.get("media_content_id") and item.get("title")
    ]}


@router.post("/settings/home-assistant/test")
async def test_home_assistant_connection(data: HomeAssistantTest, request: Request, user: Admin) -> dict:
    stored = HomeAssistantSettings()
    if data.url is None or data.token is None:
        try:
            stored = await read_home_assistant(request.app.state.db, secret_box(request))
        except SecretStorageUnavailable as error:
            raise HTTPException(409, str(error)) from None
    url = data.url or stored.url
    if url is None:
        raise HTTPException(409, "Save the Home Assistant URL before testing the connection.")
    token = data.token or stored.token
    verify_tls = stored.verify_tls if data.verify_tls is None else data.verify_tls
    return await test_home_assistant(url, token.get_secret_value() if token else None, verify_tls)


@router.put("/settings/matrix")
async def put_matrix_bot(data: MatrixBotUpdate, request: Request, user: Admin) -> dict:
    secret, user_id = data.token, None
    if data.token is not None:
        signed = await sign_in(
            data.url, data.username, data.token.get_secret_value(), data.verify_tls,
        )
        if not signed["ok"]:
            raise HTTPException(409, signed["message"])
        secret, user_id = SecretStr(signed["token"]), signed["user_id"]
    try:
        return await save_matrix_bot(
            request.app.state.db, user["username"], url=data.url, token=secret,
            clear_token=data.clear_token, enabled=data.enabled, verify_tls=data.verify_tls,
            username=data.username, user_id=user_id, allowed=data.allowed,
            box=secret_box(request),
        )
    except SecretStorageUnavailable as error:
        raise HTTPException(409, error.message) from None
    except BotConflict as error:
        raise HTTPException(409, str(error)) from None


@router.post("/settings/matrix/from-account")
async def matrix_bot_from_account(data: MatrixBotFromAccount, request: Request, user: Admin) -> dict:
    """Take the sign-in of a Matrix account a person already connected."""
    box = secret_box(request)
    try:
        found = await matrix_account_sign_in(request.app.state.db, data.account_id, box)
        current = await read_matrix_bot(request.app.state.db, box)
    except SecretStorageUnavailable as error:
        raise HTTPException(409, str(error)) from None
    if found is None or not found["url"] or not found["token"]:
        raise HTTPException(404, "No enabled Matrix account with a stored sign-in was found.")
    signed = await sign_in(found["url"], found["username"], found["token"], current.verify_tls)
    if not signed["ok"]:
        raise HTTPException(409, signed["message"])
    try:
        return await save_matrix_bot(
            request.app.state.db, user["username"], url=found["url"],
            token=SecretStr(signed["token"]), username=found["username"],
            user_id=signed["user_id"], enabled=current.enabled,
            verify_tls=current.verify_tls, box=box,
        )
    except (SecretStorageUnavailable, BotConflict) as error:
        raise HTTPException(409, str(error)) from None


@router.post("/settings/matrix/test")
async def test_matrix_bot_connection(data: MatrixBotTest, request: Request, user: Admin) -> dict:
    stored = None
    if data.url is None or data.token is None:
        try:
            stored = await read_matrix_bot(request.app.state.db, secret_box(request))
        except SecretStorageUnavailable as error:
            raise HTTPException(409, str(error)) from None
    url = data.url or (stored.url if stored else None)
    username = data.username or (stored.username if stored else None)
    token = data.token or (stored.token if stored else None)
    verify_tls = (stored.verify_tls if stored else True) if data.verify_tls is None else data.verify_tls
    secret = token.get_secret_value() if token else None
    checked = await test_matrix_bot(url, username, secret, verify_tls)
    if not checked["ok"] or data.ping is None:
        return checked
    pinged = await sign_in_and_ping(url, username, secret, verify_tls, data.ping)
    return {**checked, "pinged": pinged["ok"], "room_id": pinged["room_id"],
            "ping_message": pinged["message"]}


@router.post("/settings/matrix/invite")
async def invite_matrix_account(data: MatrixBotInvite, request: Request, user: Admin) -> dict:
    """List one account, open a direct room with it and say hello there."""
    box = secret_box(request)
    try:
        stored = await read_matrix_bot(request.app.state.db, box)
    except SecretStorageUnavailable as error:
        raise HTTPException(409, str(error)) from None
    if not stored.url or stored.token is None:
        raise HTTPException(409, "Save the bot's homeserver and sign-in before inviting anybody.")
    if data.person_key is not None:
        async with request.app.state.db.connect() as connection:
            linked = await connection.scalar(text(
                "SELECT key FROM people WHERE key = :key AND enabled"), {"key": data.person_key})
        if linked is None:
            raise HTTPException(404, "Person not found")
    invited = await invite_address(
        stored.url, stored.username, stored.token.get_secret_value(), stored.verify_tls,
        data.address,
    )
    if not invited["ok"]:
        raise HTTPException(409, invited["message"])
    mxid = invited["mxid"]
    if data.person_key is not None:
        await link_matrix_identity(request.app.state.db, mxid, data.person_key)
        allowed = [item for item in stored.allowed if item.lower() != mxid.lower()]
    else:
        allowed = sorted({*stored.allowed, mxid}, key=str.lower)
    try:
        view = await save_matrix_bot(
            request.app.state.db, user["username"], url=stored.url, enabled=stored.enabled,
            verify_tls=stored.verify_tls, username=stored.username, user_id=stored.user_id,
            allowed=allowed, box=box,
        )
    except (SecretStorageUnavailable, BotConflict) as error:
        raise HTTPException(409, str(error)) from None
    return {**view, "invited": mxid, "room_id": invited["room_id"],
            "message": invited["message"]}


@router.post("/settings/matrix/remove")
async def remove_matrix_account(data: MatrixBotRemove, request: Request, user: Admin) -> dict:
    """Stop answering one listed account. A link under People is changed there."""
    box = secret_box(request)
    try:
        stored = await read_matrix_bot(request.app.state.db, box)
        allowed = [item for item in stored.allowed if item.lower() != data.mxid.lower()]
        return await save_matrix_bot(
            request.app.state.db, user["username"], url=stored.url, enabled=stored.enabled,
            verify_tls=stored.verify_tls, username=stored.username, user_id=stored.user_id,
            allowed=allowed, box=box,
        )
    except (SecretStorageUnavailable, BotConflict) as error:
        raise HTTPException(409, str(error)) from None


@router.post("/settings/matrix/ping")
async def ping_matrix_bot(data: MatrixBotPing, request: Request, user: Admin) -> dict:
    """Send one message from the bot to a person, to prove the way out works."""
    try:
        stored = await read_matrix_bot(request.app.state.db, secret_box(request))
    except SecretStorageUnavailable as error:
        raise HTTPException(409, str(error)) from None
    token = stored.token.get_secret_value() if stored.token else None
    return await sign_in_and_ping(stored.url, stored.username, token, stored.verify_tls, data.mxid)


@router.get("/settings/matrix/agents")
async def get_bee_matrix(request: Request, user: Admin) -> dict:
    return await bee_matrix.public(request.app.state.db)


@router.post("/settings/matrix/agents/registration")
async def create_bee_matrix_registration(
    data: BeeMatrixRegistration, request: Request, response: Response, user: Admin,
) -> dict:
    """Make new tokens and hand out the homeserver's registration file, this one time."""
    try:
        content = await bee_matrix.create_registration(
            request.app.state.db, secret_box(request), user["username"], push_url=data.push_url,
        )
    except SecretStorageUnavailable as error:
        raise HTTPException(409, error.message) from None
    except bee_matrix.BridgeProblem as error:
        raise HTTPException(409, str(error)) from None
    response.headers["Cache-Control"] = "no-store"
    return {"filename": "biflok-bees-registration.yaml", "content": content}


@router.put("/settings/matrix/agents")
async def put_bee_matrix(data: BeeMatrixUpdate, request: Request, user: Admin) -> dict:
    state = request.app.state
    try:
        await bee_matrix.update(state.db, secret_box(request), user["username"],
                                enabled=data.enabled, greet=data.greet)
    except SecretStorageUnavailable as error:
        raise HTTPException(409, error.message) from None
    except bee_matrix.BridgeProblem as error:
        raise HTTPException(409, str(error)) from None
    state.bee_matrix.wake.set()
    return await bee_matrix.public(state.db)


@router.put("/settings/home-assistant/control")
async def put_home_control(data: HomeControlUpdate, request: Request, user: Admin) -> dict:
    policy = HomeControlSettings.model_validate(data.model_dump(exclude={"connection_revision"}))
    try:
        return await save_home_control(request.app.state.db, user["username"], policy,
                                       data.connection_revision, secret_box(request))
    except (HomeControlConflict, SecretStorageUnavailable) as error:
        raise HTTPException(409, str(error)) from None


@router.get("/settings/home-assistant/entities")
async def home_assistant_entities(request: Request, user: Admin) -> dict:
    try:
        stored = await read_home_assistant(request.app.state.db, secret_box(request))
    except SecretStorageUnavailable as error:
        raise HTTPException(409, str(error)) from None
    if not stored.url or not stored.token:
        raise HTTPException(409, "Save the Home Assistant URL and access token first.")
    try:
        async with home_control.client_for(stored) as client:
            return {"entities": [{"id": entity.id, "name": entity.name} for entity in await home_control.entities(client)]}
    except (httpx.HTTPError, ValueError):
        raise HTTPException(502, "Could not read the Home Assistant entity list.") from None


@router.put("/settings/notifications")
async def put_notifications(data: NotificationSettings, request: Request, user: Admin) -> dict:
    return await save_notifications(request.app.state.db, user["username"], data)


@router.put("/settings/curation")
async def put_curation(data: CurationSettings, request: Request, user: Admin) -> dict:
    return await save_curation(request.app.state.db, user["username"], data)


@router.get("/settings/home-assistant/notify-services")
async def home_assistant_notify_services(request: Request, user: Admin) -> dict:
    try:
        stored = await read_home_assistant(request.app.state.db, secret_box(request))
    except SecretStorageUnavailable as error:
        raise HTTPException(409, str(error)) from None
    if stored.url is None or stored.token is None:
        raise HTTPException(409, "Save the Home Assistant URL and token first.")
    try:
        services = await notify_services(stored.url, stored.token.get_secret_value(), stored.verify_tls)
    except (httpx.HTTPError, ValueError):
        raise HTTPException(502, "Could not read Home Assistant services.") from None
    return {"services": services}


@router.get("/settings/revisions")
async def settings_revisions(request: Request, user: Admin) -> dict:
    return {"revisions": await recent_settings_revisions(request.app.state.db)}


@router.get("/integration.zip")
async def download_integration(user: Admin) -> Response:
    try:
        archive, version = build_integration_zip(bundle_root())
    except BundleUnavailable as error:
        raise HTTPException(404, str(error)) from None
    return Response(
        archive, media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{bundle_filename(version)}"'},
    )
