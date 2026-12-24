// SOL-19's console polling contract (SW-D10).
//
// One shared `/access` read per page session gates every polled scope. Each mounted
// scope then polls on a bounded timer: Overview every 15 s, Colony every 5 s and a
// nonterminal mission detail every 5 s. The missions list fetches on mount, filter or
// page change and explicit refresh only. Polling stops at a terminal mission, while the
// page is hidden, on unmount, when entitlement is withdrawn and after a 401 or 404.
// Superseded browser requests are aborted and their results are ignored.
// This module never subscribes to the conversational SSE stream.

import { useCallback, useEffect, useRef, useState, useSyncExternalStore } from "react";

import { api, type Request } from "./api";
import {
  describeColonyFailure,
  getAccess,
  getMission,
  getMissions,
  getOverview,
  getSlots,
  isFatalFailure,
  isRetryableFailure,
  isTerminalMissionStatus,
  type Access,
  type MissionDetail,
  type MissionsPage,
  type MissionsQuery,
  type Overview,
  type Slots,
} from "./colony";

/** Poll interval per scope; the missions list has none and fetches only on demand. */
export const POLL_INTERVAL_MS = { overview: 15_000, slots: 5_000, mission: 5_000 } as const;
/** A snapshot older than this many intervals is stale even while a poll succeeds. */
export const STALE_INTERVAL_FACTOR = 2;
/** The retry delay never exceeds this, however many times a poll fails. */
export const RETRY_CEILING_MS = 60_000;

/** What a page asks the hook to poll. The union drives the payload type. */
export type ColonySource =
  | { kind: "overview" }
  | { kind: "slots" }
  | { kind: "missions"; filters?: MissionsQuery }
  | { kind: "mission"; id: string };

export type ColonyPayload = Overview | Slots | MissionsPage | MissionDetail;

export type ColonyPollOptions = {
  /** The console request helper; defaults to `api`, so pages can leave it out. */
  request?: Request;
  /** False keeps the hook inert: no access read, no polling (for example a flag that is off). */
  enabled?: boolean;
  /** The page's error sink, called once per failed request, the same one `PageProps` carries. */
  onError?: (error: unknown) => void;
};

/** Everything a scope publishes, before the hook adds render-only helpers. */
export type ColonyPollState = {
  /** The last successful snapshot, or null before the first result. */
  data: ColonyPayload | null;
  /** The server's `collected_at` for `data`; null before the first result. */
  collectedAt: string | null;
  /** When the browser received `data`, in ms since the epoch; freshness is measured from here. */
  receivedAt: number | null;
  loading: boolean;
  error: Error | null;
  /** The API could not be reached at all. */
  offline: boolean;
  /** Polling ended for this scope: terminal, withdrawn, signed out or disabled. */
  stopped: boolean;
};

/** The state the shared data-state component reads; it decides the markup. */
export type ColonyPolling<T> = Omit<ColonyPollState, "data"> & {
  data: T | null;
  /** A failed poll kept the last snapshot, or it is older than two poll intervals. */
  stale: boolean;
  /** The scope's poll interval in ms; null for the on-demand missions list. */
  interval: number | null;
  /** Fetch again now: an explicit refresh, or a new page of the missions list. */
  refresh: () => void;
};

const INITIAL: ColonyPollState = {
  data: null, collectedAt: null, receivedAt: null, loading: true, error: null, offline: false, stopped: false,
};

const SKIPPED = Symbol("colony-request-skipped");

const asError = (error: unknown): Error => (error instanceof Error ? error : new Error(String(error)));

const pageHidden = () => typeof document !== "undefined" && document.visibilityState === "hidden";

/** The browser visibility seam, so the polling rules are testable outside a browser. */
function watchVisibility(handler: () => void): () => void {
  if (typeof document === "undefined") return () => {};
  document.addEventListener("visibilitychange", handler);
  return () => { document.removeEventListener("visibilitychange", handler); };
}

