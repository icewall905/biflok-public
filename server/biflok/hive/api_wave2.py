"""Wave 2 console routes for agents: roles, packs, preview, try and reset.

Thin wrappers over the Hive action registry under ``/admin/api/hive`` (the parent router
in ``biflok.hive.api`` adds the prefix). This module deliberately does not import
``biflok.hive.api`` at module load time so ``api`` can include this router at its bottom.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

import httpx
from fastapi import APIRouter, Body, Depends, Header, HTTPException, Path, Query, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from .. import auth, llm
from ..research import search_settings as research_search
from ..tools import web_search as web_search_tool
from . import actions, events as hive_events, life as hive_life, runner, teams as hive_teams
from .context import CallContext

router = APIRouter()
Admin = Annotated[dict, Depends(auth.require_admin)]
SessionUser = Annotated[dict, Depends(auth.session_user)]
ERROR_STATUS = {
    "unknown_prompt": 404,
    "not_found": 404,
    "forbidden": 403,
    "conflict": 409,
    "invalid": 422,
    "unavailable": 503,
}
RESET_REASON = "Reset to built-in in the console"


async def _console_context(request: Request, user: dict) -> CallContext:
    return await CallContext.for_console_user(
        request.app.state.db, user["username"], via="console",
        tool_registry=getattr(request.app.state, "configured_tools", None),
    )


async def _board_context(request: Request, user: dict) -> CallContext:
    context = await _console_context(request, user)
    context.extra["state"] = request.app.state
    return context


async def _research_context(request: Request, user: dict) -> CallContext:
    try:
        return await _console_context(request, user)
    except LookupError:
        raise HTTPException(403, {
            "message": "This account is not linked to a person",
            "code": "forbidden",
        }) from None


async def _pets_context(request: Request, user: dict) -> CallContext:
    """Console context for pet routes; an admin dependency override works without a user row."""
    try:
        return await _console_context(request, user)
    except LookupError:
        if user.get("role") == "admin":
            username = user.get("username")
            return CallContext.for_person(
                None, is_admin=True, via="console", username=username,
                author_kind="person", author_ref=username or "admin",
                engine=request.app.state.db,
                tool_registry=getattr(request.app.state, "configured_tools", None),
            )
        raise HTTPException(403, {
            "message": "This account is not linked to a person",
            "code": "forbidden",
        }) from None


async def _teams_context(request: Request, user: dict) -> CallContext:
    """Console context for team routes; an admin dependency override works without a user row."""
    try:
        return await _console_context(request, user)
    except LookupError:
        if user.get("role") == "admin":
            username = user.get("username")
            return CallContext.for_person(
                None, is_admin=True, via="console", username=username,
                author_kind="person", author_ref=username or "admin",
                engine=request.app.state.db,
                tool_registry=getattr(request.app.state, "configured_tools", None),
            )
        raise HTTPException(403, {
            "message": "This account is not linked to a person",
            "code": "forbidden",
        }) from None


def _validation_error(error: ValidationError) -> HTTPException:
    problems = [
        {
            "field": ".".join(str(part) for part in item["loc"]),
            "message": item["msg"],
        }
        for item in error.errors(include_url=False, include_input=False)
    ]
    return HTTPException(422, {
        "message": problems[0]["message"] if problems else "Invalid request",
        "code": "invalid",
        "problems": problems,
    })


async def _invoke(
    name: str, arguments: dict[str, Any], context: CallContext, *, write: bool = False,
) -> Any:
    try:
        result = await actions.call(name, arguments, context)
    except actions.ActionError as error:
        raise HTTPException(
            ERROR_STATUS.get(error.code, 400),
            {"message": str(error), "code": error.code},
        ) from None
    except ValidationError as error:
        raise _validation_error(error) from None
    if write and isinstance(result, dict) and result.get("conflict") is True:
        raise HTTPException(409, jsonable_encoder({
            "message": "Someone changed this since the page loaded. Reload and try again.",
            "code": "conflict",
            **{key: value for key, value in result.items() if key != "conflict"},
        }))
    return result


@router.get("/roles")
async def roles(request: Request, user: Admin):
    context = await _console_context(request, user)
    return await _invoke("hive.role.list", {}, context)


@router.get("/packs")
async def packs(request: Request, user: Admin):
    context = await _console_context(request, user)
    return await _invoke("hive.pack.list", {}, context)


@router.post("/bees/preview")
async def bee_preview(
    request: Request, user: Admin, body: dict[str, Any] = Body(...),
):
    context = await _console_context(request, user)
    arguments = dict(body)
    arguments["dry_run"] = True
    return await _invoke("hive.bee.create", arguments, context)


class BeeTryBody(BaseModel):
    bee: str | None = Field(default=None, min_length=2, max_length=40)
    draft: dict[str, Any] | None = None
    message: str = Field(min_length=1, max_length=1000)


@router.post("/bees/try")
async def bee_try(request: Request, body: BeeTryBody, user: Admin):
    context = await _console_context(request, user)
    context.extra["state"] = request.app.state
    return await _invoke("hive.bee.try", {
        "bee": body.bee, "draft": body.draft, "message": body.message,
    }, context)


class BeeResetBody(BaseModel):
    base_rev: int = Field(ge=1)
    reason: str | None = Field(default=None, max_length=1000)


@router.post("/bees/{bee_id}/reset")
async def bee_reset(request: Request, bee_id: str, body: BeeResetBody, user: Admin):
    context = await _console_context(request, user)
    return await _invoke("hive.bee.reset", {
        "id": bee_id,
        "base_rev": body.base_rev,
        "reason": body.reason or RESET_REASON,
    }, context, write=True)


@router.get("/bees/{bee_id}/life")
async def bee_life(request: Request, bee_id: str, user: Admin):
    """One bee's mood, interests and newest-first journal."""
    engine = request.app.state.db
    row = None
    if engine is not None:
        try:
            async with engine.connect() as connection:
                row = await connection.scalar(text(
                    "SELECT 1 FROM bees WHERE id = :id"
                ), {"id": bee_id})
        except (SQLAlchemyError, OSError, AttributeError, TypeError):
            row = None
    if row is None:
        raise HTTPException(404, {
            "message": "Bee not found",
            "code": "not_found",
        })
    data = await hive_life.get_life(engine, bee_id)
    return {
        "mood": data["mood"],
        "mood_cause": data.get("mood_cause") or "",
        "interests": data["interests"],
        "story": data.get("story") or "",
        "story_updated_at": data.get("story_updated_at"),
        "threads": data.get("threads") or [],
        "journal": [
            {
                "kind": item["kind"],
                "text": item["text"],
                "created_at": item["created_at"],
                "run_id": item["run_id"],
                "importance": item.get("importance"),
            }
            for item in data["journal"]
        ],
    }


