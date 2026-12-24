#!/usr/bin/env python3
"""Capture every console page in `web/src/lib/router.tsx` at desktop and phone, dark and light.

This is the second runner of the SW-B30 harness, not a second stack: it imports
`capture_console_screenshots` and drives the same throwaway PostgreSQL container, the same
Alembic chain, the same synthetic fixtures, the same `uvicorn` process serving `web/dist` and
the same headless Chrome over the DevTools protocol. Only its page table, its extra fixtures
and its output directory are its own.

```bash
cd server && uv run --offline python ../tools/capture_all_pages.py
```

Every route of the router table is captured once — the parameterised ones
(`/planner/research/:id`, `/monitor/turns/:turn`, `/people/:key/:tab`, `/invite/:token`) at a
value the fixtures produced, with the person route captured at each of its nine tabs. Images
go to `docs/screenshots/pages/` as `<slug>.png` (desktop dark), `<slug>-light.png` (desktop
light), `<slug>-mobile.png` and `<slug>-mobile-light.png`; the ten curated images in
`docs/screenshots/` itself are never written and `docs/console.md` stays SW-E06's.

A page counts only when it rendered from the fixtures: the heading and the data-derived text it
is captured for have to be on screen, no card may still say it is loading, no error banner may
be up and no uncaught exception may have blanked the root. A page that never gets there is
skipped and named with the fixture it is missing rather than saved as if it were finished.
`--probe` prints each page's text instead of writing images, which is how the anchors below
were chosen.

The phone shots show the top of the page. Voice ID is captured with Home Assistant
unconnected, using the console's setup guidance. The runner does not enroll a voice.

The stack is disposable and the run proves it: the container is this run's own name on a
spare loopback address, the API is this run's own port, and both are removed afterwards. The
API's model endpoint points at `http://127.0.0.1:9/v1`, so no provider, Home Assistant or
device is called.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import os
import secrets
import shutil
import struct
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import capture_console_screenshots as runner  # noqa: E402  (the SW-B30 harness)

PAGES_DIR = runner.SHOTS / "pages"
THEMES = ("dark", "light")
SIZES = (("desktop", runner.DESKTOP), ("mobile", runner.MOBILE))
BUDGET = 25 * 1024 * 1024
# A card that still says this has no data to photograph.
LOADING = """(() => [...document.querySelectorAll('[role="status"], .status-message, .helper')]
    .filter(node => node.getBoundingClientRect().height > 0)
    .map(node => node.textContent.trim())
    .filter(text => /^(Loading|Connecting|Reading)/.test(text)))()"""
# The console's own error surfaces: the shell banner and a card's error line.
ERRORS = """(() => [...document.querySelectorAll('.banner.error, .status-message.error')]
    .filter(node => node.getBoundingClientRect().height > 0)
    .map(node => node.textContent.trim()))()"""
# A page that threw while rendering leaves an empty root, so its exceptions are read back too.
CATCH = """window.__pageErrors = [];
    addEventListener('error', event => window.__pageErrors.push(String(event.message)));
    addEventListener('unhandledrejection', event => window.__pageErrors.push(
        String((event.reason && event.reason.message) || event.reason)));"""


@dataclass(frozen=True)
class Page:
    """One routed page: where it lives, what proves it drew from the fixtures, how to reach it."""

    slug: str
    route: str
    # On top of the heading, which every shot also has to show.
    shows: tuple[str, ...] = ()
    # ("fill", label, text), ("click", button, row), ("scrollto", heading, offset)
    actions: tuple[tuple[str, ...], ...] = ()


PAGES = (
    # Me
    Page("home", "/home", ("Your day", "2 watches running", "2 suggestions waiting for you")),
    Page("chat", "/chat", ("Answers as Biflok",)),
    Page("today", "/today", ("2 suggestions to review.", "Agenda")),
    Page("planner-reminders", "/planner/reminders",
         ("Your reminders", "Take the recycling out", "Move the soup to the freezer")),
    Page("planner-watches", "/planner/watches",
         ("Your watches", "Which recycling bin goes out this week")),
    Page("planner-packages", "/planner/packages", ("Your packages", "RR123456789DK")),
    Page("planner-research", "/planner/research", ("Saved research", "Which recycling bins")),
    Page("planner-research-result", "/planner/research/{result}",
         ("Sources", "Search result", "Complete")),
    Page("me-assistant", "/me/assistant", ("Biflok answers you now.", "Voice & style")),
    Page("me-knowledge", "/me/knowledge",
         ("Suggestions", "Takes the bins out when the app reminds them")),
    Page("me-activity", "/me/activity",
         ("Recent turns, newest first, and how each one went.", "Ha assist")),
    Page("me-notifications", "/me/notifications",
         ("Notification channels", "In order, as they would be tried now:")),
    Page("me-accounts", "/me/accounts", ("Connected accounts", "Secret stored")),
    Page("colony", "/colony", ("Operational capacity", "Your running assignments")),
    Page("missions", "/missions", ("Research synthetic colony fixture",)),
    # Media
    Page("media-animal-sounds", "/media/animal-sounds",
         ("Animal sounds", "Bearded seal", "Custom clip"), (("fill", "Search sounds", "bear"),)),
    # Household
    Page("people", "/people", ("Everyone", "Ana Example", "Bo Example")),
    Page("people-voices", "/people/voices", ("Heard from", "Guest in the hall")),
    Page("people-voice-id", "/people/voice-id",
         ("Voice ID is not connected yet", "Open the Voice ID settings")),
    Page("person-profile", "/people/ana/profile", ("Who this person is to Biflok", "Ana")),
    Page("person-identities", "/people/ana/identities",
         ("Console user", "Home Assistant user")),
    Page("person-notifications", "/people/ana/notifications",
         ("Notification channels", "In order, as they would be tried now:")),
    Page("person-permissions", "/people/ana/permissions", ("Permissions", "Reminders and timers")),
    Page("person-preferences", "/people/ana/preferences", ("Voice & style", "Assistant name")),
    Page("person-memories", "/people/ana/memories",
         ("Works from the study on Tuesdays and Thursdays", "Waiting for you")),
    Page("person-instructions", "/people/ana/instructions",
         ("Your instructions", "Keep answers short and warm")),
    Page("person-planner", "/people/ana/planner", ("Call the plumber back",),
         (("scrollto", "Reminders"),)),
    Page("person-activity", "/people/ana/activity", ("Ha assist", "Console")),
    Page("assistants", "/assistants", ("Profiles", "Mycroft", "Bob"),
         (("scrollto", "Profiles"),)),
    Page("assistants-shared", "/assistants/shared", ("Shared instructions", "System instructions"),
         (("scrollto", "Shared instructions"),)),
    Page("assistants-routing", "/assistants/routing", ("Preview a route", "Draft"),
         (("scrollto", "Preview a route"),)),
    Page("memory", "/memory", ("Suggestions", "Takes the bins out when the app reminds them")),
    Page("memory-household", "/memory/household", ("Air the bedrooms every morning in winter",)),
    Page("memory-audit", "/memory/audit",
         ("Stored memories", "Air the bedrooms every morning in winter")),
    # System
    Page("lab", "/lab",
         ("Conversation lab", "Say something the way you would to a speaker.", "Waterfall")),
    Page("monitor-turns", "/monitor/turns", ("Good morning", "4 shown"), (("scrollto", "Turns"),)),
    Page("monitor-turn", "/monitor/turns/{turn}",
         ("Waterfall", "Which animal sounds can you play?", "Primary model"),
         (("scrollto", "Waterfall"),)),
    Page("monitor-queue", "/monitor/queue", ("Call the plumber back",),
         (("scrollto", "Delivery queue"),)),
    Page("monitor-performance", "/monitor/performance", ("Error rate", "p95 latency")),
    Page("monitor-bridges", "/monitor/bridges", ("Connections", "No bridge is connected")),
    Page("monitor-evaluation", "/monitor/evaluation", ("Run fixtures", "Run evaluation")),
    Page("monitor-status", "/monitor/status", ("Running now", "Database schema")),
    Page("settings", "/settings", ("Models & runtime", "Request timeout (seconds)")),
    Page("settings-models", "/settings/models",
         ("Models & runtime", "Request timeout (seconds)")),
    Page("settings-conversation", "/settings/conversation", ("History", "Previous turns")),
    Page("settings-tools", "/settings/tools", ("Tool sources", "Weather")),
    Page("settings-memory", "/settings/memory", ("Curation", "Memory v2")),
    Page("settings-voice", "/settings/voice", ("Noise gate", "Lowest routing confidence")),
    Page("settings-speech", "/settings/speech", ("Speech", "Speech-to-text address")),
    Page("settings-home-assistant", "/settings/home-assistant", ("Connection", "Address")),
    Page("settings-voice-id", "/settings/voice-id", ("Connection", "Speaker ID")),
    Page("settings-device-control", "/settings/device-control",
         ("Device control", "Which entities")),
    Page("settings-music", "/settings/music",
         ("Music Assistant", "No rooms are mapped yet.")),
    Page("settings-household-alerts", "/settings/household-alerts",
         ("Speakers & household alerts", "Ask for confirmation on the original speaker")),
    Page("settings-matrix", "/settings/matrix", ("Matrix bot", "Homeserver address")),
    Page("settings-sign-ins", "/settings/sign-ins",
         ("Everyone who may open this console", "bo-example"),
         (("scrollto", "Everyone who may open this console"),)),
    Page("settings-tokens", "/settings/tokens", ("Existing tokens", "Home Assistant integration"),
         (("scrollto", "Existing tokens"),)),
    Page("settings-history", "/settings/history", ("#3", "Standing task limits"),
         (("scrollto", "Change history"),)),
    Page("invite", "/invite/{invite}",
         ("Accept your invite", "Choose a password with at least 16 characters.")),
)


def filenames(page: Page) -> dict[str, str]:
    """The four files one page is captured to."""
    return {"desktop-dark": f"{page.slug}.png",
            "desktop-light": f"{page.slug}-light.png",
            "mobile-dark": f"{page.slug}-mobile.png",
            "mobile-light": f"{page.slug}-mobile-light.png"}


def url_for(page: Page, base: str, ids: dict[str, object]) -> str:
    """The hash route with the fixture values the parameterised routes need."""
    values = {"result": ids["research"], "turn": ids["turn"], "invite": ids["invite"]}
    return f"{base}/#{page.route.format(**values)}"


def view_of(page: Page, heading: str) -> runner.View:
    """The page as a runner view: its heading first, then the data it has to show."""
    return runner.View(page.slug, page.route, (heading, *page.shows), page.actions)


async def settle(page: runner.Page, timeout: float = 20.0) -> None:
    """Wait until nothing on the page still says it is loading; fail on an error banner."""
    deadline = time.monotonic() + timeout
    loading: tuple[str, ...] = ()
    while time.monotonic() < deadline:
        loading = tuple(await page.evaluate(LOADING) or ())
        if not loading:
            errors = await page.evaluate(ERRORS) or ()
            if errors:
                raise runner.CaptureSkipped("shows an error: " + " / ".join(errors)[:200])
            return
        await asyncio.sleep(0.25)
    raise runner.CaptureSkipped("never finished loading: " + (loading[0] if loading else "")[:160])


async def page_errors(page: runner.Page) -> tuple[str, ...]:
    """A crash the console did not catch, which is why a page can come back blank."""
    return tuple(await page.evaluate("window.__pageErrors ?? []") or ())


async def heading(page: runner.Page, timeout: float = 25.0) -> str:
    """The page's own <h1>, once it has drawn one."""
    deadline = time.monotonic() + timeout
    text = ""
    while time.monotonic() < deadline:
        text = await page.evaluate("document.querySelector('h1')?.textContent.trim() ?? ''") or ""
        if text:
            return text
        await asyncio.sleep(0.25)
    raise runner.CaptureSkipped("the page drew no heading")


