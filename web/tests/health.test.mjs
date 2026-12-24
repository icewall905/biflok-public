// HB-31: health-types.ts and health-view.ts imported as code; every value is synthetic.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { describe, it } from "node:test";
import {
  CONFLICT_MESSAGE, FINDING_TITLES, NOT_MEASURED, clampPercent, conflictMessage, errorMessage,
  findingEvidence, findingSeverity, findingText, findingTitle, formatDate, formatDateTime, formatEvidence,
  formatEvidenceValue, formatGoalCurrent, formatNextDue, formatNumber, formatToday, formatTodayMetric,
  goalDirection, goalProgress, goalStatusLabel, isConflict, nextDueView, normaliseWeightRate, progressPercent,
  rateSignWording, routineStatusLabel, severityLabel, sortFindings, targetRateWording, truncateText, weightDirection,
} from "../src/lib/health-view.ts";
const root = fileURLToPath(new URL("..", import.meta.url));
const src = (path) => readFileSync(`${root}/${path}`, "utf8");
const eq = assert.equal, deep = assert.deepEqual, ok = assert.ok;
const EN = "en-GB", CPH = "Europe/Copenhagen";

describe("health types mirror the backend", () => {
  it("covers every console shape with the backend field names", () => {
    const types = src("src/lib/health-types.ts");
    for (const marker of [
      "export type HealthOverview", "connection: HealthConnectionMap", "today: HealthToday", "track_guard: TrackGuardFinding[]",
      "next_due: string | null", "progress_pct: number", "current_value: number | null", "next_cursor: string | null",
      "confirmed_at: string | null", "visibility: FactVisibility", "rotated_at: string | null", "preview_md?: string",
      'event: "delta"', 'event: "done"', 'event: "error"', "HealthConflict<T", "symptom: string; severity: number",
      "HealthProfileView", "type BpEntry", "type BodyCompEntry", "type WeightEntry", "type RoutineRun",
    ]) ok(types.includes(marker), `missing ${marker}`);
    assert.match(types, /weight: number \| null; kcal_in: number \| null/);
    assert.match(src("src/lib/health-view.ts"), /^import type /m);
    ok(!/from "react"/.test(src("src/lib/health-view.ts")));
  });
});

describe("rate sign wording (positive target = lose, negative delta = lose)", () => {
  it("normalises both conventions and names the delta direction", () => {
    eq(normaliseWeightRate(0.5, "target"), 0.5); eq(normaliseWeightRate(-0.5, "delta"), 0.5);
    eq(normaliseWeightRate(0.5, "delta"), -0.5); eq(normaliseWeightRate(null, "target"), null);
    eq(normaliseWeightRate(Number.NaN, "delta"), null);
    deep([-0.4, 0.3, 0, 0.04, -0.05, -0.06, -0.08].map(value => weightDirection(value)),
      ["losing", "gaining", "maintaining", "maintaining", "maintaining", "losing", "losing"]);
    eq(weightDirection(-0.08, 0.1), "maintaining"); eq(weightDirection(null), null); eq(weightDirection(Number.NaN), null);
  });
  it("explains a profile target rate in plain words, never inverted", () => {
    eq(targetRateWording(0.4, { locale: EN }), "0.4 kg per week to lose");
    eq(targetRateWording(-0.25, { locale: EN }), "0.25 kg per week to gain");
    deep([0.04, 0].map(value => targetRateWording(value, { locale: EN })), ["Maintain weight", "Maintain weight"]);
    deep([null, Number.NaN].map(value => targetRateWording(value)), ["Not set", "Not set"]);
    eq(targetRateWording(0.5, { locale: "da-DK" }), "0,5 kg per week to lose");
  });
  it("compares a delta against the target after normalising signs", () => {
    const on = rateSignWording({ targetRateKgWk: 0.5, deltaKgWk: -0.5 });
    deep([on.direction, on.comparison, on.actualLossKgWk, on.targetLossKgWk, on.directionLabel, on.comparisonLabel, on.text],
      ["losing", "on_target", 0.5, 0.5, "Losing weight", "On target", "Losing weight · on target"]);
    const faster = rateSignWording({ targetRateKgWk: 0.5, deltaKgWk: -0.75 });
    deep([faster.direction, faster.comparison, faster.text], ["losing", "above_target", "Losing weight · above target"]);
    const slower = rateSignWording({ targetRateKgWk: 0.5, deltaKgWk: -0.25 });
    deep([slower.direction, slower.comparison], ["losing", "below_target"]);
    const gaining = rateSignWording({ targetRateKgWk: 0.5, deltaKgWk: 0.3 });
    deep([gaining.direction, gaining.comparison, gaining.actualLossKgWk], ["gaining", "below_target", -0.3]);
    const gainGoal = rateSignWording({ targetRateKgWk: -0.25, deltaKgWk: 0.25 });
    deep([gainGoal.direction, gainGoal.comparison, gainGoal.targetLossKgWk], ["gaining", "on_target", -0.25]);
    const flat = rateSignWording({ targetRateKgWk: 0.5, deltaKgWk: 0 });
    deep([flat.direction, flat.comparison, flat.text], ["maintaining", "below_target", "Maintaining weight · below target"]);
    const zero = rateSignWording({ targetRateKgWk: 0, deltaKgWk: 0 });
    deep([zero.direction, zero.comparison, zero.text], ["maintaining", "on_target", "Maintaining weight · on target"]);
    eq(rateSignWording({ targetRateKgWk: 0.5, deltaKgWk: -0.57, tolerance: -0.1 }).comparison, "on_target");
    const empty = rateSignWording({});
    deep([empty.direction, empty.comparison, empty.directionLabel, empty.comparisonLabel, empty.text],
      [null, null, "", "", NOT_MEASURED]);
    eq(rateSignWording({ targetRateKgWk: 0.4, deltaKgWk: Number.NaN }).direction, null);
  });
});

