"""The console routes for mail-triage profiles and items (MT-18, MT-19, 05 §5.1).

``router`` is included in :mod:`biflok.api` next to the other routers. Auth is the console's
own ``User`` dependency (``admin.User``, i.e. ``auth.session_user``): the Android app signs in
the same way it does for the rest of ``/admin/api/*``. Mail is private to its owner:
``visible_person`` pins every caller, admins included, to their own linked person and refuses
(403) when they name another. The admin role never opens someone else's mail.

Every handler that names one profile loads it and then checks it belongs to a visible person,
answering **404** rather than 403 so a foreign id cannot be probed. The person is re-derived
from the stored row on every write, the way :mod:`biflok.mailtriage.store` does, so a stale
scope cannot leak into a row.

Secrets never leave: no handler returns the account's encrypted secret, a password, or any
field that is not part of :mod:`biflok.mailtriage.models.Profile`. Mail is untrusted data
(06 §6.1): the ``folders`` and ``recent`` routes pass the server's answers through as values
and log neither a subject nor a sender.

``POST /profiles/{id}/test`` and ``/test-alert`` (MT-21) are the console's Try-it: the first
classifies one message through :func:`service.test_classify` — no item, decision or event
row, no ``STORE``, no job, no notify — and answers the server's nested
:class:`TestResult`; the second queues exactly one ``mail_alert`` job through
:func:`notifier.queue_alert` with ``purpose="test"``. ``GET /profiles/{id}/folders`` reads
the account's folders with the read-only IMAP helper in this module because MT-04's mailbox
additions do not include a folder listing.

``GET /overview`` (MT-20) is the page's summary: :func:`store.overview` does the counting and
buckets the timeline in the household's saved locale time zone; this module only works out
which profiles the caller may see (and refuses a profile id outside that set the way the other
handlers do) before asking the store.

The items routes (MT-19) follow the same scope: :func:`store.list_items` narrows the list to
the caller's visible people (or the one ``?person=`` names), and every handler that names one
item loads it through :func:`store.get_item` and answers **404** when its profile is not one
the caller may see. The write handlers call the service of MT-15 and map its refusals onto the
console's statuses: :class:`service.NotFound` is a 404, :class:`service.GuardError` a 409 and
:class:`service.Unavailable` a 400. Subjects and bodies are never logged here (06 §6.4); only
``ItemDetail`` carries ``body_excerpt`` (05 §5.1).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import text

from .. import identity, locale_settings, mail
from ..admin import User
from ..me_api import NOT_YOURS, person_for
from . import notifier, rules, service, store
from .models import (
    DEFAULT_CRITERIA,
    PROFILE_DEFAULTS,
    Action,
    Decision,
    ItemDecision,
    ItemDetail,
    ItemSummary,
    Overview,
    OverviewRange,
    Profile,
    ProfileCreate,
    ProfileUpdate,
    State,
    TestResult,
    UserVerdict,
)

router = APIRouter(prefix="/admin/api/mail-triage", tags=["mail-triage"])

# 05 §5.1: how many messages the ``recent`` list shows by default and, at most.
RECENT_DEFAULT = 20
RECENT_MAX = 100
# What the store's Profile carries besides the row: cursor, account and status are computed by
# the store; nothing else added here may hold a secret.
NOT_FOUND = "Profile not found"
# 05 §5.1: the items page holds at most this many rows and defaults to 50.
ITEMS_MAX = 100
ITEMS_DEFAULT = 50
ITEM_NOT_FOUND = "That item does not exist"
# 05 §5.1: the text of the one ``mail_alert`` job ``POST /profiles/{id}/test-alert`` queues.
TEST_ALERT_TEXT = "Test alert from Postmaster"


# --- Request and answer bodies -------------------------------------------------------------


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class RecentMessage(BaseModel):
    """One header row of ``GET /profiles/{id}/recent`` (05 §5.1); the sender is ``from``."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    uid: int = Field(ge=1)
    date: str | None = None
    from_addr: str | None = Field(default=None, alias="from")
    subject: str | None = None
    unread: bool = False


class Defaults(_Body):
    """``GET /defaults``: the criteria (04 §4.8) and the behaviour defaults (02 §2.1)."""

    criteria: dict[str, str]
    settings: dict[str, object]