@router.get("/digest")
async def digest(
    request: Request, user: Admin, person: str | None = Query(default=None),
):
    context = await _console_context(request, user)
    arguments = {"person": person} if person is not None else {}
    return await _invoke("hive.digest.list", arguments, context)


class ProbeTestBody(BaseModel):
    probe: dict[str, Any] = Field(...)


@router.get("/probes/kinds")
async def probe_kinds(request: Request, user: Admin):
    context = await _console_context(request, user)
    return await _invoke("probe.kinds", {}, context)


@router.post("/probes/test")
async def probe_test(request: Request, body: ProbeTestBody, user: Admin):
    context = await _console_context(request, user)
    context.extra["state"] = request.app.state
    return await _invoke("probe.test", {"probe": body.probe}, context)


class HiveSettingsUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    autonomy: bool | None = None
    social_daily_cap: int | None = Field(default=None, ge=0, le=500)
    max_turns_per_day: int | None = Field(default=None, ge=1, le=500)
    paused: bool | None = None


@router.get("/settings")
async def hive_settings(request: Request, user: Admin):
    """The global Hive settings, including autonomy and the social daily cap."""
    return await runner.public_hive_settings(request.app.state.db)


@router.put("/settings")
async def hive_settings_update(
    request: Request, body: HiveSettingsUpdate, user: Admin,
):
    """Partially update the admin-editable global Hive settings."""
    changes = body.model_dump(exclude_unset=True)
    if any(value is None for value in changes.values()):
        raise HTTPException(422, {
            "message": "Settings values may not be null",
            "code": "invalid",
        })
    engine = request.app.state.db
    current = await runner.get_hive_settings(engine)
    updated = current.model_copy(update=changes)
    return await runner.save_hive_settings(engine, user["username"], updated)