describe("not measured formatting", () => {
  const opts = { locale: EN, proteinFloor: 100 };
  const today = { weight: 67.5, kcal_in: 255, kcal_target: 1900, protein: 9, steps: 0, sleep_score: 80 };
  it("formats measured values, genuine zero, and null/undefined/NaN as not measured", () => {
    deep(formatTodayMetric("weight", today, opts), { key: "weight", label: "Weight", value: "67.5 kg", target: null, measured: true, text: "67.5 kg" });
    eq(formatTodayMetric("weight", { weight: null }, opts).text, NOT_MEASURED);
    eq(formatTodayMetric("weight", { weight: 0 }, opts).text, "0 kg");
    eq(formatTodayMetric("weight", { weight: Number.NaN }, opts).measured, false);
    eq(formatTodayMetric("steps", today, opts).text, "0 steps"); eq(formatTodayMetric("steps", { steps: null }, opts).text, NOT_MEASURED);
    deep([today, { sleep_score: 0 }, {}].map(value => formatTodayMetric("sleep_score", value, opts).text), ["80", "0", NOT_MEASURED]);
    deep([today, { kcal_target: null }, { kcal_target: 0 }].map(value => formatTodayMetric("kcal_target", value, opts).text),
      ["1,900 kcal", NOT_MEASURED, "0 kcal"]);
  });
  it("pairs intake with target and protein with floor, including partial data", () => {
    const full = formatTodayMetric("kcal_in", { kcal_in: 255, kcal_target: 1900 }, opts);
    deep([full.value, full.target, full.text, full.measured], ["255 kcal", "1,900 kcal", "255 kcal / 1,900 kcal", true]);
    const noTarget = formatTodayMetric("kcal_in", { kcal_in: 255, kcal_target: null }, opts);
    deep([noTarget.value, noTarget.target, noTarget.text], ["255 kcal", null, "255 kcal"]);
    const noIntake = formatTodayMetric("kcal_in", { kcal_in: null, kcal_target: 1900 }, opts);
    deep([noIntake.value, noIntake.target, noIntake.text, noIntake.measured], [NOT_MEASURED, "1,900 kcal", "Not measured / 1,900 kcal", false]);
    eq(formatTodayMetric("kcal_in", {}, opts).text, NOT_MEASURED);
    const protein = formatTodayMetric("protein", { protein: 9 }, opts);
    deep([protein.value, protein.target, protein.text], ["9 g", "100 g floor", "9 g / 100 g floor"]);
    const noFloor = formatTodayMetric("protein", { protein: 9 }, { locale: EN });
    deep([noFloor.value, noFloor.target, noFloor.text], ["9 g", null, "9 g"]);
    const noProtein = formatTodayMetric("protein", { protein: null }, opts);
    deep([noProtein.value, noProtein.text], [NOT_MEASURED, "Not measured / 100 g floor"]);
    eq(formatTodayMetric("protein", { protein: 0 }, { locale: EN }).text, "0 g");
  });
  it("lists the five overview rows and handles an empty payload", () => {
    const rows = formatToday({ weight: 67.5, kcal_in: 255, kcal_target: 1900, protein: 9, steps: 3000, sleep_score: 80 }, opts);
    deep(rows.map(row => row.key), ["weight", "kcal_in", "protein", "steps", "sleep_score"]);
    deep(rows.map(row => row.text), ["67.5 kg", "255 kcal / 1,900 kcal", "9 g / 100 g floor", "3,000 steps", "80"]);
    ok(formatToday({}, { locale: EN }).every(row => row.text === NOT_MEASURED && !row.measured && row.target === null));
    ok(formatToday(null, { locale: EN }).every(row => !row.measured));
  });
});

