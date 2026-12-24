# The colony API

The colony API is the console's read model for missions, their traces and shared model capacity. It is a typed JSON router mounted at `/admin/api/colony` in [`server/biflok/colony_api.py`](../server/biflok/colony_api.py), and it adds routes without changing any existing one: `/v1/*`, the existing `/admin/api/*` and `/agent/api/*` routes and the conversational SSE streams keep their current payloads. It serves seven operations — six `GET` and one `POST` that requests a cancellation. FastAPI publishes every response model in the assembled schema, so the shapes below are checked against `create_app().openapi()` as well as against the handlers.

Reading a mission is not admitting one. This API projects what the durable colony records already hold. **Product admission** — what a person may ask for, and which capability a mission may use — and **transport activation** — which provider a call goes to — are separate work with no route here. Nothing in this API creates a mission, installs a plan, claims an attempt or calls a provider, and the only mutation is a cancellation request. The four colony flags default to off; this router reads exactly one of them, `BIFLOK_COLONY_UI`. With it off the routes still mount and still authenticate, and every capability is false.

The rules these projections implement are settled in SOL-19 and, for the mission trace, SOL-20. The records behind them are described in [colony-architecture.md](colony-architecture.md).

## What one request reads

A read happens inside one `REPEATABLE READ, READ ONLY` transaction, and the caller's console linkage, the projection and `collected_at` are all resolved in it. A list is filtered in SQL before the cursor and limit are applied, and a detail resolves the owner-qualified mission before it reads that mission's children. The trace route resolves the owner-qualified mission and reads its validated origin and current-plan spans in the same snapshot. The cancellation route is the exception: it opens one snapshot to validate, runs the worker's own transaction, then opens a second snapshot to return the mission as it stands.

- `collected_at` is `transaction_timestamp()`: the snapshot instant in UTC. It measures how fresh the read is, **not** a worker heartbeat. A quiet colony still returns a recent `collected_at`.
- UUID values are JSON strings; timestamps are timezone-aware ISO 8601 (`+00:00`).
- A cursor is opaque. Treat it as an uninterpreted token; do not build one.
- Every response under `/admin/api` carries `Cache-Control: no-store`, including the error responses below.

## Authentication and capabilities

The routes use the normal console session (`biflok_session` cookie). A request without a valid session gets the console's existing response, `401 {"detail":"Sign in to continue"}`. No other credential is accepted: an agent token is not, and the old admin `?person=` convention is not — the owner always comes from the session and its current identity mapping, never from the browser, a query parameter or a cursor.

`GET /access` needs only a session and always answers `200` with three booleans. It is the one route that never returns `404`, because "no access" is exactly what it reports.

| `BIFLOK_COLONY_UI` | Console mapping | Console role | `colony` | `missions` | `capacity` |
| --- | --- | --- | --- | --- | --- |
| off | any | any | false | false | false |
| on | none | viewer | false | false | false |
| on | none | admin | true | false | true |
| on | verified console mapping to an enabled adult | viewer | true | true | false |
| on | verified console mapping to an enabled adult | admin | true | true | true |

- `missions` requires a current, verified console mapping from the signed-in account to an enabled adult person. A stale or unverified mapping, a disabled person or a non-adult person all deny it.
- `capacity` requires the existing console admin role.
- `colony` is the union of the other two. It gates the routes whose answer mixes both scopes.

An administrator without a personal mapping may read operational pools and has no personal mission access: they get `capacity: true`, `missions: false`, pools from `GET /overview` and `GET /slots`, and the shared `404` from every mission route. A linked administrator is treated like any linked person for mission data — they see only their own missions and assignments, and the pool aggregates as well. The trace route follows the same owner rule: Basic and linked admin sessions both read only their own mission's trace, and the admin role never widens the owner.

**The shared 404.** A feature that is off, a resource that does not exist and a resource that belongs to someone else are indistinguishable: `404 {"detail":"Colony resource not found"}`. A foreign mission must produce the same status and the same body as a random UUID, so the console can show one empty state for both.

