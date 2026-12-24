// SOL-19's console state contract (SW-D09): the shared loading, empty, offline, stale and
// capacity presentation that D03–D08 render.
//
// This module reads the state `useColonyPoll` already publishes and only decides markup.
// The rules come straight from SOL-19's "Polling and presentation" paragraph:
//
// - before the first result, a loading state;
// - a transient failure keeps the last snapshot with its timestamp and a stale label;
// - a snapshot older than twice the poll interval is stale too;
// - "Offline" when the API is unreachable and no snapshot is stored;
// - an online empty array is an empty result, never an error;
// - no configured pools is "Capacity unavailable", never "idle workers";
// - an unknown value is said to be unknown, never replaced with a demo number.
//
// Accessibility: one polite live region carries the freshness sentence, is mounted before
// there is anything to say (so its first message is announced) and holds text, not colour.
// No focus is moved here: nothing calls `focus()`, nothing sets `autofocus`, and a
// background refresh re-renders the same content element in the same place, so whatever
// the reader was on keeps focus.

import type { ReactNode } from "react";

import type { Pool, PoolState } from "../../lib/colony";
import { date } from "../../lib/format";
import { isStale } from "../../lib/use-colony-poll";
import { Badge, EmptyState } from "../../ui";

/** Under this age a snapshot reads as "just now"; above it the age is said in numbers. */
const JUST_NOW_MS = 5_000;
const MINUTE_MS = 60_000;

/** The five states this module renders. */
export type ColonyDataStateName = "loading" | "offline" | "error" | "stale" | "fresh";

/** Why a shown snapshot is stale: a failed refresh, an unreachable API, or its age. */
export type ColonyStaleReason = "failure" | "offline" | "age";

/**
 * What a page passes: the state `useColonyPoll` publishes, structurally. Every published
 * field is optional except the three decisions, so a page hands the hook result straight
 * through as `state={poll}`.
 */
export type ColonyDataStateInput = {
  /** True until the first result for this scope. */
  loading: boolean;
  /** True when the last refresh failed or the snapshot passed twice its poll interval. */
  stale: boolean;
  /** True when the API could not be reached at all. */
  offline: boolean;
  error?: Error | null;
  /** The last successful snapshot, or null before the first result. */
  data?: unknown;
  /** The server's `collected_at` for `data`. */
  collectedAt?: string | null;
  /** When the browser received `data`, in ms since the epoch. */
  receivedAt?: number | null;
  /** The scope's poll interval; null for the on-demand missions list. */
  interval?: number | null;
  /** Polling ended for this scope: terminal, withdrawn, signed out or disabled. */
  stopped?: boolean;
};

/** The decision for one read: which state renders, and the one sentence it announces. */
export type ColonyDataState = {
  name: ColonyDataStateName;
  /** Set only while `name` is "stale". */
  staleReason: ColonyStaleReason | null;
  /** Age of the shown snapshot in ms, never negative; null when the time is unknown. */
  ageMs: number | null;
  /** The factual freshness sentence; empty while loading, because there is no time yet. */
  text: string;
  /** True when the last snapshot stays on screen under a stale or fresh label. */
  showsSnapshot: boolean;
};

/**
 * When the shown snapshot was taken: the older of the server's `collected_at` and the
 * receive time, so a lagging clock can never make a snapshot look fresher than it is.
 * Null when neither is known — the caller then says the time is unknown.
 */
export function snapshotTakenAt(state: ColonyDataStateInput): number | null {
  const received = typeof state.receivedAt === "number" && Number.isFinite(state.receivedAt)
    ? state.receivedAt : null;
  const collected = state.collectedAt ? Date.parse(state.collectedAt) : Number.NaN;
  if (received !== null && Number.isFinite(collected)) return Math.min(collected, received);
  return received;
}

/** Age of the shown snapshot in ms; null when the snapshot time is unknown. */
export function snapshotAgeMs(state: ColonyDataStateInput, now: number = Date.now()): number | null {
  const taken = snapshotTakenAt(state);
  return taken === null ? null : Math.max(0, now - taken);
}

/**
 * The freshness sentence for a known age. An unknown age says so: no number is invented
 * to fill the gap.
 */