class ItemsPage(BaseModel):
    """One page of ``GET /items`` (05 §5.1); ``next_cursor`` reads the following page."""

    model_config = ConfigDict(extra="forbid")

    items: list[ItemSummary]
    next_cursor: str | None = None


class Correction(_Body):
    """``POST /items/{id}/correct`` (05 §5.1, 03 §3.9)."""

    verdict: UserVerdict
    note: str | None = Field(default=None, max_length=500)
    mark_unread: bool = False


class RawTestMail(_Body):
    """The ``raw`` message of ``POST /profiles/{id}/test`` (05 §5.1): text, not a UID.

    The bounds keep what the service builds out of them inside
    :class:`biflok.mailtriage.models.ExtractedMail`'s own limits, so a long field is a 422
    here rather than a validation error deeper in the call.
    """

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    from_addr: str | None = Field(default=None, alias="from", max_length=255)
    subject: str | None = Field(default=None, max_length=998)
    body: str | None = Field(default=None, max_length=60_000)


class TestClassify(_Body):
    """``POST /profiles/{id}/test`` (05 §5.1): the one message to classify, by UID or as text."""

    uid: int | None = Field(default=None, ge=1)
    raw: RawTestMail | None = None

    @model_validator(mode="after")
    def _one_message(self) -> TestClassify:
        """Exactly one of ``uid`` and ``raw`` names the message; both or neither is a 422."""
        if (self.uid is None) == (self.raw is None):
            raise ValueError("Name exactly one of uid or raw.")
        return self


class TestAlert(_Body):
    """``POST /profiles/{id}/test-alert`` answers the id of the job it queued (05 §5.1)."""

    job_id: int = Field(ge=1)


# --- Scope ---------------------------------------------------------------------------------


async def visible_person(request: Request, user: dict, person: str | None = None) -> str:
    """The caller's own person; naming anyone else is refused (403), for an admin too."""
    own = await person_for(request, user, None)
    if person is not None and person != own:
        raise HTTPException(403, NOT_YOURS)
    return own


async def _visible(request: Request, user: dict, profile_id: int) -> Profile:
    """Load a profile and prove it is the caller's own (admins included); otherwise 404."""
    profile = await store.get_profile(request.app.state.db, profile_id)
    if profile is None:
        raise HTTPException(404, NOT_FOUND)
    principal = await identity.console_account(request.app.state, user["username"])
    own = principal.person_key if principal is not None else None
    if profile.person_key != own:
        raise HTTPException(404, NOT_FOUND)
    return profile


# --- Profiles ------------------------------------------------------------------------------


@router.get("/defaults", response_model=Defaults)
async def defaults(user: User) -> Defaults:
    """What a new profile starts from: 04 §4.8's criteria and 02 §2.1's behaviour defaults."""
    criteria = {field: PROFILE_DEFAULTS[field] for field in DEFAULT_CRITERIA}
    settings = {
        key: value for key, value in PROFILE_DEFAULTS.items()
        if key not in DEFAULT_CRITERIA and key != "outage_alerted"
    }
    return Defaults(criteria=criteria, settings=settings)


@router.get("/profiles", response_model=list[Profile])
async def list_profiles(
    request: Request, user: User, person: Annotated[str | None, Query()] = None,
) -> list[Profile]:
    """The caller's own profiles, for an admin too (an unlinked caller is a 404)."""
    return await store.list_profiles(request.app.state.db, await visible_person(request, user, person))


@router.post("/profiles", response_model=Profile, status_code=201)
async def create_profile(request: Request, user: User, data: ProfileCreate) -> Profile:
    """Add a profile for the caller's person; defaults come from ``ProfileCreate``."""
    person = await visible_person(request, user, None)
    if data.rules:
        errors = rules.validate_rules([rule.model_dump(by_alias=True) for rule in data.rules])
        if errors:
            _raise_rule_errors(errors)
    try:
        return await store.create_profile(
            request.app.state.db, person, data, created_by=user["username"])
    except store.AccountNotOwned as error:
        raise HTTPException(422, str(error)) from None
    except store.ProfileNameTaken as error:
        raise HTTPException(409, str(error)) from None


@router.get("/profiles/{profile_id}", response_model=Profile)
async def get_profile(request: Request, user: User, profile_id: int) -> Profile:
    return await _visible(request, user, profile_id)