/** The scope's interval: 15 s for Overview, 5 s for Colony and a mission detail, none for a list. */
export function colonyInterval(source: ColonySource): number | null {
  switch (source.kind) {
    case "overview": return POLL_INTERVAL_MS.overview;
    case "slots": return POLL_INTERVAL_MS.slots;
    case "mission": return POLL_INTERVAL_MS.mission;
    case "missions": return null;
  }
}

/** Which `GET /access` boolean a scope needs; a false one means no request at all. */
export function colonyCapability(source: ColonySource): keyof Access {
  return source.kind === "missions" || source.kind === "mission" ? "missions" : "colony";
}

/** Everything that changes a scope's payload: a new key means a new query and a fresh load. */
export function colonyScopeKey(source: ColonySource): string {
  if (source.kind === "missions") {
    const filters = source.filters ?? {};
    // JSON keeps a search term from impersonating a neighbouring field.
    return `missions:${JSON.stringify([
      filters.status ?? "", (filters.q ?? "").trim(), filters.limit ?? "", filters.cursor ?? "",
    ])}`;
  }
  if (source.kind === "mission") return `mission:${source.id}`;
  return source.kind;
}

/** A mission detail is terminal exactly when its status is; polling then stops. */
export function isTerminalDetail(detail: MissionDetail): boolean {
  return isTerminalMissionStatus(detail.mission.status);
}

/**
 * SOL-19's retry rule: a temporary failure waits twice the poll interval, doubling per
 * consecutive failure, and never more than 60 s. A success resets the count to zero,
 * which returns the base interval.
 */
export function retryDelay(intervalMs: number, failures: number): number {
  if (!Number.isFinite(intervalMs) || intervalMs <= 0) return RETRY_CEILING_MS;
  const attempt = Math.max(1, Math.floor(failures));
  return Math.min(intervalMs * 2 ** attempt, RETRY_CEILING_MS);
}

/**
 * SOL-19's freshness rule: a snapshot is stale once it is older than twice its poll
 * interval, and a transient failure marks the last snapshot stale at once. A scope with
 * no interval (the missions list) is stale only while a failure is showing.
 */
export function isStale(receivedAt: number | null, intervalMs: number | null, now: number, failing = false): boolean {
  if (receivedAt === null) return false;
  if (failing) return true;
  return intervalMs !== null && now - receivedAt > intervalMs * STALE_INTERVAL_FACTOR;
}

type ColonyAccessStatus = "idle" | "loading" | "ready" | "unauthorized" | "error";

/** The shell-wide answer to `GET /access`, shared by every mounted colony scope. */
export type ColonyAccessState = {
  status: ColonyAccessStatus;
  access: Access | null;
  error: Error | null;
  /** When the shared read succeeded, in ms since the epoch; null before it does. */
  receivedAt: number | null;
};

const IDLE_ACCESS: ColonyAccessState = { status: "idle", access: null, error: null, receivedAt: null };

let accessState: ColonyAccessState = IDLE_ACCESS;
const accessListeners = new Set<() => void>();
let accessRequest: Promise<void> | null = null;
let accessGeneration = 0;
let accessController: AbortController | null = null;
let accessTimer: ReturnType<typeof setTimeout> | undefined;
let accessFailures = 0;
const ACCESS_RETRY_INTERVAL = 5_000;

function clearAccessTimer() {
  clearTimeout(accessTimer);
  accessTimer = undefined;
}


function announceAccess(next: ColonyAccessState) {
  accessState = next;
  for (const listener of accessListeners) listener();
}

/** The current shared answer; also the `getSnapshot` for the access subscription. */
export function colonyAccessState(): ColonyAccessState {
  return accessState;
}

export function subscribeColonyAccess(listener: () => void): () => void {
  accessListeners.add(listener);
  return () => {
    accessListeners.delete(listener);
    if (!accessListeners.size) clearAccessTimer();
  };
}

