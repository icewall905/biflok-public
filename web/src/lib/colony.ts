// SOL-19 colony console payloads and their request helpers (SW-D10).
//
// The additive JSON router lives in `server/biflok/colony_api.py` and is mounted at
// `/admin/api/colony`; every shape below mirrors one of its response models field for
// field, including explicit nulls. Requests go through the console request model in
// `./api`, so a page's `errors` sink keeps seeing the same `APIError` it sees elsewhere.
//
// Display notes for the page lanes (D03–D08), all from SOL-19: a shadow summary with a
// null goal reads as "Research observation"; an empty `pools` list means "Capacity
// unavailable", never "all workers idle"; `trace_id` is reserved and stays null through
// SOL-20; cancellation stops new work and fences attempts, it never reverses an action.

import { APIError, query as queryString, type Request } from "./api";

/** Every colony route hangs off this prefix, relative to `/admin/api`. */
export const COLONY_PATH = "/colony";

export type MissionStatus =
  | "queued"
  | "running"
  | "awaiting_approval"
  | "succeeded"
  | "partial"
  | "failed"
  | "cancelled"
  | "timed_out";
export type MissionMode = "shadow" | "read_only";
export type AssignmentStatus =
  | "queued"
  | "ready"
  | "running"
  | "retryable"
  | "blocked"
  | "succeeded"
  | "failed"
  | "cancelled"
  | "timed_out";
export type AssignmentRole = "scout" | "worker" | "archivist" | "sentinel" | "verifier";
export type OriginChannel = "web" | "api" | "voice" | "matrix" | "job" | "watch";
export type ProposalStatus =
  | "proposed"
  | "awaiting_approval"
  | "denied"
  | "applied"
  | "uncertain"
  | "failed"
  | "cancelled";
export type PoolState = "idle" | "busy" | "degraded" | "offline";
/** Only public search and fetch sources survive into this projection. */
export type FindingSource = "public_search" | "public_fetch";

/** `GET /access`: the three capability booleans the shell gates on. */
export type Access = { colony: boolean; missions: boolean; capacity: boolean };

/** Timestamps are timezone-aware ISO 8601; UUIDs are JSON strings. */
export type MissionSummary = {
  id: string;
  mode: MissionMode;
  status: MissionStatus;
  /** Null on a shadow row; display it as "Research observation". */
  goal: string | null;
  persona_id: string;
  origin_channel: OriginChannel;
  created_at: string;
  updated_at: string;
  deadline_at: string;
  finished_at: string | null;
};

export type Pool = {
  /** Opaque capacity key; no worker identity, mission ID, URL or model name. */
  pool: string;
  capacity: number;
  used: number;
  foreground: number;
  background: number;
  queued: number;
  quarantined: number;
  state: PoolState;
};

export type Slot = {
  mission_id: string;
  assignment_id: string;
  role: AssignmentRole;
  capability: string;
  started_at: string;
  /** Null for a Basic session, which never sees pool labels. */
  pool: string | null;
  /** Reserved: null through SOL-20. */
  trace_id: number | null;
};

/** `GET /overview`: owned counts plus the admin-only operational pools. */
export type Overview = {
  collected_at: string;
  /** Null without mission entitlement. */
  queued: number | null;
  /** Running plus awaiting approval; null without mission entitlement. */
  active: number | null;
  /** Five most recent owned missions; empty without mission entitlement. */
  recent_missions: MissionSummary[];
  /** Null without admin entitlement; an empty list means capacity is unavailable. */
  pools: Pool[] | null;
};

/** `GET /slots`: up to 16 owned running assignments plus optional pool aggregates. */
export type Slots = {
  collected_at: string;
  pools: Pool[] | null;
  assignments: Slot[];
};

/** `GET /missions`: newest first by created_at then id, with an opaque cursor. */
export type MissionsPage = {
  collected_at: string;
  items: MissionSummary[];
  /** Null ends traversal; reset it whenever a filter changes. */
  next_cursor: string | null;
};

export type Budget = {
  max_model_calls: number;
  max_tool_calls: number;
  max_output_tokens: number;
  spent_model_calls: number;
  spent_tool_calls: number;
  spent_output_tokens: number;
  reserved_model_calls: number;
  reserved_tool_calls: number;
  reserved_output_tokens: number;
};

