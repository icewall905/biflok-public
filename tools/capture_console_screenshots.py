#!/usr/bin/env python3
"""Capture docs/screenshots/ from a throwaway Biflok console filled with synthetic fixtures.

Every image in `docs/screenshots/` is taken from a real console build talking to a real
database, so the pictures show what the console actually draws and not a mock-up. Nothing on
the host is reused: this runner starts its own PostgreSQL container, migrates it with the
repository's own Alembic chain, serves the built web app from the API process and removes the
container again — on success and on failure alike (`--keep` leaves the stack up for
inspection instead).

```bash
cd server && uv run --offline python ../tools/capture_console_screenshots.py
```

What it does, in order:

1. Refuses to run unless the database it is about to use is one it just created. Any
   `POSTGRES_*`, `BIFLOK_DB_HOST` or `DATABASE_URL` already in the environment is an
   existing database, so it stops instead of writing fixtures into it (see `refuse()`).
2. Publishes a `pgvector/pgvector:pg17` container on a spare loopback address (`127.0.0.10`
   and up; `127.0.0.1`–`127.0.0.4` are left alone for the servers other projects keep
   there) under a name of its own, with a password and a token-encryption key generated per
   run. Neither is printed, written to a file or passed as an argument where `ps` could read
   it: they live only in the environment of the child processes.
3. Runs `alembic upgrade head`, then builds the console with `npm ci && npm run build` and
   serves `web/dist` from `uvicorn biflok.api:create_app` on a free loopback port, so `/`
   is the console and `/admin/api/*` is its data.
4. Signs in as the bootstrapped administrator (`BIFLOK_ADMIN_USER`/`BIFLOK_ADMIN_PASSWORD`
   from `biflok/auth.py`) over `POST /admin/api/login` and keeps the session cookie.
5. Seeds synthetic fixtures only: two named adults, their reminders, parcels with tracking
   history, notification channels and household alert settings, connected accounts, saved
   research, one turn with a trace and a few memory facts. Every value is invented —
   `.example` hosts, `Example` surnames, nothing that could reach a real service.
6. Drives the installed `google-chrome` over the DevTools protocol — no Playwright and no
   extra npm dependency — setting `localStorage["biflok.theme"]` and a desktop (1280x900)
   or phone (390x844) viewport before each shot. A capture only counts once the text it is
   supposed to illustrate is on screen, so a spinner, an empty state or an error banner is
   never saved as if it were the feature: the view is reported as skipped instead.
7. Runs `optipng -o2` over everything it wrote and removes the container, then says whether
   `docker ps -a` still knows the name.

The four files a view gets keep the name `docs/console.md` already links: `<view>.png` is the
desktop dark shot, `<view>-light.png` the desktop light one and `<view>-mobile.png` /
`<view>-mobile-light.png` the phone pair. `parcel-history` is the mobile-first view, so its
linked name `parcel-history-mobile.png` stays the phone capture and its desktop pair is
`parcel-history.png` / `parcel-history-light.png`.

The API is pointed at `http://127.0.0.1:9/v1` as its model, so no provider, Home Assistant or
device is called during the run. Two fixtures are deliberately invented history rather than
recorded fact: a connected account's "last tested" stamp (nothing is contacted — the
`.example` hosts do not resolve) and the saved research answer. Nothing here is a replacement
for the prose: the image index belongs to SW-E06 and `docs/console.md` to SW-B28.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import json
import os
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from datetime import timedelta
import urllib.error
import urllib.request
from dataclasses import dataclass
from http.cookiejar import CookieJar
from pathlib import Path

import asyncpg
import websockets

REPOSITORY = Path(__file__).resolve().parents[1]
SERVER = REPOSITORY / "server"
WEB = REPOSITORY / "web"
SHOTS = REPOSITORY / "docs" / "screenshots"
IMAGE = "pgvector/pgvector:pg17"
CHROME = "google-chrome"
PG_PORT = 5432
# 127.0.0.1-4 carry other projects' servers on this host; this runner starts above them and
# probes the address for being unbound before it publishes anything on it.
ADDRESSES = [f"127.0.0.{last}" for last in range(10, 60)]
DATABASE_VARIABLES = ("POSTGRES_HOST", "POSTGRES_PORT", "POSTGRES_USER", "POSTGRES_PASSWORD",
                      "POSTGRES_DB", "BIFLOK_DB_HOST", "DATABASE_URL")
DESKTOP = (1280, 900)
MOBILE = (390, 844)
# What may never be in a shot that is supposed to illustrate a finished feature.
FAILURES = ("could not be loaded", "is unavailable", "was not loaded", "not linked to a person",
            "No matching", "No saved research yet", "Nothing yet", "not found")


class CaptureSkipped(RuntimeError):
    """A view could not be shown with real data, so it is left out rather than faked."""


@dataclass(frozen=True)
class View:
    """One documented console view: where it lives, what it must show, and how to reach it."""

    name: str
    route: str
    # Text that has to be on the page before the shot counts as this feature.
    shows: tuple[str, ...]
    # Reaching the illustrated state: ("fill", label, text), ("click", button, row),
    # ("scrollto", heading, offset).
    actions: tuple[tuple[str, ...], ...] = ()


VIEWS = (
    View("planner-research", "/planner/research",
         ("Saved research", "Which recycling bins"), ()),
    View("research-result", "/planner/research/{result}",
         ("Sources", "Search result", "Complete"), ()),
    View("planner-reminders", "/planner/reminders",
         ("Your reminders", "Take the recycling out", "New reminder"), ()),
    View("notification-channels", "/me/notifications",
         ("Notification channels", "Quiet hours", "Fallback to all speakers if nobody confirms",
          "In order, as they would be tried now"),
         (("scrollto", "Notification channels", -300),)),
    View("household-alerts", "/settings/household-alerts",
         ("Speakers & household alerts", "Ask for confirmation on the original speaker",
          "Exclude from all-speaker notifications"), ()),
    View("connected-accounts", "/me/accounts",
         ("Connected accounts", "Secret stored", "Tested"), ()),
    View("animal-sounds", "/media/animal-sounds",
         ("Animal sounds", "Bearded seal", "Custom clip"),
         (("fill", "Search sounds", "bear"),)),
    View("runtime-settings", "/settings/models",
         ("Background replies", "Standing task limits", "First progress message after (seconds)"),
         (("scrollto", "Background replies"),)),
    View("turn-details", "/monitor/turns/{turn}",
         ("Waterfall", "Which animal sounds can you play?", "Primary model"),
         (("scrollto", "Waterfall"),)),
    View("parcel-history", "/planner/packages",
         ("Tracking history", "Delivered to pickup point", "Sorted at regional depot"),
         (("click", "History", "RR123456789DK"),)),
    # The Hive (UP-67), seeded by `seed_hive`.
    # The hero banner fills the top of the page, so the bees are checked for presence only.
    View("hive", "/hive", ("Many minds", "Pause all")),
    View("hive-automations", "/hive/automations",
         ("Automations", "Daily car search", "Kitchen stock check")),
    View("hive-automation", "/hive/automations/{automation}",
         ("Daily car search", "Found 2 new listings")),
    View("hive-bees", "/hive/bees", ("Bees", "Researcher", "Monitor")),
    View("hive-bee-edit", "/hive/bees/scout/edit", ("Scout", "Name", "Coordinator")),
    View("hive-changes", "/hive/changes", ("Changes", "Today", "Daily car search")),
    View("hive-prompts", "/settings/prompts", ("Prompts", "agent_runs.system", "Default")),
    # Wave 2 (W2-71), seeded by `seed_wave2`.
    # The flow's column headings are uppercased by CSS, so the check uses row text. Phones get
    # the honeycomb instead of the flow, so only the two desktop captures exist.
    View("wave2-flow", "/hive", ("Schedule", "Researcher"), (("press", "Flow"),)),
    # Category bars and table headings are uppercased by CSS, so checks use row text.
    View("wave2-board-index", "/hive/board", ("Bee lounge", "Plans & chores", "Announcements")),
    View("wave2-board-forum", "/hive/board/f/plans", ("Rain on Saturday?", "Plans & chores", "Trips, chores")),
    View("wave2-board", "/hive/board/{thread}",
         ("Rain on Saturday?", "Move the barbecue to Sunday", "#2")),
    View("wave2-research", "/hive/research/{report}",
         ("Which heat pumps suit a Danish winter?", "Sources")),
    View("wave2-teams", "/hive/teams", ("Teams", "Plan review")),
    View("wave2-team-run", "/hive/team-runs/{team_run}",
         ("Plan the spring garden clean-up", "The team's answer", "Dissent")),
    View("wave2-pet", "/hive/pets/clover", ("Clover", "Who they are now", "Clover is a tidy honeybee")),
)


def refuse() -> None:
    """Never write fixtures into a database this run did not create itself."""
    inherited = sorted(name for name in DATABASE_VARIABLES if os.environ.get(name))
    if inherited:
        raise SystemExit(
            "refusing to run: this runner creates its own disposable database, but "
            + ", ".join(inherited) + " already name an existing one. Unset "
            + (", ".join(inherited)) + " and run again."
        )
    if shutil.which("docker") is None or shutil.which("google-chrome") is None:
        raise SystemExit("docker and google-chrome are both required")


def docker(*arguments: str, environment: dict | None = None) -> subprocess.CompletedProcess:
    inherited = {key: value for key, value in os.environ.items()
                 if key not in {"DOCKER_CONTEXT", "DOCKER_HOST"}}
    return subprocess.run(["docker", *arguments], capture_output=True, text=True,
                          env={**inherited, **(environment or {})}, check=False)


def require_local_docker() -> None:
    if os.environ.get("DOCKER_HOST") or os.environ.get("DOCKER_CONTEXT"):
        raise SystemExit("this runner needs the local Docker daemon, not a remote host")
    host = subprocess.run(["docker", "context", "inspect", "--format",
                           "{{.Endpoints.docker.Host}}"], capture_output=True, text=True,
                          check=True).stdout.strip()
    if not host.startswith("unix:///"):
        raise SystemExit("this runner needs the local Docker Unix socket")


def free_address() -> str:
    for address in ADDRESSES:
        with socket.socket() as probe:
            try:
                probe.bind((address, PG_PORT))
            except OSError:
                continue
        return address
    raise SystemExit(f"no free loopback address on port {PG_PORT}")


def free_name() -> str:
    for _ in range(20):
        name = f"bf-b30-{secrets.token_hex(4)}"
        listed = docker("ps", "-a", "--filter", f"name=^{name}$", "--format", "{{.Names}}")
        if listed.returncode:
            raise SystemExit("could not list containers on the local Docker daemon")
        if not listed.stdout.strip():
            return name
    raise SystemExit("could not find an unused container name")


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def start_database(name: str, address: str, password: str) -> None:
    started = docker(
        "run", "--rm", "-d", "--name", name,
        "--label", "biflok.capture=screenshots",
        "-p", f"{address}:{PG_PORT}:{PG_PORT}",
        "-e", "POSTGRES_USER=postgres", "-e", "POSTGRES_PASSWORD", "-e", "POSTGRES_DB=postgres",
        IMAGE, environment={"POSTGRES_PASSWORD": password},
    )
    if started.returncode != 0:
        raise SystemExit(f"docker run failed: {started.stdout}{started.stderr}")


def wait_for_database(name: str, attempts: int = 60) -> None:
    for _ in range(attempts):
        if docker("exec", name, "pg_isready", "-U", "postgres", "-d", "postgres").returncode == 0:
            return
        if docker("inspect", "--format", "{{.State.Running}}", name).returncode != 0:
            raise SystemExit(f"{name} is gone before it was ready")
        time.sleep(1)
    raise SystemExit(f"{name} was not ready in {attempts}s")


def remove_database(name: str) -> bool:
    docker("rm", "-f", name)
    leftover = docker("ps", "-a", "--filter", f"name=^{name}$", "--format", "{{.Names}}")
    return leftover.returncode == 0 and not leftover.stdout.strip()


def migration(environment: dict) -> None:
    completed = subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"],
                               cwd=SERVER, env=environment, check=False)
    if completed.returncode != 0:
        raise SystemExit("alembic upgrade head failed")


def build_console() -> None:
    for command in (["npm", "ci", "--silent"], ["npm", "run", "build"]):
        completed = subprocess.run(command, cwd=WEB, check=False)
        if completed.returncode != 0:
            raise SystemExit(f"{' '.join(command)} failed in web/")


class ConsoleAPI:
    """The console's own HTTP API, signed in as the deployment's bootstrap administrator."""

    def __init__(self, base: str) -> None:
        self.base = base
        self.jar = CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar))

    def call(self, path: str, body: object | None = None, method: str | None = None) -> object:
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(
            f"{self.base}/admin/api{path}", data=data,
            method=method or ("POST" if body is not None else "GET"),
        )
        if data is not None:
            request.add_header("Content-Type", "application/json")
        try:
            with self.opener.open(request, timeout=60) as response:
                return json.loads(response.read() or b"null")
        except urllib.error.HTTPError as error:
            raise SystemExit(f"{error.code} from {path}: {error.read()[:400]!r}") from None

    def sign_in(self, username: str, password: str) -> str:
        self.call("/login", {"username": username, "password": password})
        for cookie in self.jar:
            if cookie.name == "biflok_session":
                return cookie.value
        raise SystemExit("the console did not keep a session cookie")


def seed_person(api: ConsoleAPI, key: str, display_name: str, username: str | None = None) -> None:
    api.call("/people", {"key": key, "display_name": display_name, "kind": "adult",
                         "timezone": "Europe/Copenhagen", "language": "en"})
    if username is None:
        return
    current = api.call(f"/people/{key}/identities")
    api.call(f"/people/{key}/identities", {
        "updated_at": current["updated_at"],
        "identities": [{"kind": "console_user", "value": username}],
    }, "PUT")


def seed_channels(api: ConsoleAPI) -> None:
    """Where the fixtures reach one person, in the order the console shows them."""
    current = api.call("/me/channels")
    api.call("/me/channels", {"updated_at": current["updated_at"], "channels": [
        {"kind": "matrix", "target": "@ana-example:example.org", "priority": 10,
         "quiet_hours": {"start": "22:00", "end": "07:00"}, "enabled": True},
        {"kind": "ha_notify", "target": "mobile_app_ana_example", "priority": 20,
         "quiet_hours": None, "enabled": True},
        {"kind": "speaker_area", "target": "assist_satellite.living_room", "priority": 30,
         "quiet_hours": None, "enabled": True, "presence_entity": "person.ana_example"},
    ]}, "PUT")
    preferences = api.call("/me/preferences")
    api.call("/me/preferences", {
        "updated_at": preferences["updated_at"],
        "values": {"default_channel": "matrix", "speaker_fallback_all": True},
    }, "PUT")


def seed_settings(api: ConsoleAPI) -> None:
    """The household-wide alert and runtime settings the console views illustrate."""
    api.call("/settings/notifications", {
        "enabled": True,
        "targets": {"ana": "mobile_app_ana_example", "bo": "mobile_app_bo_example"},
        "tts_entity": "tts.home_voice",
        "all_speakers": False,
        "confirm_spoken": True,
        "excluded_speakers": ["assist_satellite.kids_room", "assist_satellite.nursery"],
    }, "PUT")
    api.call("/settings/conversation", {"hold_after_seconds": 7, "handoff_after_seconds": 20,
                                        "background_max_seconds": 300}, "PUT")
    api.call("/settings/standing-task-limits",
             {"max_seconds": 60, "max_output_tokens": 4096, "max_tool_calls": 6}, "PUT")


HIVE_AUTOMATIONS = (
    ("daily-car-search", "Daily car search", "scout",
     "Search the synthetic car sites for an estate car under 90,000 and list only new results.",
     {"type": "schedule", "rrule": "FREQ=DAILY;BYHOUR=9;BYMINUTE=0", "timezone": "Europe/Copenhagen"}),
    ("kitchen-stock", "Kitchen stock", "worker",
     "Read the synthetic pantry list and say what is running low.", {"type": "manual"}),
    ("mail-watch", "Mail watch", "sentinel",
     "Check the synthetic mailbox for anything that needs a reply today.", {"type": "manual"}),
)

# (automation slug, outcome, summary, changed, hours ago), oldest first like real runs.
HIVE_RUNS = (
    ("daily-car-search", "success", "No new listings", False, 26),
    ("kitchen-stock", "success", "Oat milk and coffee are running low", True, 5),
    ("daily-car-search", "success", "Found 2 new listings", True, 2),
    ("mail-watch", "failed", "Mail check failed: the synthetic mailbox did not answer", False, 1),
)

HIVE_RUN_SQL = """
    INSERT INTO automation_runs (automation_id, automation_rev, bee_id, bee_rev, trigger_kind,
        started_at, finished_at, duration_ms, outcome, changed, summary, delivered, error)
    SELECT a.id, a.rev, a.bee_id, b.rev, 'schedule',
           now() - make_interval(hours => $2),
           now() - make_interval(hours => $2) + interval '40 seconds',
           40000, $3, $4, $5, $4, CASE WHEN $3 = 'failed' THEN $5 END
    FROM automations a JOIN bees b ON b.id = a.bee_id WHERE a.id = $1
