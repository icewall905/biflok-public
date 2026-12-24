// Live Hive events (W2-62 client; server in upgrade-plan/wave-2/specs/G-events.md). One shared
// EventSource for the whole console, fanned out to subscribers. Pages keep their own polling as
// the fallback: when the stream is missing (older server, proxy that buffers) nothing breaks, the
// pages are just a little slower. `reset` means "you may have missed something": refetch.
import { useEffect, useRef } from "react";

export type HiveEventKind = "run.started" | "run.step" | "run.finished" | "probe.checked" | "board.posted" | "board.message" | "team.round"
  | "research.status" | "bee.state" | "hive.paused" | "reset";
export type HiveEvent = { id?: string; kind: HiveEventKind; at?: string; data: Record<string, unknown> };
type Listener = (event: HiveEvent) => void;

const KINDS: HiveEventKind[] = ["run.started", "run.step", "run.finished", "probe.checked", "board.posted", "board.message", "team.round",
  "research.status", "bee.state", "hive.paused", "reset"];
const URL = "/admin/api/hive/events";
const listeners = new Set<Listener>();
let source: EventSource | null = null;
let retry: number | undefined;
let failures = 0;

/** Parse one SSE data payload: `{id, kind, at, person_key, data}` from the server, or a bare object. */
export function parseEvent(kind: string, raw: string): HiveEvent | null {
  if (!KINDS.includes(kind as HiveEventKind)) return null;
  if (kind === "reset") return { kind: "reset", data: {} };
  try {
    const value = JSON.parse(raw) as Record<string, unknown>;
    const data = (value && typeof value.data === "object" && value.data ? value.data : value) as Record<string, unknown>;
    return { kind: kind as HiveEventKind, id: typeof value.id === "string" ? value.id : undefined,
      at: typeof value.at === "string" ? value.at : undefined, data };
  } catch {
    return null;
  }
}

/** Back-off before reconnecting after `failures` failed attempts: 2 s doubling to 5 min. */
export function retryDelay(failures: number): number {
  return Math.min(300_000, 2_000 * 2 ** Math.max(0, failures - 1));
}

function emit(event: HiveEvent) {
  for (const listener of [...listeners]) {
    try { listener(event); } catch { /* one page's bug mustn't stop the others */ }
  }
}

function connect() {
  if (source || typeof EventSource === "undefined" || !listeners.size) return;
  const stream = new EventSource(URL, { withCredentials: true });
  source = stream;
  stream.onopen = () => { failures = 0; };
  for (const kind of KINDS) {
    stream.addEventListener(kind, message => {
      const event = parseEvent(kind, (message as MessageEvent<string>).data ?? "");
      if (event) emit(event);
    });
  }
  stream.onerror = () => {
    // The browser reconnects by itself while the server answers; when it gives up (404 on an older
    // server, auth gone) we back off and try again later, so a deploy picks the stream up.
    if (stream.readyState !== EventSource.CLOSED) return;
    stream.close();
    source = null;
    failures += 1;
    window.clearTimeout(retry);
    retry = window.setTimeout(connect, retryDelay(failures));
  };
}

function disconnect() {
  if (listeners.size) return;
  source?.close();
  source = null;
  window.clearTimeout(retry);
}

/**
 * Call `handler` for each live Hive event whose kind is in `kinds` (and on `reset`). The handler
 * may change between renders without resubscribing.
 */
export function useHiveEvents(kinds: readonly HiveEventKind[], handler: (event: HiveEvent) => void, enabled = true) {
  const latest = useRef(handler);
  latest.current = handler;
  const key = kinds.join(",");
  useEffect(() => {
    if (!enabled) return;
    const wanted = new Set<string>([...kinds, "reset"]);
    const listener: Listener = event => { if (wanted.has(event.kind)) latest.current(event); };
    listeners.add(listener);
    connect();
    return () => { listeners.delete(listener); disconnect(); };
  }, [key, enabled]);
}

/** A function that runs `action` at most once per `wait` ms, trailing (for "refetch on event"). */
export function debounce(action: () => void, wait: number): () => void {
  let timer: ReturnType<typeof setTimeout> | undefined;
  return () => {
    if (timer !== undefined) return;
    timer = setTimeout(() => { timer = undefined; action(); }, wait);
  };
}
