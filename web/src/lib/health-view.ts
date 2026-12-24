// Pure view helpers for the Health pages (HB-31..35). Only a type import, so `node --test`
// loads this file as code. Dates/numbers accept an explicit locale/timeZone/now.
import type { GoalEntry, GoalMetric, GoalStatus, HealthToday, TrackGuardFinding } from "./health-types";

export const DEFAULT_LOCALE = "en-DK";
export const DEFAULT_TIME_ZONE = "Europe/Copenhagen";
export const NOT_MEASURED = "Not measured";
const finite = (value: unknown): number | null => typeof value === "number" && Number.isFinite(value) ? value : null;
const humanise = (key: string): string => {
  const text = key.replace(/[_-]+/g, " ").trim();
  return text ? text.charAt(0).toUpperCase() + text.slice(1) : "";
};
export type FormatOptions = { locale?: string; timeZone?: string };
export type NumberFormatOptions = FormatOptions & { minimumFractionDigits?: number; maximumFractionDigits?: number };
export function formatNumber(value: number | null | undefined, options: NumberFormatOptions = {}): string {
  const number = finite(value);
  if (number === null) return NOT_MEASURED;
  const { locale = DEFAULT_LOCALE, timeZone: _timeZone, ...intl } = options;
  return new Intl.NumberFormat(locale, intl).format(number);
}
function toDate(value: string | number | Date | null | undefined): Date | null {
  if (value === null || value === undefined || value === "") return null;
  const parsed = value instanceof Date ? value : new Date(value);
  return Number.isNaN(parsed.getTime()) ? null : parsed;
}
const DATE_ONLY = /^\d{4}-\d{2}-\d{2}$/;
export type DateOptions = FormatOptions & { dateStyle?: "full" | "long" | "medium" | "short"; timeStyle?: "full" | "long" | "medium" | "short" };
export function formatDate(value: string | number | Date | null | undefined, options: DateOptions = {}): string {
  const parsed = toDate(value);
  if (!parsed) return NOT_MEASURED;
  const { locale = DEFAULT_LOCALE, timeZone = DEFAULT_TIME_ZONE, dateStyle = "medium" } = options;
  const dateOnly = typeof value === "string" && DATE_ONLY.test(value);
  return new Intl.DateTimeFormat(locale, { dateStyle, timeZone: dateOnly ? "UTC" : timeZone }).format(parsed);
}
const CLOCK_PARTS = new Set(["hour", "minute", "second"]);
function withColonTime(formatter: Intl.DateTimeFormat, value: Date): string {
  const parts = formatter.formatToParts(value);
  return parts.map((part, index) => part.type === "literal" && CLOCK_PARTS.has(parts[index - 1]?.type ?? "")
    && CLOCK_PARTS.has(parts[index + 1]?.type ?? "") ? ":" : part.value).join("");
}
export function formatDateTime(value: string | number | Date | null | undefined, options: DateOptions = {}): string {
  const parsed = toDate(value);
  if (!parsed) return NOT_MEASURED;
  const { locale = DEFAULT_LOCALE, timeZone = DEFAULT_TIME_ZONE, dateStyle = "medium", timeStyle = "short" } = options;
  return withColonTime(new Intl.DateTimeFormat(locale, { dateStyle, timeStyle, timeZone }), parsed);
}
function clock(date: Date, locale: string, timeZone: string): string {
  const parts = new Intl.DateTimeFormat(locale, { hour: "2-digit", minute: "2-digit", hourCycle: "h23", timeZone }).formatToParts(date);
  const part = (type: string) => parts.find(item => item.type === type)?.value ?? "00";
  return `${part("hour") === "24" ? "00" : part("hour").padStart(2, "0")}:${part("minute").padStart(2, "0")}`;
}
function dayKey(date: Date, timeZone: string): string {
  const parts = new Intl.DateTimeFormat("en-CA", { year: "numeric", month: "2-digit", day: "2-digit", timeZone }).formatToParts(date);
  const get = (type: string) => parts.find(part => part.type === type)?.value ?? "";
  return `${get("year")}-${get("month")}-${get("day")}`;
}
function dayNumber(key: string): number {
  const [year, month, day] = key.split("-").map(Number);
  return Date.UTC(year, month - 1, day) / 86_400_000;
}
export function truncateText(value: unknown, max = 120): string {
  const text = String(value ?? "").replace(/\s+/g, " ").trim();
  if (max <= 0) return "";
  return text.length <= max ? text : `${text.slice(0, max - 1).trimEnd()}…`;
}
function detailText(detail: unknown): string {
  if (typeof detail === "string") return detail.trim();
  for (const item of Array.isArray(detail) ? detail : [detail]) {
    if (!item || typeof item !== "object") continue;
    const record = item as { msg?: unknown; message?: unknown };
    const message = record.msg ?? record.message;
    if (typeof message === "string" && message.trim()) return message.trim();
  }
  return "";
}
export function errorMessage(error: unknown, fallback = "Something went wrong."): string {
  if (error instanceof Error && error.message.trim()) return error.message.trim();
  if (typeof error === "string" && error.trim()) return error.trim();
  if (error && typeof error === "object") {
    const record = error as { detail?: unknown; message?: unknown };
    const fromDetail = detailText(record.detail);
    if (fromDetail) return fromDetail;
    if (typeof record.message === "string" && record.message.trim()) return record.message.trim();
  }
  return fallback;
}
export const CONFLICT_MESSAGE = "Changed elsewhere. Reload to see the latest version, then reapply your edits.";
export const isConflict = (error: unknown): boolean =>
  Boolean(error && typeof error === "object" && (error as { status?: unknown }).status === 409);