@router.put("/profiles/{profile_id}", response_model=Profile)
async def update_profile(
    request: Request, user: User, profile_id: int, data: ProfileUpdate,
) -> Profile:
    """Apply a PUT under its optimistic ``version``; a stale version is a 409, bad rules a 422."""
    await _visible(request, user, profile_id)
    if data.rules is not None:
        errors = rules.validate_rules([rule.model_dump(by_alias=True) for rule in data.rules])
        if errors:
            _raise_rule_errors(errors)
    try:
        updated = await store.update_profile(request.app.state.db, profile_id, data)
    except store.AccountNotOwned as error:
        raise HTTPException(422, str(error)) from None
    except store.ProfileNameTaken as error:
        raise HTTPException(409, str(error)) from None
    except store.VersionConflict as error:
        raise HTTPException(409, str(error)) from None
    if updated is None:
        raise HTTPException(404, NOT_FOUND)
    return updated


@router.delete("/profiles/{profile_id}", status_code=204)
async def delete_profile(
    request: Request, user: User, profile_id: int,
    keep_history: Annotated[bool, Query()] = False,
) -> Response:
    """Delete a profile, or with ``keep_history=true`` pause it and unlink its account."""
    profile = await _visible(request, user, profile_id)
    if keep_history:
        try:
            await store.update_profile(request.app.state.db, profile.id, ProfileUpdate(
                version=profile.version, enabled=False, account_id=None))
        except store.VersionConflict as error:
            raise HTTPException(409, str(error)) from None
    elif not await store.delete_profile(request.app.state.db, profile.id):
        raise HTTPException(404, NOT_FOUND)
    return Response(status_code=204)


async def _set_enabled(request: Request, user: User, profile_id: int, enabled: bool) -> Profile:
    """Pause or resume a profile, bumping its version like any other edit."""
    profile = await _visible(request, user, profile_id)
    try:
        updated = await store.update_profile(
            request.app.state.db, profile.id, ProfileUpdate(version=profile.version, enabled=enabled))
    except store.VersionConflict as error:
        raise HTTPException(409, str(error)) from None
    if updated is None:  # pragma: no cover - _visible proved the row exists
        raise HTTPException(404, NOT_FOUND)
    return updated


@router.post("/profiles/{profile_id}/pause", response_model=Profile)
async def pause_profile(request: Request, user: User, profile_id: int) -> Profile:
    return await _set_enabled(request, user, profile_id, False)


@router.post("/profiles/{profile_id}/resume", response_model=Profile)
async def resume_profile(request: Request, user: User, profile_id: int) -> Profile:
    return await _set_enabled(request, user, profile_id, True)


@router.post("/profiles/{profile_id}/poll", status_code=202, response_model=dict)
async def poll_profile(request: Request, user: User, profile_id: int) -> dict:
    """Ask for a poll now: set ``next_poll_at`` to now so the worker picks the profile up."""
    profile = await _visible(request, user, profile_id)
    async with request.app.state.db.begin() as connection:
        await connection.execute(text(
            "UPDATE mail_triage_profiles SET next_poll_at = now(), updated_at = now() WHERE id = :id"),
            {"id": profile.id})
    return {"queued": True}


@router.get("/profiles/{profile_id}/folders", response_model=list[str])
async def profile_folders(request: Request, user: User, profile_id: int) -> list[str]:
    """The account's selectable folders, from an IMAP ``LIST`` (read-only)."""
    profile = await _visible(request, user, profile_id)
    client = await _mail_client(request, profile)
    try:
        return await _list_folders(client)
    except LookupError as error:
        raise HTTPException(400, str(error)) from None


@router.get("/profiles/{profile_id}/recent", response_model=list[RecentMessage])
async def profile_recent(
    request: Request, user: User, profile_id: int,
    limit: Annotated[int, Query(ge=1, le=RECENT_MAX)] = RECENT_DEFAULT,
) -> list[RecentMessage]:
    """The newest headers of the profile's folder, through ``mail.search_page`` (read-only)."""
    profile = await _visible(request, user, profile_id)
    client = await _mail_client(request, profile)
    try:
        page = await client.search_page(limit=limit, folder=profile.folder)
    except LookupError as error:
        raise HTTPException(400, str(error)) from None
    return [
        RecentMessage(
            uid=row["uid"], date=row.get("date") or None, from_addr=row.get("from") or None,
            subject=row.get("subject") or None, unread=bool(row.get("unread")),
        )
        for row in page["messages"]
        if isinstance(row.get("uid"), int) and not isinstance(row.get("uid"), bool) and row["uid"] > 0
    ]


