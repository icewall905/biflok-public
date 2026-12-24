# Biflok

**Many minds. One purpose.**

![Biflok banner](docs/brand/github-social.png)

Biflok is a self-hosted assistant for web chat, Home Assistant Assist and Matrix. It
runs a FastAPI API and background worker with PostgreSQL and pgvector. Its React
console gives each household member access to their own reminders, saved research
and connected accounts. Administrators manage assistant profiles, devices and
delivery settings.

Biflok is the planned successor to the Mycroft n8n workflows. See the replacement
plan and rollout checklist for what
has been qualified and which household cutover gates remain open. The [colony
architecture](docs/colony-architecture.md) covers missions, policy and the remaining
runtime work.

## What you can do

| Task | Where to start |
| --- | --- |
| Ask a question or talk hands-free | **Chat** or **Home → Talk** |
| Start public research and reopen the saved answer with sources | **Planner → Research**, or **Research in background** in Chat |
| Set a named cooking timer or manage recurring reminders | Voice, **Planner → Reminders**, or **Monitoring → Delivery queue** for administrators |
| Connect PantryNanny to find recipes, check stock, or update shopping and meal plans | **Connections → Connected accounts** |
| See a parcel's tracking timeline or run a standing watch | **Planner → Packages → History** or **Hive → Automations** |
| Create, pause, inspect or undo a household automation | **Hive**, chat ("add Bilbasen to my daily auto-search"), or the `/mcp` endpoint |
| Preview sound clips or replace a recording | **Media → Animal sounds** |
| Read, write and send mail, and let Postmaster triage and answer it | **Mail** — see [Mail](docs/mail-triage.md) |
| Plan the household's week and who does what | **Planner → Week** — see [Week Desk](docs/week.md) |
| See what happened in the house, and be told about it | **Home Assistant → House** — see [The house](docs/house.md) |
| Log food, training and wellbeing, and get coached by Hale | **Health** — see [Health](docs/health.md) |

![Planner Research showing a new question form and saved results](docs/screenshots/planner-research.png)