export function conflictMessage(error: unknown): string {
  const detail = errorMessage(error, "");
  return detail && detail !== CONFLICT_MESSAGE ? `${CONFLICT_MESSAGE} ${detail}` : CONFLICT_MESSAGE;
}

// --- Today's numbers: null/undefined is "Not measured", never zero --------------------------------
export type TodayMetricKey = "weight" | "kcal_in" | "kcal_target" | "protein" | "steps" | "sleep_score";
export type TodayMetricView = { key: TodayMetricKey; label: string; value: string; target: string | null; measured: boolean; text: string };
export type TodayOptions = { locale?: string; proteinFloor?: number | null };
const TODAY_LABELS: Record<TodayMetricKey, string> = {
  weight: "Weight", kcal_in: "Calories", kcal_target: "Calorie target", protein: "Protein", steps: "Steps", sleep_score: "Sleep score",
};
export const TODAY_FROM_OVERVIEW: readonly TodayMetricKey[] = ["weight", "kcal_in", "protein", "steps", "sleep_score"];
export function formatTodayMetric(key: TodayMetricKey, today: Partial<HealthToday> | null | undefined, options: TodayOptions = {}): TodayMetricView {
  const locale = options.locale ?? DEFAULT_LOCALE;
  const raw = finite(today?.[key]);
  const view = (value: string, target: string | null = null): TodayMetricView => ({
    key, label: TODAY_LABELS[key], value, target, measured: raw !== null, text: target ? `${value} / ${target}` : value,
  });
  const kcal = (number: number | null) => number === null ? NOT_MEASURED : `${formatNumber(number, { locale, maximumFractionDigits: 0 })} kcal`;
  if (key === "weight") return view(raw === null ? NOT_MEASURED : `${formatNumber(raw, { locale, maximumFractionDigits: 1 })} kg`);
  if (key === "kcal_target") return view(kcal(raw));
  if (key === "kcal_in") return view(kcal(raw), finite(today?.kcal_target) === null ? null : kcal(finite(today?.kcal_target)));
  if (key === "protein") {
    const value = raw === null ? NOT_MEASURED : `${formatNumber(raw, { locale, maximumFractionDigits: 1 })} g`;
    const floor = finite(options.proteinFloor);
    return view(value, floor === null ? null : `${formatNumber(floor, { locale, maximumFractionDigits: 0 })} g floor`);
  }
  if (key === "steps") return view(raw === null ? NOT_MEASURED : `${formatNumber(raw, { locale, maximumFractionDigits: 0 })} steps`);
  return view(raw === null ? NOT_MEASURED : formatNumber(raw, { locale, maximumFractionDigits: 1 }));
}
export function formatToday(today: Partial<HealthToday> | null | undefined, options: TodayOptions = {}): TodayMetricView[] {
  return TODAY_FROM_OVERVIEW.map(key => formatTodayMetric(key, today, options));
}