| Status | Body | When |
| --- | --- | --- |
| `401` | `{"detail":"Sign in to continue"}` | No valid console session. Comes from the shared session dependency, before any colony read. |
| `404` | `{"detail":"Colony resource not found"}` | `BIFLOK_COLONY_UI` is off, the caller lacks the route's capability, or the mission is not the caller's. Includes denied and nonexistent alike. |
| `409` | `{"detail":"Mission cannot be cancelled"}` | The cancellation route refused the transition. See that route. |
| `422` | `{"detail":"Invalid colony cursor"}` | The `cursor` value does not decode to a `(created_at, id)` key. |
| `422` | `{"detail":"Check the required fields and their lengths."}` | A query or path parameter failed validation — an out-of-range `limit`, an unknown `status`, an over-long `q` or `cursor`, a `mission_id` that is not a UUID. This is the application-wide validation response. |

The generated schema declares only the `200` responses and, on the four parameterised operations, that application-wide `422`. The `404`, `409` and cursor `422` responses are real but are not expressed in the schema.

## Routes

| Method | Path | Capability | Response model |
| --- | --- | --- | --- |
| `GET` | `/admin/api/colony/access` | session only | `ColonyAccess` |
| `GET` | `/admin/api/colony/overview` | `colony` | `ColonyOverview` |
| `GET` | `/admin/api/colony/slots` | `colony` | `ColonySlots` |
| `GET` | `/admin/api/colony/missions` | `missions` | `MissionPage` |
| `GET` | `/admin/api/colony/missions/{mission_id}` | `missions` | `MissionDetail` |
| `GET` | `/admin/api/colony/missions/{mission_id}/trace` | `missions` | `MissionTrace` |
| `POST` | `/admin/api/colony/missions/{mission_id}/cancel` | `missions` | `MissionSummary` |

## Endpoints

### `GET /access`

Read once per console session to gate routes, the sidebar and the palette. It reports capability only; it does not read a mission or a pool.

| Field | Type | Nullable | Meaning |
| --- | --- | --- | --- |
| `colony` | boolean | no | Any colony access: `missions` or `capacity`. |
| `missions` | boolean | no | Personal mission access for this session. |
| `capacity` | boolean | no | Operational pool access, i.e. the console admin role. |

Errors: `401` only. A `404` from this route is impossible by design — a page that needs one of the other capabilities must read it from this response rather than probe a route and interpret a `404`.

### `GET /overview`

The owned-work summary plus, for administrators, the operational pools.

