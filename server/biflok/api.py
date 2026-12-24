"""Biflok API and admin console assembly."""

import asyncio
import logging
import os
import secrets
from contextlib import asynccontextmanager, suppress
from hmac import compare_digest
from pathlib import Path
from time import perf_counter
from typing import Annotated

import httpx
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import create_async_engine

from . import (
    admin, agent_api, auth, background, bee_matrix, bridge, db, locations, matrix_bot, me_api, memory_embedding, model_settings,
    colony_api, house_snapshot, mcp_server, now_playing, people_api, prompt_cache, soundboard_api,
    speech_api, voice_id_api,
    usage, workbench,
)
from . import faults, interactive, llm, overview
from .assistants import available_assistants
from .config import Settings
from .env_aliases import resolve_setting
from .health import api as health_api
from .health import webhooks as health_webhooks
from .hive import api as hive_api
from .hive import triggers as hive_triggers
from .hive.bees import seed_bees
from .hive.seeds import seed_agents
from .house import api as house_api
from .house import events as house_events
from .week import api as week_api
from .mailsend import api as mailsend_api
from . import calendar_api, calendar_bee, calendar_sources
from .mailtriage import api as mailtriage_api
from .conversation import Reply, Turn, run_turn, stream_turn, wants_stream
from .desktop import api as desktop_api
from .desktop import notices as desktop_notices
from .desktop import loop as desktop_loop
from .desktop import observe as desktop_observe
from .routing.catalog import Catalog
from .routing.classifier import build_classifier
from .routing.engine import Router
from .routing.live import LiveRouting, RecentTurns
from .continuity import Continuity
from .settings_store import SecretBox, SecretStorageUnavailable
from .tools.policy import Approvals
from .tools.sources import load_tools

bearer = HTTPBearer(auto_error=False)
logger = logging.getLogger("uvicorn.error")