// --- Rate sign: target_rate_kg_wk positive = losing; weight deltas negative = losing ---------------
export const RATE_TOLERANCE_KG_WK = 0.05;
export type RateDirection = "losing" | "gaining" | "maintaining";
export type RateComparison = "on_target" | "above_target" | "below_target";
export type RateSignInput = { targetRateKgWk?: number | null; deltaKgWk?: number | null; tolerance?: number; locale?: string };
export type RateSignView = {
  direction: RateDirection | null; comparison: RateComparison | null;
  actualLossKgWk: number | null; targetLossKgWk: number | null;
  directionLabel: string; comparisonLabel: string; text: string;
};
/** Both conventions normalised to loss-positive kg/week: positive = losing, negative = gaining. */
export function normaliseWeightRate(value: number | null | undefined, convention: "target" | "delta"): number | null {
  const rate = finite(value);
  return rate === null ? null : convention === "delta" ? -rate : rate;
}
const toleranceOf = (value?: number): number => {
  const tolerance = finite(value);
  return tolerance === null ? RATE_TOLERANCE_KG_WK : Math.abs(tolerance);
};
const directionOf = (lossPositive: number | null, tolerance: number): RateDirection | null =>
  lossPositive === null ? null : Math.abs(lossPositive) <= tolerance ? "maintaining" : lossPositive > 0 ? "losing" : "gaining";
/** Direction from a weight-change delta (delta_7d / delta_28d: negative = losing). */
export function weightDirection(deltaKgWk: number | null | undefined, tolerance = RATE_TOLERANCE_KG_WK): RateDirection | null {
  return directionOf(normaliseWeightRate(deltaKgWk, "delta"), toleranceOf(tolerance));
}
const DIRECTION_LABELS: Record<RateDirection, string> = {
  losing: "Losing weight", gaining: "Gaining weight", maintaining: "Maintaining weight",
};
const COMPARISON_LABELS: Record<RateComparison, string> = {
  on_target: "On target", above_target: "Above target", below_target: "Below target",
};
export function rateSignWording(input: RateSignInput): RateSignView {
  const tolerance = toleranceOf(input.tolerance);
  const targetLoss = normaliseWeightRate(input.targetRateKgWk, "target"), actualLoss = normaliseWeightRate(input.deltaKgWk, "delta");
  const direction = directionOf(actualLoss, tolerance);
  let comparison: RateComparison | null = null;
  if (targetLoss !== null && actualLoss !== null) {
    const difference = actualLoss - targetLoss;
    comparison = Math.abs(difference) <= tolerance ? "on_target" : difference > 0 ? "above_target" : "below_target";
  }
  const directionLabel = direction ? DIRECTION_LABELS[direction] : "", comparisonLabel = comparison ? COMPARISON_LABELS[comparison] : "";
  const text = directionLabel && comparisonLabel ? `${directionLabel} · ${comparisonLabel.toLowerCase()}` : directionLabel || comparisonLabel || NOT_MEASURED;
  return { direction, comparison, actualLossKgWk: actualLoss, targetLossKgWk: targetLoss, directionLabel, comparisonLabel, text };
}
/** Plain words for a profile target_rate_kg_wk: "0.4 kg per week to lose". */
export function targetRateWording(targetRateKgWk: number | null | undefined, options: { locale?: string } = {}): string {
  const rate = normaliseWeightRate(targetRateKgWk, "target");
  if (rate === null) return "Not set";
  if (Math.abs(rate) <= RATE_TOLERANCE_KG_WK) return "Maintain weight";
  const amount = formatNumber(Math.abs(rate), { locale: options.locale ?? DEFAULT_LOCALE, maximumFractionDigits: 2 });
  return `${amount} kg per week to ${rate > 0 ? "lose" : "gain"}`;
}