/** Clear data and outstanding work on a console session change. */
export function resetColonyAccess(): void {
  accessGeneration += 1;
  accessController?.abort();
  accessController = null;
  accessRequest = null;
  accessFailures = 0;
  clearAccessTimer();
  announceAccess(IDLE_ACCESS);
}

/** Recheck access after a missing resource. This keeps the current session generation. */
export function refreshColonyAccess(request: Request = api): Promise<void> {
  if (accessRequest) return accessRequest;
  const background = accessState.access !== null;
  if (!background) announceAccess(IDLE_ACCESS);
  return loadColonyAccess(request, { background });
}

/**
 * The one shared access read for the session. Concurrent callers join the request in
 * flight, so a console with several colony scopes sends a single `GET /access`.
 */
export function loadColonyAccess(
  request: Request = api, options: { background?: boolean } = {},
): Promise<void> {
  if (accessRequest) return accessRequest;
  const generation = accessGeneration;
  const controller = new AbortController();
  accessController = controller;
  clearAccessTimer();
  const background = options.background === true && accessState.access !== null;
  if (!background) announceAccess({ ...accessState, status: "loading", error: null });
  const pending = getAccess(request, controller.signal)
    .then(
      access => {
        if (generation !== accessGeneration) return;
        accessFailures = 0;
        announceAccess({ status: "ready", access, error: null, receivedAt: Date.now() });
      },
      caught => {
        if (generation !== accessGeneration) return;
        const failure = describeColonyFailure(caught);
        const signedOut = failure === "unauthorized";
        announceAccess({
          status: signedOut ? "unauthorized" : "error", access: null, error: asError(caught), receivedAt: null,
        });
        if (isRetryableFailure(failure) && accessListeners.size && !pageHidden()) {
          accessTimer = setTimeout(() => {
            if (generation === accessGeneration && accessListeners.size && !pageHidden()) void loadColonyAccess(request);
          }, retryDelay(ACCESS_RETRY_INTERVAL, ++accessFailures));
        }
      },
    )
    .finally(() => {
      if (accessRequest === pending) {
        accessRequest = null;
        accessController = null;
      }
    });
  accessRequest = pending;
  return pending;
}

function loadColony(source: ColonySource, request: Request, signal: AbortSignal): Promise<ColonyPayload> {
  switch (source.kind) {
    case "overview": return getOverview(request, signal);
    case "slots": return getSlots(request, signal);
    case "missions": return getMissions(request, source.filters, signal);
    case "mission": return getMission(request, source.id, signal);
  }
}

function isTerminalPayload(source: ColonySource, payload: ColonyPayload): boolean {
  if (source.kind !== "mission" || !("mission" in payload)) return false;
  return isTerminalMissionStatus(payload.mission.status);
}

/** The console-wide capabilities, refreshed by the shell when its session changes. */
export function useColonyAccess(request: Request = api, enabled = true): ColonyAccessState {
  const state = useSyncExternalStore(subscribeColonyAccess, colonyAccessState, colonyAccessState);
  useEffect(() => {
    if (!enabled) return;
    if (!pageHidden() && colonyAccessState().status === "idle") void loadColonyAccess(request);
    return watchVisibility(() => {
      if (pageHidden()) clearAccessTimer();
      else if (colonyAccessState().status === "idle" || (
        colonyAccessState().status === "error" &&
        isRetryableFailure(describeColonyFailure(colonyAccessState().error))
      )) void loadColonyAccess(request);
    });
  }, [enabled, request]);
  return enabled ? state : IDLE_ACCESS;
}

export type ColonyPollEngineOptions = {
  source: ColonySource;
  request: Request;
  /** The poll interval; null makes a single on-demand request, like the missions list. */
  interval: number | null;
  /** The state to start from: `loading` for a new query, the last snapshot for a refresh. */
  initial: ColonyPollState;
  onState: (state: ColonyPollState) => void;
  /** One call per failed request, with the raw error for the page's error sink. */
  onError?: (error: unknown) => void;
  /** A 404 means the shared access answer may be out of date. */
  onMissing?: () => void;
  /** A 401 means the session ended. */
  onUnauthorized?: () => void;
  /**
   * The request queue of the scope. Pass the same object across a query change so the
   * new query cannot start before the superseded request settles.
   */
  queue?: { current: Promise<unknown> };
  /** Test seams: the clock, the visibility predicate and the visibility subscription. */
  now?: () => number;
  hidden?: () => boolean;
  listen?: (handler: () => void) => () => void;
};