# ---------------------------------------------------------------------------
# Live event stream (SSE), fanned out from one Postgres LISTEN connection.
# ---------------------------------------------------------------------------


async def _events_hub(request: Request) -> hive_events.EventHub:
    app_state = request.app.state
    hub = getattr(app_state, "hive_events", None)
    if hub is None or hub.closed:
        engine = app_state.db
        if engine is None:
            raise HTTPException(503, {
                "message": "Live events are unavailable without a database",
                "code": "unavailable",
            })
        hub = hive_events.EventHub(engine)
        app_state.hive_events = hub
    await hub.start()
    return hub


@router.get("/events")
async def hive_events_stream(
    request: Request,
    user: SessionUser,
    last_event_id: str | None = Header(default=None, alias="Last-Event-ID"),
):
    """Server-sent Hive events; admins see all, others household events plus their own."""
    is_admin = user.get("role") == "admin"
    person_key: str | None = None
    if not is_admin:
        try:
            context = await _console_context(request, user)
        except LookupError:
            raise HTTPException(403, {
                "message": "This account is not linked to a person",
                "code": "forbidden",
            }) from None
        person_key = context.person_key
    hub = await _events_hub(request)
    subscriber = await hub.subscribe(is_admin=is_admin, person_key=person_key)

    async def frames():
        try:
            async for frame in hub.stream(subscriber, last_event_id=last_event_id):
                yield frame
        finally:
            hub.unsubscribe(subscriber)

    return StreamingResponse(
        frames(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )


# ---------------------------------------------------------------------------
# Message board: admin or person console sessions, visibility-filtered.
# ---------------------------------------------------------------------------


class BoardThreadBody(BaseModel):
    topic: str
    body: str
    visibility: str | None = None
    person_key: str | None = None
    forum: str | None = None


class BoardModerateBody(BaseModel):
    pinned: bool | None = None
    locked: bool | None = None
    forum: str | None = None


class BoardPostBody(BaseModel):
    body: str
    reply_to: int | None = None


class BoardReactionBody(BaseModel):
    emoji: str


class BoardHideBody(BaseModel):
    reason: str | None = None


@router.get("/board/forums")
async def board_forums(request: Request, user: SessionUser):
    context = await _board_context(request, user)
    return await _invoke("board.forums", {}, context)


@router.get("/board/threads")
async def board_threads(
    request: Request, user: SessionUser,
    before: int | None = Query(default=None, ge=1),
    forum: str | None = Query(default=None, min_length=2, max_length=40),
):
    context = await _board_context(request, user)
    arguments: dict[str, Any] = {}
    if before is not None:
        arguments["before"] = before
    if forum is not None:
        arguments["forum"] = forum
    return await _invoke("board.list", arguments, context)


@router.get("/board/threads/{thread_id}")
async def board_thread(
    request: Request, thread_id: int, user: SessionUser,
    since_id: int | None = Query(default=None, ge=1),
    limit: int | None = Query(default=None, ge=1, le=200),
):
    context = await _board_context(request, user)
    arguments: dict[str, Any] = {"thread_id": thread_id}
    if since_id is not None:
        arguments["since_id"] = since_id
    if limit is not None:
        arguments["limit"] = limit
    return await _invoke("board.read", arguments, context)


@router.post("/board/threads")
async def board_thread_create(
    request: Request, body: BoardThreadBody, user: SessionUser,
):
    context = await _board_context(request, user)
    arguments: dict[str, Any] = {"topic": body.topic, "body": body.body}
    if body.visibility is not None:
        arguments["visibility"] = body.visibility
    if body.person_key is not None:
        arguments["person_key"] = body.person_key
    if body.forum is not None:
        arguments["forum"] = body.forum
    return await _invoke("board.post", arguments, context, write=True)


@router.put("/board/threads/{thread_id}")
async def board_thread_moderate(
    request: Request, thread_id: int, body: BoardModerateBody, user: Admin,
):
    context = await _board_context(request, user)
    arguments: dict[str, Any] = {"thread_id": thread_id, "reason": "Moderated in the console"}
    for key in ("pinned", "locked", "forum"):
        value = getattr(body, key)
        if value is not None:
            arguments[key] = value
    return await _invoke("board.moderate", arguments, context, write=True)


@router.post("/board/threads/{thread_id}/posts")
async def board_thread_post(
    request: Request, thread_id: int, body: BoardPostBody, user: SessionUser,
):
    context = await _board_context(request, user)
    if body.reply_to is not None:
        return await _invoke("board.reply", {
            "post_id": body.reply_to, "body": body.body,
        }, context, write=True)
    return await _invoke("board.post", {
        "thread_id": thread_id, "body": body.body,
    }, context, write=True)


@router.post("/board/posts/{post_id}/reactions")
async def board_post_reaction(
    request: Request, post_id: int, body: BoardReactionBody, user: SessionUser,
):
    context = await _board_context(request, user)
    return await _invoke("board.react", {
        "post_id": post_id, "emoji": body.emoji,
    }, context, write=True)


@router.post("/board/posts/{post_id}/hide")
async def board_post_hide(
    request: Request, post_id: int, user: Admin,
    body: BoardHideBody | None = Body(default=None),
):
    context = await _board_context(request, user)
    reason = body.reason if body is not None and body.reason else "Hidden in the console"
    return await _invoke("board.hide", {
        "post_id": post_id, "reason": reason,
    }, context, write=True)


class BoardForumBody(BaseModel):
    slug: str | None = None
    category: str | None = None
    title: str | None = None
    description: str | None = None
    position: int | None = None
    bees_may_post: bool | None = None
    locked: bool | None = None


class BoardWatchBody(BaseModel):
    mode: str


_FORUM_FIELDS = ("category", "title", "description", "position", "bees_may_post", "locked")


@router.post("/board/forums")
async def board_forum_create(request: Request, body: BoardForumBody, user: Admin):
    context = await _board_context(request, user)
    arguments: dict[str, Any] = {"slug": body.slug, "reason": "Added in the console"}
    for key in _FORUM_FIELDS:
        value = getattr(body, key)
        if value is not None:
            arguments[key] = value
    return await _invoke("board.forum.create", arguments, context, write=True)


@router.put("/board/forums/{slug}")
async def board_forum_update(request: Request, slug: str, body: BoardForumBody, user: Admin):
    context = await _board_context(request, user)
    arguments: dict[str, Any] = {"forum": slug, "reason": "Changed in the console"}
    for key in _FORUM_FIELDS:
        value = getattr(body, key)
        if value is not None:
            arguments[key] = value
    return await _invoke("board.forum.update", arguments, context, write=True)


@router.delete("/board/forums/{slug}")
async def board_forum_delete(
    request: Request, slug: str, user: Admin,
    move_to: str = Query(default="general", min_length=2, max_length=40),
):
    context = await _board_context(request, user)
    return await _invoke("board.forum.delete", {
        "forum": slug, "move_to": move_to, "reason": "Removed in the console",
    }, context, write=True)


@router.delete("/board/posts/{post_id}")
async def board_post_delete(request: Request, post_id: int, user: Admin):
    context = await _board_context(request, user)
    return await _invoke("board.delete", {
        "post_id": post_id, "reason": "Deleted in the console",
    }, context, write=True)


@router.put("/board/threads/{thread_id}/watch")
async def board_thread_watch(
    request: Request, thread_id: int, body: BoardWatchBody, user: SessionUser,
):
    context = await _board_context(request, user)
    return await _invoke("board.watch", {
        "thread_id": thread_id, "mode": body.mode,
    }, context, write=True)


class BoardEditBody(BaseModel):
    body: str


class BoardMarkReadBody(BaseModel):
    thread_id: int | None = None
    forum: str | None = None


class BoardMessageBody(BaseModel):
    to: list[str] | None = None
    subject: str | None = None
    body: str


@router.get("/board/search")
async def board_search(
    request: Request, user: SessionUser,
    q: str = Query(min_length=2, max_length=200),
    forum: str | None = Query(default=None, min_length=2, max_length=40),
    author: str | None = Query(default=None, min_length=1, max_length=128),
):
    context = await _board_context(request, user)
    arguments: dict[str, Any] = {"query": q}
    if forum is not None:
        arguments["forum"] = forum
    if author is not None:
        arguments["author"] = author
    return await _invoke("board.search", arguments, context)


@router.get("/board/members")
async def board_members(request: Request, user: SessionUser):
    context = await _board_context(request, user)
    return await _invoke("board.members", {}, context)


@router.put("/board/posts/{post_id}")
async def board_post_edit(request: Request, post_id: int, body: BoardEditBody, user: SessionUser):
    context = await _board_context(request, user)
    return await _invoke("board.edit", {"post_id": post_id, "body": body.body}, context, write=True)


@router.post("/board/read")
async def board_mark_read(request: Request, body: BoardMarkReadBody, user: SessionUser):
    context = await _board_context(request, user)
    arguments: dict[str, Any] = {}
    if body.thread_id is not None:
        arguments["thread_id"] = body.thread_id
    if body.forum is not None:
        arguments["forum"] = body.forum
    return await _invoke("board.mark_read", arguments, context, write=True)


@router.get("/board/messages")
async def board_messages(
    request: Request, user: SessionUser,
    before: int | None = Query(default=None, ge=1),
    unread_only: bool = False, overseen: bool = False,
):
    context = await _board_context(request, user)
    arguments: dict[str, Any] = {"unread_only": unread_only, "overseen": overseen}
    if before is not None:
        arguments["before"] = before
    return await _invoke("board.inbox", arguments, context)


@router.get("/board/messages/{conversation_id}")
async def board_conversation(
    request: Request, conversation_id: int, user: SessionUser,
    since_id: int | None = Query(default=None, ge=1),
):
    context = await _board_context(request, user)
    arguments: dict[str, Any] = {"conversation_id": conversation_id, "limit": 200}
    if since_id is not None:
        arguments["since_id"] = since_id
    return await _invoke("board.conversation", arguments, context)


@router.post("/board/messages")
async def board_conversation_start(request: Request, body: BoardMessageBody, user: SessionUser):
    context = await _board_context(request, user)
    return await _invoke("board.message", {
        "to": body.to or None, "subject": body.subject, "body": body.body,
    }, context, write=True)


@router.post("/board/messages/{conversation_id}")
async def board_conversation_answer(
    request: Request, conversation_id: int, body: BoardMessageBody, user: SessionUser,
):
    context = await _board_context(request, user)
    return await _invoke("board.message", {
        "conversation_id": conversation_id, "body": body.body,
    }, context, write=True)


@router.delete("/board/messages/{conversation_id}/membership")
async def board_conversation_leave(request: Request, conversation_id: int, user: SessionUser):
    context = await _board_context(request, user)
    return await _invoke("board.conversation.leave", {
        "conversation_id": conversation_id,
    }, context, write=True)


# ---------------------------------------------------------------------------
# Deep research reports: admin or person console sessions, owner-only visibility.
# ---------------------------------------------------------------------------


class ResearchStartBody(BaseModel):
    question: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000),
    ]
    depth: Literal["quick", "normal", "deep"] = "normal"