describe("track guard findings", () => {
  it("titles every rule and falls back safely for unknown or missing ids", () => {
    eq(Object.keys(FINDING_TITLES).length, 10);
    deep(Object.values(FINDING_TITLES), ["Logging gap", "Trend off target", "Protein under floor", "Fiber under target",
      "Training load spike", "Training gap", "Sleep debt", "Raised blood pressure", "Experiment due", "Goal at risk"]);
    eq(findingTitle("logging_gap"), "Logging gap"); eq(findingTitle("bp_raised"), "Raised blood pressure");
    eq(findingTitle({ id: "my_custom_rule", severity: 1, evidence: {} }), "My custom rule");
    deep(["weird-thing", null, ""].map(findingTitle), ["Weird thing", "Finding", "Finding"]);
  });
  it("labels severities, ranks them and renders finding text", () => {
    deep([3, 2, 1, 4, 0].map(severityLabel), ["High", "Medium", "Low", "Severity 4", "Severity 0"]);
    deep(["HIGH", "2", "odd", null, ""].map(severityLabel), ["High", "Medium", "Odd", "", ""]);
    deep(findingSeverity({ id: "x", severity: 3, evidence: {} }), { level: 3, label: "High", rank: 3 });
    deep(findingSeverity({ id: "x", severity: "2", evidence: {} }), { level: 2, label: "Medium", rank: 2 });
    deep(findingSeverity(null), { level: null, label: "", rank: 0 });
    eq(findingText({ id: "bp_raised", severity: 3, evidence: {} }), "Raised blood pressure (High)");
    eq(findingText({ id: "odd_thing", severity: 1, evidence: {} }), "Odd thing (Low)");
    eq(findingText(null), "Finding");
  });
  it("formats evidence primitives with dates and units, and survives unknown shapes", () => {
    const en = { locale: EN };
    deep([null, undefined, Number.NaN, Infinity, () => 1, Symbol("s")].map(value => formatEvidenceValue("x", value, en)),
      ["—", "—", "—", "—", "—", "—"]);
    deep([formatEvidenceValue("x", true, en), formatEvidenceValue("x", false, en), formatEvidenceValue("x", 10n, en)], ["Yes", "No", "10"]);
    eq(formatEvidenceValue("weight_kg", 67.5, en), "67.5 kg");
    eq(formatEvidenceValue("weight_kg", 67.5, { locale: "da-DK" }), "67,5 kg");
    deep([
      formatEvidenceValue("protein_g", 9, en), formatEvidenceValue("kcal_in", 255, en),
      formatEvidenceValue("target_rate_kg_wk", 0.4, en), formatEvidenceValue("bp_systolic", 120, en),
      formatEvidenceValue("steps", 8000, en), formatEvidenceValue("sleep_score", 80, en),
    ], ["9 g", "255 kcal", "0.4 kg/week", "120 mmHg", "8,000 steps", "80"]);
    eq(formatEvidenceValue("observed_on", "2026-02-02", en), "2 Feb 2026");
    eq(formatEvidenceValue("updated_at", "2026-02-02T07:00:00Z", { locale: EN, timeZone: "UTC" }), "2 Feb 2026, 07:00");
    eq(formatEvidenceValue("note", "plain text", en), "plain text");
    eq(formatEvidenceValue("bag", { a: 1 }, en), '{"a":1}'); eq(formatEvidenceValue("bag", [1, 2], en), "[1,2]");
    const circular = {}; circular.self = circular;
    eq(formatEvidenceValue("bag", circular, en), "[unreadable]");
    const long = formatEvidenceValue("bag", { text: "x".repeat(400) }, en);
    ok(long.length <= 240 && long.endsWith("…"));
  });
  it("turns evidence bags into rows and sorts findings by severity, stably", () => {
    deep(formatEvidence({ weight_kg: 67.5, observed_on: "2026-02-02", note: "ok" }, { locale: EN }), [
      { key: "weight_kg", label: "Weight kg", value: "67.5 kg" },
      { key: "observed_on", label: "Observed on", value: "2 Feb 2026" }, { key: "note", label: "Note", value: "ok" },
    ]);
    deep([formatEvidence(null), formatEvidence(undefined)], [[], []]);
    deep(formatEvidence("raw"), [{ key: "evidence", label: "Evidence", value: "raw" }]);
    deep(formatEvidence([1]), [{ key: "evidence", label: "Evidence", value: "[1]" }]);
    deep(findingEvidence({ id: "logging_gap", severity: 2, evidence: { days: 2 } }, { locale: EN }), [{ key: "days", label: "Days", value: "2" }]);
    deep([findingEvidence({ id: "x", severity: 1, evidence: null }), findingEvidence(null)], [[], []]);
    const input = [
      { id: "a", severity: 1, evidence: {} }, { id: "b", severity: 3, evidence: {} }, { id: "c", severity: 2, evidence: {} },
      { id: "d", severity: 3, evidence: {} }, { id: "e", severity: 0, evidence: {} },
    ];
    deep(sortFindings(input).map(item => item.id), ["b", "d", "c", "a", "e"]);
    deep(input.map(item => item.id), ["a", "b", "c", "d", "e"]);
    deep([sortFindings(null), sortFindings(undefined)], [[], []]);
  });
});