| Field | Type | Nullable | Meaning |
| --- | --- | --- | --- |
| `collected_at` | string (date-time) | no | Snapshot instant. |
| `queued` | integer | **yes** | Count of the caller's missions in `queued`. `null` without `missions`. |
| `active` | integer | **yes** | Count of the caller's missions in `running` or `awaiting_approval`. `null` without `missions`. |
| `recent_missions` | array of [MissionSummary](#missionsummary) | no | The five most recent of the caller's missions, newest first. Empty without `missions`. |
| `pools` | array of [Pool](#pool) | **yes** | Operational pool aggregates, capped and ordered as described under Pool. `null` without `capacity`; an empty array means no pool is installed. |

`null` and `0` differ on purpose: `null` is "not entitled to know", `0` is "none". The two views are independent — an unlinked administrator gets `null` counts and an empty list next to real pools, and a linked viewer gets counts and a list next to `pools: null`.

Errors: `401`; `404` when `colony` is false.

### `GET /slots`

Assigned work for the signed-in person, next to the pool aggregates an administrator may see. Administrators receive operational pool aggregates only — never another owner's assignment details.

| Field | Type | Nullable | Meaning |
| --- | --- | --- | --- |
| `collected_at` | string (date-time) | no | Snapshot instant. |
| `pools` | array of [Pool](#pool) | **yes** | As in `GET /overview`. `null` without `capacity`. |
| `assignments` | array of [Slot](#slot) | no | At most 16 of the caller's running, unexpired attempt/assignment pairs from current plans, ordered by `started_at` descending, then `mission_id`, then `assignment_id`. Empty for a caller with no mapping. |

An entry qualifies only when its mission is a `read_only` mission that is `running`, has not passed `deadline_at` and has no cancellation requested; its assignment is `running` in that mission's current plan version; and its attempt is `running` with a lease that has not expired. SOL-19 summarises these as "running, unexpired"; the mode, deadline and cancellation conditions come from the handler.

Errors: `401`; `404` when `colony` is false.

### `GET /missions`

A paginated list of the caller's missions, newest first by `created_at` descending then `id` descending. The handler reads one row beyond the limit to decide whether a next page exists and never returns more than `limit` items.

| Query parameter | Type | Default | Limits and behaviour |
| --- | --- | --- | --- |
| `limit` | integer | `25` | 1 to 100 inclusive. Outside that range is a parameter error. |
| `cursor` | string | none | 1 to 192 characters. Pass the previous response's `next_cursor`. SOL-19 does not state this bound; the handler rejects anything outside it. Reset the cursor when a filter changes. |
| `status` | enum | none | Exact match on one of `queued`, `running`, `awaiting_approval`, `succeeded`, `partial`, `failed`, `cancelled`, `timed_out`. Any other value is a parameter error rather than an empty page. |
| `q` | string | none | At most 128 characters. A case-insensitive search for a literal substring of `goal`; SQL wildcards are escaped, so a `%` in the query matches a literal `%`. The value is trimmed, and an empty or whitespace-only value applies no filter. A mission whose `goal` is `null` (a research observation) never matches. |

| Field | Type | Nullable | Meaning |
| --- | --- | --- | --- |
| `collected_at` | string (date-time) | no | Snapshot instant. |
| `items` | array of [MissionSummary](#missionsummary) | no | One page, newest first. Empty when nothing matches. |
| `next_cursor` | string | **yes** | The token for the next page, or `null` when this page is the last. |

Errors: `401`; `404` when `missions` is false; `422` for an invalid cursor and `422` for a parameter error, with the two distinct bodies listed above.

### `GET /missions/{mission_id}`

One owner-qualified mission with its current plan's children.

| Field | Type | Nullable | Meaning |
| --- | --- | --- | --- |
| `collected_at` | string (date-time) | no | Snapshot instant. |
| `mission` | [MissionSummary](#missionsummary) | no | The mission itself. |
| `result_summary` | string | **yes** | The owner-visible outcome text once a mission has one; `null` before that, and for a research observation. |
| `budget` | [Mission budget](#mission-budget) | no | The mission's limits, reservations and spend. Always present. |
| `assignments` | array of [Assignment](#assignment) | no | The current plan's assignments, ordered by `created_at` then `id`. |
| `dependencies` | array of [Dependency](#dependency) | no | Edges between two of the returned assignments, ordered by both IDs. |
| `findings` | array of [Finding](#finding) | no | Findings from succeeded attempts of the returned assignments, ordered by `created_at` then `id`. |
| `proposals` | array of [Proposal](#proposal) | no | Proposals of the returned assignments, ordered by `created_at` then `id`. |
| `can_cancel` | boolean | no | See below. |
| `can_retry` | boolean | no | Always `false` in this candidate. |
| `trace_id` | integer | **yes** | The legacy numeric turn link. Returned only for a linked administrator reading their own mission whose retained origin passes SOL-20 validation; `null` otherwise, including for a Basic session on its own mission. |

The handler bounds these collections: assignments at 8, findings at 64, proposals at 64, after filtering to the current plan. SOL-19 states no bound for the detail lists, so treat these as implementation limits, not a promise — a plan may legally hold more than eight assignments.

`can_cancel` is `true` only for a `read_only` mission that is not in a terminal status, has a `deadline_at` still in the future and has no cancellation already requested. A `shadow` mission is never cancellable.

`trace_id` is only the legacy numeric link; the redacted hierarchy is read from `GET /missions/{mission_id}/trace`.

Errors: `401`; `404` when `missions` is false, the mission does not exist, or it belongs to another owner — the same response in all three cases; `422` when `mission_id` is not a UUID.

### `GET /missions/{mission_id}/trace`

The redacted hierarchy of one owner-qualified mission: the mission root, the assignments of its current plan and their recorded attempts. It needs the `missions` capability and the normal console session. The owner is always the current verified console person — Basic and linked admin sessions both read only their own mission's trace, and the admin role never widens the owner. A nonexistent mission, a foreign mission, an unlinked admin and an off flag all return the shared `404`; successful snapshots and route-level application errors carry `Cache-Control: no-store`.

| Field | Type | Nullable | Meaning |
| --- | --- | --- | --- |
| `mission_id` | string (UUID) | no | The owned mission. |
| `collected_at` | string (date-time) | no | Snapshot instant. |
| `origin` | [TraceOrigin](#traceorigin) | **yes** | The retained turn that started the mission, only while the validated origin checks out; otherwise `null`. |
| `spans` | array of [TraceSpan](#tracespan) | no | The mission root first, then the current plan's assignments and their attempts. A shadow mission returns the root only. |

Span rules:

- **Hierarchy and bounds.** The root uses `id="mission:{mission_id}"`, null parent, null assignment/attempt/role fields, `created_at` as its start and always a null `reason`. Each assignment of the mission's current `plan_version` uses `id="assignment:{assignment_id}"` and is parented to the root; assignments are ordered by `created_at` then `id` and start at `created_at`. Each attempt uses `id="attempt:{assignment_id}:{attempt_no}"`, is parented to its assignment, is ordered by ascending `attempt_no` and starts at its persisted `started_at`. Retries and recovered attempts remain distinct children. Output is bounded to 8 assignments and at most 8 attempts per assignment. Only the current plan is included: retired plans and other missions are never stitched in, and a shadow mission returns only the root. Only attempt spans may set `work_started_at`, keeping the lease grant apart from adapter use.
- **Status and reason.** `status` is the persisted status from the stage's closed set — mission: `queued`, `running`, `awaiting_approval`, `succeeded`, `partial`, `failed`, `cancelled`, `timed_out`; assignment: `queued`, `ready`, `running`, `retryable`, `blocked`, `succeeded`, `failed`, `cancelled`, `timed_out`; attempt: `running`, `succeeded`, `failed`, `expired`, `cancelled`. `reason` is the persisted assignment or attempt `failure_code` only while it is one of six closed codes — `transient`, `invalid_result`, `policy_denied`, `budget_exhausted`, `lease_expired`, `cancelled` — and becomes `null` for any other value; the mission root has no reason.
- **Duration.** A completed span's `duration_ms` is the interval from `started_at` to `finished_at` truncated to whole milliseconds and clamped at zero. An unfinished span has `duration_ms: null`.
- **Origin resolution and redaction.** `origin` is resolved through the same validated `turns` join the origin writer applies: the retained turn must be the mission's own `origin_turn_id`, and its persisted `messages.context.principal` must confirm that exact mission owner as `person_key`, with `source` `console_user`, `trust` `verified`, `kind` `adult`, and JSON booleans `shared=false` and `sticky=false`. A missing field, a different turn ID, or a turn pruned by retention (`trace_id` cleared to null) resolves `origin` to `null`; the stored `origin_turn_id` alone is never a guessed anchor. A linked origin adds identifiers only. No raw message, legacy span, goal, result summary, objective, finding, proposal, persona, owner identifier, endpoint, model label, event payload, request or response, tool argument, auth token or lease token is copied into the response.

`MissionDetail.trace_id` and `Slot.trace_id` carry the legacy numeric turn link, not the redacted trace. Both are returned only for a linked administrator whose own mission has a validated origin; a Basic account reads this trace route and receives `null` for the legacy link even when `origin` is present. An administrator still reads only their own missions and slots, and a slot never contains another owner's assignment.

Errors: `401`; `404` when `missions` is false (including the flag off or no verified mapping), the mission does not exist, or it belongs to another owner — the same response in all cases; `422` when `mission_id` is not a UUID.

### `POST /missions/{mission_id}/cancel`

Request a cancellation. The request has an empty body. The response is the mission's [MissionSummary](#missionsummary) — not a detail — read again after the request was applied.

- A mission whose status is already `cancelled`, or that already has a cancellation recorded, returns `200` with its current summary. SOL-19 promises this for a cancelled mission; the handler also returns the current summary while a recorded cancellation has not yet reached a terminal status, which is why a repeat is safe to send.
- `409` means the transition was refused: the mission is not read-only (a research observation), it is already in a terminal status, its deadline has passed, or the worker declined because the session was no longer a current verified mapping to the owner. Refetch the mission detail and re-render the actions from the returned `can_cancel` rather than retrying in a loop.
- Cancellation stops new work and fences running attempts; it does not reverse or repeat an external action that already happened.
- A `404` after the worker call means the caller's mapping changed while the request was in flight: the handler resolves access again and applies the same shared `404`.

Errors: `401`; `404` for a missing or foreign mission, or an off flag; `409` as above; `422` when `mission_id` is not a UUID.

## Field projections

Every response object is closed: no field is optional in the sense of "may be missing", and a value the caller may not see is an explicit `null` or an omitted outer object (`pools`), never a substituted one.

### MissionSummary

| Field | Type | Nullable | Meaning |
| --- | --- | --- | --- |
| `id` | string (UUID) | no | Mission identifier. |
| `mode` | enum | no | `shadow` or `read_only`. A shadow row records that a request happened; it stores no question, plan or work. |
| `status` | enum | no | `queued`, `running`, `awaiting_approval`, `succeeded`, `partial`, `failed`, `cancelled`, `timed_out`. |
| `goal` | string | **yes** | The owner's own request text. `null` on a shadow row — display such a row as **Research observation**. |
| `persona_id` | string | no | The persona the mission was requested under, as stored. |
| `origin_channel` | enum | no | `web`, `api`, `voice`, `matrix`, `job` or `watch`. |
| `created_at` | string (date-time) | no | When the mission was recorded. The list sort key and part of the cursor. |
| `updated_at` | string (date-time) | no | Last change to the record. |
| `deadline_at` | string (date-time) | no | The instant after which the mission may no longer run and `can_cancel` becomes false. |
| `finished_at` | string (date-time) | **yes** | Set exactly when `status` is terminal: `succeeded`, `partial`, `failed`, `cancelled`, `timed_out`. |

Only the owner's goal and result summary are ever returned. Console labels may say "You" for this owner without asking the server for anyone else's name.

### Pool

| Field | Type | Nullable | Meaning |
| --- | --- | --- | --- |
| `pool` | string | no | Opaque pool key: 1 to 64 characters of letters, digits, `_` or `-`. It is not a provider, model, endpoint address or person. |
| `capacity` | integer | no | Configured concurrent tickets, 0 to 16. |
| `used` | integer | no | Tickets holding capacity now: `sent`, `quarantined`, or a `granted` ticket at the pool's current revision that has not expired. An expired unsent grant does not count. |
| `foreground` | integer | no | Of `used`, the tickets in the foreground lane. |
| `background` | integer | no | Of `used`, the tickets in the background lane. |
| `queued` | integer | no | Unexpired `waiting` tickets at the pool's current revision. |
| `quarantined` | integer | no | Capacity that is not trusted: `quarantined` tickets, plus `sent` tickets whose deadline has passed. An expired sent request stays counted here. |
| `state` | enum | no | `offline`, `degraded`, `busy` or `idle`, derived as below. |

`state` is the first rule that matches, in this order:

1. `capacity` is 0 → `offline`. The pool is retired.
2. `quarantined` is above 0, or `used` is above `capacity` → `degraded`.
3. `used` is above 0, or `queued` is above 0 → `busy`.
4. Otherwise → `idle`.

Pools are ordered by key and capped at 32 entries, so a deployment with more pools reports the first 32 keys and nothing about the rest. Nothing in the aggregate identifies a worker, a private mission, a URL or a model. No code path in this build installs a pool, so the collection is normally empty; [colony-architecture.md](colony-architecture.md#what-is-not-implemented) lists that runtime work.

### Slot

| Field | Type | Nullable | Meaning |
| --- | --- | --- | --- |
| `mission_id` | string (UUID) | no | The caller's mission. |
| `assignment_id` | string (UUID) | no | The running assignment in that mission's current plan. |
| `role` | enum | no | `scout`, `worker`, `archivist`, `sentinel` or `verifier`. |
| `capability` | string | no | The capability the assignment runs. |
| `started_at` | string (date-time) | no | When the attempt started. The sort key, newest first. |
| `pool` | string | **yes** | The pool key the attempt holds a ticket from. `null` without `capacity`, and `null` when the attempt holds no slot. |
| `trace_id` | integer | **yes** | The legacy numeric turn link. Returned only for an administrator's own running slot whose mission has a validated origin; `null` for Basic sessions and whenever the origin is missing or invalid. |

A slot is one row per running attempt-and-assignment pair, never one row per physical worker, and an empty collection is not evidence of a healthy connection. The owner's full assignment detail is available from `GET /missions/{mission_id}`; a pool aggregate never offers a link into someone else's mission. A Basic session reads the redacted trace route instead of the legacy link, and a slot never contains another owner's assignment.

### Mission budget

| Field | Type | Nullable | Meaning |
| --- | --- | --- | --- |
| `max_model_calls` | integer | no | Mission ceiling on model calls. |
| `max_tool_calls` | integer | no | Mission ceiling on tool calls. |
| `max_output_tokens` | integer | no | Mission ceiling on output tokens. |
| `spent_model_calls` | integer | no | Settled model calls. |
| `spent_tool_calls` | integer | no | Settled tool calls. |
| `spent_output_tokens` | integer | no | Settled output tokens. |
| `reserved_model_calls` | integer | no | Model calls held for in-flight attempts. |
| `reserved_tool_calls` | integer | no | Tool calls held for in-flight attempts. |
| `reserved_output_tokens` | integer | no | Output tokens held for in-flight attempts. |

What is left of one dimension is `max(0, max - spent - reserved)`: the ceilings, the holds and the spend are three separate counters, so a settled attempt releases its hold and adds to its spend.

### Assignment

| Field | Type | Nullable | Meaning |
| --- | --- | --- | --- |
| `id` | string (UUID) | no | Assignment identifier within the mission. |
| `role` | enum | no | `scout`, `worker`, `archivist`, `sentinel` or `verifier`. |
| `capability` | string | no | The capability the assignment runs. |
| `objective` | string | no | The assignment's objective, owner-visible. |
| `required` | boolean | no | Whether the mission needs this assignment to succeed. |
| `status` | enum | no | `queued`, `ready`, `running`, `retryable`, `blocked`, `succeeded`, `failed`, `cancelled`, `timed_out`. |
| `ready_at` | string (date-time) | **yes** | When the assignment became ready, if it has. |
| `updated_at` | string (date-time) | no | Last change to the record. |
| `finished_at` | string (date-time) | **yes** | Set exactly when `status` is terminal: `blocked`, `succeeded`, `failed`, `cancelled`, `timed_out`. |

### Dependency

| Field | Type | Nullable | Meaning |
| --- | --- | --- | --- |
| `assignment_id` | string (UUID) | no | The assignment that waits. |
| `needs_id` | string (UUID) | no | The assignment it waits for. |

Both IDs are in the returned `assignments` list, because edges outside the current plan are filtered out.

### Finding

| Field | Type | Nullable | Meaning |
| --- | --- | --- | --- |
| `id` | string (UUID) | no | Finding identifier. |
| `assignment_id` | string (UUID) | no | The assignment that produced it. |
| `summary` | string | no | Owner-visible text. |
| `source` | enum | no | `public_search` or `public_fetch`. Those two codes are the only provenance this view keeps. |
| `created_at` | string (date-time) | no | When the finding was recorded. |

Only findings attached to a **succeeded** attempt of the current plan are returned. Show them as text with their source attribution; do not synthesise a source URL.

### Proposal

| Field | Type | Nullable | Meaning |
| --- | --- | --- | --- |
| `id` | string (UUID) | no | Proposal identifier. |
| `assignment_id` | string (UUID) | no | The assignment that proposed it. |
| `status` | enum | no | `proposed`, `awaiting_approval`, `denied`, `applied`, `uncertain`, `failed`, `cancelled`. |

### TraceOrigin

Identifiers only: no raw message, legacy span or principal payload is copied. Present only while the validated `turns` join confirms the retained origin.

| Field | Type | Nullable | Meaning |
| --- | --- | --- | --- |
| `turn_id` | string (UUID) | no | The retained turn's turn ID. |
| `trace_id` | integer | no | The numeric legacy trace/turn link the mission carries. |

### TraceSpan

One interval in the mission hierarchy. Every field is always present; a value that does not apply to the stage is an explicit `null`.

| Field | Type | Nullable | Meaning |
| --- | --- | --- | --- |
| `id` | string | no | Stable span identifier: `mission:{mission_id}`, `assignment:{assignment_id}` or `attempt:{assignment_id}:{attempt_no}`. |
| `parent_id` | string | **yes** | Parent span identifier; `null` only for the mission root. |
| `stage` | enum | no | `mission`, `assignment` or `attempt`. |
| `assignment_id` | string (UUID) | **yes** | The assignment for an assignment or attempt span; `null` for the mission root. |
| `attempt_no` | integer | **yes** | The persisted attempt number on an attempt span; `null` for mission and assignment spans. |
| `role` | enum | **yes** | `scout`, `worker`, `archivist`, `sentinel` or `verifier` on assignment and attempt spans; `null` for the mission root. |
| `status` | string | no | The row's persisted status from its stage's closed set; see the trace route. The generated schema declares it as a string rather than an enum. |
| `reason` | string | **yes** | One of the six closed failure codes, or `null` when absent or not a member of that set; always `null` on the mission root. The generated schema declares it as a nullable string rather than an enum. |
| `started_at` | string (date-time) | no | The mission or assignment `created_at`, or the attempt's persisted `started_at`. |
| `work_started_at` | string (date-time) | **yes** | The attempt's persisted work start, distinguishing adapter use from lease grant; always `null` on mission and assignment spans. |
| `finished_at` | string (date-time) | **yes** | The row's persisted finish time; `null` while the span is unfinished. |
| `duration_ms` | integer | **yes** | The completed interval in whole milliseconds, truncated to whole milliseconds and clamped at zero; `null` while unfinished. |

## Deliberately absent

The records hold more than these projections expose, and the omissions are the point. None of the following is returned, except where a bullet names the narrower projection that deliberately exposes one field:

- **Scope.** `colony_missions.scope` is never projected, so no caller learns which tools or resources a mission may reach.
- **Hashes and request keys.** `request_hash`, `request_key`, `origin_session_ref` and `initiator_trust` stay in the database.
- **Owner, session and actor identifiers.** `owner_key` is not returned, no session identifier is returned, and neither are `job_id` or `watch_run_id`. A turn identifier appears only as `MissionTrace.origin.turn_id` beside its numeric `trace_id` while the validated origin checks out; the stored `origin_turn_id` is otherwise absent. `MissionDetail.trace_id` and `Slot.trace_id` are the same numeric legacy link, returned only under the owner and console-role rule described above.
- **Lease tokens, raw failure codes and worker state.** `attempts.lease_token`, `lease_until` and `heartbeat_at` are not returned, and neither is the raw `failure_code`: the trace projection exposes it only as a closed-set `reason`. Trace attempt spans do expose `attempt_no` and `work_started_at`; no other response does. `endpoint_label` appears only as the slot's opaque `pool` key, and only for a session with `capacity`.
- **Endpoints, addresses and model names.** No pool, slot, budget or trace field names a provider, a host, a URL or a model.
- **Raw provider output.** Findings carry a summary and a source code; `findings.provenance` is reduced to its `kind`, so the reference, the raw result and any inferred private memory stay server-side.
- **Trace payloads and legacy spans.** The trace route copies no raw messages or legacy turn spans into a response, and its spans carry no goal, result summary, objective, finding text or reference, persona, event payload, tool argument, raw request or response, auth token or lease token.
- **Proposal internals and ledger references.** `proposals.arguments`, `proposals.tool_id`, `proposals.idempotency_key` and `proposals.ledger_id` are omitted.
- **Scheduling internals.** Pool `revision`, `last_owner` and `foreground_streak` are not exposed, nor are ticket tokens (`token`, `attempt_token`), ticket ownership or the scheduler's ordering hints (`mission_created_at`, `assignment_priority`, `assignment_ready_at`).
- **Mission bookkeeping.** `expires_at`, `plan_version`, `node_key`, `cancel_requested_at` and `config_revision` are not fields; the console watches `status` and `finished_at` instead.

## Console usage

The console mounts `/colony`, `/missions` and `/missions/:id`. The sidebar, command palette, direct route guard and page mounting use the same `/access` response. The Colony view uses `colony`. The Missions list and detail use `missions`. Only sessions with `capacity` receive pool aggregates. Mission detail shows the redacted trace and offers cancellation when the response permits it.

- **Read `GET /access` once per session**, again after sign-in and after any `404` from a colony route, and share that answer across the shell. Do not fetch a page's data when its capability boolean is false.
- **Poll with a bounded interval.** Overview every 15 seconds, colony every 5 seconds, and a nonterminal mission detail every 5 seconds. The missions list fetches on first load, on a filter or page change, and on an explicit refresh — not on a timer.
- **Stop promptly.** Stop at a terminal status, while the page is hidden, on unmount and when entitlement is withdrawn. Keep one request in flight per scope, abort it on a query change and ignore stale results. Retry a temporary failure at twice the interval up to 60 seconds, and reset on success. A `401` or `404` stops polling and removes the data for that scope.
- **Do not cache.** `no-store` on every response is deliberate; the snapshot is the only truth and its `collected_at` is what a freshness label should show.
- **An empty `pools` array means no reported capacity**, never that all workers are idle. A `null` `pools` means the session is not entitled. Say "Capacity unavailable" rather than drawing zero workers.
- **`can_retry` is `false`** in this candidate. Hide unavailable actions; never imply that a retry or a cancellation undoes an action that already happened.
- **Use the trace route for trace data, and the numeric `trace_id` only when returned.** Read the redacted hierarchy from `GET /missions/{mission_id}/trace` with the console session, never an agent token. `MissionDetail.trace_id` and `Slot.trace_id` are the legacy turn link and are `null` for a Basic session or without a validated origin; hide the Turn link unless one is present. Do not fabricate a trace link.

## Agent read routes

The two SOL-20 routes use agent bearer tokens and run independently of `BIFLOK_COLONY_UI`. Full tokens can read across owners. Limited tokens see only missions owned by the enabled person bound to the token. These routes use read-only snapshots and send `Cache-Control: no-store` on successful responses.

| Method and path | Response |
| --- | --- |
| `GET /agent/api/colony/missions` | `collected_at`, `items` and nullable `next_cursor`. Each item exposes `id`, `mode`, `status`, `created_at`, `updated_at` and nullable `finished_at`. |
| `GET /agent/api/colony/missions/{mission_id}/trace` | The shared redacted [`MissionTrace`](#get-missionsmission_idtrace) projection. Missing and out-of-scope missions return the same `404 {"detail":"Colony resource not found"}`. |

For a list, pass `limit` from 1 to 100 (default 25). To continue, send the previous response's opaque `next_cursor` as `cursor`. Owner filtering runs before pagination, and results sort newest first by `created_at`, then `id`. A limited token without an eligible owner receives an empty list and a null cursor.

Colony updates use polling.

## Checking this page against the schema

FastAPI generates the schema from these models, so it is the cheapest check on this page. Run it from `server/` — this needs no database, no lifespan and no network:

```bash
uv run python -c "from biflok.api import create_app; print(create_app().openapi()['paths']['/admin/api/colony/missions'])"
```

The assembled app serves the whole document at `/openapi.json` (title `Biflok`), where the seven operations share the tag `Colony console`. Two properties of the generated document are worth knowing before reading it: the operations declare no security requirement, because the console cookie is not expressible there — `HTTPBearer` is used by existing API-key and bearer-token routes — and the error responses in this page are not declared, as noted under [the shared 404](#authentication-and-capabilities).
