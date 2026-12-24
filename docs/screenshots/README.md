# Console screenshots — before and after the Biflok redesign

This directory holds the images the documentation shows of the console, and this file is their index:
what each file is, how the set is produced, and what the console looked like before the redesign.
The prose about the pages themselves lives in [`docs/console.md`](../console.md) (SW-B28); this index
belongs to SW-E06 and only points at the files.

## What is here

Forty PNGs: ten documented views, each in four captures.

| File | Viewport | Theme |
|---|---|---|
| `<view>.png` | desktop 1280×900 | dark |
| `<view>-light.png` | desktop 1280×900 | light |
| `<view>-mobile.png` | phone 390×844 | dark |
| `<view>-mobile-light.png` | phone 390×844 | light |

`<view>` is one of the ten names in the table below. `parcel-history` keeps the naming `docs/console.md`
already links: that view is documented on a phone, so its `parcel-history-mobile.png` is the phone
capture, and its desktop pair is `parcel-history.png` / `parcel-history-light.png`.

`docs/console.md` embeds one image per view — the dark desktop capture, or `parcel-history-mobile.png`
for the phone-first view; this index links all four captures for each.

Every file is a capture of a real console build reading a real database, not a mock-up or a
comp; the harness runs `optipng -o2` over everything it writes.

## How the set is made

`tools/capture_console_screenshots.py` regenerates this directory in one run:

```bash
cd server && uv run --offline python ../tools/capture_console_screenshots.py
```

It refuses to start if `POSTGRES_*`, `BIFLOK_DB_HOST` or `DATABASE_URL` already name a database, then
publishes its own `pgvector/pgvector:pg17` container on a spare loopback address (`127.0.0.10` and up;
`127.0.0.1`–`127.0.0.4` are left alone for other servers), migrates it with the repository's
Alembic chain, builds the console, serves `web/dist` from the API process, signs in as the bootstrapped
administrator and seeds synthetic fixtures through the console's own API, plus a few plain SQL
inserts for the rows no API writes (parcel tracking history, a retained turn, memories). It drives the
installed `google-chrome` over the DevTools protocol — no Playwright, no extra npm package — setting
`localStorage["biflok.theme"]` and the viewport before each shot, and saves a view only once the text
it illustrates is on screen, so a spinner or an empty state is reported as skipped instead of shipped.
It removes its container afterwards, then says whether `docker ps -a` still knows the name.

It needs `docker` and `google-chrome`; `optipng` is used when present and skipped with a warning when
not. Useful flags: `--only VIEW` (repeatable), `--skip-build`, `--keep` (leave the stack up).

The PNGs are generated output, not artwork: to change one, change the console and rerun the harness.

## Before and after