async def capture_page(chrome_page: runner.Page, item: Page, base: str, ids: dict[str, object],
                       *, probe: bool) -> tuple[list[str], list[str]]:
    """One page, four shots; every shot verified before it is written."""
    written: list[str] = []
    skipped: list[str] = []
    url = url_for(item, base, ids)
    # The heading is read from the page itself, so a renamed title shows up as a skip.
    await runner.prepare(chrome_page, url, "dark", runner.DESKTOP)
    try:
        title = await heading(chrome_page)
    except runner.CaptureSkipped:
        if probe:
            # A page with no heading is a page that did not render: show what it left behind.
            print(f"\n===== {item.slug} {item.route} -> {url}\n--- no heading on the page")
            print(f"--- threw: {await page_errors(chrome_page)}")
            print((await chrome_page.evaluate("document.body.innerHTML"))[:2000])
            return written, skipped
        raise
    if probe:
        await settle(chrome_page)
        print(f"\n===== {item.slug} {item.route} -> {url}\n--- heading: {title!r}")
        if errors := await page_errors(chrome_page):
            print(f"--- threw: {errors}")
        print((await chrome_page.text())[:2600])
        return written, skipped
    for size, viewport in SIZES:
        for theme in THEMES:
            filename = filenames(item)[f"{size}-{theme}"]
            try:
                await runner.prepare(chrome_page, url, theme, viewport)
                # A phone shows the top of the page: scrolling there would push the heading off
                # screen, which is the one thing the phone shot is checked for.
                if viewport == runner.DESKTOP:
                    for code in runner.scripts(view_of(item, title)):
                        await chrome_page.evaluate(code)
                await runner.wait_for(chrome_page, view_of(item, title),
                                      fully=viewport == runner.DESKTOP)
                await settle(chrome_page)
                if errors := await page_errors(chrome_page):
                    raise runner.CaptureSkipped("the page threw: " + " / ".join(errors)[:200])
                await asyncio.sleep(0.35)
                (PAGES_DIR / filename).write_bytes(await chrome_page.shot())
            except runner.CaptureSkipped as problem:
                skipped.append(f"{filename}: {problem}")
                print(f"  skipped {filename}: {problem}", flush=True)
                continue
            written.append(filename)
            print(f"  {filename}", flush=True)
    return written, skipped


