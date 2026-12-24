# Upgrading to Biflok

This is the owner runbook for moving an existing installation through the Biflok bridge and cutover
candidate to the retirement candidate. Nothing here has been run against a live installation: it does
not restart a stack, migrate a real database, restore an archive, change DNS/ingress/TLS or publish
anything. The release gates and exact commands/results are in the
SW-R03 deployment packet.

Sources: SOL-25,
SW-R02 and the
SW-R03 brief. Release notes:
[CHANGELOG.md](../CHANGELOG.md). Phase gates: Biflok redesign.

## 1. Names and data kept exactly

| Kept item | Where it lives |
| --- | --- |
| Compose project selection, network and named volume `postgres`; mount `/var/lib/postgresql/data` | Compose / operator environment |
| `pgvector/pgvector:pg17`, `POSTGRES_PASSWORD` key, and the existing encryption-key bytes | Compose and operator secrets |
| Existing operator DB/role values (for example the prior `POSTGRES_DB`/`POSTGRES_USER` values) | Operator `.env` or approved DB/role migration |
| Applied migrations `0001` through `0044` as byte-for-byte immutable history; new `0045` losslessly normalizes known default-assistant identifier values with a reversible provenance table | `server/migrations/versions/` |
| People, accounts, credentials, history, ownership, ledger, dedup keys, jobs, memories, bindings | PostgreSQL volume |
| User-chosen assistant names, prompts, wake words, room/owner mappings, satellites, pipelines | PostgreSQL and Home Assistant |
| Existing legal attribution (`credits.json`, MP3 ID3 tags, licences) | Bundled assets / repository |

An existing installation must keep its resolved Compose project name: a different project starts
against an empty volume. New fresh installs default to database/role `biflok`, Compose service
`biflok` and image `biflok:local`; an existing installation keeps its old values by setting them in
the operator `.env` (or through the separately approved DB/role migration rehearsal).

## 2. Candidate sequence and deltas

| Stage | Commit | What changed |
| --- | --- | --- |
| 1. Bridge | `35572f7` | Three-family environment resolution (`BIFLOK_` > `BIFOLK_` > `RETINUE_`), raw equality, coherent groups, key-only conflicts/warnings, API/worker/tools parity, dual-read cookies/storage and legacy assistant-ID acceptance; existing paths and outputs stayed in place. |
| 2. Cutover | `8bef838` | Package, entry points, wheel, Compose service/image/defaults, runtime defaults, web/PWA assets, HA domain and metadata, exports, UA and OpenAPI title/snapshot moved to Biflok; compatibility aliases retained for the dual-read window. |
| 3. Retirement | `9d45ae614a957ec94c5c6e1a2e555ac8bfbfb3e88e9ac399c7d46b2eae76a544` | Legacy package shim, old entry points, retired environment and colony-flag aliases, old cookie/storage fallbacks, old runtime assistant/wake/sound/Matrix-read aliases, old OpenAPI/settings compatibility fields and old commands are removed. Operational details and all candidate checks are in the deployment packet. |
| Review corrections | `dd7c067020ab1bcf5731598b4222b4cb497735cdc5caddb6e0ccfda5effd8c7d` | Lossless 0045 preflight/provenance, executable real-HA 2026.8.2 migration rehearsal, and Traefik v3 file-provider routing/rollback replacing the nginx procedure. Final SW-E05 evidence is in the packet and `biflok-redesign/evidence/SW-E05/`. |

### Reviewed public-contract deltas carried by the cutover and retirement candidates

- `GET /v1/info` `display_name`: `Biflok`; assistants default id `biflok`; `Turn.assistant_id` accepts
  only `biflok` or saved profile IDs at retirement (bridge/cutover accepted the legacy default spelling
  for the migration window).
- `GET /admin/api/settings` exposes canonical `biflok: {api_key, tools_enabled}` only at retirement;
  the cutover candidate exposed both keys during the dual-read window.