// --- Track guard findings -------------------------------------------------------------------------
export const FINDING_TITLES: Record<string, string> = {
  logging_gap: "Logging gap", trend_off_target: "Trend off target", protein_under: "Protein under floor", fiber_under: "Fiber under target",
  training_spike: "Training load spike", training_gap: "Training gap", sleep_debt: "Sleep debt", bp_raised: "Raised blood pressure",
  experiment_due: "Experiment due", goal_at_risk: "Goal at risk",
};
export function findingTitle(finding: TrackGuardFinding | string | null | undefined): string {
  const id = typeof finding === "string" ? finding : finding?.id;
  if (!id) return "Finding";
  return (FINDING_TITLES[id] ?? humanise(id)) || "Finding";
}
export function severityLabel(severity: number | string | null | undefined): string {
  if (typeof severity === "number" && Number.isFinite(severity)) {
    return severity === 3 ? "High" : severity === 2 ? "Medium" : severity === 1 ? "Low" : `Severity ${formatNumber(severity)}`;
  }
  if (typeof severity !== "string") return "";
  const lower = severity.trim().toLowerCase();
  if (!lower) return "";
  if (lower === "high" || lower === "medium" || lower === "low") return humanise(lower);
  return Number.isFinite(Number(lower)) ? severityLabel(Number(lower)) : humanise(lower);
}
export type FindingSeverityView = { level: number | null; label: string; rank: number };
export function findingSeverity(finding: TrackGuardFinding | null | undefined): FindingSeverityView {
  const raw = (finding as { severity?: unknown } | null | undefined)?.severity;
  const numeric = typeof raw === "number" && Number.isFinite(raw) ? raw
    : typeof raw === "string" && raw.trim() && Number.isFinite(Number(raw)) ? Number(raw) : null;
  return { level: numeric, label: severityLabel(raw as number | string | null | undefined), rank: numeric ?? 0 };
}
export function findingText(finding: TrackGuardFinding | null | undefined): string {
  const label = findingSeverity(finding).label;
  return label ? `${findingTitle(finding)} (${label})` : findingTitle(finding);
}
export type EvidenceRow = { key: string; label: string; value: string };
export type EvidenceOptions = { locale?: string; timeZone?: string };
const safeJson = (value: unknown): string => {
  try { return JSON.stringify(value) ?? String(value); } catch { return "[unreadable]"; }
};
function unitForEvidenceKey(key: string): string {
  const k = key.toLowerCase();
  if (/rate.*wk|_kg_wk$/.test(k)) return "kg/week";
  if (k.includes("weight") || k.endsWith("_kg")) return "kg";
  if (k.endsWith("_mg") || k === "mg") return "mg";
  if (k.includes("kcal")) return "kcal";
  if (k.endsWith("_pct") || k.includes("percent")) return "%";
  if (k.includes("systolic") || k.includes("diastolic") || k === "bp") return "mmHg";
  if (k.includes("steps")) return "steps";
  return k.endsWith("_g") || k.includes("protein") || k.includes("fiber") ? "g" : "";
}
function evidenceDateKind(key: string): "date" | "datetime" | null {
  const k = key.toLowerCase();
  if (k.endsWith("_at") || k.includes("timestamp") || k.includes("datetime")) return "datetime";
  return k === "date" || k.endsWith("_on") || k === "from" || k === "to" || k === "since" ? "date" : null;
}
export function formatEvidenceValue(key: string, value: unknown, options: EvidenceOptions = {}): string {
  if (value === null || value === undefined || typeof value === "function" || typeof value === "symbol") return "—";
  if (typeof value === "boolean") return value ? "Yes" : "No";
  if (typeof value === "bigint") return value.toString();
  if (typeof value === "number") {
    if (!Number.isFinite(value)) return "—";
    const unit = unitForEvidenceKey(key);
    const number = formatNumber(value, { locale: options.locale ?? DEFAULT_LOCALE, maximumFractionDigits: unit === "steps" ? 0 : 2 });
    return unit ? `${number} ${unit}` : number;
  }
  if (typeof value === "string") {
    const kind = evidenceDateKind(key);
    if (kind === "date" && /^\d{4}-\d{2}-\d{2}/.test(value)) return formatDate(value.slice(0, 10), options);
    if (kind === "datetime" && /^\d{4}-\d{2}-\d{2}T/.test(value) && toDate(value)) return formatDateTime(value, options);
    return value;
  }
  return truncateText(safeJson(value), 240);
}
export function formatEvidence(evidence: unknown, options: EvidenceOptions = {}): EvidenceRow[] {
  if (evidence === null || evidence === undefined) return [];
  if (typeof evidence === "object" && !Array.isArray(evidence)) {
    return Object.entries(evidence as Record<string, unknown>).map(([key, value]) => ({
      key, label: humanise(key) || key, value: formatEvidenceValue(key, value, options),
    }));
  }
  return [{ key: "evidence", label: "Evidence", value: formatEvidenceValue("evidence", evidence, options) }];
}
export function findingEvidence(finding: TrackGuardFinding | null | undefined, options: EvidenceOptions = {}): EvidenceRow[] {
  return formatEvidence((finding as { evidence?: unknown } | null | undefined)?.evidence, options);
}
export function sortFindings(findings: readonly TrackGuardFinding[] | null | undefined): TrackGuardFinding[] {
  if (!Array.isArray(findings)) return [];
  return findings.map((finding, index) => ({ finding, index, rank: findingSeverity(finding).rank }))
    .sort((a, b) => b.rank - a.rank || a.index - b.index).map(entry => entry.finding);
}

