// Pure helpers for the Automations pages (UP-63): trigger words and presets, plain-language
// summaries, the form ⇄ definition mapping and diff lines. It imports only house-view.ts, which has
// no imports, so `node --test` loads this file as code.
import { emptyHouseForm, formToHouse, houseToForm, houseWords, type HouseForm, type HouseTrigger } from "./house-view.ts";

export type Trigger =
  | { type: "schedule"; rrule: string; timezone?: string; until?: string | null }
  | { type: "manual" }
  | { type: "webhook"; secret_ref: string }
  | HouseTrigger
  | { type: "mail" | "after"; [key: string]: unknown };

export type Budget = { max_seconds?: number; max_output_tokens?: number; max_tool_calls?: number };
export type Delivery = { mode: "notify" | "silent" | "inbox" | "speak"; channels?: string[] | null; quiet_hours?: boolean };
export type Condition = "change" | "match" | "always";
export type AutomationStatus = "active" | "paused" | "done" | "failed" | "needs_you";

export type AutomationRun = {
  id: number;
  automation_id: number;
  automation_rev?: number;
  bee_id: string;
  trigger_kind: string;
  started_at: string;
  finished_at?: string | null;
  duration_ms?: number | null;
  outcome: string;
  changed?: boolean;
  summary?: string | null;
  delivered?: boolean;
  tokens_in?: number;
  tokens_out?: number;
  tool_calls?: number;
  error?: string | null;
};

export type Automation = {
  id: number;
  slug: string;
  person_key: string;
  title: string;
  kind: string;
  bee_id: string;
  instruction: string;
  tools: string[];
  trigger: Trigger;
  condition: Condition;
  match_hint?: string | null;
  delivery: Delivery;
  budget?: Budget | null;
  /** Model-free first stage (W2-14): only when it sees a change does the bee run. */
  probe?: ProbeSpec | null;
  status: AutomationStatus;
  last_run_at?: string | null;
  last_result?: string | null;
  consecutive_failures?: number;
  rev: number;
  updated_at?: string | null;
  runs?: AutomationRun[] | number;
};

/** The recent runs a single-automation read carries; list rows carry a count instead. */
export function recentRuns(automation: Pick<Automation, "runs"> | null | undefined): AutomationRun[] {
  return Array.isArray(automation?.runs) ? automation.runs : [];
}

// ── Triggers in words ────────────────────────────────────────────────────────────────────────

export function parseRrule(rule: string): Record<string, string> {
  const parts: Record<string, string> = {};
  for (const piece of rule.replace(/^RRULE:/i, "").split(";")) {
    const [key, value] = piece.split("=");
    if (key && value !== undefined) parts[key.trim().toUpperCase()] = value.trim().toUpperCase();
  }
  return parts;
}

const DAY_NAMES: Record<string, string> = { MO: "Mon", TU: "Tue", WE: "Wed", TH: "Thu", FR: "Fri", SA: "Sat", SU: "Sun" };
export const WEEKDAYS = ["MO", "TU", "WE", "TH", "FR", "SA", "SU"] as const;

function hhmm(hour: string | undefined, minute: string | undefined): string | null {
  if (hour === undefined) return null;
  const firstHour = hour.split(",")[0];
  const firstMinute = (minute ?? "0").split(",")[0];
  if (!/^\d+$/.test(firstHour) || !/^\d+$/.test(firstMinute)) return null;
  return `${firstHour.padStart(2, "0")}:${firstMinute.padStart(2, "0")}`;
}