def drive(base: str, cookie: str, ids: dict[str, object], *, probe: bool) -> tuple[list[str], list[str]]:
    """Every page in one Chrome, signed in once."""

    async def run() -> tuple[list[str], list[str]]:
        chrome = runner.Chrome()
        written: list[str] = []
        skipped: list[str] = []
        try:
            page = await chrome.page()
            await page.call("Page.addScriptToEvaluateOnNewDocument", source=CATCH)
            await page.call("Network.setCookie", name="biflok_session", value=cookie,
                            domain="127.0.0.1", path="/admin/api", httpOnly=True, sameSite="Strict")
            for item in PAGES:
                try:
                    page_written, page_skipped = await capture_page(page, item, base, ids, probe=probe)
                except runner.CaptureSkipped as problem:
                    # Even the first load failed, so the page has nothing to show at all.
                    page_written, page_skipped = [], [f"{item.slug}: {problem}"]
                    print(f"  skipped {item.slug}: {problem}", flush=True)
                written.extend(page_written)
                skipped.extend(page_skipped)
        finally:
            chrome.close()
        return written, skipped

    return asyncio.run(run())


def optimise(paths: list[Path]) -> None:
    """`optipng -o2` on everything this run wrote, as the harness does."""
    if shutil.which("optipng") is None:
        print("optipng is not installed, so the PNGs were left as Chrome wrote them", flush=True)
        return
    for path in paths:
        subprocess.run(["optipng", "-o2", "-quiet", str(path)], check=False)