"Before" is the same ten views as they were in commit
[`24c7108`](https://github.com/icewall905/biflok/commit/24c7108b8cb5fa772166ba2a88bdbd28cf9586241e66eb4f5b761b7a7fb8ac8f),
the state the recapture compares against. Those images are linked at that pinned commit rather than
copied into a `before/` directory: the links do not move when `redesign` advances, and ten duplicate
PNGs (~1.2 MB) stay out of the tree. The current "After" files are the refreshed captures of SW-R01 (following the SW-B30 recapture in
[`5a5167f`](https://github.com/icewall905/biflok/commit/5a5167ff9afc0d26d2f65a388f06680878df5a5dad6698c67927f06f1c41576d)),
which is what the files in this directory are today.

The earlier set was ten images for ten views: nine desktop shots at 1440×1000 — seven dark, two light
(`connected-accounts`, `planner-reminders`) — plus one phone shot at 430×1000 for `parcel-history`,
the only view the old pages illustrated on a phone. The current set gives every view all four captures.
The pre-rename captures are historical evidence at the pinned commit above.

What changed across the ten, on the four axes:

- **Brand.** The shell's wordmark reads Biflok, with the bee-in-hexagon mark in place of the prior
  logo (SW-B21, SW-A01, SW-R01). The window title and PWA name changed too (SW-B20, SW-R01), but a
  page capture shows neither.
- **Palette.** The console moved from a cool blue-black set (`--bg: #0f1319`, `--surface: #151a22`,
  amber `--accent: #f0b456`, cool grey text `#e3e7ee`, blue `--info: #82a9f4`) to the hive/honey/cream
  set (`--bg: #0C252B`, `--surface: #15383E`, honey `#EAB353`, cream `#FFF1D2`, teal `#43C9BA` for
  focus and info) from SW-A06–A08.
- **Light theme.** Both themes existed before; the light values were retuned from cool grey
  (`--bg: #f4f5f7`, `--accent: #b9740f`) to warm off-white (`--bg: #faf8f2`, `--accent: #81500e`) and
  every view now has a light capture, where only two views did.
- **Mobile.** Every view now has a 390×844 phone capture in both themes, where the old set had one
  phone image.

## The ten views

Order follows the file names. "What changed" names what is different in the picture; the copy noted is
the string the view renders, as changed in the redesign.

| View | Before (pinned at `24c7108`) | After (current files) | What changed | Owning task |
|---|---|---|---|---|
| Animal sounds — `/media/animal-sounds` | `animal-sounds.png` | [`animal-sounds.png`](animal-sounds.png) · [`-light`](animal-sounds-light.png) · [`-mobile`](animal-sounds-mobile.png) · [`-mobile-light`](animal-sounds-mobile-light.png) | Biflok wordmark and mark; hive/honey palette; blurb now "the sounds Biflok plays"; light and phone captures added | SW-B22/SW-R01 copy · SW-B30 capture · SW-R01 refresh |
| Connected accounts — `/me/accounts` | `connected-accounts.png` | [`connected-accounts.png`](connected-accounts.png) · [`-light`](connected-accounts-light.png) · [`-mobile`](connected-accounts-mobile.png) · [`-mobile-light`](connected-accounts-mobile-light.png) | Biflok wordmark and mark; palette; helper and account blurbs name Biflok; dark and phone captures added (before: light desktop only) | SW-B22/SW-R01 copy · SW-B30 capture · SW-R01 refresh |
| Speakers & household alerts — `/settings/household-alerts` | `household-alerts.png` | [`household-alerts.png`](household-alerts.png) · [`-light`](household-alerts-light.png) · [`-mobile`](household-alerts-mobile.png) · [`-mobile-light`](household-alerts-mobile-light.png) | Biflok wordmark and mark; palette; confirmation hint now says Biflok tries the person's other channels; light and phone captures added | SW-B22/SW-R01 copy · SW-B30 capture · SW-R01 refresh |
| Notification channels — `/me/notifications` | `notification-channels.png` | [`notification-channels.png`](notification-channels.png) · [`-light`](notification-channels-light.png) · [`-mobile`](notification-channels-mobile.png) · [`-mobile-light`](notification-channels-mobile-light.png) | Biflok wordmark and mark; palette; "Everywhere Biflok may reach you, in the order it tries them."; light and phone captures added | SW-B22 + SW-B23/SW-R01 copy · SW-B30 capture · SW-R01 refresh |
| Package history — `/planner/packages` (History) | `parcel-history-mobile.png` (phone only; no desktop image existed at this commit) | [`parcel-history.png`](parcel-history.png) · [`-light`](parcel-history-light.png) · [`-mobile`](parcel-history-mobile.png) · [`-mobile-light`](parcel-history-mobile-light.png) | Biflok wordmark and mark; palette; the only view the old pages showed on a phone — a desktop pair and a 390×844 phone pair are new; the add-package form reads "Let Biflok work it out" | SW-B22/SW-R01 copy · SW-B30 capture · SW-R01 refresh |
| Planner reminders — `/planner/reminders` | `planner-reminders.png` | [`planner-reminders.png`](planner-reminders.png) · [`-light`](planner-reminders-light.png) · [`-mobile`](planner-reminders-mobile.png) · [`-mobile-light`](planner-reminders-mobile-light.png) | Biflok wordmark and mark; palette; blurb now "What Biflok will tell you, and when."; dark and phone captures added (before: light desktop only) | SW-B22/SW-R01 copy · SW-B30 capture · SW-R01 refresh |
| Planner research — `/planner/research` | `planner-research.png` | [`planner-research.png`](planner-research.png) · [`-light`](planner-research-light.png) · [`-mobile`](planner-research-mobile.png) · [`-mobile-light`](planner-research-mobile-light.png) | Biflok wordmark and mark; palette; page copy unchanged; light and phone captures added | SW-B22 · SW-B30 capture · SW-R01 refresh |
| Research result — `/planner/research/{id}` | `research-result.png` | [`research-result.png`](research-result.png) · [`-light`](research-result-light.png) · [`-mobile`](research-result-mobile.png) · [`-mobile-light`](research-result-mobile-light.png) | Biflok wordmark and mark; palette; page copy unchanged; light and phone captures added | SW-B22 · SW-B30 capture · SW-R01 refresh |
| Models & runtime — `/settings/models` | `runtime-settings.png` | [`runtime-settings.png`](runtime-settings.png) · [`-light`](runtime-settings-light.png) · [`-mobile`](runtime-settings-mobile.png) · [`-mobile-light`](runtime-settings-mobile-light.png) | Biflok wordmark and mark; palette; section intro now "The models Biflok answers with, how long one request may take, and which tools it is offered"; light and phone captures added | SW-B22/SW-R01 copy · SW-B30 capture · SW-R01 refresh |
| Turn details — `/monitor/turns/{id}` | `turn-details.png` | [`turn-details.png`](turn-details.png) · [`-light`](turn-details-light.png) · [`-mobile`](turn-details-mobile.png) · [`-mobile-light`](turn-details-mobile-light.png) | Biflok wordmark and mark; palette; no copy change on this view; light and phone captures added | SW-B23 · SW-B30 capture · SW-R01 refresh |

"Owning task" is the task whose display copy the view carries: SWARM.md gives `web/src/pages` and
`web/src/settings` to SW-B22 and `web/src/monitor`, `web/src/person` to SW-B23. Blurbs that live in the
route table (`web/src/lib/router.tsx`) were renamed in the display-copy pass, SW-R01 updated the
display name and copy to Biflok, and SW-A01 and SW-A06–A08 own the brand mark and the palette. SW-B30
owns the capture layout; the current files were refreshed under SW-R01 and verified unchanged for the
retirement candidate (E03/E06): no visible console naming changed after R01. The earlier 40-view and
full-capture provenance is preserved in the pinned commit in historical evidence.

## The Hive views (UP-67)

Seven more views, captured the same way, in the same four variants: `hive`, `hive-automations`,
`hive-automation`, `hive-bees`, `hive-bee-edit`, `hive-changes` and `hive-prompts` (Settings → Prompts).
The harness seeds them through the console API (three automations, an edited Scout, a renamed
automation) plus a few `automation_runs` rows written in SQL, because no API writes finished runs.
`tools/a11y_console.py` audits them too; the UP-67 run found no violations in either theme at either width.

| View | Route | Dark desktop |
|---|---|---|
| Hive | `/hive` | [`hive.png`](hive.png) |
| Automations | `/hive/automations` | [`hive-automations.png`](hive-automations.png) |
| Automation | `/hive/automations/:id` | [`hive-automation.png`](hive-automation.png) |
| Bees | `/hive/bees` | [`hive-bees.png`](hive-bees.png) |
| Edit a bee | `/hive/bees/scout/edit` | [`hive-bee-edit.png`](hive-bee-edit.png) |
| Changes | `/hive/changes` | [`hive-changes.png`](hive-changes.png) |
| Prompts | `/settings/prompts` | [`hive-prompts.png`](hive-prompts.png) |

## The Wave 2 views (W2-71)

Eight more views in the same four variants: `wave2-flow`, `wave2-board-index`, `wave2-board-forum`,
`wave2-board`, `wave2-research`, `wave2-teams`, `wave2-team-run` and `wave2-pet`. `seed_wave2` creates
two board threads (one pinned in Announcements) and a pet through the console API and writes a thread
in three other forums, the agent replies, a finished research report (sources on `example.org`), a finished
team run and the pet's journal in SQL, because no API writes finished agent output. The flow view is
reached by pressing the overview's Flow toggle; phones show the honeycomb instead, so the flow has
only the two desktop captures.

| View | Route | Dark desktop |
|---|---|---|
| Flow | `/hive` (Flow) | [`wave2-flow.png`](wave2-flow.png) |
| Board index | `/hive/board` | [`wave2-board-index.png`](wave2-board-index.png) |
| Forum | `/hive/board/f/:slug` | [`wave2-board-forum.png`](wave2-board-forum.png) |
| Board thread | `/hive/board/:id` | [`wave2-board.png`](wave2-board.png) |
| Research report | `/hive/research/:id` | [`wave2-research.png`](wave2-research.png) |
| Teams | `/hive/teams` | [`wave2-teams.png`](wave2-teams.png) |
| Team run | `/hive/team-runs/:id` | [`wave2-team-run.png`](wave2-team-run.png) |
| Pet | `/hive/pets/clover` | [`wave2-pet.png`](wave2-pet.png) |

## What is deliberately not shown

Nothing real is in these files. The fixtures are invented: `Example` surnames, `.example` hosts, made-up
carriers and tracking numbers, an invented saved answer. Account secrets are rendered only as "Secret
stored", and no API key, token, cookie or password is ever in frame. The run contacts no provider, Home
Assistant or device — the console's model endpoint is pointed at `127.0.0.1:9`, a closed port — and
the harness refuses to reuse a database it did not create, so no row of a real household can reach a
shot.

The per-page set under `docs/screenshots/pages/` (one capture per console page) is not in this tree
yet; it is pending SW-E03. Until it lands, these ten views are the whole illustrated set, and
`docs/console.md` links only these names.

Every link above was checked against the tree: each relative link is a file in this directory, and each
pinned link names a blob that exists at commit `24c7108` (`git cat-file -e 24c7108:<path>`).

## Full console capture

The [full capture](pages/) covers 59 concrete views in four variants each (236 PNGs). The retirement-candidate refresh added the mounted Colony and Missions pages with synthetic fixtures (`colony*`, `missions*`, `BIFLOK_COLONY_UI=true`); the remaining 228 PNGs were refreshed to Biflok under SW-R01 and all are 1280 × 900 on desktop or 390 × 844 on mobile. No visible console naming changed after R01, so this refresh captured only the newly mounted pages and left the existing Biflok screenshots intact.

## Retirement-candidate evidence refresh (SW-R03)

The retirement candidate changes browser storage keys, service-worker cleanup and settings API
shape only; no visible console label or artwork changed after the R01 Biflok captures. The 268
PNG files keep their dimensions and only show Biflok naming and assets. `docs/screenshots/README.md`
and `biflok-redesign/a11y.md` were refreshed for the renamed candidate and current paths; screenshot
recapture was not required because no visible surface changed. The full capture remains a
disposable-fixture capture (`.example` hosts, invented names, no household data).