describe("routine next-due", () => {
  it("handles null, disabled and invalid values", () => {
    for (const value of [null, undefined, "", "not-a-date"]) {
      const view = nextDueView(value, { now: "2026-12-21T10:00:00Z", locale: EN, timeZone: CPH });
      deep([view.state, view.at, view.label], ["unscheduled", null, "Not scheduled"]);
    }
    eq(formatNextDue({ enabled: false, next_due: "2026-12-22T09:00:00Z" }), "Not scheduled");
    eq(nextDueView({ enabled: true, next_due: null }).state, "unscheduled");
  });
  it("says due now and overdue, with time or date", () => {
    const base = { locale: EN, timeZone: "UTC" };
    eq(nextDueView("2026-12-21T12:00:00Z", { ...base, now: "2026-12-21T12:00:00Z" }).state, "due_now");
    eq(nextDueView("2026-12-21T12:00:00Z", { ...base, now: "2026-12-21T12:00:30Z" }).label, "Due now");
    const overdue = nextDueView("2026-12-21T12:00:00Z", { ...base, now: "2026-12-21T12:01:00Z" });
    deep([overdue.state, overdue.label], ["overdue", "Overdue since 12:00"]);
    const old = nextDueView("2026-12-20T12:00:00Z", { ...base, now: "2026-12-21T12:00:00Z" });
    eq(old.state, "overdue"); assert.match(old.label, /^Overdue since .*20 Dec 12:00$/); ok(old.at instanceof Date);
  });
  it("formats today/tomorrow from UTC or local-offset ISO, across midnight", () => {
    const opts = { now: "2026-12-21T11:00:00Z", locale: EN, timeZone: CPH };
    eq(formatNextDue("2026-12-21T12:00:00Z", opts), "Today 13:00");
    eq(formatNextDue("2026-12-21T13:00:00+01:00", opts), "Today 13:00");
    eq(nextDueView("2026-12-21T12:00:00Z", opts).state, "today");
    eq(formatNextDue("2026-12-22T08:00:00Z", { now: "2026-12-21T22:00:00Z", locale: EN, timeZone: CPH }), "Tomorrow 09:00");
    eq(formatNextDue("2026-12-21T23:30:00Z", { now: "2026-12-21T22:30:00Z", locale: EN, timeZone: CPH }), "Tomorrow 00:30");
    const utc = { now: "2026-12-21T22:00:00Z", locale: EN, timeZone: "UTC" };
    eq(formatNextDue("2026-12-21T23:30:00Z", utc), "Today 23:30");
    eq(formatNextDue("2026-12-21T23:30:00Z", { ...utc, timeZone: CPH }), "Tomorrow 00:30");
    eq(nextDueView("2026-12-22T08:00:00Z", opts).state, "tomorrow");
  });
  it("names weekdays for the coming week and dates for later, in EN and DA", () => {
    const now = "2026-12-21T10:00:00Z";
    eq(formatNextDue("2026-12-27T17:00:00Z", { now, locale: EN, timeZone: CPH }), "Sunday 18:00");
    eq(formatNextDue("2026-12-27T17:00:00Z", { now, locale: "da-DK", timeZone: CPH }), "søndag 18:00");
    const later = nextDueView("2027-01-04T08:00:00Z", { now, locale: EN, timeZone: CPH });
    deep([later.state, later.label], ["upcoming", "Mon, 4 Jan 2027 09:00"]);
    eq(formatNextDue("2027-02-04T08:00:00Z", { now: "2027-01-01T10:00:00Z", locale: EN, timeZone: CPH }), "Thu 4 Feb 09:00");
    deep(["ok", "skipped", "failed", "running", null, undefined, "", "odd"].map(routineStatusLabel),
      ["OK", "Skipped", "Failed", "Running", "", "", "", "odd"]);
  });
});