/** "Every day at 09:00", "Every 2 hours", "Mon and Thu at 18:30", "Only when you run it". */
export function triggerWords(trigger: Trigger | null | undefined): string {
  if (!trigger) return "No trigger";
  if (trigger.type === "manual") return "Only when you run it";
  if (trigger.type === "webhook") return "When its webhook is called";
  if (trigger.type === "ha_state") return houseWords(trigger as HouseTrigger);
  if (trigger.type === "mail") return "When mail arrives (coming later)";
  if (trigger.type === "after") return "After another automation (coming later)";
  const parts = parseRrule(String((trigger as { rrule?: string }).rrule ?? ""));
  const interval = Number(parts.INTERVAL ?? "1") || 1;
  const at = hhmm(parts.BYHOUR, parts.BYMINUTE);
  switch (parts.FREQ) {
    case "MINUTELY": return interval === 1 ? "Every minute" : `Every ${interval} minutes`;
    case "HOURLY": return interval === 1 ? "Every hour" : `Every ${interval} hours`;
    case "DAILY": {
      const days = interval === 1 ? "Every day" : `Every ${interval} days`;
      return at ? `${days} at ${at}` : days;
    }
    case "WEEKLY": {
      const days = (parts.BYDAY ?? "").split(",").filter(Boolean).map(day => DAY_NAMES[day] ?? day);
      const which = days.length === 0 ? "Every week"
        : days.length === 7 ? "Every day"
          : days.join(days.length === 2 ? " and " : ", ");
      return at ? `${which} at ${at}` : which;
    }
    case "MONTHLY": return at ? `Every month at ${at}` : "Every month";
    default: return "On a custom schedule";
  }
}

// ── Trigger builder presets ──────────────────────────────────────────────────────────────────

export type TriggerPreset = "daily" | "weekly" | "hourly" | "minutes" | "manual" | "webhook" | "ha_state" | "custom";

export type TriggerForm = {
  preset: TriggerPreset;
  time: string;          // "09:00"
  weekdays: string[];    // ["MO", "TH"]
  every: number;         // hours for hourly, minutes for minutes
  rrule: string;         // custom
  timezone: string;
  secretRef: string;     // webhook
  house?: HouseForm;     // ha_state
};

export const MIN_INTERVAL_MINUTES = 5;

export function defaultTriggerForm(timezone = "UTC"): TriggerForm {
  return { preset: "daily", time: "09:00", weekdays: ["MO"], every: 1, rrule: "", timezone, secretRef: "" };
}

/** Read a saved trigger back into the builder; anything it cannot show becomes "custom". */
export function triggerToForm(trigger: Trigger | null | undefined, timezone = "UTC"): TriggerForm {
  const form = defaultTriggerForm(timezone);
  if (!trigger) return form;
  if (trigger.type === "manual") return { ...form, preset: "manual" };
  if (trigger.type === "webhook") return { ...form, preset: "webhook", secretRef: (trigger as { secret_ref: string }).secret_ref };
  if (trigger.type === "ha_state") {
    const house = trigger as HouseTrigger;
    return { ...form, preset: "ha_state", house: houseToForm(house), timezone: house.timezone ?? timezone };
  }
  if (trigger.type !== "schedule") return { ...form, preset: "custom", rrule: "" };
  const rule = trigger.rrule;
  const tz = trigger.timezone ?? timezone;
  const parts = parseRrule(rule);
  const keys = Object.keys(parts).filter(key => key !== "FREQ");
  const interval = Number(parts.INTERVAL ?? "1") || 1;
  const time = hhmm(parts.BYHOUR, parts.BYMINUTE);
  const simpleTime = time !== null && !/,/.test(parts.BYHOUR ?? "") && !/,/.test(parts.BYMINUTE ?? "0");
  const only = (...allowed: string[]) => keys.every(key => allowed.includes(key));
  if (parts.FREQ === "DAILY" && interval === 1 && simpleTime && only("BYHOUR", "BYMINUTE", "INTERVAL")) {
    return { ...form, preset: "daily", time: time!, timezone: tz };
  }
  if (parts.FREQ === "WEEKLY" && interval === 1 && simpleTime && parts.BYDAY && only("BYHOUR", "BYMINUTE", "BYDAY", "INTERVAL")) {
    return { ...form, preset: "weekly", time: time!, weekdays: parts.BYDAY.split(","), timezone: tz };
  }
  if (parts.FREQ === "HOURLY" && only("INTERVAL")) return { ...form, preset: "hourly", every: interval, timezone: tz };
  if (parts.FREQ === "MINUTELY" && only("INTERVAL")) return { ...form, preset: "minutes", every: interval, timezone: tz };
  return { ...form, preset: "custom", rrule: rule, timezone: tz };
}

function splitTime(time: string): [number, number] {
  const [hour, minute] = time.split(":").map(Number);
  return [Number.isFinite(hour) ? hour : 9, Number.isFinite(minute) ? minute : 0];
}