- OpenAPI title `Biflok`; snapshot `server/tests/fixtures/openapi/biflok-v1.json`.
- `/agent/api` service/text `biflok`; default UA `BiflokBot/1.0`; export names `biflok-*`; model
  console URL configurable through `BIFLOK_CONSOLE_URL` (default `https://biflok.example`).
- Auth cookie `biflok_session`; browser storage `biflok.*`; service-worker shell `biflok-shell-v1`;
  audio worklet `biflok-capture`; CSS `--biflok-*`; mark `biflok-mark-simple.svg`.
- Home Assistant component `custom_components/biflok`, domain `biflok`, services `biflok.ask` and
  `biflok.reload`, archive `biflok-home-assistant-<version>.zip`, repository links under
  `example/biflok-home-assistant`. The migration helper in `custom_components/biflok/migration.py`
  maps an existing bridge installation's entry domain, entity platform, options, pipelines and service
  calls; it preserves IDs, bindings, titles, options and user wake words.
- Existing CalDAV event UIDs stay untouched on external calendars; new UIDs use the Biflok prefix.
  Existing homeserver room/owner bindings, tokens and notification targets stay untouched. Matrix
  transaction IDs use `biflok-` after the approved retry-drain window.
- Existing API token format `rtn_` and stored token hashes remain valid.

## 3. Compatibility windows and what retirement removes

The retirement candidate keeps explicit compatibility-window definitions for the live rollout, while
removing runtime aliases from this tree:

- **Environment:** old deployments must move whole environment groups to canonical `BIFLOK_*` through
  the bridge/cutover before running retirement. Retirement reads only `BIFLOK_*`; a retired-prefix-only
  startup fails on missing required canonical keys, while retired optional keys are ignored. Rollback
  to cutover/bridge requires the previous operator `.env` and image under the same Compose project.
- **Sessions:** bridge/cutover wrote `biflok_session` and read both cookie names; retirement reads,
  writes and clears only `biflok_session`. Keep the previous image/config for the 30-day session
  lifetime (or explicitly sign users out) before removing old-cookie support on a live install.
- **Browser state:** bridge/cutover wrote `biflok.*` and read/copied legacy storage keys without
  deleting them. Retirement reads/writes/removes only `biflok.*`; old keys remain untouched until the
  browser cleans them or the one-release storage window closes. Service-worker activation deletes every
  cache whose name differs from `biflok-shell-v1`, so the old shell cache is cleaned automatically.
- **Stored identifiers:** migration `0045_biflok_identifier_cleanup` maps only known legacy default
  assistant identifiers (`memories.assistant`, turn/episode/open-loop/self/colony default IDs,
  `p:<person>:<old-id>` thread keys, the person's `assistant` preference, the saved conversation
  `lab_assistant`, and the bundled animal-sound override slug) to `biflok`. It is lossless: a lock and
  upfront preflight reject every key collision in `assistant_modes` or `animal_sound_overrides` before
  any write, with diagnostics naming only the table and conflict kind. It never deletes the old or new
  row, never picks a winner by spelling or timestamp, and records exact rewritten rows in
  `biflok_migration_0045_provenance` so downgrade cannot remap new-origin rows as old-origin. Treat a
  collision as a held deployment: preserve the protected backup, retain the revision at `0044`, and
  resolve the duplicate with the owner before retrying. It does not rewrite custom assistant profiles,
  custom names, prompts, wake words, household content, legal attribution or historical trace text.
  User wake words/options/personas/bindings remain as data; the built-in wake regexes accept Biflok and
  the other persona names, not the retired default spelling.
- **Persisted dedup namespaces:** existing UUIDv5 namespace inputs are frozen in
  `server/biflok/persisted_keys.py` and tested for replay across the dedup fence; changing them would
  duplicate in-flight work. They are historical persisted identifiers, not active product aliases.
- **Home Assistant:** run the SOL-7 migration helper/fixture and the documented HA migration before
  retirement. Runtime HA mapping accepts only canonical `biflok`; the migration helper still contains
  the old domain/service literals solely to convert existing storage and to roll back.