describe("goal progress", () => {
  it("clamps, rounds and formats progress percentages", () => {
    deep([-5, 150, 50.5, null, Number.NaN, Infinity].map(clampPercent), [0, 100, 50.5, null, null, null]);
    deep([0, 50, 8.34, 99.6, -10, 150, null, Number.NaN].map(value => progressPercent(value)),
      ["0%", "50%", "8%", "100%", "0%", "100%", "—", "—"]);
    eq(progressPercent(8.34, { decimals: 1 }), "8.3%"); eq(progressPercent(8.34, { decimals: 2 }), "8.34%");
  });
  it("determines goal direction and labels states and current values", () => {
    deep([
      goalDirection({ start_value: 68, target_value: 62 }), goalDirection({ start_value: 60, target_value: 70 }),
      goalDirection({ start_value: 68, target_value: 68 }), goalDirection({ start_value: 0, target_value: -10 }),
      goalDirection({ start_value: 0, target_value: 0 }), goalDirection({ start_value: null, target_value: 62 }),
      goalDirection({ start_value: 68, target_value: null }), goalDirection(null),
    ], ["decrease", "increase", "maintain", "decrease", "maintain", null, null, null]);
    deep(["active", "met", "dropped", null, "odd_status"].map(goalStatusLabel), ["In progress", "Met", "Dropped", "", "Odd status"]);
    const current = (metric, current_value, locale = EN) => formatGoalCurrent({ metric, current_value }, { locale });
    deep(["weight_kg", "protein_g_avg", "fiber_g_avg", "steps_avg", "sessions_per_week", "sleep_score_avg", "bp_systolic_avg", "custom"]
      .map((metric, index) => current(metric, [67.5, 9, 30, 8000, 1, 80, 120, 42][index])),
      ["67.5 kg", "9 g", "30 g", "8,000 steps", "1 sessions/week", "80", "120 mmHg", "42"]);
    eq(current("weight_kg", 67.5, "da-DK"), "67,5 kg");
    deep([formatGoalCurrent({ metric: "weight_kg", current_value: null }), formatGoalCurrent(null)], [NOT_MEASURED, NOT_MEASURED]);
  });
  it("builds the goal progress view for active, met, dropped and bad values", () => {
    const goal = { id: 1, person_key: "p", metric: "protein_g_avg", title: "Protein", start_value: 5, target_value: 13,
      start_on: "2026-01-01", target_on: "2026-02-01", status: "active", version: 1, created_at: null, updated_at: null,
      current_value: 9, progress_pct: 50 };
    deep(goalProgress(goal, { locale: EN }), { status: "active", statusLabel: "In progress", percent: 50, percentText: "50%",
      currentValue: 9, currentText: "9 g", direction: "increase" });
    deep(goalProgress({ ...goal, status: "met", progress_pct: 8, current_value: null }, { locale: EN }), {
      status: "met", statusLabel: "Met", percent: 100, percentText: "100%", currentValue: null, currentText: NOT_MEASURED, direction: "increase" });
    const dropped = goalProgress({ ...goal, status: "dropped", progress_pct: 8.3, current_value: 7.55 }, { locale: EN });
    deep([dropped.status, dropped.statusLabel, dropped.percent, dropped.percentText, dropped.currentText], ["dropped", "Dropped", 8.3, "8%", "7.55 g"]);
    eq(goalProgress({ ...goal, progress_pct: -5 }).percent, 0); eq(goalProgress({ ...goal, progress_pct: 150 }).percentText, "100%");
    const missing = goalProgress({ ...goal, progress_pct: null }, { locale: EN });
    deep([missing.percent, missing.percentText, missing.currentValue, missing.direction], [null, "—", 9, "increase"]);
    const none = goalProgress(null);
    deep([none.status, none.statusLabel, none.percent, none.percentText, none.currentValue, none.direction], ["active", "In progress", null, "—", null, null]);
    eq(goalProgress({ ...goal, status: "met", progress_pct: null }).percentText, "100%");
  });
});