export type Assignment = {
  id: string;
  role: AssignmentRole;
  capability: string;
  objective: string;
  required: boolean;
  status: AssignmentStatus;
  ready_at: string | null;
  updated_at: string;
  finished_at: string | null;
};

export type Dependency = { assignment_id: string; needs_id: string };

export type Finding = {
  id: string;
  assignment_id: string;
  summary: string;
  source: FindingSource;
  created_at: string;
};

export type Proposal = { id: string; assignment_id: string; status: ProposalStatus };

/** `GET /missions/{id}`: one owner-qualified mission and its current-plan children. */
export type MissionDetail = {
  collected_at: string;
  mission: MissionSummary;
  /** The owner's result summary; null while there is none. */
  result_summary: string | null;
  budget: Budget;
  assignments: Assignment[];
  dependencies: Dependency[];
  findings: Finding[];
  proposals: Proposal[];
  can_cancel: boolean;
  /** Always false in this candidate; there is no user retry endpoint yet. */
  can_retry: boolean;
  /** Reserved: null through SOL-20. */
  trace_id: number | null;
};

/** The statuses SOL-19 treats as terminal, matching the server's `MISSION_TERMINAL`. */
export const TERMINAL_MISSION_STATUSES: readonly MissionStatus[] = [
  "succeeded", "partial", "failed", "cancelled", "timed_out",
];
/** The statuses SOL-19 treats as terminal, matching the server's `ASSIGNMENT_TERMINAL`. */
export const TERMINAL_ASSIGNMENT_STATUSES: readonly AssignmentStatus[] = [
  "blocked", "succeeded", "failed", "cancelled", "timed_out",
];

const missionTerminal = new Set<string>(TERMINAL_MISSION_STATUSES);
const assignmentTerminal = new Set<string>(TERMINAL_ASSIGNMENT_STATUSES);

/** Polling stops on a terminal mission; a snapshot still shows it. */
export const isTerminalMissionStatus = (status: MissionStatus) => missionTerminal.has(status);
export const isTerminalAssignmentStatus = (status: AssignmentStatus) => assignmentTerminal.has(status);

/** The query a missions list sends; every field is optional and null means "not set". */
export type MissionsQuery = {
  status?: MissionStatus | null;
  /** Case-insensitive literal goal search, at most 128 characters. */
  q?: string | null;
  /** 1–100, server default 25. */
  limit?: number | null;
  /** `next_cursor` from the previous page. */
  cursor?: string | null;
};

/** Encode a missions query, dropping unset filters so a cleared filter leaves no key. */
export function missionsQuery(filters: MissionsQuery = {}): string {
  const params: Record<string, string | number> = {};
  if (filters.status) params.status = filters.status;
  const term = filters.q?.trim();
  if (term) params.q = term;
  if (filters.limit != null) params.limit = filters.limit;
  if (filters.cursor) params.cursor = filters.cursor;
  return Object.keys(params).length ? queryString(params) : "";
}

function read<T>(request: Request, suffix: string, signal?: AbortSignal): Promise<T> {
  const path = COLONY_PATH + suffix;
  return signal ? request<T>(path, undefined, undefined, { signal }) : request<T>(path);
}

export const getAccess = (request: Request, signal?: AbortSignal) =>
  read<Access>(request, "/access", signal);

export const getOverview = (request: Request, signal?: AbortSignal) =>
  read<Overview>(request, "/overview", signal);

export const getSlots = (request: Request, signal?: AbortSignal) =>
  read<Slots>(request, "/slots", signal);

export const getMissions = (request: Request, filters: MissionsQuery = {}, signal?: AbortSignal) =>
  read<MissionsPage>(request, `/missions${missionsQuery(filters)}`, signal);

export const getMission = (request: Request, missionId: string, signal?: AbortSignal) =>
  read<MissionDetail>(request, `/missions/${encodeURIComponent(missionId)}`, signal);

/**
 * `POST /missions/{id}/cancel` takes an empty body and answers the updated summary.
 * The console request model sends the method without a body when the body is absent.
 */
