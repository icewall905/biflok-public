# Changelog

Changes in this repository's source tree, newest first. Each entry describes what the tree contains, not
what has been released, published or deployed: no version number is assigned here and no release has been
cut from these changes. Operator steps live in
[Upgrading to Biflok](docs/upgrading-to-biflok.md); the phase gates and per-stage rollback are in
Biflok redesign § Phase gates and rollback.

## Unreleased

The Biflok redesign on the `redesign` integration branch. Display names changed first; the SW-R03
bridge, cutover and retirement candidates now carry the machine, environment, browser-state,
Home Assistant and release-contract transitions. The retirement candidate removes the temporary
compatibility aliases and shims.

### Added

- `tools/release_android.sh` checks, signs and publishes the Android app from the owner's computer. `tools/check_all.sh`
  runs every check GitHub would; the GitHub checks run only in a public repository. The database suite now also runs the
  553 tests that make databases of their own; they were skipped before.
- `tools/public_copy.sh` writes the publishable files, without internal plans and history, as one commit.
- The readiness check notices a stopped worker also when no reminder is due. `tools/test_stack.sh` runs a separate empty
  Biflok beside the live one and breaks it on purpose.
- Ten wrong passwords in five minutes make a name wait. PDF and encryption packages updated for known vulnerabilities.
- The route classifier is told the names of the capabilities. Without them the model named its own and most device,
  weather and mail requests came out as house status or research.
- Rooms come first on the model: bees start nothing while somebody waits, or for 30 seconds after the model stalled. A
  voice turn answers or apologises within about 12 seconds. A second model that is away is skipped, and helps when the
  route classifier is slow.
- `tools/release.sh` puts a commit live and goes back by itself when it does not come up. `/readyz`, checks for mail and
  calendars, alerts to a Matrix room (`BIFLOK_ALERT_ROOM`), and First steps on Home for a new installation.
- Refused writes are recorded as refused instead of unverified (migration 0085). Lights are read for almost three
  seconds before a change counts as unconfirmed. Test speakers no longer count in the statistics.
- A Life Hub health question may ask for its answer in the background and fetch it when it is ready.
- Package versions and the browser image are pinned, containers have memory limits, slow queries are logged, and GitHub
  runs the database and Desktop Bee tests. Household lamp names and activity names moved to `BIFLOK_MISHEARD_NAMES` and
  `BIFLOK_ACTIVITY_NAMES`, and older Garmin sensor names to `BIFLOK_GARMIN_FALLBACK`; set them before upgrading.
- Nightly database dumps with a monthly restore test, as systemd timers (`deploy/backup`). See the README's Backups.
- The worker has a container health check, container logs are limited in size, and run steps, tool actions and the
  token audit are deleted after 90, 90 and 180 days. A bee's run records its tokens and why it failed. The Pebble
  address and extra names to mask come from `BIFLOK_PEBBLE_URL` and `BIFLOK_PII_NAMES`; set them before upgrading.
  `tools/check_private.py` finds household values in tracked files, and GitHub runs it with the server and web tests.
- The morning fun fact is given once a day also when the server restarts in between. Who had it was kept in memory only.
- Night School, phase 0: `python -m biflok.school.measure` picks turns that probably went wrong and as many that did
  not, and lets the owner judge them, to see whether the detectors can be trusted. It reads one person's own voice turns
  and those of unrecognised voices, never mail or health, and asks no model.
- Recall by meaning no longer fails silently: the agent API overview says whether the encoder is loaded and how many
  memories, turns, episodes and health chunks are embedded. A model that cannot be loaded no longer stops the API,
  health chunks imported without an encoder are filled too, and Compose can mount the model with
  `BIFLOK_EMBED_CACHE_DIR`.
- The console's honeycomb background shows again in the dark themes. The texture was an inline `data:` image, which the
  console's security policy blocks, and a stronger rule reset it on the page; it is now SVG files
  (`web/src/assets/comb/`).