*See reminders, speaker fallback, connected accounts, and more in the [console screenshot gallery](docs/console.md#screenshots). The screenshots use fixture data.*


## The Hive: bees, automations and changes

The Hive gives each household member a small staff of **bees** and a safe way to run recurring
or triggered work. Wave 2 seeds ten editable built-in agents (Biflok, Home, Researcher, Monitor,
Archivist, Planner, Kitchen, Media, Homelab and Worker) on top of the brand role templates
(`speaker` and `verifier` stay team/colony roles), with named tool packs, a guided agent builder,
model-free **probes** with a `notify.decide` ping decision, a household **board** with agent life
journals and board turns, **deep research** reports with citations, **teams** that debate and
review as board transcripts, **pets** that pick daily activities and evolve their personality
within drift limits, and a live SSE event stream for the console. An automation names one bee, a
trigger (schedule, manual, webhook or team), a condition (change, match or always), an
instruction and a delivery choice. Watch tools, the new console pages, chat and MCP all read and
write the same automations, so voice phrasing and existing watches keep working.

Every change is attributed and revertable. The **Changes** feed shows the author, reason and
diff, with **Undo** writing a new revision rather than rewriting history. Prompts are data too:
admins can override built-in prompt keys under **Settings › Prompts**. The seeded daily
what-changed digest and morning brief are ordinary Planner/Sentinel automations with protection
and the same delivery the old loops used.

Safe defaults apply throughout: a five-minute schedule floor and daily caps, per-run budgets,
optimistic concurrency with conflict results instead of overwrites, three-failure auto-pause,
Pause all, encrypted webhook secrets, untrusted web/mail/webhook content treated as evidence,
and the Coordinator as the only default bee with `hive.write`.

See [The Hive](docs/hive.md) for the full user guide, including MCP, the wave 2 agents, probes,
board, research, teams, pets, live events and the action/guardrail model.

<!-- screenshots: Claude — Hive overview, automation detail, bees, changes feed, prompt settings; wave 2: agent builder, probe editor, board, research report, team run, pets, live flow view -->

## The Desktop app

Desktop Bee is a Linux companion for KDE Plasma: it lives in the system tray, answers questions
about what is on your screen, and drives the mouse and keyboard when you allow it for that turn.
While it watches, it writes short notes about what you are doing, and those notes stay in a local
SQLite database on this machine; Biflok keeps neither them nor any frame. A Biflok API token with
the additive `can_desktop` flag signs the app in, the token is held in the Secret Service rather
than in a config file, the screen and the input come from one xdg-desktop-portal session
(ScreenCast plus RemoteDesktop), and every action passes a local gate that refuses private
windows, secrets and session-level key combinations before anything runs. The app is `desktop/`;
the Biflok side is `server/biflok/desktop/`, with the `/v1/desktop` WebSocket, the turn loop, the
observer, the speech routes and the `desktop` settings group.

### Install Desktop Bee

You need KDE Plasma 6 on Wayland, [`uv`](https://docs.astral.sh/uv/), and a Biflok server with
the Desktop bee deployed.

1. Install the system packages (Ubuntu/Kubuntu names):

   ```bash
   sudo apt install python3-gi gir1.2-gstreamer-1.0 gir1.2-gst-plugins-base-1.0 gstreamer1.0-pipewire libportaudio2
   ```

2. Get the code and run the installer. It creates the app's environment and adds Desktop Bee to
   your application launcher (`--autostart` also starts it when you log in):

   ```bash
   git clone https://github.com/icewall905/biflok.git
   biflok/desktop/packaging/install.sh --autostart
   ```

3. In the Biflok console, open **Settings › API tokens**, choose **Limited**, tick
   **Desktop app**, create the token and copy it.
4. Start **Desktop Bee** from the launcher. Click the bee in the system tray, open **Settings…**,
   enter your Biflok address and paste the token.
5. The first start asks KDE for permission to share the screen and control input. Allow it once;
   KDE remembers the choice.

Click the tray bee to show or hide the window. Default shortcuts: `Meta+Shift+B` shows or hides
the window, `Meta+Shift+Space` (hold) talks, `Meta+Shift+Escape` stops. You can change them in
System Settings › Shortcuts. To update, run `git pull` and the installer again. To remove it, run
`install.sh --uninstall`.

On a large or ultrawide screen, raise **Settings… › Screen capture › Frame size** so the bee can
read small text, and lower **Capture rate** if you want fewer frames. To use it as a general
assistant, pick its tools in the console under **Settings › Desktop Bee**. To get reminders on
your computer, add a **Desktop Bee** channel under your person's **Notifications**.

See [Desktop Bee](docs/desktop-bee.md) for the full guide: shortcuts, privacy blocklist and kill
switch, what is stored where, modes, settings and the command line.

## Run the development API

Copy `deploy/.env.example` to `deploy/.env` and restrict access to that file.
Generate independent values for `POSTGRES_PASSWORD`, `BIFLOK_API_KEY`, and
the initial `BIFLOK_ADMIN_PASSWORD` (at least 16 characters). Configure
`BIFLOK_PRIMARY_URL` and `BIFLOK_PRIMARY_MODEL` for an
OpenAI-compatible chat backend. The backend URL should include its API root,
usually `/v1`. Set the fallback URL and model together to enable a second backend.

Set `BIFLOK_PRIMARY_MAX_STREAMS` and `BIFLOK_FALLBACK_MAX_STREAMS` to the number
of simultaneous requests each endpoint allows per Biflok process. Both default
to 1, and a shared URL uses the lower limit. Administrators can override the
endpoints, credentials, and limits under **Settings › Models & runtime**.
The API applies the saved overrides immediately and the jobs worker reloads
them periodically for standing tasks.
Live conversation turns come first. Bees, agents and standing tasks may use at
most one fewer stream than an endpoint allows, and wait up to 20 seconds for a
live turn to finish before each model request. A request that has waited that
long goes on with one stream; the next request waits again. On an endpoint with
one stream, background work starts only when no turn is live or after that full
wait. Background work that a live turn runs itself, such as an automation dry
run or a board mention, counts as part of the turn and does not wait. The stream
reservation is per process. The jobs worker also learns about live turns in the
API from a shared Postgres advisory lock and waits for them the same way, so
this needs no extra setting. A fallback with the same
URL as the primary is skipped, because it waits in the same queue. Biflok still
retries the primary. A voice stream that sends nothing, not even reasoning, for
6 seconds fails over to the next backend while the room is still waiting.
A primary capacity of 3 allows the assistant to delegate up to two
independent assignments in a turn while it continues its own work. The agents
use the caller's existing tools and permissions, share the turn's tool budget,
and report back to the assistant for one final reply.

**Settings → Models & runtime → Background replies** controls the first progress
message, voice handoff, and the overall reply limit. Set **First progress message
after (seconds)** to 7 to wait seven seconds, or 0 to disable progress messages.
The shipped default is 2.5 seconds when there is no saved override. Matrix uses
notices in the original room, and the console shows progress in the conversation.
**Standing task limits** on the same settings page caps each scheduled watch's
runtime, model output allowance, and tool calls.

```bash
cd deploy
docker compose build biflok
docker compose up -d --wait
```

Open `http://127.0.0.1:5992` and sign in as the configured administrator.
In **Conversation lab**, enter an utterance and inspect its waterfall. Use
**Assistants → Shared instructions** to edit the shared system prompt and manage
revisions. In **Monitoring → Turns**, open a turn to view its timestamp, trace
waterfall, and metadata. Use **Copy ID** or
**Copy link** to refer someone with console access to the same turn. The search
box above the list searches turns when you apply the filter: **Match** defaults to
**Input message** and can be switched to **Output message** or **Tags**, where
tags are each turn's source, outcome and saved request context. **Load older
turns** keeps the active search. `GET /admin/api/traces?search=<term>&scope=input`
exposes the same filter, with `scope` set to `input`, `output` or `tags`. **Standing
task runs** in Conversation lab opens the log with the `agent` source selected.
The source filter searches across the retained log before pagination.

Turn storage retains timings and outcomes for the configured retention period.
Select **Save messages in the turn log** before a lab test to retain its
input, reply, progress messages, and diagnostics for the same period. Set
`BIFLOK_TRACE_RETAIN_MESSAGES=true` to retain that detail for all calls,
including API and satellite turns. The administrator-only detail view includes
request context, configured model names, routing decisions, and bounded tool
outcomes. With retention off, the latest test messages are still available
in the open lab session.

Mark a turn for a later look with the **Mark for follow-up** button in
**Monitoring › Turns** or the **Follow-up** card on an open turn, where you can add an optional comment
of up to 1000 characters; the same card edits or removes the mark. Marked turns
are listed by the **Only turns marked for follow-up** filter in Monitoring › Turns, with
their comments. `GET /admin/api/followups` returns every mark for an agent or
script, including the turn id and time, source, outcome, duration, the saved
input and output, the comment and who marked it. `PUT /admin/api/traces/<id>/followup`
with `{"comment":"..."}` marks or updates a turn and `DELETE` removes the mark.
Marks disappear with their turn when retention prunes it. The assistant can mark too: "Mark that
for follow-up" (optionally with a reason, "…, the light stayed on") marks the turn just
before it from the same conversation, satellite, device or person within 15 minutes, with
no model call; the `followup.mark` tool does the same when the request is worded freely.

**What happened?** on an open turn sends that turn's saved log — timing, stages,
retained messages, request context, configured models and diagnostics — to the
configured primary model, or its fallback, and asks for a plain-language
explanation. It points out anything that may not have worked, says what to
check, and names the parts it cannot judge when messages were not retained.
The explanation appears in the console only and is not stored;
`POST /admin/api/traces/<id>/explain` returns the same text and the model that
wrote it.

`GET /healthz` checks database-backed service readiness. `POST /v1/converse`
accepts `{"text":"Hello"}` and requires `Authorization: Bearer <BIFLOK_API_KEY>`.
Use the **Assistant** selector in **Conversation lab** to try Mycroft or
Bob, or pass `"assistant_id": "mycroft"` or `"assistant_id": "bob"` to the API.
Omitting the field uses the existing revision-backed assistant. The two
profiles use the speaking styles and examples from the published n8n
`mycroft-v2-chat` workflow. They run locally in Biflok using its configured
model and tool policy.

Open **Assistants → Profiles** to create a profile from scratch, duplicate an existing
profile, or start with the original Mycroft or Bob template. The writing
guide can add identity, voice, behavior, boundaries and examples to the
editable system instructions. Preview a reply from the unsaved draft before
saving. Saving makes the profile available in the agent selector and to API
clients. Edits to Mycroft and Bob keep their existing IDs.

Under **Settings › Device control**, save a Home Assistant connection,
choose **All entities**, **Whitelist**, or **Blacklist**, and enable control.
Authenticated administrators can then issue direct on/off, open/close, and
lock/unlock commands in **Conversation lab**. Use an entity name or
ID and give one command at a time. Biflok checks the observed state before
confirming a change. List rules apply to the named entity. Home Assistant
can run related automations and groups. Designer previews do not dispatch device commands. The authenticated
`/v1/converse` endpoint inherits the saved device policy for supported controls.

With `BIFLOK_CONVERSATION_ROUTING=true`, direct commands still use their
existing deterministic handlers. Other turns receive routing guidance from
the catalog, with model classification on ambiguous and mixed requests.
Use `BIFLOK_FAST_PATH_MODE=active` to run supported deterministic matches
through their existing tool and access checks. Incomplete targets and
qualified scheduling requests fall through to the conversation model.
Set `BIFLOK_WEB_SEARCH_URL` to a SearXNG base URL to offer a read-only
public search tool independently of the general tool loop.

Set `BIFLOK_ROUTING_SHADOW=true` on an isolated test deployment to observe
the preview router on incoming JSON and SSE turns, including turns handled
by the deterministic handlers. Shadow records the lane, classifier outcome
when available, and candidate operation in the turn trace. It excludes
utterances, targets and identity, and leaves reply generation and tool
dispatch with the normal path. It uses the preview classifier only if
`BIFLOK_ROUTING_LLM=true` is separately configured. The observation runs
alongside the reply and may delay JSON completion or the terminal SSE
event by up to the remaining 2.5-second observation budget.

The conversation lab and Assist streaming clients receive progress as
ordinary SSE `delta` events with `phase: "progress"`, followed by answer
deltas and a terminal event. A slow turn produces its first progress update
after about one second, with updates during tool retries and extended waits.
Assist can begin speaking before the turn finishes when the selected TTS
engine and satellite support streaming playback. The console keeps the last four
completed exchanges for follow-ups until you start a new conversation.
Deploy behind TLS and set `BIFLOK_SECURE_COOKIE=true` when binding outside
loopback. PostgreSQL uses a named volume and has no published port.

## Checks

Run these before handing in a change; each exits non-zero on a problem.

```bash
tools/check_all.sh                          # everything below plus Desktop Bee, Android and private values
cd server && uv run --with pytest pytest -q  # the server suite, skipping the database tests it cannot reach
tools/test_databases.sh 4                   # all of it, with a throwaway PostgreSQL per shard
cd server && uv run --with mypy mypy        # the routing and the conversational modules, see [tool.mypy]
cd server && uv run --with mypy mypy biflok/routing   # one package only
cd web && npm run build
```

The type check covers `biflok/routing` and the modules a turn runs through
(`conversation`, `pipeline`, `fast_path`, `identity`, `llm`, `notify`, `hold`).
The `[tool.mypy]` block in `server/pyproject.toml` lists them as `files`, so the
plain command needs no arguments, and it keeps the typing debt of the modules the
check does not cover out of the way. A third-party package without stubs is not a
finding; `ignore_missing_imports` keeps those quiet. mypy is not a server
dependency, so `--with mypy` fetches it for the run.

## Logs for coding agents

The read-only log API on `/agent/api` lets an agent read turns, jobs and
failures over HTTP instead of over SSH and SQL. Create a token under
**Settings › API tokens**: name it, choose its access, and copy the secret when
it appears, because it is never shown again. A Basic account may create only a
limited token. Revoking one refuses its holder on the next request.

Two scopes exist. **Full** reads every household member's logs, the way an
administrator does, and only an administrator can create one. **Limited** reads
only the person the account is linked to, with that person's message text, and
is the only kind a Basic account may create. Limited tokens match turns through
the person recorded in the retained request context, so they find no turns
while `BIFLOK_TRACE_RETAIN_MESSAGES` is off.

`BIFLOK_AGENT_TOKEN` is the deployment's own bootstrap token: set it to a value
of at least 24 characters in `deploy/.env` for full-scope access before anyone
has signed in, or leave it blank. Both kinds are separate from
`BIFLOK_API_KEY` and from console sessions: they read logs and nothing else,
with one exception. `DELETE /agent/api/turns/{id}/followup` clears a turn's
follow-up mark once an agent has dealt with it. It needs a stored **full** token
with **Allow writes** (`BIFLOK_AGENT_TOKEN` and limited tokens get 403), answers
404 when the turn was not marked, and every call is written to
`api_token_audit` as `agent_api.followup.clear`.

```bash
TOKEN=...   # the secret from Settings › API tokens, or BIFLOK_AGENT_TOKEN
curl -s -H "Authorization: Bearer $TOKEN" https://biflok.example/agent/api/overview?format=text
curl -s -H "Authorization: Bearer $TOKEN" "https://biflok.example/agent/api/turns?limit=20&format=text"
curl -s -H "Authorization: Bearer $TOKEN" "https://biflok.example/agent/api/turns?search=office&scope=input"
curl -s -H "Authorization: Bearer $TOKEN" https://biflok.example/agent/api/turns/1234
curl -s -H "Authorization: Bearer $TOKEN" https://biflok.example/agent/api/errors?format=text
curl -s -H "Authorization: Bearer $TOKEN" "https://biflok.example/agent/api/followups?format=text"
curl -s -X DELETE -H "Authorization: Bearer $TOKEN" https://biflok.example/agent/api/turns/1234/followup
```

| Route | Returns |
| --- | --- |
| `GET /agent/api` | the routes below, which also confirms the token |
| `GET /agent/api/overview` | release, database, assistant revision, settings flags, the last day's turn, latency and failure counts, and whether recall by meaning is on |
| `GET /agent/api/turns` | turns newest first with input, reply, person, assistant, source, outcome, route and latency; `search=`, `scope=input\|output\|tags`, `source=`, `outcome=`, `silent=true\|false`, `route_reason=`, `before=`, `since_hours=`, `limit=` |
| `GET /agent/api/turns/{id-or-uuid}` | one turn with its stage waterfall, retained messages, request context and follow-up mark |
| `GET /agent/api/followups` | turns marked for follow-up, newest mark first, with the marker and comment (full scope); `limit=` |
| `DELETE /agent/api/turns/{id}/followup` | clears that turn's follow-up mark: 204, or 404 when it was not marked (full token with Allow writes; audited) |
| `GET /agent/api/errors` | failed turns, uncertain or stuck tool actions, failed notifications and failed watch runs, `since_hours=` |
| `GET /agent/api/jobs` | timers, reminders and intentions with their notification state; `status=`, `owner=` |
| `GET /agent/api/actions` | the tool-action ledger; `status=` |
| `GET /agent/api/watches` | standing-watch runs with their watch title; `outcome=` |
| `GET /agent/api/mail-triage/items` | [mail-triage](docs/mail-triage.md) item summaries, newest first, never a body excerpt; `since_hours=`, `limit=`; the owner's limited token only |
| `GET /agent/api/mail-triage/overview` | mail-triage counts, categories, timeline, top senders and attention list; `range=24h\|7d\|30d`; the owner's limited token only |
| `GET /agent/api/mail/sent` | messages Biflok sent, newest first; `limit=`; no body excerpt or instruction; the owner's limited token only |
| `GET /agent/api/memory-events` | memory curation events; `kind=` |
| `GET /agent/api/health/routines` | health routine runs newest first with status, reason and `trace_id`; scoped to the token's person when limited; `since_hours=`, `limit=`, `before=` |
| `GET /agent/api/health/errors` | failed health routine runs and routines whose last HealthHub run stored an error; scoped to the token's person when limited; `since_hours=`, `limit=` |
| `GET /agent/api/health/profiles` | per-person health connection status (`healthhub_connected`, `lifehub_connected`) with no secrets; limited tokens read only their own person |

Mail triage is readable here too: `GET /agent/api/mail-triage/items?since_hours=24&limit=50`
and `GET /agent/api/mail-triage/overview?range=24h`, and `GET /agent/api/mail/sent` lists
what Biflok sent without body excerpts or Postmaster instructions. Mail is private to its
owner: a **limited** token sees only its linked person's mail and never a `body_excerpt`, and
a **full** token, which acts for no one, gets 403. In the other logs a full token still sees
that a mail turn, run or alert happened, with its timing, outcome and delivery state, but its
words are replaced by a `[hidden: …]` note. The same triage data is exposed as the Hive
actions `mailtriage.overview` and `mailtriage.items` (read) and `mailtriage.correct` and
`mailtriage.rerun` (write), for the caller's own mail only. The write actions work from
chat, not over a token (writing needs a full token, which owns no mail); they need a one-line
`reason`, and neither can mark mail read/unread or apply a decision — those stay in
the console. The **Mail** pages in the console and the Android app read and send mail from
the person's own IMAP/SMTP accounts, and adults can ask the assistant in chat, voice or a
Matrix reply to an alert to answer a mail (the server chooses reply recipients); see
[Mail](docs/mail-triage.md).

`?format=text` prints a compact log for `/agent/api`, `/overview`, `/turns`, a
single turn and `/errors`; everything else is JSON. A listing clips each
turn's input and reply at 1000 characters so one page stays readable; the
single-turn route returns the full retained document. Message text appears only
for turns recorded while messages were retained
(`BIFLOK_TRACE_RETAIN_MESSAGES`), and the log is pruned after
`BIFLOK_TRACE_RETENTION_DAYS`. A turn whose text was not retained still shows
its timing, stages and outcome.

A full token is not less privileged than an administrator: it reads every
household member's turns, tool arguments and results, reminder text and watch
summaries. Treat it as an admin credential and revoke it when it leaks. A
limited token exposes its own person's data and nothing else; it is the right
kind to hand to an agent working on that person's behalf. The routes are listed
in the public OpenAPI document at `/docs`; the data behind them is not.

## MCP server

Biflok serves a Model Context Protocol server at `/mcp` (JSON-RPC 2.0 over streamable
HTTP, JSON replies only). It is generated from the Hive action registry, so agents
can read and change bees, automations and prompts with the same schema validation,
optimistic concurrency, revisions, guardrails and attribution as the console. The
supported protocol versions are `2025-06-18`, `2025-03-26` and `2024-11-05`.

Authenticate with an API token from **Settings › API tokens** as a Bearer header.
A token without `can_write` sees the read tools only; writes need a full token
created with `can_write` enabled, which acts as the owner/administrator. Limited
tokens never allow writes. The deployment's static `BIFLOK_AGENT_TOKEN` is accepted
for read-only MCP calls. Every MCP tool call is recorded in `api_token_audit` with
redacted arguments and a redacted result summary.

```bash
claude mcp add --transport http biflok https://biflok.example/mcp --header "Authorization: Bearer <token>"
```

Replace `<token>` locally; never commit a token or put one in documentation. The
server's `initialize` instructions tell agents: "Read `hive.overview` first; always
`get` before `update`; pass `base_rev` and a `reason`." `tools/list` exposes the
`hive.*` verbs with `readOnlyHint` set, and results are capped at 40,000 characters.
A stale `base_rev` returns a tool result containing the conflict (`conflict`,
`rev`, `updated_by`) with `isError` true; validation errors and guardrail refusals also
come back as tool results with `isError` true. Agents cannot reach the protected
settings covered by guardrail G1 through MCP.

## Home Assistant

See the [Biflok integration](ha-integration/README.md) for setup and the
test-pipeline workflow. The custom component is published at
[example/biflok-home-assistant](https://github.com/example/biflok-home-assistant),
so HACS can add it as a custom repository; the console also serves it as a zip. The authenticated `GET /v1/info` endpoint lists the
available assistants and streaming capability. For streaming, send
`Accept: text/event-stream` to `POST /v1/converse`. The server sends `delta`
events with text and ends the turn with `done` or `error`. A `done` event
includes the turn and trace identifiers. A partial response is never
restarted on the fallback model.

The optional authenticated `/v1/bridge` WebSocket holds selected Assist
entity states in memory. Connections refresh the snapshot, and disconnecting
removes it. The bridge does not dispatch device commands.

## Sign-ins

In **Settings › Sign-ins**, an administrator can generate a single-use,
24-hour link for a Basic or Full account, and change an existing account's
access or linked person at any time. Full accounts have administrator access,
and Biflok keeps at least one active Full account. Basic accounts open
**Home**, where they can navigate to their personal settings, jobs and Planner.
Signed-in users can preview sounds in **Media → Animal sounds**.

An account's person is its `console_user` identity in **People**; link it from
either page. A linked account's Me pages and Conversation Lab turns resolve to
that person, whose Home Assistant identities (`ha_user`, `ha_person`,
`speaker_id`) stay in **People**. Account names and person keys can differ. The
person must be enabled for self-service access. A new Basic account gets a
private person profile when its invite is accepted, unless an administrator has
already linked its username. Household records, delivery settings, permissions,
system settings and traces are managed by administrators.

## Settings and the integration archive

The console’s **Settings** tab holds the Home Assistant URL, an access token and
its TLS preference, and offers the integration for download.
`GET /admin/api/settings` returns the masked section, the model endpoint
settings and the Biflok API key the integration needs. `PUT` and `POST` on
`/admin/api/settings/home-assistant` save and test the connection, and
`GET /admin/api/settings/revisions` lists the saved snapshots. A saved token is
encrypted with `BIFLOK_SECRET_KEY`; without that key the URL still saves and a
token save returns 409. The revision API exposes metadata only.

Under **Model endpoints**, configure the URL, model, key, and concurrent stream
limit for each endpoint, with optional fallback and a model request timeout.
**Restore deployment defaults** removes the saved overrides. Model keys use the
same encrypted storage as Home Assistant tokens.
**Check primary model** and **Check fallback model**
check the configured model’s presence in the backend catalog and display
response latency. The check uses `GET /models` and sends no chat prompt.

`GET /admin/api/integration.zip` streams `custom_components/biflok` and its
README from the image’s `ha-integration/` copy, named after the manifest
version. Extract it into the Home Assistant configuration directory and restart.
For HACS, add the public [Biflok integration repository](https://github.com/example/biflok-home-assistant)
as a custom repository in the Integration category.

## Routing preview and replay

For a Biflok-first Home Assistant connection, turn off **Prefer local
intents** in the Biflok integration options. On an Assist pipeline that
selects Biflok, turn off the pipeline's local-first setting as well if it
is present. These settings are scoped to the Biflok entry or selected
pipeline.

`BIFLOK_FAST_PATH_MODE` controls deterministic matching on `/v1/converse`.
`off` bypasses it. `shadow` records recognized operations in the trace and
leaves the normal model response in place. `active` can answer a state read
from the caller's bound snapshot or use Biflok's own timer and reminder
queue. Scheduling still requires the tool flag and caller policy. The
fast path generates no Home Assistant service requests. Unmatched text
uses the model. Enable active routing for household callers after the
independently labelled parity gate.

The **Assistant** screen includes a routing preview. It shows the expert,
capabilities, and any proposed direct intent without handing the result to
device tools or the conversation API.

```bash
npm ci --prefix web
python3 tools/import_mycroft.py --workflows ../workflows
python3 tools/replay_routing.py --seed eval/local/mycroft-routing-seed.json
```

The importer reads redacted workflow exports and stores its result in
`eval/local`. The output contains private household configuration and remains
local. The replay defaults to the tracked synthetic cases in
`eval/routing_cases.json`. These cases validate routing behavior, with household
parity evaluated against a separately labelled corpus.

For an authorized, labelled household corpus under `eval/local`, run
`python3 tools/replay_routing.py --compare-mycroft --corpus eval/local/household.json --seed eval/local/mycroft-routing-seed.json`.
Each case has an `input` object and `expected` and `mycroft` objects. For example:

```json
{
  "input": {"text": "Pause"},
  "expected": {"expert": "media", "capabilities": ["media"], "operation": "media.pause"},
  "mycroft": {"expert": "media", "capabilities": ["media"], "operation": "media.pause"}
}
```

The corpus is an array of cases. Use the same label fields on both sides.
`expert` and `capabilities` are required. Include `operation` and `target` where
they were labelled. Use `verified_user_id` on a case with recorded authenticated
identity. The report uses case numbers, mismatched field names and aggregate
counts. The gate requires independently labelled silence and actionable
examples. It exits unsuccessfully if either group is missing or Biflok
scores below Mycroft in either group.

To include the configured classifier in that gate, add
`--configured-classifier` with the same `BIFLOK_PRIMARY_*` environment
settings as the approved Biflok model endpoint. This sends ambiguous
utterances to that endpoint. The report counts classifier outcomes and
fails the gate on an unavailable classifier or timeout. The default replay
runs offline.

For a sample with recorded routes and no independent labels, use
`--recorded-mycroft` with the same corpus and seed arguments. In that mode, each
case supplies `input`, `mycroft`, and `mycroft_path` (`fast`, `silent`, or
`specialist`). The report gives agreement counts by path. Use the labelled
comparison for the parity gate.

The admin API offers `GET /admin/api/routing/catalog` and
`POST /admin/api/routing/preview`. For an optional private preview environment,
mount an owner-only seed readable by the runtime user and set
`BIFLOK_ROUTING_SEED` to its path in the container. Enable schema-constrained
classification on ambiguous previews with `BIFLOK_ROUTING_LLM=true`.

The private seed maps named fixtures, areas, and speakers to configured targets.
The preview accepts an optional `area` in the request body as the caller's room.
Media previews can also accept `?bridge_id=<id>` to consult the selected Assist
snapshot. A named room takes precedence for room audio commands. For unqualified
transport, the preview checks active playback on the configured group, room
speakers, and cinema player. With a selected bridge, a media target must be
present in that snapshot. Regenerate the private seed to include its speaker map.

Front-door changes and personal notebook drafts require a verified principal.
The admin preview accepts utterances for diagnosis and treats any submitted
`user_id` as a hint. It reports when identity is required or a recipient could
not be resolved. A retracted message produces a withheld proposal.

The console shows the revision used for each preview. Use the authenticated
admin API to manage revisions:

- `GET /admin/api/routing/revision` returns the active expert and capability
  definition. Pass `?revision=0` for the process baseline or use a saved revision ID.
- `GET /admin/api/routing/revisions` lists recent saves and accepts a `before` ID
  for older entries.
- `POST /admin/api/routing/revisions` accepts
  `{"base_revision": 0, "definition": {"experts": {...}, "capabilities": {...}}}`.
  Edit the full definition returned by the GET endpoint and use the current
  revision ID as `base_revision`. The server returns 409 if another save wins
  first. Restore a previous definition by saving it as a new revision.
- Pass `?revision=<id>` to the preview endpoint to compare any saved revision
  with the active one using the same utterance.

Revisions store expert descriptions, iteration budgets and persona tails, plus
capability ownership, literal keyword phrases, examples and prompt fragments.
The preview uses descriptions, capability ownership, phrases and examples.
Iteration budgets and prompt text are stored for later conversation assembly.
Built-in capability keys and the `home` and `generalist` experts are required.
Built-in and imported keyword rules and the private workflow overlay come from
the running process. Compare revisions using the same build and overlay.

To check semantic routing, install the `routing` Python extra and run
`tools/replay_routing.py --embed-cache eval/local/embedding-cache --download-model`
once to populate the model cache using the synthetic corpus. Run again with
`--corpus eval/semantic_cases.json --embed-cache eval/local/embedding-cache`
to check semantic-only cases using the cached model. To run it in a
container, build with `BIFLOK_ROUTING_EMBEDDINGS=true`, mount the populated
cache, and set `BIFLOK_ROUTING_EMBED_CACHE` to its container path. At startup
Biflok loads the model from that cache with downloads disabled.

## Tool policy and replay

`python3 tools/replay_tools.py` evaluates routed tool and target matches,
authorization decisions, and the number of writes against disposable,
in-memory fixtures. Fixtures cover light, fan, vacuum and playback controls,
lock reads and changes, notebook and list appends, messages and broadcasts.
The fixture policy requires confirmation for lock changes and messages, lets
any identified resident broadcast, and simulates retries through the action
ledger.

Anyone the household has identified also gets `messaging.broadcast` in a real
turn: Biflok reads the satellites from the saved Home Assistant connection and
announces on every one that is not unavailable, naming the speaker as their
profile says ("Dad asks: …"). A room that refuses or times out is named back to
the speaker and the action is recorded unverified rather than applied, because
Home Assistant may still be speaking in that room. `announce_name` in a person's
preferences, on their own Assistant page and in the People console, sets that
name; the registry display name is the fallback, and only a verified or
recognised identity is named at all.

The admin API provides `POST /admin/api/tools/replay` for the same simulation
and `POST /admin/api/tools/read` for bounded arithmetic and reads from a
selected, currently connected Assist snapshot. For the read endpoint, use
`{"kind":"calculator.evaluate","expression":"3 * (4 + 2)"}` or
`{"kind":"ha.state","bridge_id":"your-config-entry-id","entity_id":"sensor.example"}`.
The selected snapshot supplies the entity allowlist.

The tool executor validates schema, actor, target, confirmation, and call
budget before dispatch. The PostgreSQL ledger reserves writes before the
provider is called. A previous reservation prevents duplicate dispatch,
including when an earlier provider call ended with an uncertain result.
Device-write providers stay in the fixture until the pilot gates pass.

## Tool execution in chat

`/v1/converse` runs a bounded tool loop when `BIFLOK_TOOLS_ENABLED=true`.
Without it the endpoint keeps the chat-only path exactly as before.

The loop offers the turn's registry to the model, validates every call through
the same policy and PostgreSQL ledger as the replay API, returns a redacted
result, and stops after `BIFLOK_TOOL_ROUNDS` rounds (default 4, maximum 8).
Results are capped at 4 KB and an exhausted budget gets an explicit spoken
fallback instead of an open-ended loop. A turn can only write as an identified
adult listed in `BIFLOK_TOOL_ADULTS` (comma-separated Home Assistant user ids)
and only to a target present in the referenced bridge snapshot. Everything
else is denied with a reason that appears in the trace waterfall.

Send `bridge_id` with the turn to bind it to a connected Home Assistant bridge
snapshot; reads of `ha.state` come from that snapshot, never from a REST call.
`GET /v1/info` reports whether tools are enabled. Token streaming still starts
with the first round, so a tool call only delays the text after it.

An identified adult also gets `reminders.create`: the model supplies the
message and a duration, and the server binds the owner from the authenticated
turn, so the call can only schedule for the speaker. The reminder is a durable
`jobs` row that the worker publishes to the inbox once due; it does not send a
notification yet. `GET /admin/api/jobs?owner=<person>` lets an admin read the
jobs that belong to a household person rather than to their own login.

## People and memory

Migration `0012_people` adds a registry for profiles, linked identities,
permissions, notification channels and preferences. Take and verify a database
backup before migrating an existing deployment. Open **People** in the admin
console to add profiles or import eligible legacy keys. The equivalent importer
is `python tools/seed_people.py` with the deployment's database and routing seed
configuration. The importer keeps legacy memories in their original scopes and
leaves notification settings alone. Review identities before permitting voice
access. Use **Speak as** in Conversation lab to try a person at a chosen trust
level. A linked sign-in speaks as its person in the lab. Administrators can
export a profile's registry data, jobs and memories, or erase its Biflok
profile and associated active records by typing its key.

Biflok looks up voice and account identities on the server. It excludes private
facts from shared-satellite, probable, unknown and other people's requests.
Explicit “remember” and “forget” commands use the resolved speaker. An explicit
memory starts private. Probable speakers' memory requests go to **Memory** for
review. The notification master switch controls delivery, and profiles can have
ordered Home Assistant targets with quiet hours.
**Scheduled help** is per person and off initially. It can publish a reminder
summary in the morning, a weekly learning count, and suggestions for routines
the curator observed on at least three distinct turns. Routine suggestions
wait in the Memory inbox for review.

An optional worker curator uses `BIFLOK_CURATOR_URL`, `BIFLOK_CURATOR_MODEL`
and, if needed, `BIFLOK_CURATOR_API_KEY`. It reads eligible utterances from a
short-lived queue and validates model responses before writing active or pending
memories. Configure only a backend approved for personal data. An optional
`BIFLOK_MEMORY_EMBED_CACHE` mounted into both services enables the local MiniLM
encoder and worker backfill. Biflok uses text search when vectors are
unavailable. To turn it on: build with `BIFLOK_ROUTING_EMBEDDINGS=true`, put the
model cache in the folder named by `BIFLOK_EMBED_CACHE_DIR`, which both services
read as `/embeddings`. The
worker then fills memories, turns, episodes and health documents; until it is done,
health search misses what is not filled yet. `GET /agent/api/overview` shows how far
it is. The scheduled curator preserves imported memories and never
retires an explicit item merely because it is old.

Use `python tools/trace.py <turn UUID or numeric ID>` with the deployment's
database configuration. Retained traces include the speaker decision, memory
record IDs and available routing, model and tool diagnostics.

## Voice ID enrollment

**People › Voice ID** enrolls a voice so a satellite recognises who is speaking,
and lists the voices the speaker-id backend already holds with their sample
count, seconds of speech, threshold and the Biflok person each one maps to. An
administrator records samples through a chosen satellite and person, adds the
last utterance as a sample, resets or deletes a voice, deletes one of its
samples, and runs calibration; the report appears before anything is applied.
Only administrators see the page, and it is backed by `/admin/api/voice-id`.

The backend URL and its token come from the speaker-id container's own
configuration. Enter them in **Settings › Voice ID**, together with the Assist
Speaker ID device whose enrollment sensor the page follows: they are saved as
the `voice_id` settings row, the token encrypted with `BIFLOK_SECRET_KEY` the
way the Home Assistant token is, and no view or response returns it. Until one
is saved, People › Voice ID says so and points back here. Start and stop go to
Home Assistant as `speaker_id` services, which keeps the satellite's spoken
guide while it records and lets the page follow the enrollment sensor on the
Speaker ID device. Listing the voices and deleting a single sample go straight
to the backend API, the only place that knows a voice's individual samples, so
the page names a sample by its number.

Home Assistant and the speaker-id backend are production. A recording is
audible in the room whose satellite runs it, so pick the satellite and the
sample count deliberately: ten samples is the default and 50 is the most.
**Stop** ends the recording early, and resetting or deleting a voice cannot be
undone.

## Provider adapters

`server/biflok/tools/providers/` supports Agent-Skills prompt material,
OpenAPI 3 documents, PostgreSQL functions and approved MCP reads.

Migration `0006_tool_sources` stores provider definitions, which are loaded at
startup. An admin lists them with `GET /admin/api/tool-sources` and installs or
removes them with `PUT` or `DELETE /admin/api/tool-sources/<name>`. The list
endpoint reports the sources, the registered tool ids and any per-source
error. A source that fails to build is reported and skipped rather than
stopping startup, and a configured tool may not shadow a built-in read tool.

Admins can also use **Settings › Tools** to add and edit sources,
disable them, or remove them. MCP selection shows the read tools approved in
deployment configuration. For OpenAPI and SQL, the editor accepts the
provider fields as JSON. The list shows registration errors and the IDs
the registry loaded. Saving an enabled MCP source runs discovery.

An OpenAPI source carries its document inline (up to 256 KB), a base URL, the
selected operation ids and the argument that names each write target. A SQL
source declares the function, its typed parameters, read or write access, its
target field and its role set; the function must already exist. Skills stay
prompt material: they contribute instructions, not tools.

### MCP read tools

Define server aliases in the API container's private `BIFLOK_MCP_SERVERS`
environment variable. For example, an entry in the private Compose env file
can look like this:

```dotenv
BIFLOK_MCP_SERVERS='{"catalog":{"transport":"streamable-http","url":"https://catalog.example/mcp","headers":{"Authorization":"Bearer replace-with-read-only-token"},"read_tools":["lookup_item"]}}'
```

Use `sse` with a legacy event-stream URL, or `stdio` with an absolute
`command` path and optional `args` for a trusted executable installed inside
the API container. For HTTP authentication, put headers in the private env
file and use HTTPS. Use a credential scoped to the approved read operations.
The admin API returns aliases and approved tool names; URLs, command lines
and headers stay in deployment configuration.

After restarting the API with the server alias, send this body to
`PUT /admin/api/tool-sources/catalog` with an authenticated admin session:

```json
{"kind":"mcp","server":"catalog","tools":["lookup_item"],"roles":["adult"]}
```

Biflok registers `mcp.catalog.lookup_item` if the server advertises the tool
with `readOnlyHint: true`. The deployment allowlist remains the authority for
which tools an admin can select. Discovery runs at startup and after a source
change. The source list reports missing or unavailable tools. Remove names
from the selection, or delete the source, to withdraw them. Calls validate
the advertised arguments and return structured data or text through the
shared tool executor. Conversation use still requires the separate tool-loop
flag and the existing caller policy.

Before rolling back to a release that predates MCP, remove the MCP source
definitions through the admin API while the current release is running.

## Offline evaluation

`python3 tools/eval.py` runs the routing suite against the built-in catalog and,
when present, the private overlay, plus the policy suite. It prints a summary
and gates on `eval/baseline.json`: any drop in routing or policy passes, or any
write on the noise and phantom set, exits 1. `--update-baseline` refreshes the
baseline, `--json` prints the report, and `--baseline` points at another file.

In the Assistant tab, open **Routing preview → Start draft** to edit
capability assignments, keywords, examples and instructions, or an expert’s
description, iteration limit and instructions. **Compare draft** shows both
routes for the same utterance against the revision you started from. It
leaves the stored revision intact and never executes proposed actions.

**Save routing revision** activates the draft for routing previews. If
another session saved a newer revision, the console keeps your draft open
and refuses the stale save. To restore an earlier configuration, use
**Show routing history → Load as draft**, compare it against the current
revision, and save it as a new revision. History also includes the baseline.

Use **Export draft** to download a definition for offline replay. **Import
draft** validates the JSON and opens it against the current revision. The
expert editor can clone an expert under a new ID. Reassign an expert’s
capabilities before removing it. Home and generalist are required.

To compare a draft against a labelled corpus offline, pass the routing
definitions as JSON. Use the `definition` object from
`GET /admin/api/routing/revision` for the base when comparing against a saved
revision. Omit `--base-config` for built-in defaults with any supplied seed.

```bash
python3 tools/replay_routing.py --base-config base.json --draft-config draft.json
```

The replay reports changed case IDs and fields, base and draft scores,
regressions and improvements. It exits 1 if any case regresses.

## Dashboards

`GET /admin/api/dashboards?days=7` aggregates stored spans into per-stage p50
and p95 latency, sample counts and error rates, plus a turn summary. The
console’s **Insight** tab renders it. Dashboard telemetry reports span names, timings,
and outcomes.

## Conversation tool selection

Biflok matches case-insensitive words and phrases in the current request
against each tool’s keywords and offers all matches to the model. For example,
a request to turn off a light and check the forecast can select both lighting
and weather. **Call details** in a retained turn lists the tools offered.
Provider tools can define explicit keywords in their binding, and otherwise
Biflok matches meaningful parts of their registered names. Every built-in tool
declares its own words in the module that builds it, and
`tests/test_tool_keywords.py` asks for each tool the way a person would speak
and fails when a phrasing reaches no tool at all.

In `keywords` and `decay` modes, selection works in layers. Each layer is recorded per tool in
the `route.tools` diagnostic (`reasons`: `keyword`, `capability`, `lease`, `core`, `home_reads`,
`intent`, `widened`), so you can audit a missed tool:

- **Keywords:** the request's own words, as above.
- **Capability:** the tool groups for the route's expert and capabilities (for example, `openings`
  offers the Home Assistant reads and scripts, `media` the music and Jellyfin tools, `timers` the
  timers and reminders). When the classifier was unavailable or overruled, the keyword router's
  capability patterns read the words instead, so a fallback turn still gets these groups and not
  every tool.
- **Core:** every routed turn that is not small talk is offered `date.calculate`,
  `calculator.evaluate`, `followup.mark`, and, for identified people, the memory, profile and
  preference writes.
- **Safety nets:** if the model calls a tool the caller may use but was not offered, Biflok widens to
  every tool the caller may use and runs the call in the same round, through every permission check.
  If a reply says no tool could do it ("I don't have a tool", "I can't check that", "with the tools I
  have") while a round is left, Biflok asks again once with every tool.

The optional **Keywords + 5-turn decay** selection (`tool_selection: decay`) keeps each
keyword- or capability-matched tool available for the next five turns in the same conversation, even
when those turns do not repeat its keywords. Direct and silent replies age the lease too.
A new keyword match or tool call refreshes it; merely carrying it forward does not. For
`light_control`, only a confirmed write refreshes the lease: refused, uncertain, unverified
and shadow calls do not. Leases are held in memory per conversation/device and are lost on
restart. Console chats generate a conversation ID and generate a fresh one on Restart;
clients that supply neither a conversation nor device ID get ordinary keyword selection
rather than a shared lease. A recognized speaker who drops to probable keeps the same
person's lease; verified callers, other people and anonymous namespaces stay separate.

A confirmed single-lamp on/off write also remembers its exact entity ID and confirmed
resulting state for the immediately following decay turn. A narrow follow-up such as "turn
it off", "turn it back on" or "reverse that" can therefore reuse that entity without a model
guessing from its name. "Back" and "reverse" use the opposite of the confirmed state.
Only one unconditional on/off request qualifies: groups, sweeps, sequences, mixed requests,
conditional or multi-clause requests, and follow-ups after a gap or expiry do not inherit a
target; their confirmed writes may refresh the lease but clear target context. Decay does not use
legacy history-based "do it again" or "you forgot …" resolution, so an arbitrary earlier
request cannot bypass those checks. Every write still rechecks the caller, allowed targets,
explicit request and saved Home Assistant policy. The existing `keywords` and `all` modes,
including their history-based forms, are unchanged.

The staged `light_control` adapter supports a single explicit on/off command.
It requires the general tool gate, an authorized adult caller, a connected
bridge exposing the target, an explicit `BIFLOK_TOOL_LIGHT_TARGETS` entry,
and permission under the saved Home Assistant policy. It checks the resulting
state and deduplicates writes. Enable it for live callers only after the
household write gates in TODO.md are met.

The separate `BIFLOK_SATELLITE_LIGHT_PILOT` setting optionally binds one
satellite and device ID to one physical light and its policy alias. It accepts
explicit on/off commands from Biflok Assist, checks the saved policy for both
IDs, and sends the service call to the physical light. The action ledger
attributes the command to the configured satellite. Clear this setting and
restart the API to end the pilot.

## Scheduled jobs

Use **Planner → Reminders** for personal schedules and delivery history.
Administrators can use **Monitoring → Delivery queue** to inspect and manage jobs. The Compose
worker claims due jobs and publishes them to the inbox in PostgreSQL.
Use the due-time presets for quick scheduling. The inbox supports owner,
kind and status filters, literal message search, and cursor pagination.
Each owner view shows totals and marks overdue jobs. Other owners’ inboxes
open read-only.

Authenticated API clients can create a job with `POST /admin/api/jobs`.
Send `kind`, `message`, a timezone-aware `due_at`, and an `idempotency_key` UUID.
Retrying the same request returns the original job. Using its key with a
different request returns 409. `GET /admin/api/jobs` lists the current user's
jobs and supports `limit` and `before` pagination. Reschedule pending jobs with
`POST /admin/api/jobs/<id>/reschedule` and `{"due_at":"..."}`, or cancel them
with `POST /admin/api/jobs/<id>/cancel`.

The list accepts `owner`, `kind`, `status`, and `search` alongside its cursor.
`GET /admin/api/jobs/summary` gives the owner’s totals.

The worker can reclaim a job after its lease expires. Inbox publication and
delivery status commit together. With the conversation tool loop enabled, a
configured adult can start a relative Biflok timer, list their pending timers,
and cancel one by ID. The speaker’s identity comes from the authenticated turn.
Biflok stores the timer in Jobs and delivers it to the inbox when due. Native
Home Assistant satellite timers remain a separate checkpoint.

`python3 tools/smoke_worker_restart.py` checks that invariant end to end. It
builds the API image from the working tree, renders the Compose worker command
into a throwaway project with its own PostgreSQL 17 container, schedules a
synthetic job, stops the worker across the due time, restarts it, and requires
exactly one delivered inbox entry and one attempt. The stack publishes no host
ports and keeps no volumes, and it is removed on exit including after a
failure, together with any image it built. `--image` reuses a built image;
`--kind timer` exercises a timer job, and `--keep` leaves the stack for inspection.

The three adapters and the decisions they still need are inventoried in
[docs/household-adapters.md](docs/household-adapters.md).

## Notifications

Under **Connections → Notifications**, set a default delivery route and add
channels in priority order. Supported destinations include a Home Assistant
notify service, Matrix room or direct message, speaker or area, Ntfy and Gotify.
**Send test** checks a saved, enabled channel when household notifications are
enabled. Speaker tests respect quiet hours, presence and the Home Assistant
blocklist. An agent's own notification comes from its
[own Matrix account](docs/hive.md#agents-on-matrix). A Matrix room uses the person's connected account, while a Matrix
direct message uses Biflok's shared bot.

Administrators enable delivery under **Settings → Speakers & household alerts**.
The worker records delivery attempts and outcomes. **Planner → Reminders** shows
recent occurrences and can record receipt or snooze an eligible delivered reminder.
**Monitoring → Delivery queue** shows delivery details and errors.

### Timers and reminders speak where they were asked

A timer or reminder created by voice carries its originating Assist satellite.
With **Ask for confirmation on the original speaker** enabled, the due announcement asks for a
reply on that speaker. A matched reply such as “Yep” or “On it” acknowledges the
occurrence. After no matched reply, Biflok can use the person's other notification
channels, such as Matrix.

Each person can enable **Fallback to all speakers if nobody confirms** in their
notification settings. Use **Exclude from all-speaker notifications** in the
household alert settings to keep specific satellites, such as children's rooms,
out of that fan-out. The separate **Play alerts without a confirmation prompt on every speaker**
setting also honors that exclusion list.

### Who reaches you, for what

Under **Notifications → Who reaches you, for what**, each person can give timers,
reminders, follow-ups, important mail and health messages their own ordered steps.
For example: first the speaker where I set it; no answer after 2 minutes, a Matrix
message; no answer after 5 more minutes, every speaker in the house. Steps can use
the room's speaker, every speaker, the phone, Matrix, Ntfy, Gotify, Desktop Bee or
the console inbox. **Fill in a suggested plan** gives a starting point.

A step that cannot deliver right now passes to the next step at once. Reasons
include no matching channel, quiet hours, the person being away, or Desktop Bee
being offline. For timers and reminders, answering stops the next steps. Tap
**Done** in the app or console, say “got it” to the speaker, or say yes when the
speaker asks. Other kinds can't be answered, so their later steps only serve as
fallbacks. A kind with no steps keeps the default channel and the priority order.
A schedule that names its own channel still goes there. The plan is stored as the
`reach_plan` person preference. Migration `0079` adds the escalation state on `jobs`.

## PantryNanny, mail and packages

Add PantryNanny under **Connections → Connected accounts** with the account's
device token. Biflok can read pantry stock, shopping items, saved recipes and
meal plans. A token with write access supports shopping and meal-plan changes.
For a recipe shopping request, Biflok can preview low or missing ingredients,
ask which to add, and confirm before posting. Say **PantryNanny** when you mean
its shopping list. An ordinary shopping-list request uses the household list.
A request such as “Find our tomato soup recipe” offers saved recipe search.

Mail watches bind their cursor to the mailbox, folder and IMAP UID generation.
A mailbox change establishes a fresh starting point for future arrivals. Under
**Planner → Packages → History**, you can see distinct tracking updates. A parcel
tracked before history was added starts with its last saved update.

## Animal sounds

Open **Media → Animal sounds** to search and preview the soundboard. An
administrator can replace a clip with an MP3 up to 5 MB or restore its bundled
original. Replacements persist across deployments and are used by Biflok
speakers. See [the catalog and credits](docs/animal-sounds.md).

## Music Assistant

Biflok plays music through the Music Assistant integration that Home Assistant
already runs, so it needs no second Music Assistant credential: the saved Home
Assistant token is what reaches the library and the speakers. **Settings ›
Music** holds the Music Assistant card and saves `PUT
/admin/api/settings/music-assistant`; it holds the switch, the player that means
"the whole house", one player per spoken room, the default endless-mix setting,
an optional whole-house starting volume, and the favourites the household asks
for by name.

The card fills itself from Music Assistant rather than asking for ids:
`GET /admin/api/music/players` lists the players with their groups, `GET
/admin/api/music/library?kind=playlists|artists|radio` lists a shelf of the
library, and `GET /admin/api/music/search?q=` searches everything a provider
holds. Each favourite is a name, its `library://…` uri and its kind, so "put the
dinner jazz playlist on" plays that exact playlist instead of whatever a search
would have guessed.

A turn gets `music.play`, `music.control` and `music.now_playing` when it uses
music words and the caller has household control permission.
`music.play` takes the words and an optional room, resolves a favourite, a uri
or a search result, and plays it on the configured player with
`music_assistant/play_media`; endless mix is that service's `radio_mode`, which
keeps choosing similar music after the first item. The tool waits for the player
to report that it is playing before it counts as applied, because Music
Assistant answers before the speaker starts. With no room, a voice turn plays in
the room it came from: the console's player for that area (`living_room` matches
a room saved as "Living Room"), else the Music Assistant player whose area it is,
such as the satellite's own speaker. Only "everywhere", "whole house", "all
speakers" and the like, or a turn with no room at all (Matrix), use the
whole-house player, and the whole-house starting volume applies only there. A
room with no player is refused rather than guessed, and the reply lists the
rooms that exist. Playback controls use state, volume or track readback before
reporting success. `music.now_playing` with no room reads every media player
that is playing or paused (Music Assistant, televisions, Cast, Jellyfin; never a
satellite reading out an answer), the turn's room first. The `<house>` block's
media line lists the same players and is rebuilt at turn time from the
five-second now-playing snapshot.

## Backups

[`deploy/backup`](deploy/backup) dumps the database every night, keeps 14 dumps, and once a month restores the newest one
into a throwaway container without network to prove that it works. On the Docker host, as root:

```bash
install -m 755 deploy/backup/biflok-backup.sh /usr/local/sbin/biflok-backup
install -m 644 deploy/backup/*.service deploy/backup/*.timer /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now biflok-backup.timer biflok-backup-verify.timer
```

Set the Compose project, the folder and the copy target in `/etc/biflok-backup.conf`; the script's header lists them.
`biflok-backup dump` and `biflok-backup verify` also run by hand. A failure leaves a failed systemd unit to alert on.

- Set `BACKUP_COPY_TO`. Without it the dumps are lost together with the host. The copy needs an SSH key without a
  passphrase, and old copies are not removed on the target.
- Keep `BIFLOK_SECRET_KEY` somewhere else. It is not in the dump, and stored account passwords cannot be read without it.
- To restore, stop `biflok` and `worker`, then run `pg_restore --clean --if-exists` with the dump, using an image that
  knows the dump's schema version.

## Releases, readiness and alerts

`BIFLOK_HOST=root@biflok.example tools/release.sh [commit]` puts a commit live. It takes a lock, refuses a commit that
does not contain the live one, builds, dumps the database, waits for running automations, keeps the old containers' logs,
switches and checks. When the new release does not answer it goes back by itself, its migrations included.
`tools/release.sh --rollback` returns to the release before.

- `GET /healthz` says whether the API and its database work. `GET /readyz` also names the models, Home Assistant, speech,
  mail and calendars as `up`, `degraded`, `down` or `off`. It needs no sign-in and gives no details; it answers 503 only
  when nobody can get an answer. Home shows the same checks, with **First steps** until the essentials are connected.
- `BIFLOK_ALERT_ROOM` names a Matrix room that hears once when the model, Home Assistant, the disk (80% full), the nightly
  dump or the worker has been broken for two minutes, and once when it works again. The Matrix bot must be in that room.
- A second model on another machine is checked every minute and skipped while it is away.

## Monitoring

The **Monitoring** section holds Turns (search, follow-ups, why a voice turn stayed quiet, "Was this for Mycroft?" labels), the Delivery queue, Performance (latency and noise-gate counters), Bridges, Evaluation and Status. Memory maintenance lives under **Memory › Audit**. See [where things live](docs/console.md) and the [API behaviour](docs/workbench.md).