export const cancelMission = (request: Request, missionId: string) =>
  request<MissionSummary>(`${COLONY_PATH}/missions/${encodeURIComponent(missionId)}/cancel`, undefined, "POST");

/**
 * What a colony failure means to the console:
 * - `unauthorized`: no session (401) — stop polling.
 * - `missing`: the common colony 404, also used for a withdrawn entitlement — stop polling.
 * - `conflict`: a contended cancel (409) — refetch, do not retry blindly.
 * - `invalid`: an invalid cursor or query (422) — fix the query, do not retry.
 * - `temporary`: a 408/425/429/5xx — retry later at the backoff delay.
 * - `offline`: the request never reached the API — retry later, show "Offline".
 * - `failed`: anything else — report it, do not retry.
 */
export type ColonyFailure = "unauthorized" | "missing" | "conflict" | "invalid" | "temporary" | "offline" | "failed";

const TEMPORARY_STATUSES = new Set([0, 408, 425, 429]);

export function describeColonyFailure(error: unknown): ColonyFailure {
  if (!(error instanceof APIError)) return "offline";
  if (error.status === 401) return "unauthorized";
  if (error.status === 404) return "missing";
  if (error.status === 409) return "conflict";
  if (error.status === 422) return "invalid";
  if (TEMPORARY_STATUSES.has(error.status) || error.status >= 500) return "temporary";
  return "failed";
}

/** Temporary or unreachable failures are the ones the poller retries. */
export const isRetryableFailure = (failure: ColonyFailure) => failure === "temporary" || failure === "offline";
/** A failure that stops polling for its scope and removes that scope's data. */
export const isFatalFailure = (failure: ColonyFailure) => failure === "unauthorized" || failure === "missing";

// ── SOL-20: the redacted colony trace (SW-D12) ────────────────────────────────
//
// `GET /colony/missions/{id}/trace` projects one mission root, its current-plan
// assignments and their recorded attempts into a single span tree. It reads with the
// console session's own owner key, never with an agent bearer token, and it returns the
// same 404 for a missing and a foreign mission. Every field below is SOL-20's, including
// the explicit nulls; a value the projection redacts is simply absent here.
//
// `parent_id` is the only correlation. The tree is whatever the server sent: the console
// never stitches a span from another plan or mission, and never guesses a level.

/** A validated turn/trace correlation. Identifiers only: no message, span or payload. */
export type TraceOrigin = {
  turn_id: string;
  trace_id: number;
};

/**
 * One level of the projection. A mission root is `mission:{id}` with no parent and no
 * assignment, attempt or role; an assignment is `assignment:{id}` beneath the root; an
 * attempt is `attempt:{id}:{n}` beneath its assignment.
 */
export type TraceSpan = {
  /** Stable across polls, so a row keeps its identity between two snapshots. */
  id: string;
  /** Null on the mission root; the parent span's id on every other span. */
  parent_id: string | null;
  stage: "mission" | "assignment" | "attempt";
  assignment_id: string | null;
  attempt_no: number | null;
  role: AssignmentRole | null;
  /** The stage's own persisted status set; an attempt can also be `expired`. */
  status: string;
  /** One of SOL-20's six codes, or null when the server withheld it. */
  reason: string | null;
  started_at: string;
  /** Only an attempt sets this: the moment it began using the adapter, not the grant. */
  work_started_at: string | null;
  finished_at: string | null;
  /** Whole milliseconds for a finished span, clamped at zero; null while unfinished. */
  duration_ms: number | null;
};

/** `GET /missions/{id}/trace`: the root first, then its assignments, each with attempts. */
export type MissionTrace = {
  mission_id: string;
  collected_at: string;
  /** Null when the retained origin turn is gone or no longer validated. */
  origin: TraceOrigin | null;
  spans: TraceSpan[];
};

/** `GET /missions/{id}/trace`; the console read of the redacted trace, never an agent read. */
export const getMissionTrace = (request: Request, missionId: string, signal?: AbortSignal) =>
  read<MissionTrace>(request, `/missions/${encodeURIComponent(missionId)}/trace`, signal);