/** The trigger a builder state stands for, or an error sentence for the field. */
export function formToTrigger(form: TriggerForm, slug = "automation"): { trigger?: Trigger; error?: string } {
  const timezone = form.timezone || "UTC";
  switch (form.preset) {
    case "manual": return { trigger: { type: "manual" } };
    case "ha_state": return formToHouse(form.house ?? emptyHouseForm, form.timezone.trim() || "UTC");
    case "webhook": {
      const ref = form.secretRef || `hive.webhook.${slug}`.slice(0, 120);
      return { trigger: { type: "webhook", secret_ref: ref } };
    }
    case "daily": {
      const [hour, minute] = splitTime(form.time);
      return { trigger: { type: "schedule", rrule: `FREQ=DAILY;BYHOUR=${hour};BYMINUTE=${minute}`, timezone } };
    }
    case "weekly": {
      if (!form.weekdays.length) return { error: "Pick at least one day." };
      const [hour, minute] = splitTime(form.time);
      const days = WEEKDAYS.filter(day => form.weekdays.includes(day)).join(",");
      return { trigger: { type: "schedule", rrule: `FREQ=WEEKLY;BYDAY=${days};BYHOUR=${hour};BYMINUTE=${minute}`, timezone } };
    }
    case "hourly": {
      const every = Math.round(form.every);
      if (!(every >= 1 && every <= 24)) return { error: "Pick every 1 to 24 hours." };
      return { trigger: { type: "schedule", rrule: every === 1 ? "FREQ=HOURLY" : `FREQ=HOURLY;INTERVAL=${every}`, timezone } };
    }
    case "minutes": {
      const every = Math.round(form.every);
      if (!(every >= MIN_INTERVAL_MINUTES && every <= 1440)) {
        return { error: `Run at most every ${MIN_INTERVAL_MINUTES} minutes.` };
      }
      return { trigger: { type: "schedule", rrule: `FREQ=MINUTELY;INTERVAL=${every}`, timezone } };
    }
    default: {
      const rule = form.rrule.trim();
      if (!/FREQ=/i.test(rule)) return { error: "A custom schedule needs an RRULE such as FREQ=DAILY;BYHOUR=9." };
      return { trigger: { type: "schedule", rrule: rule, timezone } };
    }
  }
}

// ── Plain words ──────────────────────────────────────────────────────────────────────────────

const DELIVERY_WORDS: Record<string, string> = {
  notify: "tells you", silent: "keeps the result quietly", inbox: "puts it in your inbox", speak: "says it out loud",
};

const CONDITION_WORDS: Record<string, string> = {
  change: "when there is something new", match: "when it finds a match", always: "every time",
};

/** "Scout runs every day at 09:00 and tells you when there is something new." */
export function plainSummary(automation: Pick<Automation, "trigger" | "delivery" | "condition">, beeName: string): string {
  const when = triggerWords(automation.trigger);
  const runs = automation.trigger?.type === "manual" ? "runs only when you start it"
    : automation.trigger?.type === "webhook" ? "runs when its webhook is called"
      : `runs ${when.charAt(0).toLowerCase()}${when.slice(1)}`;
  const delivery = DELIVERY_WORDS[automation.delivery?.mode ?? "notify"] ?? "tells you";
  const condition = CONDITION_WORDS[automation.condition] ?? "";
  if (automation.delivery?.mode === "silent") return `${beeName} ${runs} and keeps the result quietly.`;
  return `${beeName} ${runs} and ${delivery} ${condition}.`.replace(/\s+\./, ".");
}

const STATUS: Record<string, { label: string; tone: "ok" | "warn" | "bad" | "muted" }> = {
  active: { label: "Active", tone: "ok" },
  paused: { label: "Paused", tone: "muted" },
  done: { label: "Finished", tone: "muted" },
  failed: { label: "Failed", tone: "bad" },
  needs_you: { label: "Needs you", tone: "warn" },
};

export function statusBadge(status: string): { label: string; tone: "ok" | "warn" | "bad" | "muted" } {
  return STATUS[status] ?? { label: status, tone: "muted" };
}

/** Needs-you first, then active, then the rest; newest change first within a group. */
export function sortAutomations<T extends Pick<Automation, "status" | "updated_at" | "id">>(items: readonly T[]): T[] {
  const rank: Record<string, number> = { needs_you: 0, failed: 1, active: 2, paused: 3, done: 4 };
  return [...items].sort((a, b) => (rank[a.status] ?? 5) - (rank[b.status] ?? 5)
    || String(b.updated_at ?? "").localeCompare(String(a.updated_at ?? "")) || b.id - a.id);
}