@router.get("/research")
async def research_list(
    request: Request, user: SessionUser,
    before: int | None = Query(default=None, ge=1),
    limit: int = Query(default=20, ge=1, le=100),
    person: str | None = Query(default=None, min_length=1, max_length=128),
):
    context = await _research_context(request, user)
    arguments: dict[str, Any] = {"limit": limit}
    if before is not None:
        arguments["before"] = before
    if person is not None:
        arguments["person"] = person
    return await _invoke("research.list", arguments, context)


class ResearchSearchTestBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=240)]
    settings: dict[str, Any] | None = None


def _search_url(request: Request) -> str:
    url = getattr(request.app.state.settings, "web_search_url", None)
    if url is None:
        raise HTTPException(409, "No search service is configured (BIFLOK_WEB_SEARCH_URL).")
    return str(url)


def _search_value(raw: Any) -> research_search.ResearchSearch:
    try:
        return research_search.ResearchSearch.model_validate(raw or {})
    except ValidationError as error:
        problem = error.errors()[0]
        where = ".".join(str(item) for item in problem.get("loc", ()))
        raise HTTPException(422, f"{where}: {problem.get('msg')}" if where else str(problem.get("msg"))) from None


@router.get("/research/search-settings")
async def research_search_settings(request: Request, user: Admin):
    value = await research_search.public(request.app.state.db)
    value["service"] = getattr(request.app.state.settings, "web_search_url", None) is not None
    return value


