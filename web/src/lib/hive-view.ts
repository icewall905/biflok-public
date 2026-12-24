// Pure helpers for the Hive page (UP-62): honeycomb layout, the one-line bee text, activity
// sentences and the status pill. No imports, so `node --test` loads this file as code.

export type HiveBeeState = "idle" | "running" | "done" | "needs_you";

export type HiveBee = {
  id: string;
  name: string;
  role: string;
  mascot?: string | null;
  accent?: string | null;
  description?: string | null;
  avatar?: string | null;
  kind?: string | null;
  tagline?: string | null;
  mood?: string | null;
  state: HiveBeeState | string;
  text: string;
  next_run_at?: string | null;
  updated_at?: string | null;
  automation_id?: number | null;
  /** The automation it is running, or ran last. Missing on an older server. */
  automation_title?: string | null;
  /** The automation behind `next_run_at`. */
  next_title?: string | null;
  run_id?: number | null;
  automations: number;
};

export type HiveRunItem = {
  type: "run";
  id: number;
  automation_id: number;
  title: string;
  bee_id: string;
  outcome: "success" | "failed" | "budget_exceeded" | "skipped" | "cancelled" | string;
  summary?: string | null;
  changed?: boolean;
  delivered?: boolean;
  at: string;
};

export type HiveChangeItem = {
  type: "change";
  id: number;
  kind: string;
  ref: string;
  rev: number;
  op: string;
  author_kind: string;
  author_ref?: string | null;
  via?: string | null;
  reason?: string | null;
  title?: string | null;
  bee_id?: string | null;
  undoable: boolean;
  at: string;
};

export type HiveActivity = HiveRunItem | HiveChangeItem;

export type HiveCounts = {
  bees: number;
  automations: number;
  runs_today: number;
  changes_today: number;
  needs_you: number;
};

export type HiveLive = {
  counts: HiveCounts;
  attention: unknown[];
  paused: boolean;
  bees: HiveBee[];
  activity: HiveActivity[];
  now: string;
};

// ── Honeycomb layout ─────────────────────────────────────────────────────────────────────────

/**
 * How many cells fit in the widest row. A cell is `cell` wide with `gap` between cells; the
 * narrower rows sit half a cell in, so they hold one fewer.
 */
export function combColumns(width: number, cell: number, gap: number): number {
  if (!(width > 0) || !(cell > 0)) return 1;
  return Math.max(1, Math.floor((width + gap) / (cell + gap)));
}

/**
 * Split `count` cells into honeycomb rows: wide rows of `columns`, then offset rows of one fewer,
 * alternating. With one column (or a single wide row's worth) every row holds the full width,
 * because an offset row of zero cells would never end. Returns the index ranges in reading order.
 */
export function combRows(count: number, columns: number): { start: number; end: number; offset: boolean }[] {
  const rows: { start: number; end: number; offset: boolean }[] = [];
  const wide = Math.max(1, Math.floor(columns));
  const narrow = wide > 1 ? wide - 1 : 1;
  let start = 0;
  let offset = false;
  while (start < count) {
    const size = offset && wide > 1 ? narrow : wide;
    const end = Math.min(count, start + size);
    rows.push({ start, end, offset: offset && wide > 1 });
    start = end;
    offset = !offset;
  }
  return rows;
}

// ── Words ────────────────────────────────────────────────────────────────────────────────────

const MINUTE = 60_000;
const HOUR = 60 * MINUTE;
const DAY = 24 * HOUR;

export function relativeTime(at: string | null | undefined, now: number): string {
  const ms = at ? Date.parse(at) : NaN;
  if (!Number.isFinite(ms)) return "";
  const diff = now - ms;
  const future = diff < 0;
  const span = Math.abs(diff);
  let words: string;
  if (span < MINUTE) return future ? "in a moment" : "just now";
  if (span < HOUR) words = `${Math.round(span / MINUTE)} min`;
  else if (span < DAY) words = `${Math.round(span / HOUR)} h`;
  else words = `${Math.round(span / DAY)} d`;
  return future ? `in ${words}` : `${words} ago`;
}

/** "09:00" today, "Tue 09:00" within a week, else "16 Dec". Uses the browser's time zone. */
export function clockTime(at: string | null | undefined, now: number): string {
  const ms = at ? Date.parse(at) : NaN;
  if (!Number.isFinite(ms)) return "";
  const date = new Date(ms);
  const hhmm = `${String(date.getHours()).padStart(2, "0")}:${String(date.getMinutes()).padStart(2, "0")}`;
  const today = new Date(now);
  if (date.toDateString() === today.toDateString()) return hhmm;
  if (Math.abs(ms - now) < 6 * DAY) return `${date.toLocaleDateString("en-GB", { weekday: "short" })} ${hhmm}`;
  return date.toLocaleDateString("en-GB", { day: "numeric", month: "short" });
}