export function slugify(title: string): string {
  const base = title.toLowerCase().normalize("NFKD").replace(/[̀-ͯ]/g, "")
    .replace(/æ/g, "ae").replace(/ø/g, "o").replace(/å/g, "a")
    .replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "");
  const slug = /^[a-z]/.test(base) ? base : `a-${base}`;
  return slug.slice(0, 64).replace(/-+$/, "") || "automation";
}

// ── Edit form ────────────────────────────────────────────────────────────────────────────────

export type AutomationForm = {
  title: string;
  bee_id: string;
  instruction: string;
  tools: string[];
  trigger: TriggerForm;
  condition: Condition;
  match_hint: string;
  delivery_mode: Delivery["mode"];
  quiet_hours: boolean;
  budget_seconds: number | null;
  budget_tool_calls: number | null;
  /** The probe's fields as text, `kind` included; null = no probe. */
  probe: ProbeForm | null;
};

export type ProbeSpec = { kind: string; every_minutes?: number | null } & Record<string, unknown>;
export type ProbeForm = Record<string, string>;

/** A stored probe as form text: booleans as "true"/"false", nulls dropped. */
export function probeToForm(spec: ProbeSpec | null | undefined): ProbeForm | null {
  if (!spec?.kind) return null;
  const form: ProbeForm = {};
  for (const [key, value] of Object.entries(spec)) {
    if (value === null || value === undefined || value === "") continue;
    form[key] = String(value);
  }
  return form;
}

/** The probe to save: empty fields dropped, numbers and booleans typed. Errors in words. */
export function formToProbe(form: ProbeForm | null): { probe?: ProbeSpec | null; error?: string } {
  if (!form) return { probe: null };
  if (!form.kind) return { error: "Pick what to watch." };
  const probe: ProbeSpec = { kind: form.kind };
  for (const [key, raw] of Object.entries(form)) {
    const value = raw.trim();
    if (key === "kind" || !value) continue;
    if (key === "every_minutes") {
      const minutes = Number(value);
      if (!Number.isInteger(minutes) || minutes < 5) return { error: "Check at most every 5 minutes." };
      probe.every_minutes = minutes;
    } else if (key === "include_prereleases") {
      if (value === "true") probe.include_prereleases = true;
    } else {
      probe[key] = value;
    }
  }
  return { probe };
}

export function automationToForm(automation: Automation, timezone = "UTC"): AutomationForm {
  return {
    title: automation.title,
    bee_id: automation.bee_id,
    instruction: automation.instruction,
    tools: [...(automation.tools ?? [])],
    trigger: triggerToForm(automation.trigger, timezone),
    condition: automation.condition ?? "change",
    match_hint: automation.match_hint ?? "",
    delivery_mode: automation.delivery?.mode ?? "notify",
    quiet_hours: automation.delivery?.quiet_hours ?? true,
    budget_seconds: automation.budget?.max_seconds ?? null,
    budget_tool_calls: automation.budget?.max_tool_calls ?? null,
    probe: probeToForm(automation.probe),
  };
}

/** Equal whatever order the keys are in: the database hands objects back in an order of its own. */
function same(a: unknown, b: unknown): boolean {
  const sorted = (_: string, value: unknown) => value && typeof value === "object" && !Array.isArray(value)
    ? Object.fromEntries(Object.entries(value).sort(([left], [right]) => left < right ? -1 : 1)) : value;
  return JSON.stringify(a, sorted) === JSON.stringify(b, sorted);
}

/**
 * The definition fields a form stands for. `base` supplies what the form does not edit (channels,
 * output tokens), so a save never drops them.
 */