// --- Routine next-due -----------------------------------------------------------------------------
export type NextDueInput = string | null | undefined | { next_due?: string | null; enabled?: boolean };
export type NextDueOptions = { now?: string | number | Date; locale?: string; timeZone?: string };
export type NextDueState = "unscheduled" | "due_now" | "overdue" | "today" | "tomorrow" | "upcoming";
export type NextDueView = { state: NextDueState; at: Date | null; label: string };
function nextDueDateLabel(due: Date, now: Date, locale: string, timeZone: string): string {
  const sameYear = dayKey(due, timeZone).slice(0, 4) === dayKey(now, timeZone).slice(0, 4);
  return new Intl.DateTimeFormat(locale, { weekday: "short", day: "numeric", month: "short", timeZone, ...(sameYear ? {} : { year: "numeric" }) })
    .format(due).replace(/\.$/, "");
}
export function nextDueView(input: NextDueInput, options: NextDueOptions = {}): NextDueView {
  const locale = options.locale ?? DEFAULT_LOCALE;
  const timeZone = options.timeZone ?? DEFAULT_TIME_ZONE;
  const unscheduled = (): NextDueView => ({ state: "unscheduled", at: null, label: "Not scheduled" });
  if (input && typeof input === "object") {
    if (input.enabled === false) return unscheduled();
    input = input.next_due;
  }
  if (typeof input !== "string" || !input.trim()) return unscheduled();
  const due = toDate(input), now = toDate(options.now ?? new Date());
  if (!due || !now) return unscheduled();
  const dueClock = clock(due, locale, timeZone);
  if (due.getTime() <= now.getTime()) {
    if (now.getTime() - due.getTime() < 60_000) return { state: "due_now", at: due, label: "Due now" };
    const sameDay = dayKey(due, timeZone) === dayKey(now, timeZone);
    const when = sameDay ? dueClock : `${nextDueDateLabel(due, now, locale, timeZone)} ${dueClock}`;
    return { state: "overdue", at: due, label: `Overdue since ${when}` };
  }
  const dayDiff = dayNumber(dayKey(due, timeZone)) - dayNumber(dayKey(now, timeZone));
  if (dayDiff <= 0) return { state: "today", at: due, label: `Today ${dueClock}` };
  if (dayDiff === 1) return { state: "tomorrow", at: due, label: `Tomorrow ${dueClock}` };
  if (dayDiff <= 6) {
    const weekday = new Intl.DateTimeFormat(locale, { weekday: "long", timeZone }).format(due);
    return { state: "upcoming", at: due, label: `${weekday} ${dueClock}` };
  }
  return { state: "upcoming", at: due, label: `${nextDueDateLabel(due, now, locale, timeZone)} ${dueClock}` };
}
export const formatNextDue = (input: NextDueInput, options: NextDueOptions = {}): string => nextDueView(input, options).label;
export function routineStatusLabel(status: string | null | undefined): string {
  switch (status) {
    case "ok": return "OK";
    case "skipped": return "Skipped";
    case "failed": return "Failed";
    case "running": return "Running";
    case null: case undefined: case "": return "";
    default: return status;
  }
}