# --- Test classify and test alert (MT-21, 05 §5.1) ------------------------------------------


@router.post("/profiles/{profile_id}/test", response_model=TestResult)
async def profile_test(request: Request, user: User, profile_id: int, data: TestClassify) -> TestResult:
    """Classify one message for the profile's criteria and answer the result (05 §5.1).

    This is the console's Try-it. :func:`service.test_classify` reads the message — a UID is
    fetched with ``BODY.PEEK[]``, which never sets ``\\Seen`` — and asks the model, but writes
    no item, decision or event row, sends no ``STORE``, queues no job and notifies nobody
    (06 §6.1–6.2), whatever the classification says. The answer is the server's nested
    :class:`TestResult` (``classification`` plus the model that answered), the shape the web
    client's ``testResultView`` normalises. A refusal maps the way the other service actions
    do (:func:`_service`): an unreachable mailbox or model is a 400, a body that names no
    message at all is a 409.
    """
    profile = await _visible(request, user, profile_id)
    raw = data.raw.model_dump(by_alias=True) if data.raw is not None else None
    return await _service(request, service.test_classify(
        request.app.state, profile, uid=data.uid, raw=raw))


@router.post("/profiles/{profile_id}/test-alert", response_model=TestAlert)
async def profile_test_alert(request: Request, user: User, profile_id: int) -> TestAlert:
    """Queue exactly one ``mail_alert`` job with the test text of 05 §5.1.

    The job goes to the profile's person through :func:`notifier.queue_alert` with
    ``purpose="test"``, so the worker's ordinary notification loop delivers it and it follows
    the person's channels and quiet hours like any other alert. Its idempotency key names
    this click alone (:func:`_test_alert_key`), so every press queues its own job and a test
    alert never collides with a real message's alert. Nothing else is written: no item row,
    no ``STORE``, no second job.
    """
    profile = await _visible(request, user, profile_id)
    job_id = await notifier.queue_alert(
        request.app.state.db, profile.person_key, _test_alert_key(profile.id),
        TEST_ALERT_TEXT, purpose="test")
    return TestAlert(job_id=job_id)


def _test_alert_key(profile_id: int) -> tuple[int, int, int]:
    """The item key one test-alert click is identified by: unique to that click.

    :func:`notifier.queue_alert` keys a job on ``(profile, uidvalidity, uid, purpose)``. A
    test alert has no message, so it takes UIDVALIDITY 0 and the current instant as its UID,
    the way :func:`biflok.mailtriage.poller.outage_key` keys an outage: every press queues
    its own job, and ``purpose="test"`` keeps the key apart from any real message's alert.
    """
    span = (datetime.now(UTC) - datetime(1970, 1, 1, tzinfo=UTC)) // timedelta(microseconds=1)
    return (profile_id, 0, 1 + int(span) % (2**63 - 1))


# --- Items ---------------------------------------------------------------------------------


@router.get("/items", response_model=ItemsPage)
async def list_items(
    request: Request, user: User,
    profile: Annotated[int | None, Query(ge=1)] = None,
    person: Annotated[str | None, Query()] = None,
    decision: Annotated[ItemDecision | None, Query()] = None,
    category: Annotated[str | None, Query()] = None,
    action: Annotated[Action | None, Query()] = None,
    state: Annotated[State | None, Query()] = None,
    corrected: Annotated[bool | None, Query()] = None,
    q: Annotated[str | None, Query(max_length=200)] = None,
    since: Annotated[datetime | None, Query()] = None,
    until: Annotated[datetime | None, Query()] = None,
    cursor: Annotated[str | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=ITEMS_MAX)] = ITEMS_DEFAULT,
) -> ItemsPage:
    """One page of items, newest first (05 §5.1), narrowed to the caller's visible people.

    Every caller, admins included, is pinned to their own person; ``?person=`` may only name
    it. ``?profile=`` keeps just that profile and is a 404 when it is not one the caller may see, the same answer a foreign id gets elsewhere. ``since``/``until`` are
    ISO-8601 instants; a value without a zone is read as UTC. ``cursor`` is the opaque
    ``next_cursor`` of the previous page.
    """
    filters: dict[str, Any] = {
        "profile_id": profile, "decision": decision, "category": category, "action": action,
        "state": state, "corrected": corrected, "q": q,
        "since": _utc(since), "until": _utc(until),
    }
    filters["person"] = await visible_person(request, user, person)
    if profile is not None:
        visible = await store.list_profiles(request.app.state.db, filters["person"])
        if profile not in {row.id for row in visible}:
            raise HTTPException(404, NOT_FOUND)
    try:
        items, following = await store.list_items(
            request.app.state.db, {key: value for key, value in filters.items() if value is not None},
            cursor=cursor, limit=limit)
    except store.BadCursor as error:
        raise HTTPException(400, str(error)) from None
    return ItemsPage(items=items, next_cursor=following)