export function formToFields(form: AutomationForm, base: Partial<Automation> | null, slug: string):
  { fields?: Partial<Automation>; error?: string } {
  const trigger = formToTrigger(form.trigger, slug);
  if (trigger.error) return { error: trigger.error };
  if (!form.title.trim()) return { error: "Give it a title." };
  if (!form.instruction.trim()) return { error: "Say what the bee should do." };
  if (form.condition === "match" && !form.match_hint.trim()) return { error: "Say what counts as a match." };
  const probe = formToProbe(form.probe ?? null);
  if (probe.error) return { error: probe.error };
  const budget: Budget | null = form.budget_seconds === null && form.budget_tool_calls === null ? (base?.budget ?? null) : {
    ...(base?.budget ?? {}),
    ...(form.budget_seconds !== null ? { max_seconds: form.budget_seconds } : {}),
    ...(form.budget_tool_calls !== null ? { max_tool_calls: form.budget_tool_calls } : {}),
  };
  return {
    fields: {
      title: form.title.trim(),
      bee_id: form.bee_id,
      instruction: form.instruction.trim(),
      tools: form.tools,
      trigger: trigger.trigger!,
      condition: form.condition,
      match_hint: form.condition === "match" ? form.match_hint.trim() : (base?.match_hint ?? null),
      delivery: { ...(base?.delivery ?? {}), mode: form.delivery_mode, quiet_hours: form.quiet_hours } as Delivery,
      budget,
      // Sent only when there is or was a probe, so servers without probes never see the key.
      ...(probe.probe || base?.probe ? { probe: probe.probe ?? null } : {}),
    },
  };
}

/** Only the fields that differ from the saved automation, so a save writes the smallest patch. */
export function minimalPatch(saved: Automation, fields: Partial<Automation>): Partial<Automation> {
  const patch: Record<string, unknown> = {};
  for (const [key, value] of Object.entries(fields)) {
    if (!same((saved as Record<string, unknown>)[key] ?? null, value ?? null)) patch[key] = value;
  }
  return patch as Partial<Automation>;
}

/** The editable definition as JSON for the Advanced view: no ids, revs, runs or timestamps. */
export const EDITABLE_KEYS = ["title", "kind", "bee_id", "instruction", "tools", "trigger", "condition",
  "match_hint", "delivery", "budget", "probe", "expires_at", "max_runs"] as const;

export function definitionJson(automation: Partial<Automation>): string {
  const body: Record<string, unknown> = {};
  for (const key of EDITABLE_KEYS) {
    const value = (automation as Record<string, unknown>)[key];
    if (value !== undefined) body[key] = value;
  }
  return JSON.stringify(body, null, 2);
}

export function parseDefinitionJson(text: string): { fields?: Record<string, unknown>; error?: string } {
  let value: unknown;
  try {
    value = JSON.parse(text);
  } catch (error) {
    return { error: `That is not valid JSON: ${(error as Error).message}` };
  }
  if (!value || typeof value !== "object" || Array.isArray(value)) return { error: "The definition must be a JSON object." };
  const unknown = Object.keys(value).filter(key => !(EDITABLE_KEYS as readonly string[]).includes(key));
  if (unknown.length) return { error: `These fields can't be edited here: ${unknown.join(", ")}.` };
  return { fields: value as Record<string, unknown> };
}

// ── Tools the bee may use ────────────────────────────────────────────────────────────────────

export function grantCovers(pattern: string, tool: string): boolean {
  return pattern.endsWith(".*") ? tool === pattern.slice(0, -1) || tool.startsWith(pattern.slice(0, -1)) : pattern === tool;
}

export function grantableTools<T extends { id: string }>(catalog: readonly T[], grants: readonly string[]): T[] {
  return catalog.filter(tool => grants.some(pattern => grantCovers(pattern, tool.id)));
}

// ── Diffs ────────────────────────────────────────────────────────────────────────────────────

export type DiffLine = { kind: "add" | "del" | "ctx" | "hunk" | "file"; text: string };

export function diffLines(unified: string | null | undefined): DiffLine[] {
  if (!unified) return [];
  return unified.split("\n").map(line => {
    if (line.startsWith("+++") || line.startsWith("---")) return { kind: "file", text: line };
    if (line.startsWith("@@")) return { kind: "hunk", text: line };
    if (line.startsWith("+")) return { kind: "add", text: line.slice(1) };
    if (line.startsWith("-")) return { kind: "del", text: line.slice(1) };
    return { kind: "ctx", text: line.startsWith(" ") ? line.slice(1) : line };
  });
}

