# Biflok redesign

## Biflok identifier classification

| Classification | Examples from the repository | Decision |
| --- | --- | --- |
| Cosmetic platform copy | HTML and PWA names, console chrome, product explanations, docs headings | Introduce Biflok in the cosmetic release using the file-level allowlist. |
| Public contract | `/v1/converse`, `/v1/info`, `/v1/bridge`, `/healthz`, `/admin/api/*`, `/agent/api/*`, JSON fields, SSE event names, routes and client conventions | Freeze existing behavior. Any new identifying metadata needs the additive contract review in SOL-8. Existing client names, export filenames and default provider user agents stay for this release. |
| Public deployment contract | `BIFLOK_*` settings, Python distribution and imports, Compose commands, image names, published links, HA/HACS domain and archive paths | Keep existing spellings. SOL-5 owns additive env aliases and precedence. Defer external renames to an owner-approved migration. |
| Internal persistent | Postgres and Compose storage names, Alembic revision chain, browser storage and service-worker caches, HA entries and identity keys, default assistant ID `biflok`, Matrix/account identities | Preserve the identifiers. Refer to SOL-6 and SOL-7 for persistence and HA upgrade requirements. Preserve all persona names and wake words. |

Classify an occurrence by the value consumers use. For example, `Biflok` in an HA integration description can be cosmetic while `biflok` in a config entry, domain, manifest key, link or archive name has compatibility implications.

## Existing runtime

| Capability | Current implementation and constraint |
| --- | --- |
| Ingress, trust and routing | `server/biflok/api.py`, `conversation.py`, `identity.py`, `fast_path.py` and `routing/catalog.py` already route audio, web and API turns. Keep deterministic controls on their existing path. Keep principal and policy checks before tools and carry the originating persona and channel through the reply. |
| Delegation and experts | `server/biflok/delegation.py` and `pipeline.py` already offer bounded subagent fan-out on eligible turns with capacity, share tool scope and budget, and return findings to one reply. The routing catalog defines existing expert lanes. Preserve all of these paths until colony execution has a qualified replacement. |
| Model capacity | `server/biflok/llm.py` provides per-endpoint slots, and `config.py` and `model_settings.py` supply environment defaults plus saved overrides. Multiple model roles can share one endpoint. The scheduler must preserve account limits, free leases and let foreground work proceed without coordinator deadlock. |
| Durable work | `server/biflok/jobs.py`, `schedules.py`, `watch_runs.py` and `agent_runs.py` already process scheduled work, standing watches and research. Reuse their ownership, scheduling and delivery contracts. Mission, assignment and dependency state are proposed additions. |
| External effects | `server/biflok/tools/ledger.py`, `tools/execution.py` and `tools/policy.py` already track effects and enforce policy. Uncertain actions must reconcile without blind retry. Planning, proposing and applying effects are separate steps. |
| Memory and telemetry | `server/biflok/memory.py`, `recall.py`, `people_api.py`, `telemetry.py` and `agent_api.py` provide scoped history, review, trace access and retention. Keep private/shared distinctions and extend export, deletion and retention to durable mission state before enabling it. |
| Storage | `server/migrations/versions/` currently reaches the additive `0040_colony_missions.py`. Postgres, its persistent volume and the `biflok` package and Compose identity stay in place. |
| Console and integrations | The route table in `web/src/lib/router.tsx` directs auth-scoped views. The console and HA integration consume existing HTTP, WebSocket and SSE contracts. Carry forward existing navigation and permission checks. |

## Inventory and baseline evidence

- Biflok occurrences and preservation rules cover the server, console, HA component, deployment files and docs and tools. The environment inventory distinguishes shared settings, direct runtime reads and build/Compose-only keys.
- The route and SSE inventory, console view map and asset inventory describe the source baseline. Keep compatibility tests tied to those contracts as additive work lands.
- Baseline reports cover pytest, mypy, web build, offline evaluation and synthetic concurrency. The original baseline recorded stale test expectations for the addressed greeting and policy corpus size, plus four existing type errors. The test expectations on `redesign` now check the intended greeting and require every current policy case to pass with zero writes. The synthetic timing uses the existing slot scheduler, with a staged model stub and in-memory light fixture. Treat model timing, progress and real device latency as separate from those measurements. Colony mode remains pending.

## Phase gates and rollback

| Rollout stage | Gate before activation | Rollback |
| --- | --- | --- |
| 1. Cosmetic rebrand | Build, static asset and deep-link checks, responsive and keyboard review. Preserve install identity. | Revert rendered copy and assets with a previous build. |
| 2. Compatibility aliases | Prove settings precedence, API/worker parity, existing install and an isolated fresh/upgrade path with synthetic data. | Use the previous image and legacy key spellings. Keep the existing database and volumes. |
| 3. Schema and observation | Additive schema, isolation, export, deletion and retention proven against an isolated database. Shadow planning records observations with zero dispatch and no new latency regression. | Turn off planning and keep additive schema until a separately reviewed data lifecycle decision. |
| 4. Bounded read-only execution | One- and three-slot synthetic latency, cancellation, failure, budget and lease checks. | Turn off execution first. Existing delegation and deterministic routes remain available. |
| 5. Verification and proposals | Permissions, confirmation, ledger and uncertain-effect recovery verified. Owner approves any live activation. | Disable live-action dispatch. Preserve ledger evidence and reconcile outstanding actions through existing procedures. |
| 6. Standing missions and console | Delayed work rechecks scope. UI preserves all routes, and both roles see only authorized data. | Disable UI and admission of new mission work. Review pending work before any restart. |
| 7. Optional distributed workers | Prior gates plus multiworker claim and restart tests, capacity and privacy review. | Return to the prior scheduler topology through a separately approved deployment. |

All operational steps remain subject to the owner's hard-limit approval. This plan has no deployment side effects.
