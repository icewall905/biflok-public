// Bee state → mascot mood, labels and accents for the Hive (UP-61).
//
// Self-contained on purpose: no imports, so `node --test` can load it directly and the mapping is
// tested as code, not as text. The four states are the ones `server/biflok/hive/state.py` emits.
// The mood is decoration only: every caller also shows `stateLabel`, never the face alone.

export type BeeState = "idle" | "running" | "done" | "needs_you";
export type Mood = "happy" | "focused" | "excited" | "curious";

export const BEE_STATES: readonly BeeState[] = ["idle", "running", "done", "needs_you"];

/** A finished run makes the bee excited for this long, then it settles back to happy. */
export const EXCITED_FOR_MS = 10 * 60 * 1000;

const LABELS: Record<BeeState, string> = {
  idle: "Idle",
  running: "Working",
  done: "Done",
  needs_you: "Needs you",
};

/** An unknown or missing state reads as idle rather than breaking the page. */
/** Wave 2 activity states (W2-64) fold into the four base states for the face, glow and label. */
const FOLD: Record<string, BeeState> = {
  probing: "running", in_team: "running", researching: "running", posting: "running", pottering: "running",
  probe_changed: "done", probe_quiet: "idle", asleep: "idle", paused: "idle",
};

export function normaliseState(value: unknown): BeeState {
  if (typeof value !== "string") return "idle";
  if ((BEE_STATES as readonly string[]).includes(value)) return value as BeeState;
  return FOLD[value] ?? "idle";
}

export function stateLabel(state: unknown): string {
  return LABELS[normaliseState(state)];
}

function toMillis(value: string | number | Date | null | undefined): number | null {
  if (value === null || value === undefined || value === "") return null;
  const ms = value instanceof Date ? value.getTime() : typeof value === "number" ? value : Date.parse(value);
  return Number.isFinite(ms) ? ms : null;
}

/**
 * idle → happy, running → focused, needs_you → curious, done → excited for ten minutes after
 * `updatedAt`, then happy. A done state with no usable time stays excited: the server only says
 * done when it has nothing newer to report.
 */
export function moodFor(state: unknown, updatedAt?: string | number | Date | null, now: number = Date.now()): Mood {
  switch (normaliseState(state)) {
    case "running": return "focused";
    case "needs_you": return "curious";
    case "done": {
      const at = toMillis(updatedAt);
      return at === null || now - at < EXCITED_FOR_MS ? "excited" : "happy";
    }
    default: return "happy";
  }
}

/**
 * Eye strokes per mood, in the mascots' own coordinates (inside the shared
 * `translate(75 73) scale(1.15)` group). Happy is the shipped default in every SVG file.
 */
export const EYES: Record<Mood, string> = {
  happy: "M-18-4q6-9 12 0M6-4q6-9 12 0",
  focused: "M-18-6h12M6-6h12",
  excited: "M-18-11l10 5-10 5M18-11l-10 5 10 5",
  curious: "M-18-4q6-9 12 0M6-6a6 6 0 1 0 12 0a6 6 0 1 0-12 0",
};

/** The fixed accent set for user-made bees; each maps to an existing token, never a new colour. */
export const ACCENTS = ["honey", "teal", "bronze", "cream", "ok", "route"] as const;
export type Accent = typeof ACCENTS[number];

const ACCENT_VARS: Record<Accent, string> = {
  honey: "var(--biflok-honey, #EAB353)",
  teal: "var(--biflok-teal, #43C9BA)",
  bronze: "var(--biflok-bronze, #B67A32)",
  cream: "var(--biflok-cream, #FFF1D2)",
  ok: "var(--ok)",
  route: "var(--route)",
};

export function accentColor(accent: unknown): string {
  return ACCENT_VARS[(ACCENTS as readonly string[]).includes(String(accent)) ? accent as Accent : "honey"];
}

/**
 * The accessible name of a hex cell, e.g. "Scout, working: checking 3 car sites. 2 automations".
 * The line is optional; the count is spoken only when there is one.
 */
export function cellLabel(name: string, state: unknown, line?: string | null, count?: number | null, role?: string | null): string {
  const shown = (role ?? "").trim();
  // The visible role goes into the name too, so the accessible name contains the visible text (WCAG 2.5.3).
  const who = `${name.trim() || "Unnamed bee"}${shown ? `, ${shown}` : ""}`;
  const what = stateLabel(state).toLowerCase();
  const detail = (line ?? "").trim();
  const head = detail ? `${who}, ${what}: ${detail}` : `${who}, ${what}`;
  if (!count || count < 1) return head;
  return `${head}. ${count} ${count === 1 ? "automation" : "automations"}`;
}