@router.get("/items/{item_id}", response_model=ItemDetail)
async def get_item(request: Request, user: User, item_id: int) -> ItemDetail:
    """One item in full (05 §5.1), only when its profile is visible; otherwise a 404."""
    return await _visible_item(request, user, item_id)


@router.post("/items/{item_id}/correct", response_model=ItemDetail)
async def correct_item(
    request: Request, user: User, item_id: int, data: Correction,
) -> ItemDetail:
    """Record the person's verdict (03 §3.9), optionally re-marking the message unread."""
    await _visible_item(request, user, item_id)
    await _service(request, service.correct(
        request.app.state, item_id, data.verdict, data.note, mark_unread=data.mark_unread))
    return await _visible_item(request, user, item_id)


@router.post("/items/{item_id}/rerun", response_model=Decision)
async def rerun_item(request: Request, user: User, item_id: int) -> Decision:
    """Re-classify one item into a new, unapplied ``rerun`` decision (03 §3.10); it never acts."""
    await _visible_item(request, user, item_id)
    return await _service(request, service.rerun(request.app.state, item_id))


@router.post("/items/{item_id}/decisions/{decision_id}/apply", response_model=ItemDetail)
async def apply_decision(
    request: Request, user: User, item_id: int, decision_id: int,
) -> ItemDetail:
    """Copy one stored decision onto the item and act on it, honouring dry run (05 §5.1)."""
    await _visible_item(request, user, item_id)
    decision = await store.get_decision(request.app.state.db, item_id, decision_id)
    if decision is None:
        raise HTTPException(404, service.NO_SUCH_DECISION)
    await _service(request, service.apply_decision(request.app.state, item_id, decision))
    return await _visible_item(request, user, item_id)


@router.post("/items/{item_id}/retry", response_model=ItemDetail)
async def retry_item(request: Request, user: User, item_id: int) -> ItemDetail:
    """Reset a ``deferred`` or ``retry_wait`` item to ``new`` with a fresh budget (03 §3.7)."""
    await _visible_item(request, user, item_id)
    await _service(request, service.retry(request.app.state, item_id))
    return await _visible_item(request, user, item_id)


@router.post("/items/{item_id}/mark-unread", response_model=ItemDetail)
async def mark_unread_item(request: Request, user: User, item_id: int) -> ItemDetail:
    """Re-mark one message unread (06 §6.2): only an item Postmaster marked read."""
    await _visible_item(request, user, item_id)
    await _service(request, service.mark_unread(request.app.state, item_id))
    return await _visible_item(request, user, item_id)


def _utc(value: datetime | None) -> datetime | None:
    """A date filter as an aware UTC instant: a value without a zone is read as UTC (05 §5.1).

    A naive parameter handed to PostgreSQL would be taken in the session's zone, so it is
    pinned to UTC here rather than left to the database's own reading.
    """
    if value is None or value.tzinfo is not None:
        return value
    return value.replace(tzinfo=UTC)


async def _visible_item(request: Request, user: dict, item_id: int) -> ItemDetail:
    """Load one item and prove its profile's person is visible to this caller; otherwise 404."""
    item = await store.get_item(request.app.state.db, item_id)
    if item is None:
        raise HTTPException(404, ITEM_NOT_FOUND)
    await _visible(request, user, item.profile_id)
    return item