describe("shared formatting, errors and truncation", () => {
  it("formats numbers and dates in the requested locale/timezone", () => {
    eq(formatNumber(1234.5, { locale: EN, maximumFractionDigits: 1 }), "1,234.5");
    eq(formatNumber(1234.5, { locale: "da-DK", maximumFractionDigits: 1 }), "1.234,5");
    deep([formatNumber(null), formatNumber(Number.NaN)], [NOT_MEASURED, NOT_MEASURED]);
    eq(formatDate("2026-02-02", { locale: EN }), "2 Feb 2026"); eq(formatDate("2026-02-02", { locale: "da-DK" }), "2. feb. 2026");
    eq(formatDate("2026-02-02T23:30:00Z", { locale: EN, timeZone: CPH }), "3 Feb 2026");
    deep([formatDate(null), formatDate("bad")], [NOT_MEASURED, NOT_MEASURED]);
    eq(formatDateTime("2026-02-02T07:00:00Z", { locale: EN, timeZone: "UTC" }), "2 Feb 2026, 07:00");
    eq(formatDateTime(null), NOT_MEASURED);
  });
  it("truncates and collapses whitespace safely", () => {
    deep([truncateText(null), truncateText(undefined), truncateText("  hello \n  world "), truncateText("hello", 5),
      truncateText("hello world", 5), truncateText("hello", 1), truncateText("hello", 0), truncateText("abcdef", 6)],
      ["", "", "hello world", "hello", "hell…", "…", "", "abcdef"]);
  });
  it("extracts error and conflict messages from API and plain errors", () => {
    deep([errorMessage(new Error("Boom")), errorMessage("Plain failure"), errorMessage({ message: "Wrapped" }),
      errorMessage({ detail: "Server detail" }), errorMessage({ detail: [{ msg: "Field is required" }] }),
      errorMessage({ detail: { message: "Nested" } }), errorMessage(null), errorMessage({}, "Fallback")],
      ["Boom", "Plain failure", "Wrapped", "Server detail", "Field is required", "Nested", "Something went wrong.", "Fallback"]);
    deep([isConflict({ status: 409 }), isConflict({ status: 422 }), isConflict(null)], [true, false, false]);
    eq(conflictMessage({ status: 409, detail: "Version conflict" }), `${CONFLICT_MESSAGE} Version conflict`);
    eq(conflictMessage({ status: 409 }), CONFLICT_MESSAGE);
    eq(conflictMessage("Version conflict"), `${CONFLICT_MESSAGE} Version conflict`);
  });
});