// --- Goal progress --------------------------------------------------------------------------------
export type GoalDirection = "increase" | "decrease" | "maintain";
export type GoalProgressView = {
  status: GoalStatus | string; statusLabel: string; percent: number | null; percentText: string;
  currentValue: number | null; currentText: string; direction: GoalDirection | null;
};
export function clampPercent(value: number | null | undefined): number | null {
  const number = finite(value);
  return number === null ? null : Math.max(0, Math.min(100, number));
}
function roundTo(value: number, decimals: number): number {
  const factor = 10 ** Math.max(0, Math.min(4, Math.trunc(decimals)));
  return Math.round((value + Number.EPSILON) * factor) / factor;
}
export function progressPercent(value: number | null | undefined, options: { decimals?: number } = {}): string {
  const clamped = clampPercent(value);
  if (clamped === null) return "—";
  const decimals = Math.min(4, Math.max(0, Math.trunc(options.decimals ?? 0)));
  const rounded = roundTo(clamped, decimals);
  return `${decimals > 0 ? rounded.toFixed(decimals) : String(rounded)}%`;
}
export function goalDirection(goal: Pick<GoalEntry, "start_value" | "target_value"> | null | undefined): GoalDirection | null {
  const start = finite(goal?.start_value), target = finite(goal?.target_value);
  if (start === null || target === null) return null;
  return target > start ? "increase" : target < start ? "decrease" : "maintain";
}
export function goalStatusLabel(status: string | null | undefined): string {
  switch (status) {
    case "active": return "In progress";
    case "met": return "Met";
    case "dropped": return "Dropped";
    case null: case undefined: case "": return "";
    default: return humanise(status);
  }
}
const GOAL_UNITS: Record<GoalMetric, string> = {
  weight_kg: "kg", protein_g_avg: "g", fiber_g_avg: "g", steps_avg: "steps",
  sessions_per_week: "sessions/week", sleep_score_avg: "", bp_systolic_avg: "mmHg", custom: "",
};
export function formatGoalCurrent(goal: Pick<GoalEntry, "metric" | "current_value"> | null | undefined, options: { locale?: string } = {}): string {
  const value = finite(goal?.current_value);
  if (value === null) return NOT_MEASURED;
  const unit = goal ? GOAL_UNITS[goal.metric] ?? "" : "";
  const number = formatNumber(value, { locale: options.locale ?? DEFAULT_LOCALE, maximumFractionDigits: goal?.metric === "steps_avg" ? 0 : 2 });
  return unit ? `${number} ${unit}` : number;
}
export function goalProgress(goal: GoalEntry | null | undefined, options: { locale?: string } = {}): GoalProgressView {
  const status = (goal?.status ?? "active") as GoalStatus | string;
  const raw = status === "met" ? 100 : clampPercent(goal?.progress_pct);
  return {
    status, statusLabel: goalStatusLabel(status), percent: raw === null ? null : roundTo(raw, 1),
    percentText: status === "met" ? "100%" : progressPercent(goal?.progress_pct),
    currentValue: finite(goal?.current_value), currentText: formatGoalCurrent(goal, options), direction: goalDirection(goal),
  };
}
