// The Hive page's API client and its 5 s poll (UP-62).
//
// One endpoint, `GET /admin/api/hive/live`, carries everything the page shows. The hook polls it
// every 5 s while the tab is visible, aborts a superseded request, and keeps the last good
// snapshot on screen when a poll fails (the page says it is stale instead of going blank).
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { APIError, type Request } from "./api";
import type { HiveLive } from "./hive-view";
import { debounce, useHiveEvents } from "./hive-events";

export * from "./hive-view";

export const HIVE_POLL_MS = 5_000;

export function getLive(request: Request, signal?: AbortSignal): Promise<HiveLive> {
  return request<HiveLive>("/hive/live", undefined, undefined, signal ? { signal } : undefined);
}

export function setPaused(request: Request, paused: boolean): Promise<{ paused: boolean }> {
  return request("/hive/pause", { paused }, "PUT");
}

/** Undo = go back one revision, guarded by `base_rev` so a newer edit is never overwritten. */
export function undoChange(request: Request, kind: "automation" | "bee", ref: string, rev: number) {
  const path = kind === "automation" ? `/hive/automations/${encodeURIComponent(ref)}/revert`
    : `/hive/bees/${encodeURIComponent(ref)}/revert`;
  return request(path, { to_rev: rev - 1, base_rev: rev });
}

export type HiveLiveState = {
  data: HiveLive | null;
  loading: boolean;
  /** The last poll failed; `data` (if any) is the previous snapshot. */
  stale: boolean;
  denied: boolean;
  refresh: () => void;
};

export function useHiveLive(request: Request, onAuth?: (error: unknown) => void): HiveLiveState {
  const [data, setData] = useState<HiveLive | null>(null);
  const [loading, setLoading] = useState(true);
  const [stale, setStale] = useState(false);
  const [denied, setDenied] = useState(false);
  const inflight = useRef<AbortController | null>(null);
  const alive = useRef(true);

  const load = useCallback(async () => {
    inflight.current?.abort();
    const controller = new AbortController();
    inflight.current = controller;
    try {
      const value = await getLive(request, controller.signal);
      if (!alive.current || controller.signal.aborted) return;
      setData(value);
      setStale(false);
      setDenied(false);
    } catch (error) {
      if (!alive.current || controller.signal.aborted) return;
      if (error instanceof APIError && (error.status === 401 || error.status === 403)) {
        setDenied(true);
        if (error.status === 401) onAuth?.(error);
      } else {
        setStale(true);
      }
    } finally {
      if (alive.current && inflight.current === controller) setLoading(false);
    }
  }, [request, onAuth]);

  useEffect(() => {
    alive.current = true;
    void load();
    const timer = window.setInterval(() => {
      if (document.visibilityState === "visible") void load();
    }, HIVE_POLL_MS);
    const wake = () => { if (document.visibilityState === "visible") void load(); };
    document.addEventListener("visibilitychange", wake);
    return () => {
      alive.current = false;
      inflight.current?.abort();
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", wake);
    };
  }, [load]);

  // Live events (W2-62) make the page react within a moment; the poll above stays as the fallback.
  const soon = useMemo(() => debounce(() => { if (document.visibilityState === "visible") void load(); }, 400), [load]);
  useHiveEvents(["run.started", "run.finished", "probe.checked", "bee.state", "hive.paused", "team.round", "research.status"], soon);

  return { data, loading, stale, denied, refresh: () => void load() };
}
