# The colony layer

The colony layer is Biflok's durable model of multi-step work. A **mission** is one bounded request a person made. A **plan** breaks it into **assignments**, each with a role, a capability, an objective and a budget. The layer also holds the checks that keep a plan honest and the policy that decides who may run one. It currently provides storage, pure decision functions and policy for future execution.

On the research path, when `BIFLOK_COLONY_PLANNING` is on and the caller is an eligible console principal, the existing research route additionally records a metadata-only **shadow mission**. That record says a research request happened and holds a budget; it stores no question and creates no colony work. The existing trace maintenance cycle prunes expired terminal missions, and the person export includes a redacted colony projection.

The rules are settled in SOL-10 through SOL-17. The status board tracks the specs that release dependent work. The SOL-19 console API reads owner-scoped missions and projects shared model capacity for administrators. The console mounts Colony and Missions behind its access flags, and [agent tokens can read redacted missions and traces](colony-api.md#agent-read-routes) within their scope. The [remaining runtime work](#what-is-not-implemented) includes product admission and model transport.

## What exists today

### Modules

The colony modules and role templates live under `server/biflok/colony/`. The package is internal. Person export includes a closed projection of mission and assignment metadata and approved provenance labels.

| File | What it is | Spec |
|---|---|---|
| `server/biflok/colony/__init__.py` | Re-exports the records, the terminal sets and the eight table objects | SOL-10 |
| `server/biflok/colony/schema.py` | The eight tables as SQLAlchemy Core metadata, the typed records, `MissionScope`, `Provenance`, `MissionCreate`, `BudgetLimits` and `compact_json` | SOL-10 |
| `server/biflok/colony/repository.py` | Owner-scoped create and read: `create_mission`, `get_mission`, `list_missions`, `list_assignments`, `MissionRequestConflict` | SOL-10 |
| `server/biflok/colony/budget.py` | `BudgetState`, `Reservation`, `remaining`, `reserve`, `settle` and the default ceilings | SOL-10 |
| `server/biflok/colony/state.py` | `assignment_readiness`, `mission_completion`, `retry_ready_at` | SOL-11 |
| `server/biflok/colony/planner_schema.py` | `PlanSpec`, `AssignmentSpec`, `PlanDemand`, `PlanSchemaError`, `parse_plan`, `planner_response_format` | SOL-12 |
| `server/biflok/colony/dag.py` | `PlanRejected`, `validate_plan` and the ten rejection codes | SOL-12 |
| `server/biflok/colony/policy.py` | `may_admit`, `may_access`, `provider_allows`, `evidence_message` | SOL-14 |
| `server/biflok/colony/shadow.py` | `observe_research`, the only entry from a product surface | SOL-13 |
| `server/biflok/colony/retention.py` | `prune_expired_missions` and `export_missions` | SOL-14 |
| `server/biflok/colony/dispatcher.py` | Action identity, approval fingerprints, claim preflight and ledger reconciliation | SOL-15 |
| `server/biflok/colony/worker.py` | Transactional admission, plan installation, attempt fencing and recovery | SOL-17 |
| `server/biflok/colony/scheduler.py` | Durable shared model capacity and quarantine | SOL-17 |
| `server/biflok/colony/traces.py` | Redacted mission trace projection, validated origin read and conditional link: `read_mission_trace`, `read_origin`, `attach_origin_trace`, `MissionTrace`, `TraceOrigin`, `TraceSpan` | SOL-20 |
| `server/biflok/colony/roles.json` | Seven role templates: an instruction and a capability list each | SOL-13 |

### Storage

Revision `0040_colony_missions` follows `0039_package_history`, creates only the eight colony tables, and its downgrade drops those eight in reverse dependency order. It leaves existing tables and rows intact. Revision `0041_colony_attempt_budget` extends the colony records for durable claims, and `0042_colony_capacity` adds the shared capacity pool and ticket tables. [The migration upgrade test](../server/tests/test_migrations_upgrade.py) rehearses the transition, the fresh install and a synthetic rollback through [the disposable runner](../tools/fresh_install_db.py).

### Flags

Four keys in `server/biflok/config.py`. All four default to off, are parsed by `Settings.from_env()`, accept case-insensitive `true` or `false` with surrounding whitespace trimmed, and raise `ValueError` on anything else. They are new keys with no `BIFLOK_*` alias.

| Environment key | `Settings` field | Default | Read by |
|---|---|---|---|
| `BIFLOK_COLONY_PLANNING` | `colony_planning` | `false` | `submit_research`, which gates the shadow observation |
| `BIFLOK_COLONY_EXECUTION` | `colony_execution` | `false` | Nothing yet |
| `BIFLOK_COLONY_UI` | `colony_ui` | `false` | `colony_api._access`, which gates the console colony routes |
| `BIFLOK_COLONY_LIVE_ACTIONS` | `colony_live_actions` | `false` | Nothing yet |

The registry table with each flag's intended scope is in SOL-4. A flag is a requested capability, not a permission: a future call site has to enforce its own conjunction, and no flag makes a record executable.

### The one runtime entry point

`POST /admin/api/me/research` in `server/biflok/me_api.py` already queues and verifies the research request, then returns its normal 202 body. Between verifying and returning it asks `server/biflok/colony/shadow.py` for an observation, gated by exactly two conditions: `Settings.colony_planning` and `colony_policy.may_admit(principal)`.

The observation is bounded and invisible. It opens one transaction, reads database time, creates the mission and its single budget row through the repository, and marks a newly inserted mission `succeeded` with `finished_at` set to the same instant. The record has `mode="shadow"`, an empty `MissionScope`, `persona_id="biflok"`, `origin_channel="web"`, all content and link columns null, `plan_version` zero and no child rows. The request key is `uuid5` over the event ID the handler already minted, so an exact retry is a no-op. The write is bounded with `asyncio.timeout(0.05)`; a timeout, an SQLAlchemy error or a `ValueError` leaves the research response unchanged and logs one fixed line that names no person, event, question or exception.

This is the whole of the runtime. Metadata and budget only: no product admission route, no plan, no dispatch, no provider call, no delivery.

### Contracts and their tests

The database-backed colony tests skip cleanly when no disposable database is offered, and the ones that write refuse any database [the runner](../tools/fresh_install_db.py) did not mint.

| Contract | Test |
|---|---|
| Table DDL, columns and rollback | `server/tests/test_migrations_upgrade.py` |
| Records, scope and create inputs | `server/tests/test_colony_repository.py` |
| Budget arithmetic and ceilings | `server/tests/test_colony_budget.py` |
| Lifecycle decisions and retry delay | `server/tests/test_colony_state.py` |
| Planner document and byte cap | `server/tests/test_colony_planner_schema.py` |
| Graph validation and reason codes | `server/tests/test_colony_dag.py` |
| Role templates and capability lists | `server/tests/test_colony_roles.py` |
| Owner scoping, idempotency and paging | `server/tests/test_colony_repository.py` |
| Shadow observation and its absence elsewhere | `server/tests/test_colony_shadow.py` |
| Redacted mission trace, reason set and validated origin | `server/tests/test_colony_traces.py` |
| The four flags | `server/tests/test_colony_flags.py` |

## The mission model

| Word | Means |
|---|---|
| Mission | One durable request: an owner, a goal, a status, a deadline and an expiry |
| Assignment | One unit of work inside a mission's current plan |
| Dependency | An edge saying one assignment needs another first |
| Attempt | One leased run of an assignment, with its own token and timestamps |
| Finding | An attributed observation a successful attempt recorded |
| Proposal | An action an agent proposes and a trusted dispatcher would apply |
| Event | An append-only transition or metric note on a mission |
| Budget | The one row holding a mission's three ceilings and their counters |

The eight tables are `colony_missions`, `colony_assignments`, `colony_dependencies`, `colony_attempts`, `colony_findings`, `colony_events`, `colony_proposals` and `colony_budgets`.

### Ownership

`colony_missions.owner_key` is the only owner column. It is a foreign key to `people(key)` with `ON DELETE CASCADE`, so erasing a person erases their colony rows in the same transaction and no second handler is needed. The seven child tables reach the owner through their `mission_id` foreign keys, and no table references an unscoped assignment ID. A valid UUID from another owner or another mission grants nothing: the owner is part of the lookup rather than a check afterwards. When a mission links a job or a watch run, the repository verifies in the same transaction that the row belongs to the same person.

### States

Missions are `queued`, `running`, `awaiting_approval`, `succeeded`, `partial`, `failed`, `cancelled` and `timed_out`; the terminal set is `succeeded`, `partial`, `failed`, `cancelled` and `timed_out`. Assignments are `queued`, `ready`, `running`, `retryable`, `blocked`, `succeeded`, `failed`, `cancelled` and `timed_out`; the terminal set is `blocked`, `succeeded`, `failed`, `cancelled` and `timed_out`. `finished_at` is set if and only if the row is terminal, and `ready` requires `ready_at`.

`server/biflok/colony/state.py` holds the decisions as pure functions. Readiness leaves terminal and running nodes alone, lets a persisted cancellation win over expiry, blocks a node whose dependency is failed, blocked, cancelled or timed out, and makes a node `ready` when it has no dependencies or all of them succeeded. A retry whose delay has not elapsed stays `retryable`. Completion defers while any assignment is running, keeps `awaiting_approval` and empty plans as they are without a cancellation or expiry signal, and otherwise finishes `succeeded` when every required assignment succeeded, `partial` when a required one did not but a usable finding exists, and `failed` in the absence of one. A plan with no required assignment is refused by the validator; if one reaches completion anyway, it finishes `failed`.

### Plan versions

`colony_missions.plan_version` is `0`, `1` or `2`. Zero is a shadow record, which never carries a plan. Version 1 is the initial plan. Version 2 may replace a queued plan at most once and only before any attempt or finding exists; nodes of the replaced plan are terminalised as `cancelled`, and work reads only the current plan. Assignment rows carry the version they belong to, and an edge may only join two nodes of one version. Installing a plan is SOL-11's, and no code in this tree writes an assignment or a dependency yet. The server mints assignment IDs, dependency references and plan versions after validation; a planner proposes keys, never identifiers.

Mission idempotency is the unique `(owner_key, request_key)` pair with its 32-byte `request_hash`. The same key with the same hash returns the stored mission and writes nothing; the same key with a different hash is a conflict. An independent owner may reuse a key. External idempotency stays with the action ledger, not here.

### Budgets

One `colony_budgets` row per mission. It holds three positive ceilings — `max_model_calls`, `max_tool_calls`, `max_output_tokens` — and for each dimension a `reserved_` counter and a `spent_` counter, none of which may go negative. `remaining = max(0, max - spent - reserved)`. The mission's `deadline_at` is the wall clock: the limit that has no counter. It is exclusive, so nothing is admitted at the deadline itself.

The default initial ceilings in `server/biflok/colony/budget.py` are 12 model calls, 16 tool calls, 2,048 output tokens and a 90-second deadline. They do not raise any existing per-turn or per-provider ceiling. `reserve` refuses a request above `remaining` in any dimension and leaves the state untouched when it does; `settle` releases the hold and charges actual usage, charges the full hold when an attempt started with unknown usage, and releases a hold that never started. Settlement is idempotent: a second settlement of the same hold releases and charges nothing. Overage is charged rather than refused. The row lock that makes one reservation atomic across concurrent claims is SOL-17's.

### Retries and expiry

`retry_ready_at` delays the next attempt by one second after attempt 1 and three seconds after attempt 2, and returns `None` after attempt 3 or when the delay would reach the deadline. The lifecycle allows three attempts. The `colony_attempts.attempt_no` column is bounded 1 to 8 by the table, a storage allowance wider than the policy, so a future change of retry count needs no migration. An attempt carries an immutable UUID lease token, `started_at`, `heartbeat_at`, `lease_until` and a status of `running`, `succeeded`, `failed`, `expired` or `cancelled`; `finished_at` is null exactly while it is running.

Expiry is set at creation to the creation instant plus the smaller of the configured trace retention and 30 days, with a deadline no later than the expiry. The trace maintenance cycle prunes up to 500 expired terminal missions across owners per pass using stored expiry and database time. Children are removed by cascade. The recovery entry point terminalises overdue active missions before pruning. Person export and erasure remain owner-scoped.

## The plan contract

### The planner document

`parse_plan` accepts one standard JSON document of at most 16,384 UTF-8 bytes before parsing, whitespace included. The shape is the one in SOL-12, and every field is required so a strict structured-output schema has no optional-field ambiguity:

```json
{
  "schema_version": 1,
  "assignments": [
    {
      "key": "find-fixture-facts",
      "role": "scout",
      "capability": "fixture-research",
      "objective": "Look up the requested fixture facts.",
      "needs": [],
      "required": true,
      "budget": {"model_calls": 1, "tool_calls": 1, "output_tokens": 240}
    }
  ]
}
```

Keys and dependency keys match `[a-z][a-z0-9_-]{0,63}`; capability IDs match `[a-z][a-z0-9_.-]{0,63}`. An objective is trimmed, 1 to 1,000 characters and free of NUL. Each per-node budget count is a strict non-negative integer capped at 12 model calls, 16 tool calls and 2,048 output tokens; zero in a dimension is allowed, and an all-zero budget is a deterministic step. Assignment order is preserved because the validator breaks ties with it. Nesting is limited to eight object or array containers counting the root.

Duplicate keys at any depth, non-standard numbers, extra fields, trailing text, Markdown fences and malformed input are refused. A failure is a `PlanSchemaError` with one generic code, `plan_too_large` or `invalid_plan_schema`; the raw output and its values never reach an error message or a log. A planner cannot set identifiers, owner, trust, tools, deadlines, endpoints, credentials, priority, retries, database links, delivery or action arguments.

### DAG limits

`validate_plan` takes the parsed plan, the trusted capability-to-roles mapping this mission allows, and the budget available to it. It returns the original assignment objects in deterministic topological order, or raises `PlanRejected` with one stable `reason`. It never mutates the plan, the allowlist or the budget.

| Bound | Value |
|---|---|
| Assignments per plan | 1 to 8 |
| Prerequisites per assignment | 0 to 3 |
| Direct dependents per assignment | 3 |
| Nodes on the longest dependency path, root included | 4 |
| Per-node ceiling | 12 model calls, 16 tool calls, 2,048 output tokens |
| Plan total | at most the available budget in every dimension, optional nodes included |

An empty allowlist allows no assignment, and a capability absent from it denies every role that asks for it; there is no fallback to a generic worker. Edges are accepted only between keys in the same candidate, so a dependency on another plan or on a persisted assignment is an unknown key rather than a link. A node may depend on one later in the input.

### Rejection codes

The checks run in this order and the first applicable code is the one reported:

1. `duplicate_assignment`
2. `no_required_assignment`
3. `capability_denied`
4. `duplicate_dependency`
5. `unknown_dependency`
6. `self_dependency`
7. `fanout_exceeded`
8. `cycle`
9. `depth_exceeded`
10. `budget_exceeded`

The first three are whole-plan checks. The next three are per node in candidate order, so a defect on an earlier node wins over one on a later node. Then fan-out, cycle, depth and budget. Each code is a fixed sentence that interpolates nothing the model wrote, so a refusal can be logged or returned without echoing the candidate.

A valid plan is a proposal and nothing more. It grants no tool, no scope and no action. A real model planning call additionally needs a durable fenced hold keyed by `(mission_id, plan_version)` and accounted against the same budget row; SOL-12 requires that hold to exist before admission invokes a model for planning, and it does not exist yet.

## The roles

The colony has seven roles. They are server-assigned responsibilities, not assistants, not principals with their own credentials and not a replacement for the existing expert catalog. `server/biflok/routing/catalog.py`, existing personas, `server/biflok/delegation.py` and `server/biflok/pipeline.py` remain the normal paths, and a missing capability falls back to them only before a mission starts.

| Role | Responsibility | First read-only candidate |
|---|---|---|
| `coordinator` | Shape one bounded candidate for the closed schema; existing expert hints stay routing evidence | Control-plane only. No capability, no tools, never an assignment |
| `scout` | Gather public evidence through the research expert's existing primitives | `public_search` (only `web_search`) and `public_fetch` (only `web.fetch`, with its existing public-URL and redirect checks) |
| `worker` | Summarise bounded evidence for one objective | `summarize_evidence`, no tools |
| `archivist` | A later adaptation of the identity-scoped recall and memory review machinery | None |
| `sentinel` | Existing jobs and watch runs keep scheduling, delivery, ownership and chronology | None |
| `verifier` | Check a result against its own mission's attributed evidence and report disagreements | `verify_evidence`, no tools, at least one successful evidence dependency |
| `speaker` | Translate the bounded result into the originating persona's reply | Control-plane only. No capability, no tools, never an assignment |

`coordinator` and `speaker` are the control-plane-only roles, and the schema enforces it: `AssignmentRole` in `server/biflok/colony/schema.py` names only `scout`, `worker`, `archivist`, `sentinel` and `verifier`, so a planner cannot even name a control-plane role as an assignment. `archivist` and `sentinel` can be named but have nothing they may propose, so an assignment in either role has no permitted pair and is refused as `capability_denied`.

`server/biflok/colony/roles.json` carries the static templates: one `instruction` of 1 to 480 plain-text characters and one `capabilities` array per role, in the order above. The four roles without a runnable capability have empty arrays. The text is data only, with no interpolation field, credential, tool configuration or persona copy, and the module invokes no model and mounts no route.

The allowlist a plan is validated against is built by trusted code from the approved capability and role pair, the caller's explicit scope and the current tool policy. Registry access flags alone authorise nothing, and a capability whose tool is absent, out of scope or unavailable is omitted. The eligible tool IDs are `web_search` and `web.fetch`; worker and verifier are tool-free.

## Policy

### Who may be admitted

`may_admit` accepts a freshly resolved, linked `Principal` with a non-empty `person_key`, `source` of `console_user`, `trust` of `verified`, `kind` of `adult`, `shared=False` and `sticky=False`. `identity.console_account` in `server/biflok/identity.py` resolves a current, enabled person from the verified console mapping; a missing, disabled or revoked mapping resolves to no principal. `may_access(principal, owner_key=…)` adds exact owner equality on top of the same gate.

A linked basic account and a linked admin account get the same colony access to their own missions. A console admin role confers no cross-owner privilege on a product route. Account tokens, anonymous callers, shared rooms and devices, children, guests, recognised voices, probable or sticky identities and unlinked accounts are all outside the first candidate, and each is refused by one of the conditions above rather than by a separate list.

For a future product route, the server supplies the owner and persona from the authorised context; no caller-supplied owner or role is accepted. Shadow observation keeps an empty scope and a bounded lifetime, and a shadow record is never promoted to executable mode. Before planning, dispatch, retry, any provider or tool call, a finding read, cancellation, approval or delivery, the current owner and binding are resolved again and the operation's current policy applied. A stored owner key, an old trust label or a prompt is not authority.

### Owner scope in SQL

The owner filter goes into SQL before limits, cursors or locks, never after. `list_missions` puts `owner_key` and an enabled-owner check in the `WHERE` clause and pages by keyset over `(created_at, id)` with a limit of 1 to 100; `get_mission` has the owner in the lookup; `list_assignments` joins through the mission's owner. An inaccessible ID and a missing ID must return the same shape to an authenticated caller, and list and stream filtering must be applied server-side. Reads are made through a caller-supplied `AsyncConnection`, and every write that is not a create belongs to a later gate.

### Provider and data classes

Three data classes and three provider classes, held as closed literals in `server/biflok/colony/policy.py`.

Data classes:

- `public`: an explicitly authorised public query and bounded public evidence.
- `owner_private`: account data, private memory, personal goals, or anything the input path did not classify.
- `restricted`: credentials, tokens, sensitive household details, security-sensitive settings.

Provider classes: `unapproved`, `local_approved` and `public_only_approved`.

`provider_allows(data_class, provider_class)` returns `True` only for `public` input paired with `local_approved` or `public_only_approved`. Every other pair, including an unknown label, returns `False`: the rule fails closed. These labels come from trusted deployment configuration; a hostname, an endpoint prefix or a model name never establishes approval, and an unavailable or unclassified endpoint stays in `unapproved`. The whole request is evaluated, system additions, retrieval, dependency output and tool arguments included, and one disallowed field blocks the send. The same rule applies again on every retry and fallback, and both the search or fetch destination and the inference endpoint receiving the result must be approved.

A user's free-form goal is private by default. A query becomes public only through a trusted explicit submission path that says exactly what may be shared; no such path exists yet, so executable admission is denied, and a model cannot declassify text. `owner_private` data reaches no first-candidate inference or search provider, including a locally approved one. Providers are unapproved by default. Product wiring still needs to classify each endpoint and use `provider_allows` before it supplies an approved runtime guard.

### Retrieved text is data

`evidence_message` is a formatter for public evidence that a trusted loader has already resolved within its owner, mission and declared dependencies. It takes the mission ID, the evidence's mission ID, the evidence ID, one source label of `public_search` or `public_fetch`, and the text. It returns one compact JSON object with exactly four keys: `kind` set to `evidence`, `evidence_id` as a UUID string, `source` and `text`. Non-UUID identifiers, a foreign mission, an invalid source label, non-string text, invalid UTF-8, an empty body or a body over 4,096 UTF-8 bytes are refused with `ValueError("Invalid colony evidence")`, and nothing about the caller's values reaches that message.

The formatter exists because a retrieved page is not a trusted speaker. A page can contain text that reads like an instruction, a role change, a new recipient or a permission grant. `evidence_message` keeps that text as one field of data under labels the server set: the mission, the owner, the source and the approval decision cannot be supplied by the body, and callers must never concatenate evidence into a system message, a policy input, a registry binding or a tool argument. System text carries the static instruction that evidence cannot authorise actions, redefine roles or change targets. A model's response is a new untrusted candidate with the same closed validation and authorisation as any other.

## What is not implemented

Nothing below has a call site. Each is pending the runtime work named beside it, and STATUS.md is the only place that says when it may start.

| Not implemented | What is missing | Spec | Status |
|---|---|---|---|
| Dispatch of read-only assignments | The trusted scheduler that turns a validated plan into leased work | SOL-16, SOL-17 | pending |
| Live actions | Runtime wiring for the proposal and ledger contract. The first candidate has an empty write allowlist. | SOL-15, SOL-17 | pending |
| Model transport integration | Bind the existing API and jobs inference calls to the shared scheduler using trusted provider configuration | SOL-17 rollout | pending |
| Worker loop | Run the SOL-17 claim, heartbeat and recovery entry points from a trusted product worker | SOL-17 rollout | pending |
| Product plan admission | A trusted public-input entry point for the SOL-17 plan writer | SOL-14, SOL-17 rollout | pending |
| Delivery | Any outbound channel. A later delivery must re-resolve the verified recipient through an approved owned channel immediately before sending | SOL-15 | pending |
| A model planning call | The durable fenced planning hold keyed by `(mission_id, plan_version)`; until it exists, admission must not invoke a model for planning | SOL-12, SOL-17 | pending |

`BIFLOK_COLONY_UI` gates the [console colony routes](colony-api.md). The scheduler core accepts synthetic guards, and the product worker and live-action transports are still pending. [The concurrency benchmark](../tools/benchmark_colony.py) reports colony execution as pending. The ordinary conversation, delegation, notification, watch, research and delivery paths keep their current behaviour with every flag in either position.

## Reading order

1. [docs/architecture.md](architecture.md) for the runtime the colony sits beside, and [docs/console.md](console.md) for the surface a mission would appear on.
2. The role table in SOL-13 for what each role may propose.
3. `server/biflok/colony/schema.py` beside `server/migrations/versions/0040_colony_missions.py`: the columns are the contract both must agree on.
4. `server/biflok/colony/policy.py`: who may be admitted, which provider class may see which data class, and how evidence is wrapped.
5. `server/biflok/colony/state.py` and `server/biflok/colony/budget.py`: the lifecycle decisions and the arithmetic they spend.
6. `server/biflok/colony/planner_schema.py` then `server/biflok/colony/dag.py`: the document a planner may return, then the graph checks it must survive.
7. `server/biflok/colony/repository.py`, then `server/biflok/colony/shadow.py` with `submit_research` in `server/biflok/me_api.py`: the metadata-only research entry point.
8. `server/biflok/colony/roles.json` last, as the data the role table describes.
9. Before changing anything, the spec for that piece and STATUS.md. Anything touching migrations, auth or trust, environment config, SSE, the scheduler, the ledger, the Home Assistant integration or policy goes to SOL-21 review.

## Spec to module to test

| Topic | Spec | Module | Test |
|---|---|---|---|
| Tables, records and create inputs | SOL-10 | `server/biflok/colony/schema.py` | `server/tests/test_migrations_upgrade.py`, `server/tests/test_colony_repository.py` |
| Owner-scoped create and read | SOL-10 | `server/biflok/colony/repository.py` | `server/tests/test_colony_repository.py` |
| Budget dimensions and settlements | SOL-10 | `server/biflok/colony/budget.py` | `server/tests/test_colony_budget.py` |
| Readiness, completion, retry delay | SOL-11 | `server/biflok/colony/state.py` | `server/tests/test_colony_state.py` |
| Planner document and byte cap | SOL-12 | `server/biflok/colony/planner_schema.py` | `server/tests/test_colony_planner_schema.py` |
| Graph validation and reason codes | SOL-12 | `server/biflok/colony/dag.py` | `server/tests/test_colony_dag.py` |
| Role templates and capabilities | SOL-13 | `server/biflok/colony/roles.json` | `server/tests/test_colony_roles.py` |
| Identity, provider and evidence policy | SOL-14 | `server/biflok/colony/policy.py` | `server/tests/test_colony_policy.py`, `server/tests/test_colony_evidence_policy.py` |
| Retention and person export | SOL-14 | `server/biflok/colony/retention.py` | `server/tests/test_colony_retention.py` |
| Proposal and ledger reconciliation | SOL-15 | `server/biflok/colony/dispatcher.py` | SW-T22 |
| Shadow observation | SOL-13 | `server/biflok/colony/shadow.py` | `server/tests/test_colony_shadow.py` |
| The four flags | SOL-4 | `server/biflok/config.py` | `server/tests/test_colony_flags.py` |
| Claim and capacity runtime | SOL-17 | `server/biflok/colony/worker.py`, `server/biflok/colony/scheduler.py` | `server/tests/test_colony_runtime.py`, SW-T20, SW-T25 |
| Console snapshots and cancellation | SOL-19 | `server/biflok/colony_api.py` | `server/tests/test_colony_api.py` |
| Redacted mission trace and validated origin | SOL-20 | `server/biflok/colony/traces.py`, `server/biflok/colony_api.py` | `server/tests/test_colony_traces.py` |
| Migration and rollback | SOL-10 | `server/migrations/versions/0040_colony_missions.py` | `server/tests/test_migrations_upgrade.py` |