export function freshnessText(ageMs: number | null): string {
  if (ageMs === null || !Number.isFinite(ageMs)) return "Update time unknown";
  const age = Math.max(0, ageMs);
  if (age < JUST_NOW_MS) return "Updated just now";
  if (age < MINUTE_MS) return `Updated ${Math.floor(age / 1_000)} s ago`;
  return `Updated ${Math.floor(age / MINUTE_MS)} min ago`;
}

/** The snapshot instant as local text, through the console's shared date format. */
export function snapshotLabel(takenAt: number): string {
  return date.format(new Date(takenAt));
}

/** What the live region and the freshness line say for a snapshot that is being kept. */
function staleText(reason: ColonyStaleReason, takenAt: number | null): string {
  const lead = reason === "offline" ? "Connection lost"
    : reason === "failure" ? "Could not refresh"
      : "Snapshot out of date";
  return takenAt === null ? `${lead}. The snapshot time is unknown` : `${lead}. Showing data from ${snapshotLabel(takenAt)}`;
}

/**
 * Decide the state for one read. A snapshot is kept under a stale label after a failed
 * refresh and once it passes twice its poll interval; with no snapshot, "Offline" wins
 * over "loading" because the API being unreachable is the more useful fact.
 */
export function colonyDataState(state: ColonyDataStateInput, now: number = Date.now()): ColonyDataState {
  const takenAt = snapshotTakenAt(state);
  const ageMs = takenAt === null ? null : Math.max(0, now - takenAt);
  const hasSnapshot = state.data !== null && state.data !== undefined;

  if (!hasSnapshot) {
    if (state.offline) {
      return { name: "offline", staleReason: null, ageMs: null, text: "Connection lost", showsSnapshot: false };
    }
    if (state.error || state.stopped) {
      return { name: "error", staleReason: null, ageMs: null, text: "Could not load colony data", showsSnapshot: false };
    }
    return { name: "loading", staleReason: null, ageMs: null, text: "", showsSnapshot: false };
  }

  const failing = Boolean(state.error) || state.offline;
  const stale = state.stale === true || isStale(takenAt, state.interval ?? null, now, failing);
  if (stale) {
    const reason: ColonyStaleReason = state.offline ? "offline" : state.error ? "failure" : "age";
    return { name: "stale", staleReason: reason, ageMs, text: staleText(reason, takenAt), showsSnapshot: true };
  }
  return { name: "fresh", staleReason: null, ageMs, text: freshnessText(ageMs), showsSnapshot: true };
}

export function StatusNote({ text }: { text: string }) {
  return <p className="visually-hidden colony-status-note"
    role="status" aria-live="polite" aria-atomic="true">{text}</p>;
}

/**
 * The freshness line, and the page's one polite live region. It is always mounted, so the
 * element is already in the document when its first meaningful message arrives; an empty
 * body (the loading state) reserves it and the stylesheet hides its height.
 */
export function FreshnessNote({ state, now, className }: {
  state: ColonyDataStateInput;
  /** Clock seam for tests; pages never pass it. */
  now?: number;
  className?: string;
}) {
  const resolved = colonyDataState(state, now);
  const classes = className ? `colony-freshness ${className}` : "colony-freshness";
  return <p className={classes} role="status" aria-live="polite" aria-atomic="true">
    {resolved.text && <span className="colony-freshness-text">{resolved.text}</span>}
    {/* The sentence above already says it, so the badge repeats it for the eye only: a
        polite region that read both would announce the same fact twice. */}
    {resolved.name === "stale" && <span aria-hidden="true">
      <Badge tone="warn" title="This snapshot is kept while a newer one is unavailable">Stale</Badge>
    </span>}
  </p>;
}

/** The block shown while there is no snapshot to render. */
function DataPlaceholder({ name }: { name: ColonyDataStateName }) {
  if (name === "loading") {
    return <EmptyState title="Loading colony data">Waiting for the first snapshot from the colony API.</EmptyState>;
  }
  if (name === "offline") {
    return <EmptyState title="Offline">
      The colony API could not be reached and no snapshot is stored, so no figures are shown.
    </EmptyState>;
  }
  return <EmptyState title="Could not load colony data">
    The last read returned no snapshot, so no figures are shown.
  </EmptyState>;
}

/**
 * The state wrapper every colony page reuses. It renders the freshness line, then either
 * the page's own content under the last snapshot or a placeholder for the missing one.
 * `children` receives the snapshot, so a page can type it and never has to check for
 * null itself; `emptyWhen` marks the online empty case so it renders `empty` (an empty
 * result) rather than the page's content.
 */