def dimensions(path: Path) -> tuple[int, int]:
    """Width and height straight out of the PNG header, so no imaging library is needed."""
    header = path.read_bytes()[:24]
    if header[:8] != b"\x89PNG\r\n\x1a\n":
        raise SystemExit(f"{path} is not a PNG")
    return struct.unpack(">II", header[16:24])


def verify(filenames: list[str]) -> list[str]:
    """Every written image has to be the size of the viewport it claims to show."""
    problems: list[str] = []
    for filename in sorted(filenames):
        mobile = "-mobile" in filename
        expected = runner.MOBILE if mobile else runner.DESKTOP
        found = dimensions(PAGES_DIR / filename)
        if found != expected:
            problems.append(f"{filename}: {found[0]}x{found[1]}, expected {expected[0]}x{expected[1]}")
    return problems


def seed(api: runner.ConsoleAPI, dsn: str, username: str) -> dict[str, object]:
    """The B30 fixtures plus what the remaining pages need, all invented."""
    runner.seed_person(api, "ana", "Ana Example", username)
    runner.seed_person(api, "bo", "Bo Example")
    runner.seed_settings(api)
    runner.seed_channels(api)
    runner.seed_reminders(api)
    runner.seed_accounts(api)
    seed_identities(api, username)
    ids: dict[str, object] = dict(asyncio.run(runner.seed_database(dsn)))
    ids["invite"] = seed_console(api)
    seed_schema(dsn)
    return ids