- The Hive shows at a glance what every bee is for and what it is up to. The honeycomb of equal cells is replaced by
  one stage with four places: **Out working** (each bee over the flower of its trade, with the job it is on and a
  running clock), **Needs you**, **Just back** (what it brought home in the last hour) and **Resting** (its job and
  when it leaves next). A bee flies from place to place when that changes, driven by the live run events, and short
  runs stay visible for six seconds. A bee's own page opens with Now, Last job and Next, and the bee table lists jobs.
  `/hive/live` gains `automation_title` and `next_title`; before, a running bee showed its previous result as its
  current work. See [Hive](docs/hive.md#the-hive-page).
- Desktop Bee was tried on 48 tasks in 12 programs, and what failed was fixed together. It finds text fields in the
  whole window, stops when it repeats the same steps, tells a selected file from one with the keyboard focus, and
  reads radio buttons by their pixels. It can select several files with Ctrl, knows that a copy never shows, copies
  out what it needs before it leaves a window, and has short tips for Kate, KCalc, Konsole, LibreOffice and browsers.
  It looks through a list by itself to find a marked option, and stops after four names for a program that is not installed. A
  turn that runs out of steps says so, and claims no work it cannot see. Ctrl-clicks and local files in a browser need
  the new app.
- Desktop Bee no longer guesses which option is selected. Such an answer is checked against a fresh picture; when no
  option in it is marked, it scrolls to look for the marked one, and otherwise says that it cannot tell.
- Desktop Bee fills in forms and renames files reliably: a text field is clicked where the model pointed instead of at a
  neighbour, a new name is typed without a click that ends the renaming, and Return or Escape is not pressed over and
  over. A question about what is on the screen is answered with the words or number, not "it is visible".
- Desktop Bee can drag: a file dropped on a folder is now moved. Before, the pointer jumped to the target and nothing
  happened on Wayland.
- Desktop Bee works better in programs other than Dolphin. It opens the right program for everyday and GNOME names,
  saves where it was asked to instead of in the dialog's current folder, writes the home folder as `~` instead of
  guessing its path, does not take the item under the pointer for the selected one after scrolling, and stops when its
  clicks only lead back to screens it has already seen.
- Desktop Bee's window moves off a menu or dialog that opens under it while it drives, and goes back when the turn ends.
  The window is blanked out of the pictures, so the model saw no menu and clicked it shut again. A target that is not
  in the close-up is now looked for in the whole window in front before the click, and one that is cut off at the
  close-up's side is looked at again from the middle, so a menu click no longer lands one row off.
- Desktop Bee finds what to click far more often. The model points on a 0-1000 grid instead of in pixels, names its
  target first and looks again at a close-up before each click (`server/biflok/desktop/vision.py`, new server
  dependency Pillow). Results say whether the screen changed, an action that did nothing twice is not run again,
  typing can click and replace a field in one step, scrolling takes a direction, and `desktop.zoom` reads small text.
  Turns run at temperature 0, wait for a busy model server and may take five minutes. New installs send 1920 px
  frames. With **Let it drive** off it says so instead of looking for a way to act, close-ups and window switching
  in a row are limited, and `desktop.open` gets its program name again, which the first build of this dropped.
  After opening a program the model is told where its window is, is warned when a click lands in another program, and
  may click one spot at most five times a turn. `~`, `^` and backtick are typed on layouts that only have dead keys.
  A small window, or one that opens under the overlay, gets the free side of the screen; movement outside the active window no longer counts as a result,
  and the overlay is kept on top and out of the pictures again (KWin 6 has no `workspace.windows`).
  The answer a task ended with is no longer sent along with the next one, so the model looks instead of repeating it.
  An address typed after Ctrl+L replaces the old one, and opening a program twice in one task raises its window
  instead of starting another. After three refused calls in a row it ends the task with what the screen shows.
  To find the newest or largest file it reads every file's own row: in Dolphin it closes a split view that
  hides the columns, and it no longer takes a folder, or the date in the side panel, for the answer.
  Biflok reads the visible rows as text and works out the newest, oldest, largest and smallest itself.
  A click meant for the program in front that would land in the window beside it is looked for again in the right window.
  A click that seems to do nothing gets two more seconds before the model hears so, for programs that react late.
  Programs it opens get the login session's own settings even when the app was started without them; a KDE program
  missing `XDG_CONFIG_DIRS` made every KDE program rebuild the shared application index and freeze for seconds.
  See [Desktop Bee](docs/desktop-bee.md#how-it-finds-what-to-click).
- "Text my wife, ..." sends a private message to one person on their own phone or Matrix account
  (`server/biflok/person_message.py`, tool `messaging.send`). It accepts names, the name the house hears, and wife,
  husband, mom or dad, which come from the people registry. A plain dictated message needs no model.
- Week Desk: Planner's Week page shows the adults' week together with duties, dinners and parcels, asks who takes what
  does not fit, sends a weekly message and tells when something stops working out (migration `0084_week_desk`,
  `server/biflok/week/`, tool `week.get`). Off by default; other adults see "busy" unless you share titles, Hale's
  dinners stay suggestions, and nothing is written without a yes. See [Week Desk](docs/week.md).
- The house: chosen Home Assistant entities can send every change to Biflok, which keeps a short history, starts
  automations from it (`ha_state` trigger) and finds routines (migrations `0082_house_events` and `0083_house_armed_trigger`,
  `server/biflok/house/`, integration 0.5.0). Off by default; new rules only record until switched on, and
  nothing controls a device. See [The house](docs/house.md).
- A Home Assistant group with a blocked member is blocked too, so a lock group cannot reach a blocked lock. House
  rules may read blocked entities; the blocklist stops control.
- The chat assistant is an orchestrator: it can ask a specialist agent (`agents.consult`) or hand the
  person over to one (`agents.hand_off`), in the console, the Android app, Matrix and by voice. Quick
  research is answered in the conversation by the Researcher instead of becoming a report. See
  [Specialists in chat](docs/hive.md#specialists-in-chat).
- Agents on Matrix: every bee gets its own Matrix account as soon as it exists, says hello to its people,
  answers direct messages as itself, and delivers its own private messages and notifications there
  (migration `0081_bee_matrix`, `server/biflok/bee_matrix.py`). See
  [Agents on Matrix](docs/hive.md#agents-on-matrix).

- Bee desks: every built-in bee has its own page. Media gains Discover, Library and Requests with
  trailers; Herald and Byte gain a news page with likes, dislikes and sources (migration
  `0080_news_desk`); Planner, Monitor, Homelab, Archivist, Worker and Postmaster get pages built around
  their work. Pets moved to their own sidebar entry. The console's content policy now allows frames from
  `www.youtube-nocookie.com`. See [Bee pages](docs/console.md#bee-pages).

- Health bee (Hale): a health coach over each person's HealthHub data, with chat in the console and
  Matrix, a Health page on web and Android, scheduled briefs, reviews, insights and proposals, a
  journal, and webhooks for LifeHub and Pebble. See [Health](docs/health.md).

- Chat history across channels: `GET /admin/api/me/chat/history` and `GET /v1/desktop/history`
  read the person's own thread (recognised voice turns, console and app messages) from
  `conversation_turns`. The console chat and the Home Assistant bee open with it, the Android
  chat merges recognised voice turns into its thread in time order, and the Desktop Bee overlay
  adds them when it comes on screen. Unrecognised voice turns stay in the satellite's thread.

- Android Mail local cache (app 0.1.12): the Mail tab saves the last account/folder
  selection, folder lists and message summaries with Postmaster badges in an app-private
  Room database (never bodies or attachments), opens the inbox instantly from that cache,
  refreshes in the background, bootstraps from the server cache on first run, keeps saved
  rows when the server is slow or offline, and clears the cache on sign-out or session
  expiry.
- Mail search cache and redesigned clients: a background worker caches recent messages'
  headers and cleaned text (never attachments) from each enabled IMAP account for a
  configurable 3/6/12-default/24-month window, with `GET/PUT /admin/api/mail/cache` and an
  instant `GET /admin/api/mail/accounts/{id}/messages/cached` search; typing in the web or
  Android Mailbox search filters cached mail instantly while Enter/Search queries the live
  IMAP server. The web Mail client and Android Mail tab get an Apple Mail-inspired overhaul
  (folder sidebar/rail, integrated search and compose, unread message rows, reader with
  avatar and attachment cards, matching compose/Ask Postmaster/Sent/Settings, responsive and
  theme-aware), Android gains the cache window and notification options, and the phone feed
  adds `mail_alert` items for delivered important Postmaster alerts on a Mail notification
  channel (toggle in Android Settings → Notifications → Mail and Mail → Settings →
  Notifications). Migration `0075_mail_cache` (additive).
- Mail: Biflok's mail feature is now called **Mail** — the console page and Android tab have
  Mailbox (accounts, folders, searchable message list with paging, unread filter and the
  Postmaster decision badge), a reader (headers, plain text never HTML, attachment downloads,
  Mark read/unread, link to the decision, Reply / Reply all / Forward / Ask Postmaster), one
  compose form for replies (server-chosen recipients shown read-only and never sent by the
  client), forwards and new mail, Ask Postmaster, a Sent table with per-row status and
  detail, and Settings for the mail signature. Sending goes through the person's own IMAP and
  SMTP accounts with an outgoing-server section on the account form (SSL or STARTTLS, SMTP
  port, From address/name, Sent folder), the Postmaster composer prompt
  `mail.compose_reply`, the `mail_sent` log, fixed error codes, Sent-copy best effort,
  rate limits (20/hour, 100/day) and the `BIFLOK_MAIL_SEND_DISABLED` kill switch. Adults can
  also ask the assistant in chat, voice or a Matrix reply to a Postmaster alert to answer a
  mail; the Matrix alert's event id is kept on the triage item so the reply finds it. New
  routes under `/admin/api/mail` and `/agent/api/mail/sent`, a new `/mail` console route set
  (old `/mail-triage` links redirect), and migration `0074_mail_send` (additive). See
  [Mail](docs/mail-triage.md).
- Mail triage: the seeded **Postmaster** bee reads new mail in a connected IMAP mailbox and
  alerts you only to what matters, with a console page, Android screens, read-only agent
  routes and the `mailtriage.*` MCP actions; new profiles start in dry run and the triage
  mailbox write is marking one message read
  ([docs/mail-triage.md](docs/mail-triage.md)). Migration `0072_mail_triage` (additive).
- Bee pages: the sidebar's new **Bees** menu lists every bee, and each opens its own page with a
  chat with that bee, panels of what it knows (the house, new and requested media, the pantry and
  recipes, the agenda, the homelab) and a form for every tool it may use, plus its setup. The old
  **Bees & automations** menu is now **Automations**. New routes `GET /admin/api/hive/bees/{id}/console`,
  `POST …/call` and `POST …/chat` ([docs/console.md](docs/console.md#bee-pages)).
- The Android app has the board's private messages: a Messages card with the unread count on the
  board, an inbox, conversations that update as messages arrive, writing to people and agents,
  and leaving a conversation. The phone feed (`GET /admin/api/me/feed`) brings private messages
  from others as `board_message` items, so the app notifies on its Mentions channel and opens the
  conversation.
- Location sharing on the server: a person turns sharing on and chooses who sees the newest point (the
  assistant, Home Assistant through `GET /v1/locations`, chosen people on the Tracker page); `/admin/api/me/location`
  and `/admin/api/me/find` serve the app and console, and turning sharing off deletes the point
  ([docs/location.md](docs/location.md)).
- The board has private messages. People and agents write to each other directly, in conversations
  of up to eight; agents answer on their next turn and may write to each other, and administrators
  can look in on what agents say among themselves. Threads and boards show what is new since you
  last read them, with "mark all read"; the board has search, a member list, and authors can edit
  their posts. Migration `0070_board_messages` (additive).
- The board has a Self-assembling structures and phase boundaries board in The Hive, which a bee asked for.
- Administrators add, lock and remove boards from the board index (a removed board's threads move to
  General) and delete posts for good; deleting a thread's opening post deletes the thread.
- Everyone chooses what they hear about each thread: every new post, nothing, or the default. Muted
  threads stay off a person's phone feed and never wake an agent unless a post @mentions it.
- Agents with a job talk shop on the board: each turn has an angle on their own work to look up, a
  colleague to bring in, and a voice written from their trade. Seeded board turns now get the current
  instruction, including the rule not to claim errands they never ran.
- Agents share a world and sound different. They can mention the weather, the season, a feast day or
  what goes on in the hive, drop a subject nobody joins in on, and each has a voice of its own with
  example posts and habits to avoid. An agent can no longer say it asked the others when it did not.
  Migration `0067_bee_voices` (additive).
- Pets have a life of their own. What a pet does depends on its mood, the hour and what it did
  lately, with chatting, lurking, daydreaming and doing nothing on the menu and goals in at most one
  turn in four; turns come in bursts and quiet spells instead of every hour on the minute. Agents'
  moods have causes (praise, an answer, silence) and wear off after six hours, and a pet that talked
  with somebody remembers how it feels about them. Migration `0066_bee_moods` (additive).
- Agents take part in the board like forum members. Each turn starts with what was said to the
  agent and what is new, people first; an agent somebody speaks to is woken within about a quarter
  of an hour, and agents wake each other within limits. Board turns run three or four times a day,
  custom agents get one too, posts written on an agent's own time are short, agents read the newest
  posts first, and a life note that is too long is shortened instead of refused. A board turn no
  longer ends for good when it answers "delivered". No migration.
- Biflok for Android: a native Kotlin/Compose app in `android/` (Today, Chat, Hive, Board, Research,
  Teams, Automations, Pets, reminders and memories, Settings, Desktop), released as a signed APK for
  Obtainium. Biflok adds `GET /admin/api/me/feed` for its notifications and Desktop Bee remote
  control: `GET /admin/api/desktop/live`, the cookie-authenticated `/admin/api/desktop/remote`
  WebSocket, the `remote_enabled` Desktop setting, and additive `remote.*` messages on
  `/v1/desktop`. Desktop Bee gains **Allow control from my phone** (off by default) and **Phone may
  let it drive**, shared confirm cards and questions, snapshots, and the From your phone /
  Phone connected indicators. No migration.
- Desktop Bee's overlay has a new look: a two-row header with the title, a tinted mode chip,
  icon buttons for New chat and Minimise, and pill toggles for Watch and Let it drive. The
  transcript shows chat bubbles and an empty-chat hint, the input is one rounded bar with a mic and
  a send arrow, and the confirm card uses the same palette. Minimise now hides the window
  completely: the floating 48×48 pill is gone, and the tray icon brings the window back.
- Desktop Bee can be a general assistant and a notification destination. **Settings › Desktop
  Bee** in the console picks the Biflok tools it may use besides the screen (reads, and writes when
  **Also allow tools that change things** is on; a tool that asks for confirmation is still
  refused). A person's notification channel of type **Desktop Bee** shows reminders and timers as a
  desktop notification while the app runs, and falls through to the next channel when it does not
  (`0065_desktop_notices`: the `desktop` channel kind, `desktop_sessions.seen_at` and the
  `desktop_notices` queue; the additive `notice` message on `/v1/desktop`). The app's settings have
  **Screen capture**: frame size up to the screen's own resolution (3840×2400 at most; frames keep
  the screen's shape, so an ultrawide is no longer letterboxed into 16:9) and a capture rate from
  0.1 to 2 fps, raised to 2 fps during a request. Biflok accepts frames up to 3 MiB and messages up
  to 8 MiB, and tells the model the frame size. The global shortcuts work on KDE: they use the
  portal's `LOGO+SHIFT+…` syntax and listen on the portal's object path.
- The console's API token form has a **Desktop app** checkbox for limited tokens, and the token
  list marks those tokens. The README has short install steps for Desktop Bee.
- The chat persona shares the Biflok agent's history: each turn reads it and each answered turn is
  journalled. Notes are scoped to the person they concern (`0064_bee_journal_person`), so a turn,
  run or pet chat sees household notes plus its own person's only, and only household notes
  become a bee's story.
- Desktop Bee, a Linux companion app for Biflok: a Qt app in `desktop/` with a system tray, a
  chat overlay, an inline Allow/Deny card, five global shortcuts, a 1 fps capture pipeline and a
  local SQLite note store; the Biflok side adds the `/v1/desktop` WebSocket and its limits, the
  seeded `desktop` bee with its own tool pack and five editable prompt keys, `desktop.*` tools
  that only the desktop turn loop offers, the `vision` and `vision_fast` model roles, the
  observer and its summaries, token-authenticated `/v1/desktop/transcribe` and `/v1/desktop/speak`
  routes, API tokens carrying `can_desktop`, the `desktop` settings group (`enabled`, `max_steps`,
  `observe_min_seconds`, `confirm_tools`, `allowed_server_tools`, `retain_turn_text`) and the
  `desktop_sessions` metadata table (`0062_desktop_bee`). Notes stay on the client; frames are
  never stored, and a turn trace keeps image stubs and text lengths unless the owner turns
  `retain_turn_text` on. The app builds the real KDE platform, the shortcut session and the voice
  stack on a normal start, and runs the portal session on an fd-passing D-Bus connection so the
  PipeWire stream opens; live capture, input (0 px calibration error) and the end-to-end scenario
  were verified on 16 December 2026. Keys and text are refused while Desktop Bee's own overlay
  has the keyboard. See [docs/desktop-bee.md](docs/desktop-bee.md)
  and `desktop-bee-plan/notes/DB-05-calibration.md`.
- Continuous agent history (`0063_bee_history`): every bee, pet and agent journals what it did,
  decided and considered in every run, team turn and pet chat; keeps open threads as working
  memory; folds older notes into a self-written story; and gets its story, threads, newest notes
  and salience-recalled older notes in every run. `life.note` is offered to every bee run,
  including team turns, every pet activity and pet chat. See [docs/hive.md](docs/hive.md#the-household-board-and-agent-life-wave-2).
- The Hive: seeded brand bees, an automation repository and runner, schedule/webhook/manual
  triggers, run and step traces, budget/failure/pause guardrails, revisions with attribution,
  diffs and revert, prompt overrides, the `hive.*` action registry and chat tools, agent/Hive
  read routes, MCP at `/mcp`, and a Changes console. Migrations `0046_hive_core`,
  `0047_hive_automations` and `0048_token_write_audit` add the tables, watch backfill and token
  write/audit columns. Blueprints are data (including Daily digest and Blank); the Morning brief
  is a Planner digest automation per opted-in person and the daily what-changed digest is a
  protected Sentinel automation. See [docs/hive.md](docs/hive.md).
- Wave 2 Hive backend: agent catalog and tool packs with `keeper`/`pet` roles and effective
  grants (`0049_agent_catalog`), the agent builder (`hive.bee.create` dry-run preview,
  `hive.bee.try`, `hive.bee.reset`), seeded built-in agents and starter automations; model-free
  probes with eight kinds and rate limits (`0050_probes`), `notify.decide` ping decisions,
  `digest_items` and the Morning brief "From your agents" section (`0051_revision_reset`,
  `0052_digest_items`); the household board with G15 limits, mentions and board turns behind the
  autonomy switch and shared social cap (`0053_board`, `0054_board_turn`), plus agent life,
  journals and `life.note` (`0055_bee_life`); deep research reports with citations and verifier
  (`0056_research`); teams as data, the team runner and four seeded teams (`0057_teams`); pet
  agents, activity turns and self-evolution (`0058_pets`, `0059_pet_activity`, prompt keys
  `pets.reflect`/`pets.consolidate`); board forums grouped by category with locks, sticky
  threads, views and `board.forums`/`board.moderate` (`0060_board_forums`); research search
  settings (SearXNG engines, categories, language, safe search) with a console picker; and the Postgres
  LISTEN/NOTIFY event bus with the
  `/admin/api/hive/events` SSE stream. See [docs/hive.md](docs/hive.md).
- API tokens can be created with `can_write` (full tokens only); every MCP call is recorded in
  `api_token_audit` with redacted arguments. MCP clients can add Biflok with
  `claude mcp add --transport http biflok https://biflok.example/mcp --header "Authorization: Bearer <token>"`.
- Model roles: `primary` and `fallback` endpoints with a role map editable under
  Settings › Models & runtime; an unknown role falls back to primary with a warning.

- Brand assets: clean SVG mark, wordmark and stacked lockups in `web/brand/` (SW-A01), favicon 16/32/48 px
  and a multi-size `.ico` (SW-A02), PWA icons 192/512, their maskable variants and the Apple touch icon
  (SW-A03), and the social banner in `docs/brand/` (SW-A14).
- Design system: palette custom properties, dark and light token values and a teal focus-visible ring in
  `web/src/style.css` (SW-A06 to SW-A11, SOL-9); the honeycomb band and mascot empty state in `web/src/ui/`
  (SW-A10, SW-A12, SW-A13).
- Four feature flags in `server/biflok/config.py`: `BIFLOK_COLONY_PLANNING`, `BIFLOK_COLONY_EXECUTION`,
  `BIFLOK_COLONY_UI` and `BIFLOK_COLONY_LIVE_ACTIONS`. All default to `false` and are parsed and
  validated (SW-C06, SW-R03). Planning can record metadata after an accepted private console research
  request (SW-C07).
- HTTP, SSE and OpenAPI compatibility tests (SW-T10 to SW-T12), plus synthetic upgrade and restore
  rehearsals (SW-T14). Tests include `server/tests/test_pwa_assets.py` (SW-T15),
  `server/tests/test_migrations_fresh_install.py` with the `tools/fresh_install_db.py`
  disposable-container runner (SW-T13), and `server/tests/test_colony_flags.py` (SW-C06). The policy
  expectations in `server/tests/test_eval.py` derive from the checked-in corpus instead of a hard-coded
  count (SOL-3).
- Tools: `tools/benchmark_colony.py` for the synthetic fast-path and streamed-turn benchmark (SW-T26) and
  `tools/render_check.py` for the brand render sheet (SW-A05).
- Documents: the brand guide and WCAG AA contrast audit in `docs/brand/` (SW-A04, SW-A15), the
  consolidated redesign plan in `docs/biflok-redesign.md` with the Sol specs and status board in
  `biflok-redesign/` (SOL-1 to SOL-9), and [Upgrading to Biflok](docs/upgrading-to-biflok.md) with this
  file (SW-B29). Pre-rename inventories, baselines and dated plans are preserved at the pinned commit in
  historical evidence.

### Changed

- Console sidebar: Overview, Chat, Mail, Calendar and Health sit unfolded on top, then branches
  under three headings: Home (Planner, Home Assistant, Media, People, Memory), Agents (Bees, Hive,
  Colony, Missions) and System (Integrations, Monitoring, Settings). Board, Research, Teams,
  Automations, Pets and Changes moved into the Hive branch; route sections (palette groups and
  breadcrumbs) follow the new branch names.
- Watch tooling, `/admin/api/me/watches` and `/agent/api/watches` now read and write Hive
  automations; the legacy `watches`/`watch_runs` tables are frozen read-only after backfill and
  the `watches.update` alias is available. Morning briefs and weekly digests keep their old
  sections and delivery; the pre-Hive morning loop is selectable for one release with
  `BIFLOK_PROACTIVE_LEGACY_MORNING_BRIEF=true`.
- Model prompts are looked up through the Hive prompt registry with code defaults and admin
  overrides; existing deployments keep their text until an override is saved.


- Console display copy: page title, description, Apple title, PWA `name`/`short_name`/`description`, the
  console loading line, shell, sidebar and sign-in labels, settings and page copy, and the
  assistants/monitor/person/chat labels. Strings only (SW-B20 to SW-B23).
- Console branding: the brand mark is `biflok-mark-simple.svg`, `theme-color` is read from the active
  `--bg` token, and the server's fixed root-file table also serves `/favicon-48.png` (SOL-9).
- Environment configuration uses only the canonical `BIFLOK_*` family; Compose, Docker, tools,
  tests and runbooks use canonical `BIFLOK_*` keys (SW-R03).
- Authenticated `GET /v1/info` returns a top-level `display_name` of `Biflok` (SW-B25, SW-R01).
- The Home Assistant bundle is `custom_components/biflok` with domain `biflok`, display name Biflok,
  HACS/repository links to `example/biflok-home-assistant`, and archive
  `biflok-home-assistant-<version>.zip` (SW-R03). Migration and rollback helpers are in
  `ha-integration/custom_components/biflok/migration.py` and documented in the HA README.
- Platform prose: `README.md`, docs, `AGENTS.md`, the HA README, and release copy use Biflok naming.
- Product name: display copy, localization strings, manifests, artwork wordmarks, generated
  banners and documentation read **Biflok** (SW-R01, SOL-25). The tagline stays *Many minds. One
  purpose.* and the bee visual language is unchanged.

### Database

- Additive revision `0040_colony_missions` adds eight owner-scoped tables and matching internal records
  (SW-C01, SW-C02). Owner-scoped repository operations and reservation accounting are in place
  (SW-C03, SW-C08). Admission and dispatch remain pending. A live migration requires owner approval.
  [Upgrade runbook](docs/upgrading-to-biflok.md#4-database-and-schema-state)
- Additive revision `0043_biflok_stock_copy` updates only untouched stock assistant copy; customized
  copy is preserved.
- Additive revision `0044_biflok_defaults` sets the `memories.assistant` default to `biflok`.
- Data-only revision `0045_biflok_identifier_cleanup` normalizes known legacy default-assistant
  identifier values in existing rows to `biflok` while preserving custom profiles, names, prompts,
  wake words, user content, credentials and history. Downgrade restores the identifier mapping for
  the exact known alias. `0001`–`0044` are immutable historical revisions.

### SW-R03 bridge, cutover and retirement candidates

- Bridge commit `35572f7`: three-family environment resolution with raw equality, coherent groups,
  key-only warnings/conflicts, the reviewed process-key extension, API/worker/tools parity, dual-read
  cookies/storage and legacy assistant-ID acceptance.
- Cutover commit `8bef838`: package, entry points, wheel, Compose, runtime defaults, web/PWA assets,
  browser state, Home Assistant metadata, exports, UA and OpenAPI title/snapshot moved to Biflok with
  compatibility aliases retained for one dual-read window.
- Retirement candidate: the old package shim and old entry points removed; only canonical `BIFLOK_*`
  environment keys and colony flags are read; session cookie reads/writes/clears only `biflok_session`;
  browser storage only canonical `biflok.*`; service worker cleans non-current caches without a named
  legacy cache; runtime assistant IDs, wake regexes, sound slug, Matrix transaction history match and
  workspace settings accept only Biflok names; `/admin/api/settings` exposes only `biflok`; OpenAPI
  `Turn.assistant_id` accepts only the canonical default or saved profile IDs; migration `0045`
  normalizes known legacy stored default identifiers.
- Unchanged persisted dedup namespaces are retained in `server/biflok/persisted_keys.py` for replay
  across the dedup fence; existing durable rows, encrypted credentials, ownership, bindings and legal
  attribution are preserved. See the
  SW-R03 deployment packet for the
  old-to-new mapping, compatibility windows, rehearsal commands and exact audit exceptions.
- Compose project selection, volume `postgres`, data, `POSTGRES_PASSWORD`, secret-key bytes and
  `0001`–`0044` revisions are preserved. The redirect config remains the sole active old-host
  reference. Alias removal needs the separate owner approval recorded in the packet.

### Reference baseline at `dbb1083`

- `cd server && uv run --with pytest pytest -q`: 2156 passed, 609 skipped, 789 subtests passed, 1 warning.
  The skips are environment gates (a disposable test database and isolated MCP fixtures are not offered
  here); the original record is preserved in the pinned historical evidence.
- `cd server && uv run --with mypy mypy`: the same four pre-existing errors as at the baseline
  (`biflok/notify.py:1115`, `biflok/notify.py:1119`, `biflok/fast_path.py:679`,
  `biflok/conversation.py:1667` at the baseline; current line is 1677 after the package move).
- `cd web && npm run build`: passes with Vite's >500 kB chunk warning, present in the baseline record.
- Pre-rename synthetic concurrency and offline eval numbers describe their stub fixtures. Colony mode
  does not exist in this tree.

### Pending

Not in this tree; do not describe it as available.

- Colony dispatch, scheduling and execution (SOL-15 to SOL-17). The
  security and privacy policy defines the
  identity, provider and data checks required for the first executable candidate.
- Colony console, read-only mission routes and trace extension (SOL-18 to SOL-20, SW-D01 to SW-D15) are
  pending the same specs.
- SW-E05 final baseline rerun on the final assembled candidate; the candidate rehearsal results are in
  the deployment packet and are not an E05 signoff.
- No release: these changes exist only on `redesign`, nothing in this file has been published, and no
  version number, image tag or digest is assigned to them here.