@router.put("/research/search-settings")
async def research_search_settings_save(
    request: Request, user: Admin, body: dict[str, Any] = Body(...),
):
    value = _search_value(body)
    return await research_search.save(request.app.state.db, user["username"], value)


@router.get("/research/search-engines")
async def research_search_engines(request: Request, user: Admin):
    try:
        return await research_search.available(request.app.state.client, _search_url(request))
    except (httpx.HTTPError, LookupError, ValueError) as error:
        raise HTTPException(502, f"The search service could not list its engines: {error}") from None


@router.post("/research/search-settings/test")
async def research_search_test(request: Request, user: Admin, body: ResearchSearchTestBody):
    """Run one search with the given (unsaved) or saved settings and return the top results."""
    value = (_search_value(body.settings) if body.settings is not None
             else await research_search.get(request.app.state.db))
    tool = web_search_tool.web_search(request.app.state.client, _search_url(request), value.params())
    try:
        output = await tool.handler(tool.arguments(query=body.query, limit=8))
    except (httpx.HTTPError, LookupError, ValueError) as error:
        return {"results": [], "error": str(error) or type(error).__name__}
    return {"results": output.data.get("results", []), "error": None}


@router.get("/research/{report_id}")
async def research_get(
    request: Request, report_id: Annotated[int, Path(ge=1)], user: SessionUser,
):
    context = await _research_context(request, user)
    return await _invoke("research.get", {"report_id": report_id}, context)