def seed_identities(api: runner.ConsoleAPI, username: str) -> None:
    """The Home Assistant identities the People list names, next to the console sign-in."""
    for key, identities in (
        ("ana", ({"kind": "console_user", "value": username},
                 {"kind": "ha_user", "value": "0123456789abcdef0123456789abcdef"},
                 {"kind": "speaker_id", "value": "spk_example_ana"})),
        ("bo", ({"kind": "ha_user", "value": "fedcba9876543210fedcba9876543210"},)),
    ):
        current = api.call(f"/people/{key}/identities")
        api.call(f"/people/{key}/identities",
                 {"updated_at": current["updated_at"], "identities": list(identities)}, "PUT")


def seed_console(api: runner.ConsoleAPI) -> str:
    """The fixtures the console's own forms create: watches, a token and an open invite."""
    api.call("/me/watches", {"instruction": "Which recycling bin goes out this week",
                             "every": "every Tuesday evening"})
    api.call("/me/watches", {"instruction": "When does the heat pump grant open again",
                             "every": "every 6 hours", "condition": "change"})
    api.call("/tokens", {"name": "Home Assistant integration", "scope": "full"})
    for kind, text in (
        ("style", "Keep answers short and warm."),
        ("like", "Likes a cup of tea after the school run."),
        ("dislike", "Dislikes being called by a nickname in front of visitors."),
        ("do", "Always name the room when a speaker will answer."),
        ("dont", "Never read the shopping list out loud."),
        ("fact_about_me", "Plays the cello on Sunday afternoons."),
    ):
        api.call("/me/rules", {"kind": kind, "text": text})
    invited = api.call("/accounts/invites", {"username": "bo-example", "role": "viewer",
                                             "person_key": "bo"})
    return str(invited["token"])