"""


def seed_hive(api: ConsoleAPI, dsn: str) -> dict[str, int]:
    """Hive fixtures (UP-67): three automations, a few runs, an edited bee and a renamed
    automation, so every Hive page has real rows and the Changes feed has diffs. All synthetic."""
    ids: dict[str, int] = {}
    for slug, title, bee, instruction, trigger in HIVE_AUTOMATIONS:
        created = api.call("/hive/automations", {"definition": {
            "slug": slug, "person_key": "ana", "title": title, "bee_id": bee, "instruction": instruction,
            "tools": [], "trigger": trigger, "condition": "change"}})
        assert isinstance(created, dict)
        ids[slug] = int(created["id"])
    api.call(f"/hive/automations/{ids['kitchen-stock']}",
             {"base_rev": 1, "patch": {"title": "Kitchen stock check"}, "reason": "Clearer name"}, "PATCH")
    scout = api.call("/hive/bees/scout")
    assert isinstance(scout, dict)
    prompt = str(scout["prompt"]) + "\nPrefer listings with a service history."
    api.call("/hive/bees/scout", {"base_rev": scout["rev"], "patch": {"prompt": prompt},
                                  "reason": "Asked for service history"}, "PATCH")

    async def runs() -> None:
        connection = await asyncpg.connect(dsn)
        try:
            for slug, outcome, summary, changed, hours in HIVE_RUNS:
                await connection.execute(HIVE_RUN_SQL, ids[slug], hours, outcome, changed, summary)
            # The runner stamps last_run_at; the fixture runs bypass it, so stamp it here.
            await connection.execute("""
                UPDATE automations a SET last_run_at = r.started_at
                FROM (SELECT automation_id, max(started_at) AS started_at FROM automation_runs
                      GROUP BY automation_id) r
                WHERE r.automation_id = a.id
            """)
        finally:
            await connection.close()

    asyncio.run(runs())
    return {"automation": ids["daily-car-search"]}


# (forum, bee, topic, first post): synthetic threads so every category on the index has activity.
WAVE2_FORUM_THREADS = (
    ("lounge", "scout", "Three new heat pump reviews this week",
     "Found three new heat pump reviews this week; the quietest model is in the research desk."),
    ("tech", "sentinel", "Backup finished in record time",
     "Last night's backup took 11 minutes, the fastest this month."),
    ("garden", "clover", "The apple tree is in bloom",
     "Ooh, the apple tree is in bloom. I counted twelve blossoms on the lowest branch."),
)

WAVE2_REPORT_BODY = (
    "Air-to-water heat pumps rated for -20 °C keep working through a Danish winter [1]. "
    "Their efficiency falls as it gets colder, so a seasonal COP of about 3 is typical [2]. "
    "Running costs depend mostly on the electricity price and the house's insulation [1][3]."
)
WAVE2_SOURCES = (
    (1, "https://example.org/heat-pumps-cold-climates", "Heat pumps in cold climates",
     [{"claim": "Rated units work down to -20 °C", "quote": "rated for operation down to -20 °C"}]),
    (2, "https://example.org/seasonal-cop", "Seasonal efficiency explained",
     [{"claim": "A seasonal COP of about 3 is typical", "quote": "a seasonal COP of around 3"}]),
    (3, "https://example.org/running-costs", "What a heat pump costs to run",
     [{"claim": "Costs follow the electricity price", "quote": "mostly the price of electricity"}]),
)
WAVE2_TEAM_POSTS = (
    ("planner", "Saturday morning, two hours: rake the lawn, cut back the perennials, then fill "
                "the green bin. Ana owns the lawn, Bo the beds."),
    ("coordinator", "Verdict: concerns. The green bin is collected on Friday, so it will be full "
                    "by Saturday noon."),
    ("verifier", "Verdict: approve. The steps are in a sensible order and each has an owner."),
    ("planner", "Revised: start with the beds while the bin is empty, then the lawn, and bag the "
                "rest for the recycling centre on Sunday."),
)


def seed_wave2(api: ConsoleAPI, dsn: str) -> dict[str, int]:
    """Wave 2 fixtures (W2-71): a board thread with agent replies, a finished research report,
    a finished team run and a pet with a journal. All synthetic."""
    thread = api.call("/hive/board/threads", {
        "topic": "Rain on Saturday?", "forum": "plans",
        "body": "The forecast says rain on Saturday. Should we move the barbecue?"})
    news = api.call("/hive/board/threads", {
        "topic": "Bins go out Thursday this week", "forum": "announcements",
        "body": "Holiday schedule: the bins are collected Thursday, not Wednesday."})
    assert isinstance(news, dict)
    api.call(f"/hive/board/threads/{news['thread_id']}", {"pinned": True}, "PUT")
    assert isinstance(thread, dict)
    api.call("/hive/pets", {
        "id": "clover", "name": "Clover", "species": "honeybee", "owner_person": "ana",
        "seed": {"summary": "Clover is a tidy honeybee who keeps track of the garden's flowers.",
                 "traits": ["careful", "friendly"], "likes": ["clover", "sunny mornings"],
                 "dislikes": ["wasps"], "quirks": ["hums when thinking"], "voice": "calm and short",
                 "backstory": "Moved into the garden hive this spring.", "goals": ["learn every flower"],
                 "opinions": [], "relationships": []},
        "cadence": {"per": "day", "turns": 2}, "enabled": True})

    async def rows() -> dict[str, int]:
        connection = await asyncpg.connect(dsn)
        try:
            bees = {row["id"] for row in await connection.fetch("SELECT id FROM bees")}
            first = next(iter(sorted(bees - {"clover"})))

            def bee(name: str) -> str:
                return name if name in bees else first

            async with connection.transaction():
                question_post = await connection.fetchval(
                    "SELECT min(id) FROM board_posts WHERE thread_id = $1", thread["thread_id"])
                reply = await connection.fetchval("""
                    INSERT INTO board_posts (thread_id, author_kind, author_ref, body, reply_to)
                    VALUES ($1, 'bee', $2, $3, $4) RETURNING id
                """, thread["thread_id"], bee("planner"),
                    "Move the barbecue to Sunday: the forecast is dry from 11:00 and the calendar is free.",
                    question_post)
                await connection.execute("""
                    INSERT INTO board_posts (thread_id, author_kind, author_ref, body, reply_to)
                    VALUES ($1, 'bee', $2, $3, $4)
                """, thread["thread_id"], bee("scout"),
                    "Sunday also has the lowest wind of the weekend, 3 m/s.", reply)
                for forum, author, topic, body in WAVE2_FORUM_THREADS:
                    started = await connection.fetchval("""
                        INSERT INTO board_threads (topic, visibility, created_by_kind, created_by_ref,
                            forum_id, view_count)
                        VALUES ($1, 'household', 'bee', $2,
                            (SELECT id FROM board_forums WHERE slug = $3), 7)
                        RETURNING id
                    """, topic, bee(author), forum)
                    await connection.execute("""
                        INSERT INTO board_posts (thread_id, author_kind, author_ref, body)
                        VALUES ($1, 'bee', $2, $3)
                    """, started, bee(author), body)
                for emoji in ("👍", "🐝"):
                    await connection.execute("""
                        INSERT INTO board_reactions (post_id, author_kind, author_ref, emoji)
                        VALUES ($1, 'person', 'ana', $2)
                    """, reply, emoji)
                report = await connection.fetchval("""
                    INSERT INTO research_reports (person_key, question, depth, status, body, summary,
                        stats, created_at, finished_at)
                    VALUES ('ana', 'Which heat pumps suit a Danish winter?', 'normal', 'done', $1, $2,
                        $3::jsonb, now() - interval '20 minutes', now() - interval '18 minutes')
                    RETURNING id
                """, WAVE2_REPORT_BODY, WAVE2_REPORT_BODY.split(". ")[0] + ".",
                    json.dumps({"sources_found": 6, "sources_used": 3, "claims": 3,
                                "claims_dropped": 0, "model_calls": 9, "seconds": 74}))
                for number, url, title, notes in WAVE2_SOURCES:
                    await connection.execute("""
                        INSERT INTO research_sources (report_id, n, url, title, fetched_at, notes)
                        VALUES ($1, $2, $3, $4, now() - interval '19 minutes', $5::jsonb)
                    """, report, number, url, title, json.dumps(notes))
                team = await connection.fetchrow(
                    "SELECT id, rev FROM teams ORDER BY (id = 'plan-review') DESC, id LIMIT 1")
                team_thread = await connection.fetchval("""
                    INSERT INTO board_threads (topic, visibility, person_key, created_by_kind,
                        created_by_ref, forum_id)
                    VALUES ('Team: Plan the spring garden clean-up', 'person', 'ana', 'team', $1,
                        (SELECT id FROM board_forums WHERE slug = 'team-rooms'))
                    RETURNING id
                """, team["id"])
                for author, body in WAVE2_TEAM_POSTS:
                    await connection.execute("""
                        INSERT INTO board_posts (thread_id, author_kind, author_ref, body)
                        VALUES ($1, 'bee', $2, $3)
                    """, team_thread, bee(author), body)
                team_run = await connection.fetchval("""
                    INSERT INTO team_runs (team_id, team_rev, person_key, question, status, round,
                        thread_id, answer, dissent, stats, created_at, finished_at)
                    VALUES ($1, $2, 'ana', 'Plan the spring garden clean-up', 'done', 2, $3, $4, $5,
                        $6::jsonb, now() - interval '9 minutes', now() - interval '7 minutes')
                    RETURNING id
                """, team["id"], team["rev"], team_thread, WAVE2_TEAM_POSTS[-1][1],
                    "Biflok still prefers Sunday for the lawn, when the bin has been emptied.",
                    json.dumps({"rounds": 2, "posts": 4, "model_calls": 6}))
                for kind, text_value, minutes in (
                        ("noticed", "The lavender opened today.", 50),
                        ("felt", "Happy: counted twelve clover flowers.", 30),
                        ("posted", "Told the board the apple tree is in bloom.", 10)):
                    await connection.execute("""
                        INSERT INTO bee_journal (bee_id, kind, text, created_at)
                        VALUES ('clover', $1, $2, now() - make_interval(mins => $3))
                    """, kind, text_value, minutes)
            return {"thread": int(thread["thread_id"]), "report": int(report),
                    "team_run": int(team_run)}
        finally:
            await connection.close()

    return asyncio.run(rows())


def seed_reminders(api: ConsoleAPI) -> None:
    api.call("/me/schedules", {"message": "Take the recycling out", "when": "tomorrow at 18:00",
                               "channel": "matrix", "repeat": "every tuesday"})
    api.call("/me/schedules", {"message": "Move the soup to the freezer", "when": "tomorrow at 18:00",
                               "channel": "", "repeat": ""})


def seed_accounts(api: ConsoleAPI) -> None:
    api.call("/me/accounts", {"kind": "pantrynanny", "label": "Household pantry",
                              "config": {"url": "https://pantry.example/api/mcp"},
                              "secret": "example-token-not-a-real-credential"})
    api.call("/me/accounts", {"kind": "caldav", "label": "Family calendar",
                              "config": {"url": "https://calendar.example/dav/family", "username": "ana"},
                              "secret": "example-password-not-a-real-credential"})
    api.call("/me/accounts", {"kind": "imap", "label": "Personal mailbox",
                              "config": {"host": "imap.example", "port": 993, "ssl": True,
                                         "username": "ana", "folder": "INBOX"},
                              "secret": "example-password-not-a-real-credential"})


RESEARCH_ANSWER = (
    "Kerbside collection takes four streams where the fixtures live: paper, plastic and metal, "
    "food waste, and residual waste. Glass is not kerbside; it goes to the container at the "
    "recycling point.\n\n"
    "Bins are emptied every second Tuesday, and the household's own calendar already carries "
    "that rhythm, so nothing extra needs to be scheduled."
)

RESEARCH_EVIDENCE = [
    {"tool": "web.fetch", "data": {"final_url": "https://example.org/waste/kerbside",
                                   "title": "Kerbside collection: what goes in which bin"}},
    {"tool": "web.fetch", "data": {"final_url": "https://example.org/waste/glass",
                                   "title": "Glass and bulky waste at the recycling point"}},
    {"tool": "web.search", "data": {"results": [
        {"url": "https://example.org/waste/calendar", "title": "Collection calendar for the example district"},
        {"url": "https://example.org/waste/faq", "title": "Waste collection questions"},
    ]}},
]


async def seed_database(dsn: str) -> dict[str, int]:
    """Everything the console has no form for, written straight into the migrated schema."""
    connection = await asyncpg.connect(dsn)
    try:
        ids: dict[str, object] = {}
        async with connection.transaction():
            parcels = (
                ("PostNord", "RR123456789DK", "Cookbook", "delivered", "Delivered to pickup point",
                 timedelta(hours=48), timedelta(hours=2), 4),
                ("DHL", "JJD009987654321", "Replacement headphones", "in transit",
                 "Sorted at regional depot", timedelta(days=2), None, 6),
                ("UPS", "1Z999AA10123456784", "Garden tools", "out for delivery",
                 "Out for delivery", timedelta(hours=6), None, 5),
            )
            for carrier, number, label, status, event, eta, delivered, hours in parcels:
                package = await connection.fetchval("""
                    INSERT INTO packages (person_key, carrier, number, label, status, last_event, eta,
                        delivered_at, source, created_at, updated_at)
                    VALUES ('ana', $1, $2, $3, $4, $5,
                        CASE WHEN $6::interval IS NULL THEN NULL ELSE now() + $6::interval END,
                        CASE WHEN $7::interval IS NULL THEN NULL ELSE now() - $7::interval END,
                        'console', now() - make_interval(days => $8), now())
                    RETURNING id
                """, carrier, number, label, status, event, eta, delivered, 4)
                ids[label] = package
                for step in range(1, hours + 1):
                    step_status, detail = (
                        ("in transit", "Parcel data received") if step == 1 else
                        ("in transit", "Sorted at regional depot") if step == 2 else
                        ("out for delivery", "Loaded onto delivery vehicle") if step == 3 else
                        (status, event) if step == hours else ("in transit", "On its way to the next depot")
                    )
                    await connection.execute("""
                        INSERT INTO package_events (package_id, observed_at, status, last_event, eta,
                            delivered_at)
                        VALUES ($1, now() - make_interval(hours => $2), $3, $4,
                            CASE WHEN $5::interval IS NULL THEN NULL ELSE now() + $5::interval END,
                            CASE WHEN $6::interval IS NULL THEN NULL ELSE now() - $6::interval END)
                    """, package, (hours - step + 1) * 3, step_status, detail, eta,
                        delivered if step == hours else None)

            questions = (
                ("Which recycling bins does the example district collect kerbside?", "ok",
                 RESEARCH_ANSWER, True),
                ("How much does a heat pump save on heating in a cold month?", None, None, False),
                ("What opens the recycling point on a Sunday?", "cancelled", None, True),
            )
            for instruction, outcome, reply, finished in questions:
                await connection.execute("""
                    INSERT INTO matrix_research (event_id, person_key, homeserver, bot_user, room_id,
                        sender, instruction, created_at, next_attempt, attempts, reply, evidence, outcome,
                        delivery, finished_at)
                    VALUES ($1, 'ana', '', '', '', 'demo', $2,
                        now() - interval '1 day', now(), 1, $3, $4::jsonb, $5,
                        CASE WHEN $5::text IS NULL THEN NULL
                             WHEN $5::text = 'cancelled' THEN 'cancelled' ELSE 'inbox' END,
                        CASE WHEN $6::boolean THEN now() - interval '20 hours' ELSE NULL END)
                """, f"web:fixture-{abs(hash(instruction)) % 10 ** 8}", instruction, reply,
                    json.dumps(RESEARCH_EVIDENCE) if reply else None, outcome, finished)

            ids["research"] = await connection.fetchval(
                "SELECT md5(event_id) FROM matrix_research WHERE outcome = 'ok' LIMIT 1")

            spans = [
                {"stage": "turn", "offset_ms": 0, "duration_ms": 420, "outcome": "ok"},
                {"stage": "route.conversation", "offset_ms": 0, "duration_ms": 18, "outcome": "ok"},
                {"stage": "model.primary", "offset_ms": 18, "duration_ms": 340, "outcome": "ok"},
                {"stage": "tool.soundboard_play", "offset_ms": 120, "duration_ms": 60, "outcome": "ok"},
                {"stage": "reply", "offset_ms": 360, "duration_ms": 8, "outcome": "ok"},
            ]
            messages = {
                "input": "Which animal sounds can you play?",
                "output": "Bears, bearded seals and polar bears. Ask for one and I will play it.",
                "progress": ["Looking in the soundboard."],
                "silent": False,
                "context": {"conversation_id": "01j-example-conversation", "language": "en",
                            "principal": {"person_key": "ana", "trust": "known",
                                          "source": "console_user"}},
                "diagnostics": [{"stage": "route.conversation", "reason": "household"}],
            }
            ids["turn"] = await connection.fetchval("""
                INSERT INTO turns (turn_id, source, outcome, duration_ms, revision, spans, messages,
                    created_at)
                VALUES (gen_random_uuid(), 'console', 'ok', 420,
                    (SELECT max(id) FROM config_revisions), $1::jsonb, $2::json, now() - interval '35 minutes')
                RETURNING id
            """, json.dumps(spans), json.dumps(messages))

            for content, category, importance in (
                ("Prefers tea over coffee after the evening meal", "preference", 0.6),
                ("Keeps the recycling in the cupboard by the door", "fact", 0.5),
                ("Works from the study on Tuesdays and Thursdays", "routine", 0.7),
            ):
                await connection.execute("""
                    INSERT INTO memories (person, category, content, importance, scope, status, source)
                    VALUES ('ana', $1, $2, $3, 'person', 'active', 'explicit')
                """, category, content, importance)

            # A stored clip, so the soundboard shows the replace/restore controls the page documents.
            await connection.execute(
                "INSERT INTO animal_sound_overrides (slug, audio) VALUES ('bear', '\\x00'::bytea)")
            # When the fixture connections were last seen working. Nothing was contacted for them:
            # the hosts are .example names and the secrets are invented.
            await connection.execute("""
                UPDATE person_accounts SET verified_at = now() - interval '3 days'
                WHERE label IN ('Family calendar', 'Personal mailbox')
            """)
        return {key: value for key, value in ids.items()}
    finally:
        await connection.close()


class Page:
    """One Chrome tab, driven over the DevTools protocol so no npm client is needed."""

    def __init__(self, websocket) -> None:
        self.websocket = websocket
        self.ident = 0

    async def call(self, method: str, **params):
        self.ident += 1
        await self.websocket.send(json.dumps({"id": self.ident, "method": method, "params": params}))
        while True:
            message = json.loads(await self.websocket.recv())
            if message.get("id") == self.ident:
                if "error" in message:
                    raise RuntimeError(f"{method}: {message['error']}")
                return message.get("result", {})

    async def evaluate(self, expression: str):
        result = await self.call("Runtime.evaluate", expression=expression, returnByValue=True,
                                 awaitPromise=True)
        if result.get("exceptionDetails"):
            raise RuntimeError(json.dumps(result["exceptionDetails"])[:600])
        return result["result"].get("value")

    async def text(self) -> str:
        return await self.evaluate("document.body.innerText") or ""

    async def shot(self) -> bytes:
        result = await self.call("Page.captureScreenshot", format="png", fromSurface=True,
                                 captureBeyondViewport=False)
        return base64.b64decode(result["data"])


class Chrome:
    """A headless Chrome of its own, on a debugging port nobody else knows."""

    def __init__(self) -> None:
        self.profile = tempfile.mkdtemp(prefix="biflok-capture-")
        self.process = subprocess.Popen(
            [CHROME, "--headless=new", "--no-sandbox", "--disable-gpu", "--hide-scrollbars",
             "--no-first-run", "--no-default-browser-check", "--disable-extensions", "--disable-background-networking",
             "--force-color-profile=srgb", "--remote-debugging-port=0",
             f"--user-data-dir={self.profile}", "about:blank"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )

    def endpoint(self) -> str:
        marker = Path(self.profile) / "DevToolsActivePort"
        for _ in range(400):
            if marker.exists():
                lines = marker.read_text().splitlines()
                if len(lines) >= 2:
                    return f"http://127.0.0.1:{lines[0]}"
            time.sleep(0.05)
        raise SystemExit("chrome did not open a debugging port")

    def page_endpoint(self) -> str:
        base = self.endpoint()
        for _ in range(400):
            try:
                targets = json.load(urllib.request.urlopen(f"{base}/json/list", timeout=5))
            except OSError:
                targets = []
            for target in targets:
                if target.get("type") == "page" and target.get("webSocketDebuggerUrl"):
                    return target["webSocketDebuggerUrl"]
            time.sleep(0.05)
        raise SystemExit("chrome opened no page to drive")

    async def page(self) -> Page:
        websocket = await websockets.connect(self.page_endpoint(), max_size=2 ** 28)
        page = Page(websocket)
        await page.call("Page.enable")
        await page.call("Network.enable")
        await page.call("Runtime.enable")
        return page

    def close(self) -> None:
        self.process.terminate()
        try:
            self.process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.process.kill()
        shutil.rmtree(self.profile, ignore_errors=True)


def scripts(view: View) -> list[str]:
    """The JavaScript that puts the page into the state the documentation describes."""
    code = []
    for action in view.actions:
        if action[0] == "fill":
            _, label, text = action
            code.append(f"""(() => {{
                const field = [...document.querySelectorAll('label.field')]
                    .find(node => node.querySelector('span')?.textContent.trim() === {json.dumps(label)});
                const input = field?.querySelector('input');
                if (!input) return 'no field';
                const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set;
                setter.call(input, {json.dumps(text)});
                input.dispatchEvent(new Event('input', {{bubbles: true}}));
                return 'filled';
            }})()""")
        elif action[0] == "click":
            _, button, row = action
            code.append(f"""(() => {{
                const line = [...document.querySelectorAll('tr')]
                    .find(node => node.textContent.includes({json.dumps(row)}));
                const target = line && [...line.querySelectorAll('button')]
                    .find(node => node.textContent.trim() === {json.dumps(button)});
                if (!target) return 'no button';
                target.click();
                return 'clicked';
            }})()""")
        elif action[0] == "press":
            # The button appears once the page's data has loaded, so wait for it.
            code.append(f"""(async () => {{
                for (let tries = 0; tries < 50; tries++) {{
                    const target = [...document.querySelectorAll('button')]
                        .find(node => node.textContent.trim() === {json.dumps(action[1])});
                    if (target) {{ target.click(); return 'pressed'; }}
                    await new Promise(done => setTimeout(done, 200));
                }}
                return 'no button';
            }})()""")
        elif action[0] == "scrollto":
            heading, offset = action[1], (action[2] if len(action) > 2 else 0)
            code.append(f"""(() => {{
                const heading = [...document.querySelectorAll('h2, h3')]
                    .find(node => node.textContent.trim().startsWith({json.dumps(heading)}));
                if (!heading) return 'no heading';
                let container = heading.parentElement;
                while (container && container.scrollHeight <= container.clientHeight) {{
                    container = container.parentElement;
                }}
                const bar = document.querySelector('header');
                const covered = bar ? bar.getBoundingClientRect().height : 0;
                if (!container || container === document.documentElement || container === document.body) {{
                    window.scrollTo({{top: heading.getBoundingClientRect().top + window.scrollY
                        - covered - 12 + {offset}}});
                    return 'scrolled window';
                }}
                container.scrollTop += heading.getBoundingClientRect().top
                    - container.getBoundingClientRect().top - covered - 12 + {offset};
                return 'scrolled';
            }})()""")
    return code


async def prepare(page: Page, url: str, theme: str, viewport: tuple[int, int]) -> None:
    width, height = viewport
    await page.call("Emulation.setDeviceMetricsOverride", width=width, height=height,
                    deviceScaleFactor=1, mobile=width < 600)
    await page.call("Page.navigate", url=url)
    await asyncio.sleep(0.8)
    # The theme is read once, when the app boots, so it is stored and the page reloaded.
    await page.evaluate(f"""localStorage.setItem('biflok.theme', {json.dumps(theme)})""")
    await page.call("Page.reload")
    await asyncio.sleep(1.0)


ON_SCREEN = """((needle) => [...document.querySelectorAll(
        'h1, h2, h3, dt, dd, p, li, label, span, strong, summary, a, td, th, div, code, small')]
    .filter(node => node.textContent.includes(needle))
    .some(node => {
        const box = node.getBoundingClientRect();
        return box.height > 0 && box.top >= 0 && box.bottom <= window.innerHeight;
    }))(NEEDLE)"""


async def wait_for(page: Page, view: View, *, fully: bool, timeout: float = 25.0) -> None:
    """Wait until the feature is on screen with data, never saving a spinner or an error.

    A desktop shot has to show everything the view is captured for. On a phone the same content
    is taller than the screen, so only the view's own title has to be on screen above the fold;
    the rest is checked for presence, not for position.
    """
    deadline = time.monotonic() + timeout
    missing = view.shows
    while time.monotonic() < deadline:
        text = await page.text()
        missing = tuple(item for item in view.shows if item not in text)
        if not missing:
            failure = next((marker for marker in FAILURES if marker in text), None)
            if failure is not None:
                at = text.index(failure)
                context = " ".join(text[max(0, at - 80):at + len(failure) + 40].split())
                failed = await page.evaluate("""JSON.stringify(performance.getEntriesByType('resource')
                    .filter(entry => entry.responseStatus >= 400)
                    .map(entry => `${entry.responseStatus} ${new URL(entry.name).pathname}${new URL(entry.name).search}`))""")
                raise CaptureSkipped(f"the page says {failure!r} (…{context}…); failed requests: {failed}")
            # Present in the DOM is not enough: it has to be inside the viewport.
            for item in (view.shows if fully else view.shows[:1]):
                on_screen = ON_SCREEN.replace("NEEDLE", json.dumps(item))
                if not await page.evaluate(on_screen):
                    missing = (f"{item} (below the fold)",)
                    break
            else:
                return
        await asyncio.sleep(0.3)
    raise CaptureSkipped("never showed " + ", ".join(repr(item) for item in missing))


def names(view: View) -> dict[str, str]:
    """The four files a view is captured to, keeping the filename `docs/console.md` links."""
    if view.name == "parcel-history":
        return {"desktop-dark": "parcel-history.png",
                "desktop-light": "parcel-history-light.png",
                "mobile-dark": "parcel-history-mobile.png",
                "mobile-light": "parcel-history-mobile-light.png"}
    return {"desktop-dark": f"{view.name}.png",
            "desktop-light": f"{view.name}-light.png",
            "mobile-dark": f"{view.name}-mobile.png",
            "mobile-light": f"{view.name}-mobile-light.png"}


async def capture(base: str, cookie: str, ids: dict[str, int],
                  views: tuple[View, ...]) -> tuple[list[str], list[str]]:
    chrome = Chrome()
    written: list[str] = []
    skipped: list[str] = []
    try:
        page = await chrome.page()
        await page.call("Network.setCookie", name="biflok_session", value=cookie, domain="127.0.0.1",
                        path="/admin/api", httpOnly=True, sameSite="Strict")
        for view in views:
            route = view.route.format(result=ids["research"], **ids)
            url = f"{base}/#{route}"
            for size, viewport in (("desktop", DESKTOP), ("mobile", MOBILE)):
                for theme in ("dark", "light"):
                    filename = names(view)[f"{size}-{theme}"]
                    try:
                        await prepare(page, url, theme, viewport)
                        for code in scripts(view):
                            await page.evaluate(code)
                        await wait_for(page, view, fully=viewport == DESKTOP)
                        await asyncio.sleep(0.4)
                        mark_loaded = await page.evaluate("""(async () => {
                          const mark = document.querySelector('img.brand-mark');
                          if (!mark?.currentSrc || new URL(mark.currentSrc).origin !== location.origin) return false;
                          try { await mark.decode(); } catch { return false; }
                          return mark.naturalWidth > 0;
                        })()""")
                        if not mark_loaded:
                            raise CaptureSkipped("the same-origin console brand mark failed to load")
                        (SHOTS / filename).write_bytes(await page.shot())
                    except CaptureSkipped as problem:
                        # An older file is left alone, and named, rather than passed off as new.
                        skipped.append(f"{filename}: {problem}")
                        print(f"  skipped {filename}: {problem}", flush=True)
                        continue
                    written.append(filename)
                    print(f"  {filename}", flush=True)
    finally:
        chrome.close()
    return written, skipped


def optimise(filenames: list[str]) -> None:
    if shutil.which("optipng") is None:
        print("optipng is not installed, so the PNGs were left as Chrome wrote them")
        return
    for name in filenames:
        subprocess.run(["optipng", "-o2", "-quiet", str(SHOTS / name)], check=False)


def serve(environment: dict, port: int) -> subprocess.Popen:
    process = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "biflok.api:create_app", "--factory",
         "--host", "127.0.0.1", "--port", str(port)],
        cwd=SERVER, env=environment, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    for _ in range(120):
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=2) as response:
                if response.status == 200:
                    return process
        except OSError:
            pass
        if process.poll() is not None:
            raise SystemExit("the API stopped before it answered /healthz")
        time.sleep(0.5)
    process.terminate()
    raise SystemExit("the API did not answer /healthz")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--only", action="append", default=None, metavar="VIEW",
                        help="capture only this view (repeatable)")
    parser.add_argument("--skip-build", action="store_true", help="reuse web/dist as it is")
    parser.add_argument("--keep", action="store_true", help="leave the container and the API running")
    arguments = parser.parse_args()

    refuse()
    require_local_docker()
    views = tuple(view for view in VIEWS
                  if arguments.only is None or view.name in arguments.only)
    if not views:
        raise SystemExit("no view matched --only")
    SHOTS.mkdir(parents=True, exist_ok=True)

    password = secrets.token_urlsafe(24)
    secret_key = base64.urlsafe_b64encode(secrets.token_bytes(32)).decode()
    username, admin_password = "demo", secrets.token_urlsafe(18)
    name = free_name()
    address = free_address()
    port = free_port()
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
        "BIFLOK_WEB_ROOT": str(WEB / "dist"),
        "BIFLOK_SECURE_COOKIE": "false",
        "BIFLOK_ADMIN_USER": username,
        "BIFLOK_ADMIN_PASSWORD": admin_password,
        "BIFLOK_TIMEZONE": "Europe/Copenhagen",
    }

    print(f"starting {name} on {address}:{PG_PORT}", flush=True)
    start_database(name, address, password)
    api_process = None
    try:
        wait_for_database(name)
        print("migrating the disposable database", flush=True)
        migration(environment)
        if not arguments.skip_build:
            print("building the console", flush=True)
            build_console()

        print("serving the console", flush=True)
        api_process = serve(environment, port)
        base = f"http://127.0.0.1:{port}"
        api = ConsoleAPI(base)
        session = api.sign_in(username, admin_password)

        print("seeding synthetic fixtures", flush=True)
        seed_person(api, "ana", "Ana Example", username)
        seed_person(api, "bo", "Bo Example")
        seed_settings(api)
        seed_channels(api)
        seed_reminders(api)
        seed_accounts(api)
        dsn = f"postgresql://postgres:{password}@{address}:{PG_PORT}/postgres"
        ids = asyncio.run(seed_database(dsn))
        ids.update(seed_hive(api, dsn))
        ids.update(seed_wave2(api, dsn))
        print(f"  fixtures ready: {', '.join(f'{key} {value}' for key, value in ids.items())}",
              flush=True)

        print("capturing", flush=True)
        written, skipped = asyncio.run(capture(base, session, ids, views))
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
            removed = remove_database(name)
            print(f"{name} removed: {'yes' if removed else 'NO — check docker ps -a'}", flush=True)
            if not removed:
                raise SystemExit(f"could not verify removal of container {name}")

    if written:
        print("optimising the PNGs", flush=True)
        optimise(written)
    print(f"{len(written)} screenshots written to {SHOTS.relative_to(REPOSITORY)}", flush=True)
    if skipped:
        print(f"{len(skipped)} not captured, left as they were:", flush=True)
        for line in skipped:
            print(f"  {line}", flush=True)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