/**
 * Run one scope's requests and timers, outside React so the contract can be tested.
 * The hook owns the returned lifetime: `stop()` clears the timer, drops later results
 * and detaches the visibility listener. Results that arrive after the query changed are
 * dropped, never published into the new scope.
 */
export function startColonyPoll(options: ColonyPollEngineOptions): { stop: () => void } {
  const { source, request, interval, onState, onError, onMissing, onUnauthorized } = options;
  const now = options.now ?? (() => Date.now());
  const hidden = options.hidden ?? pageHidden;
  const listen = options.listen ?? watchVisibility;
  const queue = options.queue ?? { current: Promise.resolve() as Promise<unknown> };
  let state = options.initial;
  let disposed = false;
  let failures = 0;
  let inFlight = false;
  let controller: AbortController | undefined;
  let timer: ReturnType<typeof setTimeout> | undefined;

  function clearTimer() {
    if (timer !== undefined) {
      clearTimeout(timer);
      timer = undefined;
    }
  }

  function emit(next: Partial<ColonyPollState>) {
    if (disposed) return;
    state = { ...state, ...next };
    onState(state);
  }

  function schedule(delay: number) {
    clearTimer();
    // A hidden page holds no timer at all: visibility return starts a fresh one.
    if (disposed || state.stopped || hidden()) return;
    timer = setTimeout(() => { void tick(); }, Math.max(0, delay));
  }

  function handleFailure(caught: unknown) {
    const failure = describeColonyFailure(caught);
    onError?.(caught);
    if (isFatalFailure(failure)) {
      emit({
        data: null, collectedAt: null, receivedAt: null, loading: false,
        error: asError(caught), offline: false, stopped: true,
      });
      if (failure === "missing") onMissing?.();
      else onUnauthorized?.();
      return;
    }
    const retryable = isRetryableFailure(failure);
    emit({ loading: false, error: asError(caught), offline: failure === "offline", stopped: !retryable });
    if (retryable && interval !== null) {
      failures += 1;
      schedule(retryDelay(interval, failures));
    }
  }

  async function tick(): Promise<void> {
    timer = undefined;
    if (disposed || inFlight || state.stopped || hidden()) return;
    inFlight = true;
    const active = new AbortController();
    controller = active;
    const run = queue.current.catch(() => undefined).then<ColonyPayload | typeof SKIPPED>(() => (
      active.signal.aborted || hidden() ? SKIPPED : loadColony(source, request, active.signal)
    ));
    queue.current = run.then(() => undefined, () => undefined);
    try {
      const result = await run;
      if (disposed || active.signal.aborted || result === SKIPPED) return;
      failures = 0;
      const terminal = isTerminalPayload(source, result);
      emit({
        data: result, collectedAt: result.collected_at, receivedAt: now(),
        loading: false, error: null, offline: false, stopped: terminal,
      });
      if (!terminal && interval !== null) schedule(interval);
    } catch (caught) {
      if (!disposed && !active.signal.aborted) handleFailure(caught);
    } finally {
      inFlight = false;
      controller = undefined;
      if (active.signal.aborted && !disposed && !hidden()) schedule(0);
    }
  }

  function onVisibility() {
    if (disposed || state.stopped) return;
    if (hidden()) {
      clearTimer();
      controller?.abort();
    } else if (!inFlight) {
      schedule(0);
    }
  }

  const unlisten = listen(onVisibility);
  void tick();
  return {
    stop() {
      disposed = true;
      controller?.abort();
      clearTimer();
      unlisten();
    },
  };
}