async def authenticate(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> None:
    expected = request.app.state.settings.api_key.get_secret_value().encode()
    if credentials is None or not compare_digest(credentials.credentials.encode(), expected):
        raise HTTPException(401, "Invalid API key", headers={"WWW-Authenticate": "Bearer"})


async def prune_periodically(engine, retention_days: int):
    while True:
        await asyncio.sleep(3600)
        try:
            await db.prune_traces(engine, retention_days)
        except SQLAlchemyError:
            logger.warning("Biflok could not prune old traces")


def create_app(settings: Settings | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        # Resolved once, first: a spelling conflict or a half-moved group stops startup
        # before a database engine or backend exists. Injected settings bypass environment loading.
        app.state.settings = (settings.model_copy(deep=True) if settings is not None
                              else Settings.from_env(warn=True))
        secret_key = app.state.settings.secret_key
        app.state.secret_box = SecretBox(secret_key.get_secret_value() if secret_key is not None else None)
        engine = create_async_engine(db.database_url(), pool_pre_ping=True, hide_parameters=True)
        app.state.db = engine
        await seed_bees(engine)
        await seed_agents(engine)
        app.state.bridge = bridge.BridgeCache()
        try:
            app.state.deployment_settings = app.state.settings
            saved = await model_settings.read(engine)
            app.state.model_settings_lock = asyncio.Lock()
            try:
                configured = model_settings.resolve(app.state.deployment_settings, saved, app.state.secret_box)
            except SecretStorageUnavailable:
                logger.warning("Saved model keys could not be decrypted. Using the deployment's model settings.")
                app.state.model_settings_warning = "Saved model keys could not be read. Biflok is using the deployment settings."
                configured = app.state.deployment_settings
                saved = model_settings.ModelSettings()
            model_settings.activate(app.state, configured, saved)
            await auth.bootstrap_admin(engine)
            app.state.dummy_password_hash = await asyncio.to_thread(auth.passwords.hash, secrets.token_urlsafe(32))
            app.state.password_slots = asyncio.Semaphore(2)
            app.state.approvals = Approvals(secrets.token_bytes(32))
            app.state.tool_confirmations = {}
            await db.prune_traces(engine, app.state.settings.trace_retention_days)
            cleanup = asyncio.create_task(prune_periodically(engine, app.state.settings.trace_retention_days))
            usage_flush = asyncio.create_task(usage.flush_periodically(engine))
            # Live turns here make the worker's bees give way (biflok.interactive).
            interactive_signal = interactive.start_publisher(engine)
            app.state.matrix_stop = asyncio.Event()
            matrix = asyncio.create_task(matrix_bot.MatrixLoop(app).run(app.state.matrix_stop))
            app.state.bee_matrix = bee_matrix.BeeMatrix(app)
            bees = asyncio.create_task(app.state.bee_matrix.run(app.state.matrix_stop))
            notices = asyncio.create_task(desktop_notices.run(app, app.state.matrix_stop))
            fallback_watch = fault_watch = None
            try:
                async with httpx.AsyncClient(timeout=None, trust_env=False) as client:
                    app.state.client = client
                    fallback_watch = asyncio.create_task(llm.watch_fallback(client, lambda: app.state.settings))
                    fault_watch = faults.start(app.state, worker=False)
                    seed_path = resolve_setting(os.environ, "ROUTING_SEED")
                    catalog = Catalog(Path(seed_path) if seed_path else None)
                    classifier = None
                    routing_llm = resolve_setting(os.environ, "ROUTING_LLM", "") or ""
                    if routing_llm.lower() == "true":
                        classifier = build_classifier(client, lambda: app.state.settings.routing_backend(),
                                                      fallback=lambda: app.state.settings.fallback)
                    embed_cache = resolve_setting(os.environ, "ROUTING_EMBED_CACHE")
                    semantic = None
                    if embed_cache:
                        from .routing.semantic import NearestNeighbors
                        semantic = await asyncio.to_thread(NearestNeighbors, Path(embed_cache))
                    app.state.memory_encoder = semantic.model if semantic is not None else None
                    if memory_cache := resolve_setting(os.environ, "MEMORY_EMBED_CACHE"):
                        app.state.memory_encoder = await memory_embedding.load_or_none(memory_cache)
                    app.state.router = Router(catalog, semantic, classifier)
                    if app.state.settings.conversation_routing:
                        app.state.live_routing = LiveRouting(
                            engine, app.state.router,
                            lambda config: build_classifier(client, lambda: app.state.settings.routing_backend(), config,
                                                            fallback=lambda: app.state.settings.fallback),
                        )
                    app.state.tool_source_lock = asyncio.Lock()
                    app.state.configured_tools, app.state.tool_errors = await load_tools(
                        engine, app.state.client, app.state.settings.mcp_servers,
                    )
                    now_playing.start(app.state)
                    house_snapshot.start(app.state)
                    app.state.prompt_warmer = prompt_cache.Warmer()
                    app.state.chat_warmer = prompt_cache.Warmer(
                        variants=3, read_seconds=60, backs_off=True, local_only=True)
                    warming = asyncio.gather(*(warmer.run(app.state) for warmer in (
                        app.state.prompt_warmer, app.state.chat_warmer)))
                    try:
                        yield
                    finally:
                        warming.cancel()
                        await background.cancel_all(app.state)
            finally:
                app.state.matrix_stop.set()
                matrix.cancel()
                bees.cancel()
                notices.cancel()
                cleanup.cancel()
                usage_flush.cancel()
                for watching in (fallback_watch, fault_watch):
                    if watching is not None:
                        watching.cancel()
                interactive_signal.cancel()
                for task in (matrix, bees, notices, cleanup, usage_flush, interactive_signal):
                    with suppress(asyncio.CancelledError):
                        await task
        finally:
            hub = getattr(app.state, "hive_events", None)
            if hub is not None:
                await hub.aclose()
            await engine.dispose()

    app = FastAPI(title="Biflok", lifespan=lifespan)
    app.state.recent_turns = RecentTurns()
    app.state.continuity = Continuity()
    app.include_router(admin.router)
    app.include_router(bee_matrix.router)
    app.include_router(hive_api.router)
    app.include_router(hive_triggers.router)
    app.include_router(agent_api.router)
    app.include_router(people_api.router)
    app.include_router(voice_id_api.router)
    app.include_router(speech_api.router)
    app.include_router(soundboard_api.router)
    app.include_router(me_api.router)
    app.include_router(colony_api.router)
    app.include_router(workbench.router)
    app.include_router(bridge.router)
    app.include_router(house_events.router)
    app.include_router(house_api.router)
    app.include_router(week_api.router)
    app.include_router(desktop_api.router)
    app.include_router(mailtriage_api.router)
    app.include_router(mailsend_api.router)
    app.include_router(calendar_api.router)
    app.include_router(calendar_bee.router)
    app.include_router(calendar_sources.router)
    app.include_router(health_api.router)
    app.include_router(health_webhooks.router)
    app.include_router(health_webhooks.admin_router)
    # The turn loop and the observer own the socket's own handlers, not a route: they
    # are bound to this application's state so an open session picks them up.
    desktop_loop.install(app.state)
    desktop_observe.install(app.state)
    app.include_router(mcp_server.router)

    @app.middleware("http")
    async def headers(request: Request, call_next):
        started = perf_counter()

        def count(status: int) -> None:
            # Counted by route template, so /monitor/turns/41 and /42 are one endpoint.
            if not request.url.path.startswith(("/assets/", "/healthz")):
                route = request.scope.get("route")
                template = getattr(route, "path", None) or ("(static)" if request.method == "GET" else "(unmatched)")
                usage.count_request(request.method, template, status, (perf_counter() - started) * 1000)

        try:
            response = await call_next(request)
        except Exception:
            count(500)
            raise
        count(response.status_code)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' https://tile.openstreetmap.org; "
            # Trailers play in YouTube's no-cookie player, and only after a click.
            "frame-src https://www.youtube-nocookie.com; "
            "frame-ancestors 'none'; form-action 'self'"
        )
        if request.url.path.startswith(("/admin/api", "/agent/api", "/v1/")):
            # A picture proxied for a bee page names its own lifetime; everything else is never kept.
            response.headers.setdefault("Cache-Control", "no-store")
        return response

    @app.exception_handler(RequestValidationError)
    async def invalid_input(request: Request, error: RequestValidationError):
        return JSONResponse({"detail": "Check the required fields and their lengths."}, status_code=422)

    @app.get("/healthz")
    async def health(request: Request) -> dict[str, str]:
        try:
            async with asyncio.timeout(2), request.app.state.db.connect() as connection:
                await connection.execute(text("SELECT 1"))
        except (SQLAlchemyError, TimeoutError, OSError):
            raise HTTPException(503, "Database unavailable") from None
        return {"status": "ok"}

    @app.get("/readyz")
    async def ready(request: Request) -> JSONResponse:
        """Which parts work, by name and state only: anyone who reaches the server may ask."""
        states = {row["id"]: row["state"] for row in await overview.services(request)}
        models = {states.get("model.primary"), states.get("model.fallback")}
        ok = states.get("core.database") != "down" and bool(models & {"up", "degraded"})
        troubled = any(state in {"down", "degraded"} for state in states.values())
        return JSONResponse({"status": "down" if not ok else "degraded" if troubled else "ok", "checks": states},
                            status_code=200 if ok else 503)

    @app.get("/v1/info", dependencies=[Depends(authenticate)])
    async def info(request: Request):
        engine = request.app.state.db
        settings = request.app.state.settings
        config = await db.active_config(engine)
        return {"version": 1, "streaming": True, "tools": settings.tools_enabled,
                "conversation_routing": settings.conversation_routing,
                "web_search": bool(settings.web_search_url),
                "fast_path_mode": settings.fast_path_mode,
                "model_max_streams": {role: backend.max_streams for role, backend in (
                    ("primary", settings.primary), ("fallback", settings.fallback),
                ) if backend is not None},
                "assistants": await available_assistants(engine, config["assistant_name"]),
                "display_name": "Biflok"}

    @app.get("/v1/locations", dependencies=[Depends(authenticate)])
    async def shared_locations(request: Request):
        return await locations.for_home_assistant(request.app.state.db)

    @app.get("/v1/bridge/status", dependencies=[Depends(authenticate)])
    async def bridge_status(request: Request):
        return {"bridges": request.app.state.bridge.sizes()}

    @app.get("/v1/bridge/events", dependencies=[Depends(authenticate)])
    async def bridge_events(request: Request):
        """Whether the integration should open the socket of the same name."""
        try:
            return {"wanted": await house_events.offered(request.app.state.db)}
        except house_events.UNREACHABLE:
            raise HTTPException(503, "The database is unavailable") from None

    @app.post("/v1/converse", dependencies=[Depends(authenticate)], response_model=Reply)
    async def converse(turn: Turn, request: Request) -> Reply | StreamingResponse:
        if wants_stream(request):
            return StreamingResponse(
                await stream_turn(turn, request, allow_home_control=True), media_type="text/event-stream",
                headers={"X-Accel-Buffering": "no"},
            )
        reply, _ = await run_turn(turn, request, "api", allow_home_control=True)
        return reply

    web_root = resolve_setting(os.environ, "WEB_ROOT", "/app/web")
    web = Path(web_root if web_root is not None else "/app/web")
    if web.joinpath("index.html").is_file():
        app.mount("/assets", StaticFiles(directory=web / "assets"), name="web-assets")
        if web.joinpath("avatars").is_dir():
            # Agent portraits (/avatars/bees/<id>.webp); without this mount every portrait 404s
            # outside the Vite dev server, which serves web/public itself.
            app.mount("/avatars", StaticFiles(directory=web / "avatars"), name="web-avatars")

        @app.get("/", include_in_schema=False)
        async def home():
            return FileResponse(web / "index.html", headers={"Cache-Control": "no-cache"})

        # The icons, the web app manifest and the service worker live at the root, where
        # browsers look for them; only these names are served, never an arbitrary path.
        root_files = {
            "favicon.ico": "image/x-icon", "favicon-16.png": "image/png", "favicon-32.png": "image/png",
            "favicon-48.png": "image/png",
            "apple-touch-icon.png": "image/png", "icon-192.png": "image/png", "icon-512.png": "image/png",
            "icon-maskable-192.png": "image/png", "icon-maskable-512.png": "image/png",
            "manifest.webmanifest": "application/manifest+json", "mail-app.webmanifest": "application/manifest+json",
            "sw.js": "text/javascript",
        }
        for name, media_type in root_files.items():
            if not web.joinpath(name).is_file():
                continue

            def serve(path: Path = web / name, kind: str = media_type, fresh: bool = name in {"sw.js", "manifest.webmanifest", "mail-app.webmanifest"}):
                cache = "no-cache" if fresh else "public, max-age=86400"
                return FileResponse(path, media_type=kind, headers={"Cache-Control": cache})

            app.add_api_route(f"/{name}", serve, methods=["GET", "HEAD"], include_in_schema=False)

        # The Mail window: the same console page under /mail-app/ with its own manifest, so the
        # browser can install it as a separate "Biflok Mail" app. Only these two paths.
        @app.get("/mail-app", include_in_schema=False)
        async def mail_app_redirect():
            return RedirectResponse("/mail-app/", status_code=308)

        @app.get("/mail-app/", include_in_schema=False)
        async def mail_app():
            return HTMLResponse(mail_app_page(web.joinpath("index.html").read_text(encoding="utf-8")),
                                headers={"Cache-Control": "no-cache"})

    return app


def mail_app_page(index: str) -> str:
    """The console's index page as the Mail window: its manifest and titles, nothing else."""
    return (index
            .replace('href="/manifest.webmanifest"', 'href="/mail-app.webmanifest"', 1)
            .replace("<title>Biflok</title>", "<title>Biflok Mail</title>", 1)
            .replace('name="apple-mobile-web-app-title" content="Biflok"',
                     'name="apple-mobile-web-app-title" content="Biflok Mail"', 1))
