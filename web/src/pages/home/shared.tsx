// The two overview shapes (contract C5), the one polling hook Home reads them with and small shared bits.
import { useCallback, useEffect, useRef, useState } from "react";

import { APIError, type Request } from "../../lib/api";
import { time } from "../../lib/format";
import { dateFormat, numberFormat } from "../../lib/locale";

export type ProbeState = "up" | "degraded" | "down" | "off";
export type ProbeGroup = "core" | "models" | "voice" | "home" | "messaging" | "lab";

export type Probe = {
  id: string;
  label: string;
  group: ProbeGroup;
  state: ProbeState;
  latency_ms: number | null;
  detail: string | null;
  checked_at: string;
};

export type Greeting = {
  name: string;
  part_of_day: "morning" | "afternoon" | "evening" | "night";
  timezone: string;
  now: string;
};
export type AssistantBrief = {
  id: string;
  name: string;
  blurb: string | null;
  voice: string | null;
  self_mood: string | null;
  traits: string[];
};
export type CalEvent = { summary: string | null; start: string | null };
export type ReminderBrief = { id?: number; message?: string; next_run_at?: string | null };
export type TodayBrief = {
  next_event: CalEvent | null;
  reminders_due_today: number;
  next_reminder: ReminderBrief | null;
  packages_on_way: number;
  active_watches: number;
  pending_suggestions: number;
};
export type WeatherBrief = { summary: string; temp_c: number; icon: string };
export type Account = { kind: string; label: string; ok: boolean | null };
export type LabBrief = {
  connected: boolean;
  act_now: number;
  needs_you: number;
  top: { title: string; ref: string }[] | null;
  error?: string | null;
};
export type MemoryBrief = { facts: number; preferences: number; instructions: number };

/** What `GET /admin/api/me/overview` answers: personal cards for any sign-in. */
export type MeOverview = {
  greeting: Greeting | null;
  assistant: AssistantBrief | null;
  today: TodayBrief | null;
  weather: WeatherBrief | null;
  memory: MemoryBrief | null;
  accounts: Account[] | null;
  lab: LabBrief | null;
  fun_fact: string | null;
};

export type NowBrief = {
  in_flight: number;
  llm_slots: { backend: string; used: number; max: number }[] | null;
  bridges_connected: number;
  jobs_due_next_hour: number;
};
export type SpeechStats = { calls: number; failed: number; p95_ms: number | null };
export type DayStats = {
  turns: number;
  failed: number;
  by_source: { voice: number; chat: number; api: number; other: number } | null;
  p50_ms: number | null;
  p95_ms: number | null;
  first_token_p95_ms: number | null;
  overheard: number;
  stt: SpeechStats | null;
  tts: SpeechStats | null;
};
export type HourPoint = { hour: number; turns_today: number; turns_avg_7d: number };
export type DayPoint = { day: string; turns: number; failed: number };
export type HouseholdBrief = {
  people: number;
  satellites: { room: string; name: string; online: boolean }[] | null;
  entities_bridged: number;
  voices_unrecognized: number;
};

/** What `GET /admin/api/workbench/overview` answers: admins only, hidden when it refuses. */
export type WorkbenchOverview = {
  services: Probe[] | null;
  now: NowBrief | null;
  today: DayStats | null;
  hourly: HourPoint[] | null;
  last_7d: DayPoint[] | null;
  household: HouseholdBrief | null;
  release: string | null;
  uptime_s: number | null;
};

export type Polled<T> = {
  data: T | undefined;
  loading: boolean;
  failed: boolean;
  /** The endpoint asked for an admin and this sign-in is not one. */
  denied: boolean;
  /** Read again now; `fresh` bypasses the server's probe cache. */
  refresh: (fresh?: boolean) => void;
};

/**
 * One endpoint, read once, then every `every` ms (30 s by default) while the tab is visible.
 * Failures stay on the page as a quiet per-card note, never as a page error.
 */
export function useOverview<T>(request: Request, path: string,
  { enabled = true, onAuth, every = 30_000 }: {
    enabled?: boolean; onAuth?: (error: unknown) => void; every?: number;
  } = {}): Polled<T> {
  const [data, setData] = useState<T>();
  const [loading, setLoading] = useState(enabled);
  const [failed, setFailed] = useState(false);
  const [denied, setDenied] = useState(false);
  const alive = useRef(true);

  const load = useCallback(async (fresh = false) => {
    if (!enabled) return;
    try {
      const value = await request<T>(fresh ? `${path}${path.includes("?") ? "&" : "?"}fresh=1` : path);
      if (!alive.current) return;
      setData(value);
      setFailed(false);
      setDenied(false);
    } catch (error) {
      if (!alive.current) return;
      if (error instanceof APIError && (error.status === 403 || error.status === 401)) {
        setData(undefined);
        setDenied(true);
        if (error.status === 401) onAuth?.(error);
      } else {
        setFailed(true);
      }
    } finally {
      if (alive.current) setLoading(false);
    }
  }, [request, path, enabled, onAuth]);

  useEffect(() => {
    alive.current = true;
    if (!enabled) { setLoading(false); return; }
    void load();
    const timer = window.setInterval(() => {
      if (document.visibilityState === "visible") void load();
    }, every);
    return () => { alive.current = false; window.clearInterval(timer); };
  }, [enabled, load, every]);

  return { data, loading, failed, denied, refresh: fresh => void load(fresh) };
}

/** The muted line a block that could not be read leaves behind. */
export function Unreadable({ children = "Couldn't read this right now." }: { children?: string }) {
  return <p className="home-unreadable">{children}</p>;
}

/** Skeleton placeholders that hold a card's shape while its first answer arrives. */
export function Skeleton({ rows = 3 }: { rows?: number }) {
  return <div className="home-skeleton" aria-hidden="true">
    {Array.from({ length: rows }, (_, index) => <span key={index} style={{ width: `${[92, 74, 84, 62, 78][index % 5]}%` }} />)}
  </div>;
}

export const number = numberFormat({ maximumFractionDigits: 0 });

export const millis = (value: number | null | undefined) => value === null || value === undefined ? "—" : time(value);

export const seconds = (value: number | null | undefined) => {
  if (value === null || value === undefined) return "—";
  if (value < 90) return `${Math.round(value)} s`;
  if (value < 5400) return `${Math.round(value / 60)} min`;
  if (value < 172800) return `${(value / 3600).toFixed(1)} h`;
  return `${Math.round(value / 86400)} days`;
};

export const clock = dateFormat({ hour: "2-digit", minute: "2-digit" });
export const longDay = dateFormat({ weekday: "long", day: "numeric", month: "long" });
export const shortWeekday = dateFormat({ weekday: "short" });

/** A calendar value may be a plain date; read that at noon so it keeps its day. */
export const momentOf = (value: string) =>
  /^\d{4}-\d{2}-\d{2}$/.test(value) ? new Date(`${value}T12:00:00`) : new Date(value);

/** Parse a server timestamp, falling back to `undefined` rather than "Invalid Date". */
export function parsed(value: string | null | undefined): Date | undefined {
  if (!value) return undefined;
  const at = momentOf(value);
  return Number.isNaN(at.getTime()) ? undefined : at;
}