export function DataState<T>({ state, now, children, empty, emptyWhen, className }: {
  state: ColonyDataStateInput & { data?: T | null };
  /** Clock seam for tests; pages never pass it. */
  now?: number;
  /** The page's content for one snapshot. Never called without one. */
  children?: (data: T) => ReactNode;
  /** What an empty result says; the page chooses the wording. */
  empty?: ReactNode;
  /** True when this snapshot is an empty list or set, which is a result, not an error. */
  emptyWhen?: (data: T) => boolean;
  className?: string;
}) {
  const resolved = colonyDataState(state, now);
  const data = state.data ?? null;
  const classes = className ? `colony-data-state ${className}` : "colony-data-state";
  const isEmpty = data !== null && emptyWhen?.(data) === true;
  return <div className={classes} aria-busy={resolved.name === "loading" ? true : undefined}>
    <FreshnessNote state={state} now={now} />
    {resolved.showsSnapshot && data !== null
      ? <div className="colony-data-content">
        {isEmpty ? empty ?? <EmptyResult title="No results" /> : children?.(data)}
      </div>
      : <DataPlaceholder name={resolved.name} />}
  </div>;
}

/** An online empty array: an empty result with the page's wording, never an error. */
export function EmptyResult({ title, children }: { title: ReactNode; children?: ReactNode }) {
  return <EmptyState title={title}>{children}</EmptyState>;
}

/**
 * The capacity block. A pool list is shown only when the API reported capacity: null
 * means the answer is not available to this session, an empty list means no runtime
 * capacity has reported in, and undefined means no snapshot has arrived at all. None of
 * them is "all workers idle", and none shows a count.
 */
export function CapacityState({ pools, children }: {
  /** The snapshot's `pools`: null without admin entitlement, undefined before any snapshot. */
  pools: Pool[] | null | undefined;
  /** The page's own pool table or grid, shown only when capacity was reported. */
  children?: ReactNode;
}) {
  if (pools && pools.length) return <>{children}</>;
  // Before the first snapshot the page's own loading state says more than a claim about
  // capacity would, so this block stays out of the way.
  if (pools === undefined) return null;
  return <EmptyState title="Capacity unavailable">
    {pools === null
      ? "Pool figures are part of the console admin view, so none are shown for this session."
      : "No runtime capacity has been reported. This is not the same as idle workers."}
  </EmptyState>;
}

/** The four pool states in words; a degraded pool never reads as an idle one. */
export const POOL_STATE_LABELS: Record<PoolState, string> = {
  idle: "Idle",
  busy: "Busy",
  degraded: "Degraded",
  offline: "Retired",
};

const POOL_STATE_TONES: Record<PoolState, "muted" | "info" | "warn"> = {
  idle: "muted",
  busy: "info",
  degraded: "warn",
  offline: "muted",
};

const POOL_STATE_TITLES: Record<PoolState, string> = {
  idle: "Available capacity with no active request and no waiting queue",
  busy: "Active requests or a waiting queue",
  degraded: "Quarantined or over-limit capacity",
  offline: "Retired capacity",
};

/** A pool's state as text, so meaning never rests on colour alone. */
export function PoolStateBadge({ state }: { state: PoolState }) {
  return <Badge tone={POOL_STATE_TONES[state]} title={POOL_STATE_TITLES[state]}>{POOL_STATE_LABELS[state]}</Badge>;
}

const POOL_STATE_ORDER: readonly PoolState[] = ["idle", "busy", "degraded", "offline"];

export function poolStateSummary(pools: readonly Pool[] | null | undefined): string {
  if (!pools || pools.length === 0) return "Capacity unavailable.";
  const counts = new Map<string, number>();
  for (const pool of pools) {
    const state = String(pool.state);
    counts.set(state, (counts.get(state) ?? 0) + 1);
  }
  const parts: string[] = [];
  for (const state of POOL_STATE_ORDER) {
    const count = counts.get(state) ?? 0;
    if (count > 0) parts.push(`${count} ${POOL_STATE_LABELS[state]}`);
    counts.delete(state);
  }
  for (const [state, count] of [...counts].sort(([left], [right]) => (left < right ? -1 : left > right ? 1 : 0))) {
    if (count > 0) parts.push(`${count} ${state}`);
  }
  return parts.length > 0 ? `Pools: ${parts.join(", ")}.` : "Capacity unavailable.";
}