export function useColonyPoll(source: { kind: "overview" }, options?: ColonyPollOptions): ColonyPolling<Overview>;
export function useColonyPoll(source: { kind: "slots" }, options?: ColonyPollOptions): ColonyPolling<Slots>;
export function useColonyPoll(
  source: { kind: "missions"; filters?: MissionsQuery }, options?: ColonyPollOptions,
): ColonyPolling<MissionsPage>;
export function useColonyPoll(
  source: { kind: "mission"; id: string }, options?: ColonyPollOptions,
): ColonyPolling<MissionDetail>;
/**
 * Poll one SOL-19 scope. The hook issues its first request as soon as this page is
 * visible and its capability is granted, then keeps one timer for the scope. Changing
 * the query (filters, page, mission ID) drops the older result and reloads; `refresh()`
 * fetches again without clearing what is shown.
 */
export function useColonyPoll(source: ColonySource, options: ColonyPollOptions = {}): ColonyPolling<ColonyPayload> {
  const { request = api, enabled = true, onError } = options;
  const access = useColonyAccess(request, enabled);
  const key = colonyScopeKey(source);
  const interval = colonyInterval(source);
  const granted = access.access?.[colonyCapability(source)] === true;
  const denied = !granted && (access.status === "ready" || access.status === "unauthorized");
  const [state, setState] = useState<ColonyPollState>(INITIAL);
  const [nonce, setNonce] = useState(0);
  const latest = useRef<ColonyPollState>(INITIAL);
  const errorSink = useRef(onError);
  errorSink.current = onError;
  const queue = useRef<Promise<unknown>>(Promise.resolve());
  const session = accessGeneration;
  const scope = JSON.stringify([key, session]);
  const lastScope = useRef(scope);
  const stoppedRun = useRef("");
  const run = JSON.stringify([scope, nonce]);

  useEffect(() => {
    if (!enabled) {
      latest.current = INITIAL;
      setState(INITIAL);
      return;
    }
    if (!granted) {
      if (denied) {
        const cleared: ColonyPollState = {
          ...INITIAL, loading: false, stopped: true, error: access.error ? asError(access.error) : null,
        };
        latest.current = cleared;
        setState(cleared);
      }
      return;
    }
    const changed = lastScope.current !== scope;
    lastScope.current = scope;
    if (changed) {
      latest.current = INITIAL;
      setState(INITIAL);
    }
    if (stoppedRun.current === run) return;
    const engine = startColonyPoll({
      source,
      request,
      interval,
      initial: { ...latest.current, stopped: false },
      queue,
      onState: next => {
        if (next.stopped) stoppedRun.current = run;
        latest.current = next;
        setState(next);
      },
      onError: caught => errorSink.current?.(caught),
      onMissing: () => void refreshColonyAccess(request),
      onUnauthorized: () => {
        resetColonyAccess();
        announceAccess({ ...IDLE_ACCESS, status: "unauthorized", error: latest.current.error });
      },
    });
    return () => engine.stop();
  }, [access.error, denied, enabled, granted, interval, request, run, scope]);

  const refresh = useCallback(() => {
    if (colonyAccessState().status === "error") void refreshColonyAccess(request);
    setNonce(value => value + 1);
  }, [request]);
  const accessDown = access.status === "error";
  const current = enabled && granted && lastScope.current === scope ? state : INITIAL;
  const now = Date.now();
  const collected = current.collectedAt ? Date.parse(current.collectedAt) : Number.NaN;
  const ageFrom = Number.isFinite(collected) && current.receivedAt !== null
    ? Math.min(collected, current.receivedAt) : current.receivedAt;
  return {
    data: current.data,
    collectedAt: current.collectedAt,
    receivedAt: current.receivedAt,
    loading: enabled && current.loading && !accessDown && !denied,
    stale: isStale(ageFrom, interval, now, current.error !== null || accessDown),
    offline: current.offline || (accessDown && current.data === null),
    error: current.error ?? access.error,
    stopped: !enabled || denied || current.stopped,
    interval,
    refresh,
  };
}