const FIELD_NAMES: Record<string, string> = {
  title: "title", bee_id: "bee", instruction: "instruction", tools: "tools", trigger: "schedule",
  condition: "when to report", match_hint: "match rule", delivery: "delivery", budget: "budget",
  status: "status", expires_at: "end date", max_runs: "run limit", kind: "kind",
  name: "name", description: "description", skills: "skills", prompt: "prompt", model_role: "model", tool_grants: "tools",
  mascot: "mascot", accent: "colour", colony_role: "colony role", enabled: "on/off switch", role: "role",
};

/** "Changed the instruction and schedule." */
export function changedFieldsSentence(fields: readonly string[] | null | undefined): string {
  const names = (fields ?? []).map(field => FIELD_NAMES[field] ?? field.replace(/_/g, " "));
  if (!names.length) return "No visible change.";
  if (names.length === 1) return `Changed the ${names[0]}.`;
  return `Changed the ${names.slice(0, -1).join(", ")} and ${names.at(-1)}.`;
}

// ── Run steps ────────────────────────────────────────────────────────────────────────────────

export type RunStep = { id: number; seq: number; kind: string; name?: string | null; started_at?: string | null;
  ms?: number | null; ok?: boolean | null; detail?: unknown };

const STEP_WORDS: Record<string, string> = {
  model: "Thought", tool: "Used a tool", condition: "Checked whether to report", delivery: "Delivered",
  trigger: "Started", budget: "Budget", error: "Error",
};

export function stepLabel(step: RunStep): string {
  const base = STEP_WORDS[step.kind] ?? step.kind;
  return step.name ? `${base}: ${step.name}` : base;
}

export function duration(ms: number | null | undefined): string {
  if (ms === null || ms === undefined || !Number.isFinite(ms)) return "";
  if (ms < 1000) return `${Math.round(ms)} ms`;
  if (ms < 60_000) return `${(ms / 1000).toFixed(ms < 10_000 ? 1 : 0)} s`;
  return `${Math.floor(ms / 60_000)} min ${Math.round((ms % 60_000) / 1000)} s`;
}

export type SideRow = { left: string | null; right: string | null; kind: "same" | "changed" | "hunk" };

/** Pair removed and added lines into rows for a side-by-side view; headers are dropped. */
export function sideBySide(lines: readonly DiffLine[]): SideRow[] {
  const rows: SideRow[] = [];
  let dels: string[] = [];
  let adds: string[] = [];
  const flush = () => {
    for (let index = 0; index < Math.max(dels.length, adds.length); index++) {
      rows.push({ left: dels[index] ?? null, right: adds[index] ?? null, kind: "changed" });
    }
    dels = [];
    adds = [];
  };
  for (const line of lines) {
    if (line.kind === "del") dels.push(line.text);
    else if (line.kind === "add") adds.push(line.text);
    else {
      flush();
      if (line.kind === "ctx") rows.push({ left: line.text, right: line.text, kind: "same" });
      else if (line.kind === "hunk") rows.push({ left: null, right: null, kind: "hunk" });
    }
  }
  flush();
  return rows;
}

// ── Blueprints ───────────────────────────────────────────────────────────────────────────────

export type BlueprintLike = { key: string; title: string; instruction: string; tools: string[]; rrule: string | null;
  condition: Condition; kind: string; bee_id: string; trigger?: Trigger };

/** Fill the form from a blueprint; `{placeholders}` stay in the instruction for the person to fill. */
export function blueprintToForm(blueprint: BlueprintLike, timezone = "UTC"): AutomationForm {
  const trigger: Trigger = blueprint.trigger ?? (blueprint.rrule ? { type: "schedule", rrule: blueprint.rrule, timezone } : { type: "manual" });
  return {
    title: blueprint.key === "blank" ? "" : blueprint.title,
    bee_id: blueprint.bee_id,
    instruction: blueprint.instruction,
    tools: [...blueprint.tools],
    trigger: triggerToForm(trigger, timezone),
    condition: blueprint.condition,
    match_hint: "",
    delivery_mode: "notify",
    quiet_hours: true,
    budget_seconds: null,
    budget_tool_calls: null,
    probe: null,
  };
}

/** The `{url}`-style gaps a blueprint left in an instruction. */
export function placeholders(instruction: string): string[] {
  return [...new Set([...instruction.matchAll(/\{([a-z_]+)\}/g)].map(match => match[1]))];
}