- **Historical documents and attribution:** prior inventories, baselines, dated plans and superseded
  specs live at the pinned commit in
  historical evidence. Animal-sound `credits.json` and MP3
  ID3 attribution retain `Retinue contributors` as legally required credit. The legacy host belongs only
  in the Traefik redirect config `deploy/traefik/biflok.yml` and approved compatibility evidence.

## 4. Database and schema state

| Item | Candidate value |
| --- | --- |
| Alembic head | `0045_biflok_identifier_cleanup` (down revision `0044_biflok_defaults`) |
| Historical revisions | `0001` through `0044` immutable; single head line |
| `0043_biflok_stock_copy` | Appends Biflok stock copy only for the exact untouched single system revision; preserves custom rows |
| `0044_biflok_defaults` | Sets `memories.assistant` default to `biflok`; unchanged by the lossless 0045 correction |
| `0045_biflok_identifier_cleanup` | Lossless normalization of known legacy default identifiers; lock + upfront preflight refuses collisions before writes, provenance makes downgrade exact, custom/new-origin rows survive |
| Live migration | requires separate owner approval; if 0045 reports a collision, hold at `0044`, keep the protected backup and do not edit rows in place; never downgrade `0039_package_history` |

Disposable rehearsals cover fresh install, `0039 -> head` upgrade with synthetic fingerprints, repeat
upgrade no-op, `pg_dump`/`pg_restore` into a second database, `0040` rollback/re-upgrade limits, 0045
collision refusal (both tables independently and together), atomic Alembic revision rollback, normal
rename, safe re-run, provenance downgrade, new-origin preservation, reverse-direction collision refusal,
encrypted secret-key carry-over, and a DB/role rename/rollback check. No live database is changed by the
candidate.

## 5. Rehearsal checks

The exact commands, results, failure cases and artifact digests are recorded in section 5 of the
SW-R03 deployment packet. The
runbook only names the gates: server and web suites, mypy, disposable PostgreSQL migrations/restore,
real Home Assistant 2026.8.2 bridge/cutover rehearsal with archive digests, disposable Traefik v3
redirect/API/SSE/WebSocket rehearsal, wheel/entry-point smoke, browser-state and dedup replay tests, and
the zero-occurrence audit.

## 6. Before any rollout: identify the installation

Record these five items from the approved Compose directory before changing anything:

```bash
docker compose ls -a
docker compose config --images
docker compose config --volumes
docker compose ps
```

Record the image tag/digest, volume name and mount, schema revision from `alembic_version`, the
console release label (`BIFLOK_RELEASE`), and lifecycle configuration outside Compose (restart units,
reverse proxy/ingress, Home Assistant entry/pipeline/satellite bindings, backup jobs). A locally built
`biflok:local` or previous image has no registry digest; record its content id.

## 7. Protected copy and key material

Keep one owner-only (`umask 077`) copy of the resolved Compose config, `.env`/secret source and the
existing encryption key. Stored tokens are Fernet-encrypted with the value carried to
`BIFLOK_SECRET_KEY`; rotate neither the bytes nor the password during the rename. Never print or commit
secret values.

## 8. Backup, restore and DB/role migration rehearsal

Take a logical `pg_dump -Fc` after approved quiescence, verify with `pg_restore --list`, and qualify a
restore into a fresh disposable `pgvector/pgvector:pg17` instance before approval. The repository's
disposable runner (`tools/fresh_install_db.py`) and migration tests exercise fresh/upgrade/restore,
repeat upgrade, `0040` rollback/re-upgrade limits, `0045` collision refusal/provenance rollback and
DB/role rename and rollback. Keep the same Compose project and volume; do not restore over a running
database. A 0045 collision is a hold: leave the revision at `0044`, preserve the backup and operator
notes, and resolve the duplicate with the owner before retrying.

## 9. Cutover deployment order (each phase separately approved)

1. **Pin and verify the bridge** (`35572f7` or later bridge tip) with old env spellings, same Compose
   project, volume, DB/user and old HA domain. Keep old clients, cookie and storage state working.