def seed_schema(dsn: str) -> None:
    """The fixtures no console form reaches: heard voices, pending suggestions, older turns."""
    import asyncpg

    async def write() -> None:
        connection = await asyncpg.connect(dsn)
        try:
            async with connection.transaction():
                for kind, value, label, satellite, area, turns, seen in (
                    ("speaker_id", "spk_example_guest", "Guest in the hall",
                     "assist_satellite.living_room", "living_room", 3, 2),
                    ("device", "4331-example", "Kitchen satellite",
                     "assist_satellite.kitchen", "kitchen", 1, 30),
                ):
                    await connection.execute("""
                        INSERT INTO heard_identities (kind, value, label, first_seen_at, last_seen_at,
                            turn_count, last_status, last_satellite_id, last_area_id)
                        VALUES ($1, $2, $3, now() - make_interval(days => $7), now() - make_interval(hours => $6),
                            $4, 'ok', $5, $8)
                    """, kind, value, label, turns, satellite, seen, 9, area)
                for scope, person, content, category in (
                    ("person", "ana", "Takes the bins out when the app reminds them", "routine"),
                    ("person", "ana", "Prefers the living room speaker for reminders", "preference"),
                ):
                    await connection.execute("""
                        INSERT INTO memories (person, category, content, importance, scope, status,
                            source)
                        VALUES ($1, $2, $3, 0.5, $4, 'pending', 'learned')
                    """, person, category, content, scope)
                await connection.execute("""
                    INSERT INTO colony_missions (id, owner_key, request_key, request_hash,
                        initiator_trust, scope, persona_id, origin_channel, mode, status, goal,
                        plan_version, created_at, updated_at, deadline_at, expires_at)
                    VALUES ('4f14c0de-0000-4000-8000-000000000201', 'ana',
                        '4f14c0de-0000-4000-8000-000000000202', decode(repeat('00', 32), 'hex'),
                        'verified', '{}'::jsonb, 'biflok', 'web', 'read_only', 'running',
                        'Research synthetic colony fixture', 1, now() - interval '5 minutes',
                        now() - interval '5 minutes', now() + interval '1 hour',
                        now() + interval '2 hours')
                """)
                await connection.execute("""
                    INSERT INTO colony_assignments (mission_id, id, plan_version, node_key, role,
                        capability, objective, status, ready_at, created_at, updated_at)
                    VALUES ('4f14c0de-0000-4000-8000-000000000201',
                        '4f14c0de-0000-4000-8000-000000000203', 1, 'fixture.node', 'scout',
                        'public_search', 'Check the synthetic colony fixture.', 'running',
                        now() - interval '5 minutes', now() - interval '5 minutes',
                        now() - interval '5 minutes')
                """)
                await connection.execute("""
                    INSERT INTO colony_attempts (mission_id, assignment_id, attempt_no, lease_token,
                        lease_until, heartbeat_at, started_at, endpoint_label, status)
                    VALUES ('4f14c0de-0000-4000-8000-000000000201',
                        '4f14c0de-0000-4000-8000-000000000203', 1,
                        '4f14c0de-0000-4000-8000-000000000204', now() + interval '1 hour',
                        now(), now() - interval '5 minutes', 'primary', 'running')
                """)
                await connection.execute("""
                    INSERT INTO colony_capacity_pools (pool_key, capacity, revision)
                    VALUES ('primary', 2, 0)
                """)
                await connection.execute("""
                    INSERT INTO memories (person, category, content, importance, scope, status, source)
                    VALUES ('ana', 'routine', 'Air the bedrooms every morning in winter', 0.4,
                        'household', 'active', 'explicit')
                """)
                # The delivery queue and a person's Planner read the same jobs table.
                for kind, message, due, status in (
                    ("reminder", "Take the recycling out", timedelta(hours=3), "queued"),
                    ("timer", "Call the plumber back", timedelta(minutes=45), "queued"),
                    ("reminder", "Move the soup to the freezer", timedelta(days=-1), "delivered"),
                ):
                    await connection.execute("""
                        INSERT INTO jobs (owner, idempotency_key, request_hash, kind, message,
                            due_at, status, person_key, delivered_at)
                        VALUES ('demo', gen_random_uuid(), sha256(convert_to($1, 'UTF8')),
                            $2, $3, now() + $4::interval, $5, 'ana',
                            CASE WHEN $5 = 'delivered' THEN now() - interval '1 day' END)
                    """, message, kind, message, due, status)
                # Older turns, so Turns and Performance have a spread rather than a single row.
                await connection.execute("""
                    INSERT INTO turns (turn_id, source, outcome, duration_ms, revision, spans, messages,
                        created_at)
                    VALUES
                        (gen_random_uuid(), 'ha_assist', 'ok', 610,
                         (SELECT max(id) FROM config_revisions),
                         '[{"stage": "turn", "offset_ms": 0, "duration_ms": 610, "outcome": "ok"},
                           {"stage": "model.primary", "offset_ms": 15, "duration_ms": 540, "outcome": "ok"}]'::jsonb,
                         '{"input": "What is on the calendar tomorrow?", "output": "One reminder and a parcel.",
                           "silent": false, "context": {"language": "en",
                           "principal": {"person_key": "bo", "trust": "known", "source": "ha"}}}'::json,
                         now() - interval '2 hours'),
                        (gen_random_uuid(), 'console', 'error', 1900,
                         (SELECT max(id) FROM config_revisions),
                         '[{"stage": "turn", "offset_ms": 0, "duration_ms": 1900, "outcome": "error"},
                           {"stage": "model.primary", "offset_ms": 20, "duration_ms": 1800, "outcome": "error"}]'::jsonb,
                         '{"input": "Play the bear sound", "output": "The soundboard did not answer.",
                           "silent": false, "diagnostics": [{"stage": "tool", "reason": "timeout"}],
                           "context": {"language": "en",
                           "principal": {"person_key": "ana", "trust": "known", "source": "console_user"}}}'::json,
                         now() - interval '5 hours'),
                        (gen_random_uuid(), 'ha_assist', 'ok', 380,
                         (SELECT max(id) FROM config_revisions),
                         '[{"stage": "turn", "offset_ms": 0, "duration_ms": 380, "outcome": "ok"}]'::jsonb,
                         '{"input": "Good morning", "output": "Morning. Two things today.",
                           "silent": false, "context": {"language": "en",
                           "principal": {"person_key": "ana", "trust": "known", "source": "ha"}}}'::json,
                         now() - interval '9 hours')
                """)
        finally:
            await connection.close()

    asyncio.run(write())


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--only", action="append", default=None, metavar="SLUG",
                        help="capture only this page (repeatable)")
    parser.add_argument("--probe", action="store_true",
                        help="print each page's text instead of writing images")
    parser.add_argument("--skip-build", action="store_true", help="reuse web/dist as it is")
    parser.add_argument("--keep", action="store_true",
                        help="leave the container and the API running")
    arguments = parser.parse_args()

    runner.refuse()
    runner.require_local_docker()
    if arguments.only is not None:
        # One page at a time on a stack of its own, so a fixed anchor can be re-shot alone.
        chosen = tuple(page for page in PAGES if page.slug in arguments.only)
        if not chosen:
            raise SystemExit("no page matched --only")
        globals()["PAGES"] = chosen
    if not arguments.probe:
        PAGES_DIR.mkdir(parents=True, exist_ok=True)

    password = secrets.token_urlsafe(24)
    secret_key = base64.urlsafe_b64encode(secrets.token_bytes(32)).decode()
    username, admin_password = "demo", secrets.token_urlsafe(18)
    name = runner.free_name()
    address = runner.free_address()
    port = runner.free_port()
    environment = {
        "PATH": os.environ.get("PATH", ""),
        "POSTGRES_USER": "postgres",
        "POSTGRES_PASSWORD": password,
        "POSTGRES_DB": "postgres",
        "BIFLOK_DB_HOST": address,
        "BIFLOK_API_KEY": secrets.token_urlsafe(24),
        "BIFLOK_SECRET_KEY": secret_key,
        "BIFLOK_PRIMARY_URL": "http://127.0.0.1:9/v1",
        "BIFLOK_PRIMARY_MODEL": "synthetic-capture-model",
        "BIFLOK_WEB_ROOT": str(runner.WEB / "dist"),
        "BIFLOK_SECURE_COOKIE": "false",
        "BIFLOK_ADMIN_USER": username,
        "BIFLOK_ADMIN_PASSWORD": admin_password,
        "BIFLOK_TIMEZONE": "Europe/Copenhagen",
        "BIFLOK_COLONY_UI": "true",
    }

    print(f"starting {name} on {address}:{runner.PG_PORT}", flush=True)
    runner.start_database(name, address, password)
    api_process = None
    written: list[str] = []
    skipped: list[str] = []
    try:
        runner.wait_for_database(name)
        print("migrating the disposable database", flush=True)
        runner.migration(environment)
        if not arguments.skip_build:
            print("building the console", flush=True)
            runner.build_console()

        print("serving the console", flush=True)
        api_process = runner.serve(environment, port)
        base = f"http://127.0.0.1:{port}"
        api = runner.ConsoleAPI(base)
        session = api.sign_in(username, admin_password)

        print("seeding synthetic fixtures", flush=True)
        ids = seed(api, f"postgresql://postgres:{password}@{address}:{runner.PG_PORT}/postgres",
                   username)
        # The invite token is the one fixture value that is not printed.
        printed = {key: ("set" if key == "invite" else value) for key, value in ids.items()}
        print(f"  fixtures ready: {', '.join(f'{key} {value}' for key, value in printed.items())}",
              flush=True)

        if arguments.probe:
            print("probing every page", flush=True)
            drive(base, session, ids, probe=True)
        else:
            print("capturing", flush=True)
            written, skipped = drive(base, session, ids, probe=False)
    finally:
        if api_process is not None and not arguments.keep:
            api_process.terminate()
            try:
                api_process.wait(timeout=20)
            except subprocess.TimeoutExpired:
                api_process.kill()
        if arguments.keep:
            print(f"kept {name} and the API on port {port}", flush=True)
        else:
            removed = runner.remove_database(name)
            print(f"{name} removed: {'yes' if removed else 'NO — check docker ps -a'}", flush=True)
            if not removed:
                raise SystemExit(f"could not verify removal of container {name}")

    if arguments.probe:
        return 0
    paths = [PAGES_DIR / filename for filename in written]
    if paths:
        print("optimising the PNGs", flush=True)
        optimise(paths)
    problems = verify(written)
    total = sum(path.stat().st_size for path in PAGES_DIR.glob("*.png"))
    print(f"{len(written)} screenshots written to "
          f"{PAGES_DIR.relative_to(runner.REPOSITORY)}; {total / 1024 / 1024:.1f} MB "
          f"under that directory", flush=True)
    print(f"dimensions: {len(written) - len(problems)} of {len(written)} as captured", flush=True)
    for problem in problems:
        print(f"  {problem}", flush=True)
    if total > BUDGET:
        print(f"  over the {BUDGET // 1024 // 1024} MB budget", flush=True)
        problems.append("over budget")
    if skipped:
        print(f"{len(skipped)} not captured:", flush=True)
        for line in skipped:
            print(f"  {line}", flush=True)
    return 1 if (skipped or problems) else 0


if __name__ == "__main__":
    sys.exit(main())