async def _service(request: Request, call: Any) -> Any:
    """Await one service action and turn its refusals into the console's statuses.

    :class:`service.NotFound` is a 404, :class:`service.GuardError` a 409 (the item is not in a
    state this action allows) and :class:`service.Unavailable` a 400 (the mailbox or model could
    not be reached); the detail is the service's own user-safe text.
    """
    try:
        return await call
    except service.NotFound as error:
        raise HTTPException(404, error.message) from None
    except service.GuardError as error:
        raise HTTPException(409, error.message) from None
    except service.Unavailable as error:
        raise HTTPException(400, error.message) from None


# --- Overview ------------------------------------------------------------------------------


@router.get("/overview", response_model=Overview)
async def overview(
    request: Request, user: User,
    profile: Annotated[str | None, Query()] = None,
    person: Annotated[str | None, Query()] = None,
    range: Annotated[OverviewRange, Query()] = "24h",
) -> Overview:
    """The counts, categories, timeline, senders and attention list for the visible profiles.

    ``range`` is the query's own name (05 §5.1); it shadows the builtin for this function only.

    The profile set is what :func:`list_profiles` would answer for this caller, optionally
    narrowed by ``?person=``; ``?profile=`` keeps just that one. ``?profile=all`` (or an empty
    value, or no value) means every visible profile, the way the page sends it (07 §7.2). A
    numeric id outside that set is a 404, the same answer as for a foreign id elsewhere, so an
    id cannot be probed (and a profile the named person does not own does not leak into their
    counts); anything else is a 422. The timeline is bucketed in the household's saved locale
    time zone (05 §5.1).
    """
    selected = await _visible_profiles(request, user, person)
    chosen = _profile_id(profile)
    if chosen is not None:
        if chosen not in {row.id for row in selected}:
            raise HTTPException(404, NOT_FOUND)
        selected = [row for row in selected if row.id == chosen]
    zone = await _timezone(request)
    return await store.overview(
        request.app.state.db, [row.id for row in selected], range, zone)


def _profile_id(value: str | None) -> int | None:
    """The one profile ``?profile=`` names, or None for all; ``all``/empty mean all (07 §7.2)."""
    if value is None or value == "" or value == "all":
        return None
    try:
        profile_id = int(value)
    except ValueError:
        raise HTTPException(422, "profile must be a profile id or all") from None
    if profile_id < 1:
        raise HTTPException(422, "profile must be a profile id or all")
    return profile_id


async def _visible_profiles(request: Request, user: dict, person: str | None) -> list[Profile]:
    """The profiles this caller may see in aggregate, with ``list_profiles``' own rules."""
    return await store.list_profiles(
        request.app.state.db, await visible_person(request, user, person))


async def _timezone(request: Request) -> str:
    """The household's locale time zone (``locale_settings``), overridden by ``state.locale``."""
    zone = getattr(request.app.state, "locale", None)
    if zone is None:
        zone = await locale_settings.cached(request.app.state.db)
    return getattr(zone, "timezone", None) or locale_settings.LocaleSettings().timezone


# --- Helpers -------------------------------------------------------------------------------


def _raise_rule_errors(errors: list[rules.RuleError]) -> None:
    """Answer a refused rule list with 422, naming each rule's position and reason (05 §5.1)."""
    detail = "; ".join(f"rule {error.index}: {error.message}" for error in errors)
    raise HTTPException(422, detail)


async def _mail_client(request: Request, profile: Profile) -> mail.MailClient:
    """The profile's IMAP client, opened read-only; a missing account is a 400, not empty."""
    if profile.account_id is None:
        raise HTTPException(400, mail.MISSING)
    box = getattr(request.app.state, "secret_box", None)
    try:
        account = await mail.account_by_id(request.app.state.db, box, profile.account_id)
    except LookupError as error:
        raise HTTPException(400, str(error)) from None
    return mail.MailClient(account)


async def _list_folders(client: mail.MailClient) -> list[str]:
    """The account's selectable folders in the server's spelling, decoded to read as written."""

    def listed(connection) -> list[str]:
        status, data = connection.list()
        if status != "OK":
            raise LookupError(mail.SEARCH_FAILED)
        return [mail.utf7_decoded(name) for name in mail.folder_names(data)]

    return await client.perform(listed, mail.SEARCH_FAILED)