@router.post("/research")
async def research_start(
    request: Request, body: ResearchStartBody, user: SessionUser,
):
    context = await _research_context(request, user)
    return await _invoke("research.start", {
        "question": body.question, "depth": body.depth,
    }, context, write=True)


@router.post("/research/{report_id}/cancel")
async def research_cancel(
    request: Request, report_id: Annotated[int, Path(ge=1)], user: SessionUser,
):
    context = await _research_context(request, user)
    return await _invoke("research.cancel", {
        "report_id": report_id,
    }, context, write=True)


@router.delete("/research/{report_id}")
async def research_delete(
    request: Request, report_id: Annotated[int, Path(ge=1)], user: SessionUser,
):
    context = await _research_context(request, user)
    return await _invoke("research.delete", {
        "report_id": report_id,
    }, context, write=True)


# ---------------------------------------------------------------------------
# Pets: admin-created, owner/admin console routes, chat and the full pet shape.
# ---------------------------------------------------------------------------


class PetCreateBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=40)]
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
    species: str = Field(min_length=1, max_length=32)
    avatar: str | None = None
    owner_person: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128),
    ]
    seed: dict[str, Any] = Field(...)
    cadence: dict[str, Any] | None = None
    quiet_hours: dict[str, Any] | None = None
    enabled: bool = False


class PetUpdateBody(BaseModel):
    base_rev: int = Field(ge=1)
    patch: dict[str, Any] = Field(default_factory=dict)
    reason: str | None = Field(default=None, max_length=1000)


class PetChatBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]
    conversation_id: Annotated[str, StringConstraints(max_length=255)] | None = None


class PetFreezeBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    frozen: bool


class PetSelfRevertBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    to_rev: int = Field(ge=1)