function trimLine(text: string | null | undefined, limit = 80): string {
  const clean = (text ?? "").replace(/\s+/g, " ").trim();
  return clean.length > limit ? `${clean.slice(0, limit - 1).trimEnd()}…` : clean;
}

/**
 * The bee's one line: what it is doing now, what it found, what comes next, or that it needs a
 * look. Never empty, so a cell always says something in words.
 */
/**
 * Wave 2 states (W2-64) beyond the four UP-62 ones: what the bee is busy with, in words, with the
 * state's own text when there is one ("Checking 4 releases") and a fallback when there isn't.
 */
export const ACTIVITY_COPY: Record<string, { lead: string; empty: string }> = {
  probing: { lead: "", empty: "Checking for changes…" },
  probe_changed: { lead: "Spotted a change: ", empty: "Spotted a change" },
  probe_quiet: { lead: "Checked: ", empty: "Checked, nothing new" },
  in_team: { lead: "In a team: ", empty: "Talking it over with a team…" },
  researching: { lead: "Researching: ", empty: "Reading sources…" },
  posting: { lead: "On the board: ", empty: "Writing on the board…" },
  pottering: { lead: "", empty: "Pottering about" },
  asleep: { lead: "", empty: "Asleep" },
  paused: { lead: "Paused: ", empty: "Paused" },
};

export function beeLine(bee: Pick<HiveBee, "state" | "text" | "next_run_at" | "automations" | "automation_title"> & { mood?: string | null }, now: number): string {
  const line = baseLine(bee, now);
  const mood = trimLine(bee.mood, 24);
  // "content" is the server's resting default (hive/life.py), so only a real mood is worth words.
  return mood && mood.toLowerCase() !== "content" && bee.state !== "needs_you" ? `${line} · feeling ${mood}` : line;
}

function baseLine(bee: Pick<HiveBee, "state" | "text" | "next_run_at" | "automations" | "automation_title">, now: number): string {
  const text = trimLine(bee.text);
  const copy = ACTIVITY_COPY[bee.state];
  if (copy) return text ? `${copy.lead}${text}` : copy.empty;
  switch (bee.state) {
    // While it runs, the server's text can still be the previous run's result; the title never is.
    case "running": return trimLine(bee.automation_title) || text || "Working on it…";
    case "needs_you": return text ? `Needs a look: ${text}` : "Something failed – take a look";
    case "done": return text || "Finished its last job";
    default: {
      if (bee.next_run_at) return `Next: ${clockTime(bee.next_run_at, now)}`;
      if (text) return `Last: ${text}`;
      return bee.automations ? "Resting between jobs" : "Ready when you are";
    }
  }
}

function author(item: HiveChangeItem, bees: Map<string, string>): string {
  if (item.author_kind === "bee") return bees.get(item.author_ref ?? "") ?? item.author_ref ?? "A bee";
  if (item.author_kind === "token") return "An API token";
  if (item.author_kind === "system") return "Biflok";
  return item.author_ref ? item.author_ref : "Someone";
}

const VERB: Record<string, string> = {
  create: "created", update: "changed", revert: "undid a change to", delete: "removed",
  pause: "paused", resume: "resumed", seed: "set up", reset: "reset",
};

/** "Scout changed *Car search*", "Biflok set up *Sentinel*". The title is returned separately for emphasis. */
export function changeSentence(item: HiveChangeItem, bees: Map<string, string>): { who: string; verb: string; what: string } {
  return {
    who: author(item, bees),
    verb: VERB[item.op] ?? "changed",
    what: trimLine(item.title ?? item.ref, 60) || item.ref,
  };
}

const OUTCOME: Record<string, string> = {
  success: "Finished", failed: "Failed", budget_exceeded: "Ran out of budget", skipped: "Skipped", cancelled: "Cancelled",
};

export function runOutcome(outcome: string): { label: string; tone: "ok" | "bad" | "warn" | "" } {
  const label = OUTCOME[outcome] ?? outcome;
  const tone = outcome === "success" ? "ok" : outcome === "failed" || outcome === "budget_exceeded" ? "bad"
    : outcome === "skipped" ? "" : "warn";
  return { label, tone };
}

/** The header pill: paused wins, then anything needing a person, then all clear. */
export function hiveStatus(live: Pick<HiveLive, "paused" | "counts"> | null | undefined): { label: string; tone: "ok" | "warn" | "bad" } {
  if (!live) return { label: "Connecting…", tone: "warn" };
  if (live.paused) return { label: "Paused", tone: "warn" };
  const needs = live.counts?.needs_you ?? 0;
  if (needs > 0) return { label: `${needs} ${needs === 1 ? "needs" : "need"} you`, tone: "bad" };
  return { label: "Colony running", tone: "ok" };
}

/** The visible name for a role ("scout" → "Scout"); custom roles keep their own text. */
export function roleName(role: string | null | undefined): string {
  const value = (role ?? "").trim();
  return value ? value[0].toUpperCase() + value.slice(1) : "";
}