2. **Move operator env groups** to canonical `BIFLOK_*` with equal raw values as desired during bridge
   observation. Keep `POSTGRES_DB`/`POSTGRES_USER` existing values unless the approved DB/role rename
   path is chosen.
3. **Apply the cutover candidate** (`8bef838`): update image/Compose service/defaults, run additive
   `alembic upgrade head` through `0044` (or head when approved), verify `/healthz`, `/v1`, SSE,
   console, worker, exports and `/admin/api/settings` dual keys. Keep the previous image, protected
   config and backup.
4. **Home Assistant:** follow the migration section in `ha-integration/README.md`. With HA stopped,
   install `custom_components/biflok`, dry-run then apply
   `custom_components/biflok/migration.py --config-dir /config --apply --backup-dir
   /config/biflok-migration-backup`, start HA normally, and verify the preserved entry/entity IDs,
   options, pipeline entity reference, `biflok.ask` and sensors; keep the protected backup and bridge
   archive for rollback. Existing HA clients that do not follow redirects must explicitly change the
   base URL to `https://biflok.example`.
5. **Ingress/DNS/TLS:** `https://biflok.example` is canonical; deploy the Traefik v3 dynamic route
   group in `deploy/traefik/biflok.yml` for the canonical host and the authorized legacy-host redirect,
   preserving path/query without a redirect loop. Keep unrelated live aliases and route files untouched.
   Rehearse with synthetic hosts before touching live ingress, and keep `deploy/traefik/biflok.rollback.yml`
   plus the previous dynamic directory backup ready.
6. **Matrix:** new display/device metadata is safe; drain the in-flight retry window before switching
   the transaction-ID prefix so a retried send cannot duplicate. Existing rooms/owner bindings/tokens
   stay untouched.
7. **Apply retirement** (`9d45ae61`, with the `dd7c067` lossless 0045/HA/Traefik corrections) only after the cookie/session, storage, HA and client
   adoption windows close and `0045` runs with approval; verify durable data, wake behavior, API/SSE/WS
   and the audit exceptions in the packet.
8. **Observed acceptance before closing the rollout:** existing clients, old cookies/storage windows,
   HA entries, exports, dedup replay, backup/restore and the package/HA/registry publication checks all
   pass. Publication and live operations remain separate approvals.

## 10. Rollback

- **Retirement -> cutover:** select the cutover image (`8bef838`) with canonical `BIFLOK_*` settings
  under the same Compose project/volume; it reads normalized `biflok` rows and dual-read browser state.
  Migration `0045` downgrade uses its provenance table to restore the exact legacy identifier mapping
  and refuses safely if a new-origin row would collide with an old key.
- **Cutover -> bridge:** select the bridge image with old `RETINUE_*` spellings under the same Compose
  project/volume; it accepts both assistant IDs and reads the same durable data. If an installation
  renamed DB/role or the schema rehearsal requires it, restore the approved backup into a fresh volume
  and rehearse the cutback; never overwrite a running database.
- **Home Assistant:** stop HA, run
  `python3 custom_components/biflok/migration.py --config-dir /config --rollback --backup-dir
  /config/biflok-migration-backup`, remove `custom_components/biflok`, restore the bridge
  `custom_components/retinue` copy and protected `.storage` backups (or reinstall the old archive),
  then restart and verify entries/entities/pipelines/satellites.
- **Ingress/Traefik:** swap `deploy/traefik/biflok.yml` for `deploy/traefik/biflok.rollback.yml` (or
  restore the previous dynamic-directory backup), verify router health and remove any obsolete direct
  legacy-host router definitions before declaring rollback complete.
- **Browser/old clients:** old keys/cookies may remain on disk; clearing/deleting them is a separate
  user/browser action. Old cookie clients require sign-in after retirement. Never use
  `docker compose down -v` as rollback and never downgrade `0039_package_history`.

## 11. Approvals that are separate

Each of these needs its own recorded owner approval: live production deploy/restart, migration or
restore against a real DB, live Home Assistant changes, DNS/ingress/TLS/redirect changes, new repo or
HACS publication, release notes/screenshots/archive/image publication, and retirement/alias removal.