class PetSelfResetBody(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PetSelfEditBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    base_rev: int = Field(ge=1)
    patch: dict[str, Any] = Field(default_factory=dict)


def _pet_full_shape(result: dict[str, Any]) -> dict[str, Any]:
    bee = result["bee"]
    profile = result["profile"]
    life = result["life"]
    journal = [
        {
            "kind": item.get("kind"),
            "text": item.get("text"),
            "created_at": item.get("created_at"),
            "run_id": item.get("run_id"),
            "importance": item.get("importance"),
        }
        for item in (life.get("journal") or [])
    ]
    return {
        "id": bee["id"],
        "name": bee["name"],
        "species": profile["species"],
        "avatar": bee.get("avatar"),
        "mood": life.get("mood"),
        "enabled": bool(bee.get("enabled")),
        "rev": int(bee.get("rev") or 1),
        "owner_person": profile["owner_person"],
        "seed": profile["seed"],
        "self": profile["self"],
        "self_rev": int(profile.get("self_rev") or 1),
        "frozen": bool(profile.get("frozen")),
        "cadence": profile["cadence"],
        "quiet_hours": profile.get("quiet_hours"),
        "journal": journal,
        "story": life.get("story") or "",
        "threads": life.get("threads") or [],
        "last_activity": actions._pet_last_activity(life),
    }


@router.get("/pets")
async def pet_list(request: Request, user: SessionUser):
    context = await _pets_context(request, user)
    return await _invoke("pet.list", {}, context)


@router.get("/pets/{pet_id}")
async def pet_get(request: Request, pet_id: str, user: SessionUser):
    context = await _pets_context(request, user)
    result = await _invoke("pet.get", {"id": pet_id}, context)
    if result is None:
        raise HTTPException(404, {"message": "Pet not found", "code": "not_found"})
    return _pet_full_shape(result)


@router.post("/pets")
async def pet_create(request: Request, body: PetCreateBody, user: Admin):
    context = await _pets_context(request, user)
    arguments: dict[str, Any] = {
        "id": body.id,
        "name": body.name,
        "species": body.species,
        "avatar": body.avatar,
        "owner_person": body.owner_person,
        "seed": body.seed,
        "enabled": body.enabled,
    }
    if body.cadence is not None:
        arguments["cadence"] = body.cadence
    if body.quiet_hours is not None:
        arguments["quiet_hours"] = body.quiet_hours
    return await _invoke("pet.create", arguments, context, write=True)


@router.put("/pets/{pet_id}")
async def pet_update(request: Request, pet_id: str, body: PetUpdateBody, user: Admin):
    context = await _pets_context(request, user)
    return await _invoke("pet.update", {
        "id": pet_id,
        "base_rev": body.base_rev,
        "patch": body.patch,
        "reason": body.reason or "Edited pet in the console",
    }, context, write=True)


@router.get("/pets/{pet_id}/self/history")
async def pet_self_history(request: Request, pet_id: str, user: SessionUser):
    context = await _pets_context(request, user)
    return await _invoke("pet.self.history", {"id": pet_id}, context)


@router.get("/pets/{pet_id}/self/diff")
async def pet_self_diff(
    request: Request, pet_id: str, user: SessionUser,
    from_rev: int = Query(..., ge=1),
    to_rev: int = Query(..., ge=1),
):
    context = await _pets_context(request, user)
    return await _invoke("pet.self.diff", {
        "id": pet_id, "from_rev": from_rev, "to_rev": to_rev,
    }, context)


@router.post("/pets/{pet_id}/freeze")
async def pet_freeze(
    request: Request, pet_id: str, body: PetFreezeBody, user: SessionUser,
):
    context = await _pets_context(request, user)
    reason = "Freeze pet evolution in the console" if body.frozen else (
        "Unfreeze pet evolution in the console"
    )
    return await _invoke("pet.freeze", {
        "id": pet_id, "frozen": body.frozen, "reason": reason,
    }, context, write=True)


@router.post("/pets/{pet_id}/self/revert")
async def pet_self_revert(
    request: Request, pet_id: str, body: PetSelfRevertBody, user: SessionUser,
):
    context = await _pets_context(request, user)
    return await _invoke("pet.self.revert", {
        "id": pet_id, "to_rev": body.to_rev,
        "reason": f"Revert pet self to revision {body.to_rev} in the console",
    }, context, write=True)


@router.post("/pets/{pet_id}/self/reset")
async def pet_self_reset(
    request: Request, pet_id: str, user: SessionUser,
    body: PetSelfResetBody | None = Body(default=None),
):
    context = await _pets_context(request, user)
    return await _invoke("pet.self.reset", {
        "id": pet_id, "reason": "Reset pet self to its seed in the console",
    }, context, write=True)


@router.put("/pets/{pet_id}/self")
async def pet_self_edit(
    request: Request, pet_id: str, body: PetSelfEditBody, user: SessionUser,
):
    context = await _pets_context(request, user)
    return await _invoke("pet.self.edit", {
        "id": pet_id, "base_rev": body.base_rev, "patch": body.patch,
        "reason": "Edit pet self in the console",
    }, context, write=True)


@router.post("/pets/{pet_id}/chat")
async def pet_chat(request: Request, pet_id: str, body: PetChatBody, user: SessionUser):
    context = await _pets_context(request, user)
    result = await _invoke("pet.get", {"id": pet_id}, context)
    if result is None:
        raise HTTPException(404, {"message": "Pet not found", "code": "not_found"})
    bee = result["bee"]
    profile = result["profile"]
    pet = {**bee, "species": profile["species"]}
    principal_person = context.person_key or profile.get("owner_person")
    try:
        return await runner.pet_chat_turn(
            request.app.state,
            pet=pet,
            self_doc=profile["self"],
            person_key=principal_person,
            message=body.text,
            conversation_id=body.conversation_id,
        )
    except (ValueError, TimeoutError, llm.ModelError) as error:
        raise HTTPException(503, {
            "message": str(error) or "The pet could not answer right now",
            "code": "unavailable",
        }) from None


# ---------------------------------------------------------------------------
# Teams: admin console CRUD, run viewing, cancellation and chat start.
# ---------------------------------------------------------------------------


class TeamUpdateBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    base_rev: int = Field(ge=1)
    patch: dict[str, Any] = Field(default_factory=dict)
    reason: str | None = Field(default=None, max_length=1000)


class TeamStartBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000),
    ]


@router.get("/teams")
async def team_list(request: Request, user: Admin):
    context = await _teams_context(request, user)
    return await _invoke("team.list", {}, context)


@router.get("/teams/{team_id}/history")
async def team_history(request: Request, team_id: str, user: Admin):
    context = await _teams_context(request, user)
    engine = request.app.state.db
    if engine is None:
        raise HTTPException(404, {"message": "Team not found", "code": "not_found"})
    row = await hive_teams.get_team(engine, team_id)
    if row is None:
        raise HTTPException(404, {
            "message": f"Team {team_id!r} not found", "code": "not_found",
        })
    rows = await hive_teams.team_history(engine, team_id)
    await actions._author_names(engine, rows)
    return {"revisions": rows}


@router.get("/teams/{team_id}")
async def team_get(request: Request, team_id: str, user: Admin):
    context = await _teams_context(request, user)
    result = await _invoke("team.get", {"id": team_id}, context)
    if result is None:
        raise HTTPException(404, {
            "message": f"Team {team_id!r} not found", "code": "not_found",
        })
    return result


@router.post("/teams")
async def team_create(
    request: Request, user: Admin, body: dict[str, Any] = Body(...),
):
    context = await _teams_context(request, user)
    return await _invoke("team.create", dict(body), context, write=True)


@router.put("/teams/{team_id}")
async def team_update(
    request: Request, team_id: str, body: TeamUpdateBody, user: Admin,
):
    context = await _teams_context(request, user)
    return await _invoke("team.update", {
        "id": team_id,
        "base_rev": body.base_rev,
        "patch": body.patch,
        "reason": body.reason or "Edited team in the console",
    }, context, write=True)


@router.delete("/teams/{team_id}")
async def team_delete(request: Request, team_id: str, user: Admin):
    context = await _teams_context(request, user)
    return await _invoke("team.delete", {
        "id": team_id,
        "reason": "Deleted team in the console",
    }, context, write=True)


@router.post("/teams/{team_id}/start")
async def team_start(
    request: Request, team_id: str, body: TeamStartBody, user: Admin,
):
    context = await _teams_context(request, user)
    context.extra["state"] = request.app.state
    return await _invoke("team.start", {
        "team_id": team_id,
        "question": body.question,
    }, context, write=True)


@router.get("/team-runs")
async def team_run_list(
    request: Request, user: Admin, limit: int = Query(default=10, ge=1, le=50),
):
    await _teams_context(request, user)
    engine = request.app.state.db
    if engine is None:
        return {"runs": []}
    return {"runs": await hive_teams.list_team_runs(engine, limit=limit)}


@router.get("/team-runs/{run_id}")
async def team_run_get(
    request: Request, run_id: Annotated[int, Path(ge=1)], user: Admin,
):
    context = await _teams_context(request, user)
    return await _invoke("team.run.get", {"id": run_id}, context)


@router.post("/team-runs/{run_id}/cancel")
async def team_run_cancel(
    request: Request, run_id: Annotated[int, Path(ge=1)], user: Admin,
):
    context = await _teams_context(request, user)
    return await _invoke("team.cancel", {
        "id": run_id,
        "reason": "Cancelled team run in the console",
    }, context, write=True)
