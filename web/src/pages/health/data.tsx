// Health › My data (08 §8.3): Facts (grouped by kind, Hale proposals, partner read-only),
// Goals (server progress), Documents (upload/delete, household/read-only scope) and Entries.
import { useCallback, useEffect, useRef, useState } from "react";

import { APIError, type PageProps, type Request } from "../../lib/api";
import {
  conflictMessage, errorMessage, formatDate, formatGoalCurrent, formatNumber, goalProgress, isConflict,
} from "../../lib/health-view";
import type {
  ApiValidationIssue, BpEntryResult, BodyCompEntryResult, DeleteResult, DocumentVisibility,
  EntryKind, EntryResult, FactCreate, FactKind, FactUpdate, FactVisibility, GoalCreate, GoalEntry,
  GoalMetric, GoalStatus, GoalUpdate, HealthDocument, HealthFact, Severity, SymptomEntryResult,
  WeightEntryResult,
} from "../../lib/health-types";
import { locale } from "../../lib/locale";
import { Link, pathFor } from "../../lib/router";
import {
  Badge, Button, Card, ConfirmButton, DataTable, EmptyState, Field, NumberField, SelectField,
  StatusMessage, TextField,
} from "../../ui";
import { healthPath } from "./overview";

const humanise = (text: string): string => {
  const value = text.replace(/[_-]+/g, " ").trim();
  return value ? value.charAt(0).toUpperCase() + value.slice(1) : "";
};
const traceSuffix = (error: unknown): string => error instanceof APIError && error.traceId ? ` (trace ${error.traceId})` : "";
export function dataProblemText(error: unknown): string {
  const message = errorMessage(error);
  return `${isConflict(error) && /changed since|version/i.test(message) ? conflictMessage(error) : message}${traceSuffix(error)}`;
}

export const FACT_KINDS: readonly FactKind[] = ["goal", "condition", "allergy", "intolerance", "medication",
  "supplement", "injury", "lab_result", "clinician_advice", "preference", "note"];
export const FACT_KIND_OPTIONS = FACT_KINDS.map(value => ({ value, label: humanise(value) }));
export const SEVERITY_OPTIONS = [{ value: "", label: "None" }, ...(["low", "medium", "high"] as const).map(value => ({ value, label: humanise(value) }))];
export const FACT_VISIBILITY_OPTIONS = [{ value: "private", label: "Private (only you)" }, { value: "partner", label: "Partner-visible" }];
export const GOAL_METRICS: readonly GoalMetric[] = ["weight_kg", "protein_g_avg", "fiber_g_avg", "steps_avg",
  "sessions_per_week", "sleep_score_avg", "bp_systolic_avg", "custom"];
export const METRIC_LABELS: Record<GoalMetric, string> = {
  weight_kg: "Weight (kg)", protein_g_avg: "Protein avg (g)", fiber_g_avg: "Fiber avg (g)", steps_avg: "Steps avg",
  sessions_per_week: "Sessions per week", sleep_score_avg: "Sleep score avg", bp_systolic_avg: "BP systolic avg", custom: "Custom",
};
export const GOAL_METRIC_OPTIONS = GOAL_METRICS.map(value => ({ value, label: METRIC_LABELS[value] }));
export const GOAL_STATUS_OPTIONS = [{ value: "active", label: "In progress" }, { value: "met", label: "Met" }, { value: "dropped", label: "Dropped" }];
export const DOCUMENT_VISIBILITY_OPTIONS = [{ value: "private", label: "Private" }, { value: "partner", label: "Partner-visible" }, { value: "household", label: "Household" }];
export const ENTRY_KINDS: readonly EntryKind[] = ["weight", "bp", "body-comp", "symptom"];
export const ENTRY_KIND_OPTIONS = [{ value: "weight", label: "Weight" }, { value: "bp", label: "Blood pressure" },
  { value: "body-comp", label: "Body composition" }, { value: "symptom", label: "Symptom" }];

// --- Facts -------------------------------------------------------------------------------------
export type FactForm = { kind: FactKind; title: string; detail: string; value_num: number | null; unit: string;
  observed_on: string; valid_until: string; severity: Severity | ""; visibility: FactVisibility };
export type FactFormErrors = Partial<Record<keyof FactForm | "general", string>>;
export type FactEditing = { mode: "create"; baseline: FactForm } | { mode: "edit"; id: number; version: number; baseline: FactForm };
export type FactSaveResult =
  | { ok: true; fact: HealthFact; status: string }
  | { ok: false; error: unknown; message: string; errors: FactFormErrors; conflict?: boolean;
      latest?: HealthFact; draft?: FactForm; baseline?: FactForm; version?: number };
const FACT_FIELDS = ["kind", "title", "detail", "value_num", "unit", "observed_on", "valid_until", "severity", "visibility"] as const;
const ISO_DATE = /^\d{4}-\d{2}-\d{2}$/;
export function isIsoDate(value: string): boolean {
  if (!ISO_DATE.test(value)) return false;
  const date = new Date(`${value}T00:00:00Z`);
  return !Number.isNaN(date.getTime()) && date.toISOString().slice(0, 10) === value;
}
export const emptyFactForm = (): FactForm => ({ kind: "note", title: "", detail: "", value_num: null, unit: "",
  observed_on: "", valid_until: "", severity: "", visibility: "private" });
export const factFormFrom = (fact: HealthFact): FactForm => ({
  kind: fact.kind, title: fact.title, detail: fact.detail ?? "", value_num: typeof fact.value_num === "number" ? fact.value_num : null,
  unit: fact.unit ?? "", observed_on: (fact.observed_on ?? "").slice(0, 10), valid_until: (fact.valid_until ?? "").slice(0, 10),
  severity: fact.severity ?? "", visibility: fact.visibility,
});
export function validateFactForm(form: FactForm): { errors: FactFormErrors; body?: FactCreate } {
  const errors: FactFormErrors = {}, title = form.title.trim();
  if (!title) errors.title = "Title is required.";
  else if (title.length > 120) errors.title = "Title must be 120 characters or fewer.";
  if (form.detail.length > 2000) errors.detail = "Detail must be 2,000 characters or fewer.";
  if (form.unit.trim().length > 20) errors.unit = "Unit must be 20 characters or fewer.";
  if (form.value_num !== null && !Number.isFinite(form.value_num)) errors.value_num = "Value must be a finite number.";
  if (form.observed_on && !isIsoDate(form.observed_on)) errors.observed_on = "Use a valid date (YYYY-MM-DD).";
  if (form.valid_until && !isIsoDate(form.valid_until)) errors.valid_until = "Use a valid date (YYYY-MM-DD).";
  if (!errors.observed_on && !errors.valid_until && form.observed_on && form.valid_until && form.valid_until < form.observed_on) {
    errors.valid_until = "valid_until must be on or after observed_on.";
  }
  if (!FACT_KINDS.includes(form.kind)) errors.kind = "Choose a fact kind.";
  if (form.severity !== "" && !["low", "medium", "high"].includes(form.severity)) errors.severity = "Choose low, medium or high severity.";
  if (form.visibility !== "private" && form.visibility !== "partner") errors.visibility = "Choose private or partner visibility.";
  if (Object.keys(errors).length) return { errors };
  return { errors, body: { kind: form.kind, title, detail: form.detail, value_num: form.value_num,
    unit: form.unit.trim() || null, observed_on: form.observed_on || null, valid_until: form.valid_until || null,
    severity: form.severity === "" ? null : form.severity, visibility: form.visibility } };
}
export function mapFactProblem(error: unknown): FactFormErrors {
  const errors: FactFormErrors = {}, message = errorMessage(error);
  const detail = error instanceof APIError && Array.isArray(error.detail) ? error.detail as ApiValidationIssue[] : [];
  for (const issue of detail) {
    const loc = Array.isArray(issue.loc) ? issue.loc.map(String) : [];
    const field = loc.find(part => (FACT_FIELDS as readonly string[]).includes(part));
    if (field && !errors[field as keyof FactForm]) errors[field as keyof FactForm] = issue.msg ?? message;
  }
  if (!Object.keys(errors).length) {
    const lower = message.toLowerCase();
    if (/secret-looking/.test(lower)) errors.general = message;
    else if (/finite|value_num/.test(lower)) errors.value_num = message;
    else if (/valid_until/.test(lower)) errors.valid_until = message;
    else if (/observed_on/.test(lower)) errors.observed_on = message;
    else if (/unit/.test(lower)) errors.unit = message;
    else if (/detail/.test(lower)) errors.detail = message;
    else if (/title/.test(lower)) errors.title = message;
    else if (/visibility/.test(lower)) errors.visibility = message;
    else if (/severity/.test(lower)) errors.severity = message;
    else if (/kind/.test(lower)) errors.kind = message;
  }
  return errors;
}
export function mergeFactConflict(baseline: FactForm, draft: FactForm, latest: HealthFact): {
  draft: FactForm; baseline: FactForm; version: number;
} {
  const next = factFormFrom(latest), merged: FactForm = { ...next };
  for (const key of FACT_FIELDS) if (draft[key] !== baseline[key]) (merged as unknown as Record<string, unknown>)[key] = draft[key];
  return { draft: merged, baseline: next, version: latest.version };
}
export async function saveFactDraft({ request, person, editing, form }: {
  request: Request; person?: string | null; editing: FactEditing; form: FactForm;
}): Promise<FactSaveResult> {
  const checked = validateFactForm(form);
  if (!checked.body) return { ok: false, error: null, message: "Check the highlighted fields.", errors: checked.errors };
  try {
    if (editing.mode === "create") {
      const fact = await request<HealthFact>(healthPath(person, "/health/facts"), checked.body, "POST");
      return { ok: true, fact, status: "Fact saved." };
    }
    const { kind: _kind, ...fields } = checked.body;
    const update: FactUpdate = { version: editing.version, ...fields };
    const fact = await request<HealthFact>(healthPath(person, `/health/facts/${editing.id}`), update, "PUT");
    return { ok: true, fact, status: "Fact saved." };
  } catch (error) {
    const message = dataProblemText(error), errors = mapFactProblem(error);
    if (!isConflict(error) || editing.mode !== "edit") return { ok: false, error, message, errors, conflict: false };
    try {
      const facts = await request<HealthFact[]>(healthPath(person, "/health/facts"));
      const latest = facts.find(item => item.id === editing.id);
      if (!latest) return { ok: false, error, message, errors, conflict: true };
      return { ok: false, error, message, errors, conflict: true, latest, ...mergeFactConflict(editing.baseline, form, latest) };
    } catch { return { ok: false, error, message, errors, conflict: true }; }
  }
}
export const confirmFact = (request: Request, person: string | null | undefined, id: number): Promise<HealthFact> =>
  request<HealthFact>(healthPath(person, `/health/facts/${id}/confirm`), undefined, "POST");
export const deleteFact = (request: Request, person: string | null | undefined, id: number): Promise<DeleteResult<number>> =>
  request<DeleteResult<number>>(healthPath(person, `/health/facts/${id}`), undefined, "DELETE");

// --- Goals -------------------------------------------------------------------------------------
export type GoalForm = { metric: GoalMetric; title: string; start_value: number | null; target_value: number | null;
  start_on: string; target_on: string; status: GoalStatus };
export type GoalFormErrors = Partial<Record<keyof GoalForm | "general", string>>;
export type GoalEditing = { mode: "create"; baseline: GoalForm } | { mode: "edit"; id: number; version: number; baseline: GoalForm };
export type GoalSaveResult =
  | { ok: true; goal: GoalEntry; status: string }
  | { ok: false; error: unknown; message: string; errors: GoalFormErrors; conflict?: boolean;
      latest?: GoalEntry; draft?: GoalForm; baseline?: GoalForm; version?: number };
const GOAL_FIELDS = ["metric", "title", "start_value", "target_value", "start_on", "target_on", "status"] as const;
export const emptyGoalForm = (): GoalForm => ({ metric: "weight_kg", title: "", start_value: null, target_value: null,
  start_on: "", target_on: "", status: "active" });
export const goalFormFrom = (goal: GoalEntry): GoalForm => ({ metric: goal.metric, title: goal.title,
  start_value: goal.start_value, target_value: goal.target_value, start_on: goal.start_on, target_on: goal.target_on, status: goal.status });
export function validateGoalForm(form: GoalForm): { errors: GoalFormErrors; create?: GoalCreate; update?: Omit<GoalUpdate, "version"> } {
  const errors: GoalFormErrors = {}, title = form.title.trim();
  if (!title) errors.title = "Title is required.";
  else if (title.length > 120) errors.title = "Title must be 120 characters or fewer.";
  if (!GOAL_METRICS.includes(form.metric)) errors.metric = "Choose a metric.";
  if (form.start_value !== null && !Number.isFinite(form.start_value)) errors.start_value = "Start value must be a finite number.";
  if (form.target_value !== null && !Number.isFinite(form.target_value)) errors.target_value = "Target value must be a finite number.";
  if (!form.start_on) errors.start_on = "Start date is required.";
  else if (!isIsoDate(form.start_on)) errors.start_on = "Use a valid date (YYYY-MM-DD).";
  if (!form.target_on) errors.target_on = "Target date is required.";
  else if (!isIsoDate(form.target_on)) errors.target_on = "Use a valid date (YYYY-MM-DD).";
  if (!errors.start_on && !errors.target_on && form.target_on < form.start_on) errors.target_on = "target_on must be on or after start_on.";
  if (!["active", "met", "dropped"].includes(form.status)) errors.status = "Choose active, met or dropped.";
  if (Object.keys(errors).length) return { errors };
  const base = { title, start_value: form.start_value, target_value: form.target_value, start_on: form.start_on, target_on: form.target_on };
  return { errors, create: { metric: form.metric, ...base }, update: { ...base, status: form.status } };
}
export function mapGoalProblem(error: unknown): GoalFormErrors {
  const errors: GoalFormErrors = {}, message = errorMessage(error);
  const detail = error instanceof APIError && Array.isArray(error.detail) ? error.detail as ApiValidationIssue[] : [];
  for (const issue of detail) {
    const loc = Array.isArray(issue.loc) ? issue.loc.map(String) : [];
    const field = loc.find(part => (GOAL_FIELDS as readonly string[]).includes(part));
    if (field && !errors[field as keyof GoalForm]) errors[field as keyof GoalForm] = issue.msg ?? message;
  }
  if (!Object.keys(errors).length) {
    const lower = message.toLowerCase();
    if (/secret-looking/.test(lower)) errors.general = message;
    else if (/goal values must be finite/.test(lower)) { errors.start_value = message; errors.target_value = message; }
    else if (/start_value/.test(lower)) errors.start_value = message;
    else if (/target_value/.test(lower)) errors.target_value = message;
    else if (/target_on/.test(lower)) errors.target_on = message;
    else if (/start_on/.test(lower)) errors.start_on = message;
    else if (/title/.test(lower)) errors.title = message;
    else if (/metric/.test(lower)) errors.metric = message;
    else if (/status/.test(lower)) errors.status = message;
  }
  return errors;
}
export function mergeGoalConflict(baseline: GoalForm, draft: GoalForm, latest: GoalEntry): {
  draft: GoalForm; baseline: GoalForm; version: number;
} {
  const next = goalFormFrom(latest), merged: GoalForm = { ...next };
  for (const key of GOAL_FIELDS) if (draft[key] !== baseline[key]) (merged as unknown as Record<string, unknown>)[key] = draft[key];
  return { draft: merged, baseline: next, version: latest.version };
}
export async function saveGoalDraft({ request, person, editing, form }: {
  request: Request; person?: string | null; editing: GoalEditing; form: GoalForm;
}): Promise<GoalSaveResult> {
  const checked = validateGoalForm(form);
  if (!checked.create || !checked.update) return { ok: false, error: null, message: "Check the highlighted fields.", errors: checked.errors };
  try {
    if (editing.mode === "create") {
      const goal = await request<GoalEntry>(healthPath(person, "/health/goals"), checked.create, "POST");
      return { ok: true, goal, status: "Goal saved." };
    }
    const update: GoalUpdate = { version: editing.version, ...checked.update };
    const goal = await request<GoalEntry>(healthPath(person, `/health/goals/${editing.id}`), update, "PUT");
    return { ok: true, goal, status: "Goal saved." };
  } catch (error) {
    const message = dataProblemText(error), errors = mapGoalProblem(error);
    if (!isConflict(error) || editing.mode !== "edit") return { ok: false, error, message, errors, conflict: false };
    try {
      const goals = await request<GoalEntry[]>(healthPath(person, "/health/goals"));
      const latest = goals.find(item => item.id === editing.id);
      if (!latest) return { ok: false, error, message, errors, conflict: true };
      return { ok: false, error, message, errors, conflict: true, latest, ...mergeGoalConflict(editing.baseline, form, latest) };
    } catch { return { ok: false, error, message, errors, conflict: true }; }
  }
}
export const deleteGoal = (request: Request, person: string | null | undefined, id: number): Promise<DeleteResult<number>> =>
  request<DeleteResult<number>>(healthPath(person, `/health/goals/${id}`), undefined, "DELETE");

// --- Documents ---------------------------------------------------------------------------------
export const MAX_DOCUMENT_BYTES = 5 * 1024 * 1024;
export const DOCUMENT_MIMES = ["text/plain", "text/markdown", "application/pdf"] as const;
export const DOCUMENT_EXTENSIONS = [".txt", ".md", ".markdown", ".pdf"] as const;
export type DocumentFileLike = { name: string; type: string; size: number };
export type DocumentUploadErrors = Partial<Record<"title" | "visibility" | "file" | "general", string>>;
export function validateDocumentUpload(title: string, visibility: string, file: DocumentFileLike | null | undefined): DocumentUploadErrors {
  const errors: DocumentUploadErrors = {}, trimmed = title.trim();
  if (!trimmed) errors.title = "Title is required.";
  else if (trimmed.length > 200) errors.title = "Title must be 200 characters or fewer.";
  if (!DOCUMENT_VISIBILITY_OPTIONS.some(option => option.value === visibility)) errors.visibility = "Choose private, partner or household visibility.";
  if (!file) errors.file = "Choose a file to upload.";
  else if (file.size === 0) errors.file = "The file is empty.";
  else if (file.size > MAX_DOCUMENT_BYTES) errors.file = "The document is larger than 5 MB.";
  else {
    const mime = (file.type || "").split(";")[0].trim().toLowerCase(), name = (file.name || "").toLowerCase();
    if (!(DOCUMENT_MIMES as readonly string[]).includes(mime) && !DOCUMENT_EXTENSIONS.some(suffix => name.endsWith(suffix))) {
      errors.file = "Upload a text, Markdown or PDF document.";
    }
  }
  return errors;
}
export function formatBytes(bytes: number | null | undefined, options: { locale?: string } = {}): string {
  const value = typeof bytes === "number" && Number.isFinite(bytes) && bytes >= 0 ? bytes : null;
  if (value === null) return "—";
  if (value < 1024) return `${formatNumber(value, { locale: options.locale, maximumFractionDigits: 0 })} B`;
  if (value < 1024 * 1024) return `${formatNumber(value / 1024, { locale: options.locale, maximumFractionDigits: 1 })} KB`;
  return `${formatNumber(value / (1024 * 1024), { locale: options.locale, maximumFractionDigits: 1 })} MB`;
}
export const documentStatusLabel = (status: string): string =>
  status === "indexed" ? "Indexed" : status === "failed" ? "Failed" : status === "pending" ? "Pending" : humanise(status);
export type Fetcher = (input: string, init?: RequestInit) => Promise<Response>;
export const defaultFetcher: Fetcher = (input, init) => fetch(input, init);
export const newIdempotencyKey = (): string =>
  globalThis.crypto?.randomUUID?.() ?? `${Date.now().toString(36)}-${Math.random().toString(36).slice(2)}`;
export async function readHealthResponse<T>(response: Response): Promise<T> {
  const data = await response.json().catch(() => null);
  if (!response.ok) {
    const detail = data?.detail;
    const invalid = Array.isArray(detail) ? detail[0] : undefined;
    const message = typeof detail === "string" ? detail
      : invalid?.msg ?? (detail && typeof detail === "object" && typeof detail.message === "string" ? detail.message : undefined)
        ?? "Biflok is unavailable.";
    throw new APIError(response.status, message, data?.trace_id ?? (detail && typeof detail === "object" ? detail.trace_id : undefined), detail);
  }
  return data as T;
}
export async function uploadHealthDocument({ fetcher = defaultFetcher, person, file, filename, title, visibility }: {
  fetcher?: Fetcher; person?: string | null; file: Blob; filename: string; title: string; visibility: DocumentVisibility;
}): Promise<HealthDocument> {
  const form = new FormData();
  form.append("file", file, filename);
  form.append("title", title.trim());
  form.append("visibility", visibility);
  return readHealthResponse<HealthDocument>(await fetcher(`/admin/api${healthPath(person, "/health/documents")}`, { method: "POST", body: form }));
}
export const deleteDocument = (request: Request, person: string | null | undefined, id: number): Promise<DeleteResult<number>> =>
  request<DeleteResult<number>>(healthPath(person, `/health/documents/${id}`), undefined, "DELETE");

// --- Entries -----------------------------------------------------------------------------------
export type EntryDraft = { date: string; time: string; weight_kg: number | null; systolic: number | null;
  diastolic: number | null; pulse: number | null; body_fat_pct: number | null; muscle_mass_kg: number | null;
  symptom: string; severity: number | null; notes: string };
export type EntryFormErrors = Partial<Record<keyof EntryDraft | "general", string>>;
export const emptyEntryDraft = (): EntryDraft => ({ date: "", time: "", weight_kg: null, systolic: null,
  diastolic: null, pulse: null, body_fat_pct: null, muscle_mass_kg: null, symptom: "", severity: null, notes: "" });
const positiveInt = (value: number | null): boolean => value !== null && Number.isInteger(value) && value > 0;
export function validateEntryDraft(kind: EntryKind, draft: EntryDraft): { errors: EntryFormErrors; fields?: Record<string, string> } {
  const errors: EntryFormErrors = {};
  if (!draft.date) errors.date = "Date is required.";
  else if (!isIsoDate(draft.date)) errors.date = "Use a valid date (YYYY-MM-DD).";
  if (kind === "weight") {
    if (draft.weight_kg === null || !Number.isFinite(draft.weight_kg)) errors.weight_kg = "Enter your weight in kg.";
    else if (draft.weight_kg < 25 || draft.weight_kg > 300) errors.weight_kg = "Weight must be between 25 and 300 kg.";
  } else if (kind === "bp") {
    if (!draft.time) errors.time = "Time is required.";
    else if (!/^([01]\d|2[0-3]):[0-5]\d$/.test(draft.time)) errors.time = "Use a 24-hour time (HH:MM).";
    if (!positiveInt(draft.systolic)) errors.systolic = "Systolic must be a whole number above 0.";
    if (!positiveInt(draft.diastolic)) errors.diastolic = "Diastolic must be a whole number above 0.";
    if (draft.pulse !== null && !positiveInt(draft.pulse)) errors.pulse = "Pulse must be a whole number above 0, or blank.";
  } else if (kind === "body-comp") {
    if (draft.body_fat_pct !== null && !Number.isFinite(draft.body_fat_pct)) errors.body_fat_pct = "Body fat must be a finite number.";
    if (draft.muscle_mass_kg !== null && !Number.isFinite(draft.muscle_mass_kg)) errors.muscle_mass_kg = "Muscle mass must be a finite number.";
  } else if (kind === "symptom") {
    const symptom = draft.symptom.trim();
    if (!symptom) errors.symptom = "Describe the symptom.";
    else if (symptom.length > 200) errors.symptom = "Symptom must be 200 characters or fewer.";
    if (draft.severity === null || !Number.isInteger(draft.severity) || draft.severity < 1 || draft.severity > 5) errors.severity = "Severity must be a whole number from 1 to 5.";
    if (draft.notes.length > 2000) errors.notes = "Notes must be 2,000 characters or fewer.";
  }
  if (Object.keys(errors).length) return { errors };
  const fields: Record<string, string> = {};
  if (kind === "weight") { fields.date = draft.date; fields.weight_kg = String(draft.weight_kg); }
  else if (kind === "bp") {
    fields.measured_at = new Date(`${draft.date}T${draft.time}:00`).toISOString();
    fields.systolic = String(draft.systolic); fields.diastolic = String(draft.diastolic);
    if (draft.pulse !== null) fields.pulse = String(draft.pulse);
  } else if (kind === "body-comp") {
    fields.date = draft.date;
    if (draft.body_fat_pct !== null) fields.body_fat_pct = String(draft.body_fat_pct);
    if (draft.muscle_mass_kg !== null) fields.muscle_mass_kg = String(draft.muscle_mass_kg);
  } else {
    fields.date = draft.date; fields.symptom = draft.symptom.trim(); fields.severity = String(draft.severity);
    if (draft.notes) fields.notes = draft.notes;
  }
  return { errors, fields };
}
export async function submitHealthEntry({ fetcher = defaultFetcher, person, kind, fields, idempotencyKey }: {
  fetcher?: Fetcher; person?: string | null; kind: EntryKind; fields: Record<string, string>; idempotencyKey?: string;
}): Promise<EntryResult> {
  const form = new FormData();
  for (const [name, value] of Object.entries(fields)) form.append(name, value);
  const key = idempotencyKey?.trim() || newIdempotencyKey();
  return readHealthResponse<EntryResult>(await fetcher(`/admin/api${healthPath(person, `/health/entries/${kind}`)}`,
    { method: "POST", body: form, headers: { "Idempotency-Key": key } }));
}
export function entryResultText(kind: EntryKind, result: EntryResult, options: { locale?: string } = {}): string {
  const loc = options.locale;
  if (kind === "weight") {
    const row = result as WeightEntryResult;
    return `HealthHub saved weight ${formatNumber(row.weight_kg, { locale: loc, maximumFractionDigits: 1 })} kg for ${formatDate(row.date, { locale: loc })}.`;
  }
  if (kind === "bp") {
    const row = result as BpEntryResult;
    return `HealthHub saved blood pressure ${row.systolic}/${row.diastolic} mmHg${row.pulse != null ? ` · pulse ${row.pulse}` : ""} for ${formatDate(row.date, { locale: loc })} (${row.readings} reading${row.readings === 1 ? "" : "s"}).`;
  }
  if (kind === "body-comp") {
    const row = result as BodyCompEntryResult, parts = [
      row.body_fat_pct != null ? `body fat ${formatNumber(row.body_fat_pct, { locale: loc, maximumFractionDigits: 1 })}%` : "",
      row.muscle_mass_kg != null ? `muscle mass ${formatNumber(row.muscle_mass_kg, { locale: loc, maximumFractionDigits: 1 })} kg` : "",
    ].filter(Boolean);
    return `HealthHub saved body composition for ${formatDate(row.date, { locale: loc })}${parts.length ? `: ${parts.join(" · ")}` : ""}.`;
  }
  const row = result as SymptomEntryResult;
  return `HealthHub saved symptom ${row.symptom} (severity ${row.severity}/5) for ${formatDate(row.onset_at, { locale: loc })}.`;
}

export type HealthDataLoad = {
  facts: HealthFact[]; goals: GoalEntry[]; documents: HealthDocument[]; personKey: string;
  factsProblem: string; goalsProblem: string; documentsProblem: string;
};
export async function loadHealthDataTabData(request: Request, person?: string | null, errors?: (error: unknown) => void): Promise<HealthDataLoad> {
  const [factsResult, goalsResult, docsResult, meResult] = await Promise.allSettled([
    request<HealthFact[]>(healthPath(person, "/health/facts")),
    request<GoalEntry[]>(healthPath(person, "/health/goals")),
    request<HealthDocument[]>(healthPath(person, "/health/documents")),
    person ? Promise.resolve({ person_key: person }) : request<{ person_key: string | null }>("/me"),
  ]);
  const report = (error: unknown) => { if (error instanceof APIError && error.status === 401) errors?.(error); };
  const problem = (result: PromiseSettledResult<unknown>): string => {
    if (result.status !== "rejected") return "";
    report(result.reason);
    return dataProblemText(result.reason);
  };
  if (meResult.status === "rejected") report(meResult.reason);
  return {
    facts: factsResult.status === "fulfilled" && Array.isArray(factsResult.value) ? factsResult.value : [],
    goals: goalsResult.status === "fulfilled" && Array.isArray(goalsResult.value) ? goalsResult.value : [],
    documents: docsResult.status === "fulfilled" && Array.isArray(docsResult.value) ? docsResult.value : [],
    personKey: meResult.status === "fulfilled" ? meResult.value.person_key ?? "" : "",
    factsProblem: problem(factsResult), goalsProblem: problem(goalsResult), documentsProblem: problem(docsResult),
  };
}

// --- Views -------------------------------------------------------------------------------------
export function FactFormFields({ form, errors = {}, disabled = false, onChange }: {
  form: FactForm; errors?: FactFormErrors; disabled?: boolean; onChange: (form: FactForm) => void;
}) {
  const set = (patch: Partial<FactForm>) => onChange({ ...form, ...patch });
  return <>
    <SelectField label="Kind" value={form.kind} options={FACT_KIND_OPTIONS} disabled={disabled} error={errors.kind}
      onChange={kind => set({ kind: kind as FactKind })} />
    <TextField label="Title" value={form.title} maxLength={120} disabled={disabled} error={errors.title} onChange={title => set({ title })} />
    <Field label="Detail" error={errors.detail}><textarea rows={3} maxLength={2000} value={form.detail} disabled={disabled}
      onChange={event => set({ detail: event.target.value })} /></Field>
    <NumberField label="Value" value={form.value_num} step={0.01} disabled={disabled} error={errors.value_num}
      hint="Numeric value such as a lab result, if any." onChange={value_num => set({ value_num })} />
    <TextField label="Unit" value={form.unit} maxLength={20} disabled={disabled} error={errors.unit} onChange={unit => set({ unit })} />
    <Field label="Observed on" error={errors.observed_on}><input type="date" value={form.observed_on} disabled={disabled}
      onChange={event => set({ observed_on: event.target.value })} /></Field>
    <Field label="Valid until" error={errors.valid_until}><input type="date" value={form.valid_until} disabled={disabled}
      onChange={event => set({ valid_until: event.target.value })} /></Field>
    <SelectField label="Severity" value={form.severity} options={SEVERITY_OPTIONS} disabled={disabled} error={errors.severity}
      hint="Used for allergies, conditions and similar facts." onChange={severity => set({ severity: severity as Severity | "" })} />
    <SelectField label="Visibility" value={form.visibility} options={FACT_VISIBILITY_OPTIONS} disabled={disabled}
      error={errors.visibility} onChange={visibility => set({ visibility: visibility as FactVisibility })} />
  </>;
}
export function FactGroups({ facts, personKey, busyId = null, onEdit, onConfirm, onDelete }: {
  facts: readonly HealthFact[]; personKey: string; busyId?: number | null;
  onEdit?: (fact: HealthFact) => void; onConfirm?: (fact: HealthFact) => void; onDelete?: (fact: HealthFact) => void;
}) {
  const loc = locale(), format = { locale: loc.region, timeZone: loc.timezone };
  if (!facts.length) return <EmptyState title="No facts yet">Add a fact to tell Hale about allergies, conditions, medications, lab results or goals.</EmptyState>;
  return <>{FACT_KINDS.map(kind => {
    const group = facts.filter(fact => fact.kind === kind);
    if (!group.length) return null;
    return <section key={kind} aria-label={`${humanise(kind)} facts`}>
      <h3>{humanise(kind)} <Badge>{group.length}</Badge></h3>
      <ul>{group.map(fact => {
        const own = fact.person_key === personKey, proposal = own && fact.source === "hale" && !fact.confirmed_at;
        return <li key={fact.id}>
          <strong>{fact.title}</strong> <Badge>{fact.visibility === "partner" ? "Partner-visible" : "Private"}</Badge>
          {!own && <> <Badge tone="warn">Shared by partner · read-only</Badge></>}
          {proposal && <> <Badge tone="warn">Hale proposal · needs confirmation</Badge></>}
          {own && fact.source === "hale" && fact.confirmed_at && <> <Badge tone="ok">Hale proposal · confirmed</Badge></>}
          {fact.severity && <> <Badge tone={fact.severity === "high" ? "bad" : fact.severity === "medium" ? "warn" : "muted"}>Severity: {fact.severity}</Badge></>}
          {(fact.value_num !== null || fact.unit) && <span className="quiet"> {fact.value_num !== null ? formatNumber(fact.value_num, { locale: loc.region, maximumFractionDigits: 2 }) : ""}{fact.unit ? ` ${fact.unit}` : ""}</span>}
          {fact.observed_on && <span className="quiet"> · observed {formatDate(fact.observed_on, format)}</span>}
          {fact.valid_until && <span className="quiet"> · until {formatDate(fact.valid_until, format)}</span>}
          {fact.detail && <p>{fact.detail}</p>}
          {own && <span className="button-line">
            {proposal && <Button busy={busyId === fact.id} aria-label={`Confirm ${fact.title}`} onClick={() => onConfirm?.(fact)}>Confirm</Button>}
            <Button aria-label={`Edit ${fact.title}`} disabled={busyId === fact.id} onClick={() => onEdit?.(fact)}>Edit</Button>
            <ConfirmButton confirmLabel="Delete fact" busy={busyId === fact.id} aria-label={`Delete ${fact.title}`}
              onConfirm={() => onDelete?.(fact)}>Delete</ConfirmButton>
          </span>}
        </li>;
      })}</ul>
    </section>;
  })}</>;
}
export function GoalFormFields({ form, errors = {}, disabled = false, editing = false, onChange }: {
  form: GoalForm; errors?: GoalFormErrors; disabled?: boolean; editing?: boolean; onChange: (form: GoalForm) => void;
}) {
  const set = (patch: Partial<GoalForm>) => onChange({ ...form, ...patch });
  return <>
    <SelectField label="Metric" value={form.metric} options={GOAL_METRIC_OPTIONS} disabled={disabled || editing}
      error={errors.metric} hint={editing ? "The metric cannot be changed after creation." : undefined}
      onChange={metric => set({ metric: metric as GoalMetric })} />
    <TextField label="Title" value={form.title} maxLength={120} disabled={disabled} error={errors.title} onChange={title => set({ title })} />
    <NumberField label="Start value" value={form.start_value} step={0.01} disabled={disabled} error={errors.start_value}
      onChange={start_value => set({ start_value })} />
    <NumberField label="Target value" value={form.target_value} step={0.01} disabled={disabled} error={errors.target_value}
      onChange={target_value => set({ target_value })} />
    <Field label="Start date" error={errors.start_on}><input type="date" value={form.start_on} disabled={disabled}
      onChange={event => set({ start_on: event.target.value })} /></Field>
    <Field label="Target date" error={errors.target_on}><input type="date" value={form.target_on} disabled={disabled}
      onChange={event => set({ target_on: event.target.value })} /></Field>
    {editing && <SelectField label="Status" value={form.status} options={GOAL_STATUS_OPTIONS} disabled={disabled}
      error={errors.status} onChange={status => set({ status: status as GoalStatus })} />}
  </>;
}
export function GoalList({ goals, busyId = null, onEdit, onDelete }: {
  goals: readonly GoalEntry[]; busyId?: number | null; onEdit?: (goal: GoalEntry) => void; onDelete?: (goal: GoalEntry) => void;
}) {
  const loc = locale(), format = { locale: loc.region, timeZone: loc.timezone };
  if (!goals.length) return <EmptyState title="No goals yet">Add a goal to track progress against a target.</EmptyState>;
  return <ul>{goals.map(goal => {
    const progress = goalProgress(goal, { locale: loc.region });
    const direction = progress.direction === "increase" ? "Increasing" : progress.direction === "decrease" ? "Decreasing"
      : progress.direction === "maintain" ? "Maintaining" : "—";
    const target = formatGoalCurrent({ metric: goal.metric, current_value: goal.target_value }, { locale: loc.region });
    return <li key={goal.id}>
      <strong>{goal.title}</strong> <Badge tone={goal.status === "met" ? "ok" : goal.status === "dropped" ? "muted" : "info"}>{progress.statusLabel}</Badge>{" "}
      <Badge>{METRIC_LABELS[goal.metric] ?? goal.metric}</Badge> <span>{progress.percentText}</span>{" "}
      <progress value={progress.percent ?? 0} max={100} aria-label={`${goal.title} progress`}>{progress.percentText}</progress>{" "}
      <span className="quiet">current {progress.currentText} · target {target} · {direction}</span>
      <p className="helper">Start {formatDate(goal.start_on, format)} → target date {formatDate(goal.target_on, format)}</p>
      <span className="button-line">
        <Button aria-label={`Edit ${goal.title}`} disabled={busyId === goal.id} onClick={() => onEdit?.(goal)}>Edit</Button>
        <ConfirmButton confirmLabel="Delete goal" busy={busyId === goal.id} aria-label={`Delete ${goal.title}`}
          onConfirm={() => onDelete?.(goal)}>Delete</ConfirmButton>
      </span>
    </li>;
  })}</ul>;
}
export function DocumentUploadFields({ title, visibility, errors = {}, disabled = false, onTitle, onVisibility, onFile }: {
  title: string; visibility: DocumentVisibility; errors?: DocumentUploadErrors; disabled?: boolean;
  onTitle: (value: string) => void; onVisibility: (value: DocumentVisibility) => void; onFile: (file: File | null) => void;
}) {
  return <>
    <TextField label="Document title" value={title} maxLength={200} disabled={disabled} error={errors.title} onChange={onTitle} />
    <SelectField label="Visibility" value={visibility} options={DOCUMENT_VISIBILITY_OPTIONS} disabled={disabled}
      error={errors.visibility} onChange={value => onVisibility(value as DocumentVisibility)} />
    <Field label="File" error={errors.file} hint="Text, Markdown or PDF, up to 5 MB.">
      <input type="file" accept=".txt,.md,.markdown,.pdf,text/plain,text/markdown,application/pdf" disabled={disabled}
        onChange={event => onFile(event.target.files?.[0] ?? null)} />
    </Field>
  </>;
}
export function DocumentTable({ documents, personKey, busyId = null, onDelete }: {
  documents: readonly HealthDocument[]; personKey: string; busyId?: number | null; onDelete?: (document: HealthDocument) => void;
}) {
  const loc = locale(), format = { locale: loc.region, timeZone: loc.timezone };
  return <DataTable rows={[...documents]} rowKey={row => row.id} empty="No documents yet."
    columns={[
      { key: "title", header: "Title" },
      { key: "status", header: "Status", render: row => <>
        <Badge tone={row.status === "indexed" ? "ok" : row.status === "failed" ? "bad" : "info"}>{documentStatusLabel(row.status)}</Badge>
        {row.error && <span className="field-error" role="alert"> {row.error}</span>}</> },
      { key: "chunk_count", header: "Chunks" },
      { key: "mime", header: "Type" },
      { key: "bytes", header: "Size", render: row => formatBytes(row.bytes, { locale: loc.region }) },
      { key: "visibility", header: "Visibility", render: row => humanise(row.visibility) },
      { key: "source", header: "Source", render: row => humanise(row.source) },
      { key: "created_at", header: "Created", render: row => row.created_at ? formatDate(row.created_at, format) : "—" },
    ]}
    actions={row => row.person_key === personKey
      ? <ConfirmButton confirmLabel="Delete document" busy={busyId === row.id} aria-label={`Delete ${row.title}`}
          onConfirm={() => onDelete?.(row)}>Delete</ConfirmButton>
      : <Badge>Read-only{row.person_key === null ? " · household" : " · shared"}</Badge>} />;
}
export function EntryFormFields({ kind, draft, errors = {}, disabled = false, onChange, onKind }: {
  kind: EntryKind; draft: EntryDraft; errors?: EntryFormErrors; disabled?: boolean;
  onChange: (draft: EntryDraft) => void; onKind?: (kind: EntryKind) => void;
}) {
  const set = (patch: Partial<EntryDraft>) => onChange({ ...draft, ...patch });
  return <>
    {onKind && <SelectField label="Entry type" value={kind} options={ENTRY_KIND_OPTIONS} disabled={disabled}
      onChange={value => onKind(value as EntryKind)} />}
    <Field label="Date" error={errors.date}><input type="date" value={draft.date} disabled={disabled}
      onChange={event => set({ date: event.target.value })} /></Field>
    {kind === "weight" && <NumberField label="Weight (kg)" value={draft.weight_kg} min={25} max={300} step={0.1}
      disabled={disabled} error={errors.weight_kg} onChange={weight_kg => set({ weight_kg })} />}
    {kind === "bp" && <>
      <Field label="Time" error={errors.time}><input type="time" value={draft.time} disabled={disabled}
        onChange={event => set({ time: event.target.value })} /></Field>
      <NumberField label="Systolic (mmHg)" value={draft.systolic} min={1} step={1} disabled={disabled} error={errors.systolic}
        hint="Submit one reading per entry; repeat to add multiple readings." onChange={systolic => set({ systolic })} />
      <NumberField label="Diastolic (mmHg)" value={draft.diastolic} min={1} step={1} disabled={disabled} error={errors.diastolic}
        onChange={diastolic => set({ diastolic })} />
      <NumberField label="Pulse (bpm)" value={draft.pulse} min={1} step={1} disabled={disabled} error={errors.pulse}
        onChange={pulse => set({ pulse })} />
    </>}
    {kind === "body-comp" && <>
      <NumberField label="Body fat (%)" value={draft.body_fat_pct} step={0.1} disabled={disabled} error={errors.body_fat_pct}
        onChange={body_fat_pct => set({ body_fat_pct })} />
      <NumberField label="Muscle mass (kg)" value={draft.muscle_mass_kg} step={0.1} disabled={disabled} error={errors.muscle_mass_kg}
        onChange={muscle_mass_kg => set({ muscle_mass_kg })} />
    </>}
    {kind === "symptom" && <>
      <TextField label="Symptom" value={draft.symptom} maxLength={200} disabled={disabled} error={errors.symptom}
        onChange={symptom => set({ symptom })} />
      <NumberField label="Severity (1–5)" value={draft.severity} min={1} max={5} step={1} disabled={disabled} error={errors.severity}
        onChange={severity => set({ severity })} />
      <Field label="Notes" error={errors.notes}><textarea rows={3} maxLength={2000} value={draft.notes} disabled={disabled}
        onChange={event => set({ notes: event.target.value })} /></Field>
    </>}
  </>;
}

// --- Tab ---------------------------------------------------------------------------------------
export type DataSection = "facts" | "goals" | "documents" | "entries";
export const DATA_SECTIONS: readonly { id: DataSection; label: string }[] = [
  { id: "facts", label: "Facts" }, { id: "goals", label: "Goals" }, { id: "documents", label: "Documents" },
  { id: "entries", label: "Entries" },
];
type FactEditor = { mode: "create" | "edit"; id?: number; version?: number; baseline: FactForm; form: FactForm };
type GoalEditor = { mode: "create" | "edit"; id?: number; version?: number; baseline: GoalForm; form: GoalForm };

export function HealthDataTab({ request, errors, person }: PageProps & { person?: string }) {
  const [section, setSection] = useState<DataSection>("facts");
  const [loaded, setLoaded] = useState(false);
  const [loading, setLoading] = useState(true);
  const [personKey, setPersonKey] = useState("");
  const [facts, setFacts] = useState<HealthFact[]>([]);
  const [goals, setGoals] = useState<GoalEntry[]>([]);
  const [documents, setDocuments] = useState<HealthDocument[]>([]);
  const [factsProblem, setFactsProblem] = useState("");
  const [goalsProblem, setGoalsProblem] = useState("");
  const [documentsProblem, setDocumentsProblem] = useState("");
  const [factEditor, setFactEditor] = useState<FactEditor | null>(null);
  const [factErrors, setFactErrors] = useState<FactFormErrors>({});
  const [factNotice, setFactNotice] = useState("");
  const [factStatus, setFactStatus] = useState("");
  const [factProblem, setFactProblem] = useState("");
  const [factSaving, setFactSaving] = useState(false);
  const [factBusy, setFactBusy] = useState<number | null>(null);
  const [goalEditor, setGoalEditor] = useState<GoalEditor | null>(null);
  const [goalErrors, setGoalErrors] = useState<GoalFormErrors>({});
  const [goalNotice, setGoalNotice] = useState("");
  const [goalStatus, setGoalStatus] = useState("");
  const [goalProblem, setGoalProblem] = useState("");
  const [goalSaving, setGoalSaving] = useState(false);
  const [goalBusy, setGoalBusy] = useState<number | null>(null);
  const [docTitle, setDocTitle] = useState("");
  const [docVisibility, setDocVisibility] = useState<DocumentVisibility>("private");
  const [docFile, setDocFile] = useState<File | null>(null);
  const [docInputKey, setDocInputKey] = useState(0);
  const [docErrors, setDocErrors] = useState<DocumentUploadErrors>({});
  const [docStatus, setDocStatus] = useState("");
  const [docProblem, setDocProblem] = useState("");
  const [uploading, setUploading] = useState(false);
  const [docBusy, setDocBusy] = useState<number | null>(null);
  const [entryKind, setEntryKind] = useState<EntryKind>("weight");
  const [entryDraft, setEntryDraft] = useState<EntryDraft>(emptyEntryDraft);
  const [entryErrors, setEntryErrors] = useState<EntryFormErrors>({});
  const [entryStatus, setEntryStatus] = useState("");
  const [entryProblem, setEntryProblem] = useState("");
  const [entryBusy, setEntryBusy] = useState(false);
  const entryKey = useRef(newIdempotencyKey());

  const load = useCallback(async () => {
    setLoading(true); setFactProblem(""); setGoalProblem(""); setDocProblem("");
    const result = await loadHealthDataTabData(request, person, errors);
    setFacts(result.facts); setGoals(result.goals); setDocuments(result.documents); setPersonKey(result.personKey);
    setFactsProblem(result.factsProblem); setGoalsProblem(result.goalsProblem); setDocumentsProblem(result.documentsProblem);
    setLoaded(true); setLoading(false);
  }, [request, errors, person]);
  useEffect(() => { void load(); }, [load]);

  const clearFact = () => { setFactErrors({}); setFactNotice(""); setFactStatus(""); setFactProblem(""); };
  const openAddFact = () => { clearFact(); setFactEditor({ mode: "create", baseline: emptyFactForm(), form: emptyFactForm() }); };
  const openEditFact = (fact: HealthFact) => {
    clearFact();
    setFactEditor({ mode: "edit", id: fact.id, version: fact.version, baseline: factFormFrom(fact), form: factFormFrom(fact) });
  };
  const changeFactForm = (form: FactForm) => {
    setFactEditor(current => current ? { ...current, form } : current);
    setFactErrors({}); setFactStatus(""); setFactNotice("");
  };
  async function saveFact() {
    if (!factEditor || factSaving) return;
    const editing: FactEditing = factEditor.mode === "edit" && factEditor.id !== undefined && factEditor.version !== undefined
      ? { mode: "edit", id: factEditor.id, version: factEditor.version, baseline: factEditor.baseline }
      : { mode: "create", baseline: factEditor.baseline };
    setFactSaving(true); clearFact();
    const result = await saveFactDraft({ request, person, editing, form: factEditor.form });
    if (result.ok) {
      const saved = result.fact;
      setFacts(current => current.some(item => item.id === saved.id) ? current.map(item => item.id === saved.id ? saved : item) : [saved, ...current]);
      setFactEditor(null); setFactStatus(result.status);
    } else {
      if (result.error instanceof APIError && result.error.status === 401) errors(result.error);
      setFactErrors(result.errors);
      if (result.conflict) {
        setFactNotice("Changed elsewhere. The latest version was loaded and your edits were kept; review and save again.");
        if (result.latest) setFacts(current => current.map(item => item.id === result.latest!.id ? result.latest! : item));
        if (result.draft && result.baseline) setFactEditor(current => current
          ? { ...current, form: result.draft!, baseline: result.baseline!, version: result.version ?? current.version } : current);
      } else if (!Object.keys(result.errors).length) setFactErrors({ general: result.message });
    }
    setFactSaving(false);
  }
  async function confirmFactRow(fact: HealthFact) {
    if (factBusy !== null) return;
    setFactBusy(fact.id); clearFact();
    try {
      const confirmed = await confirmFact(request, person, fact.id);
      setFacts(current => current.map(item => item.id === confirmed.id ? confirmed : item));
      setFactStatus(`Confirmed “${confirmed.title}”.`);
    } catch (error) {
      if (error instanceof APIError && error.status === 401) errors(error);
      setFactProblem(dataProblemText(error));
    } finally { setFactBusy(null); }
  }
  async function deleteFactRow(fact: HealthFact) {
    if (factBusy !== null) return;
    setFactBusy(fact.id); clearFact();
    try {
      await deleteFact(request, person, fact.id);
      setFacts(current => current.filter(item => item.id !== fact.id));
      setFactStatus(`Deleted “${fact.title}”.`);
    } catch (error) {
      if (error instanceof APIError && error.status === 401) errors(error);
      setFactProblem(dataProblemText(error));
    } finally { setFactBusy(null); }
  }

  const clearGoal = () => { setGoalErrors({}); setGoalNotice(""); setGoalStatus(""); setGoalProblem(""); };
  const openAddGoal = () => { clearGoal(); setGoalEditor({ mode: "create", baseline: emptyGoalForm(), form: emptyGoalForm() }); };
  const openEditGoal = (goal: GoalEntry) => {
    clearGoal();
    setGoalEditor({ mode: "edit", id: goal.id, version: goal.version, baseline: goalFormFrom(goal), form: goalFormFrom(goal) });
  };
  const changeGoalForm = (form: GoalForm) => {
    setGoalEditor(current => current ? { ...current, form } : current);
    setGoalErrors({}); setGoalStatus(""); setGoalNotice("");
  };
  async function saveGoal() {
    if (!goalEditor || goalSaving) return;
    const editing: GoalEditing = goalEditor.mode === "edit" && goalEditor.id !== undefined && goalEditor.version !== undefined
      ? { mode: "edit", id: goalEditor.id, version: goalEditor.version, baseline: goalEditor.baseline }
      : { mode: "create", baseline: goalEditor.baseline };
    setGoalSaving(true); clearGoal();
    const result = await saveGoalDraft({ request, person, editing, form: goalEditor.form });
    if (result.ok) {
      const saved = result.goal;
      setGoals(current => current.some(item => item.id === saved.id) ? current.map(item => item.id === saved.id ? saved : item) : [...current, saved]);
      setGoalEditor(null); setGoalStatus(result.status);
    } else {
      if (result.error instanceof APIError && result.error.status === 401) errors(result.error);
      setGoalErrors(result.errors);
      if (result.conflict) {
        setGoalNotice("Changed elsewhere. The latest version was loaded and your edits were kept; review and save again.");
        if (result.latest) setGoals(current => current.map(item => item.id === result.latest!.id ? result.latest! : item));
        if (result.draft && result.baseline) setGoalEditor(current => current
          ? { ...current, form: result.draft!, baseline: result.baseline!, version: result.version ?? current.version } : current);
      } else if (!Object.keys(result.errors).length) setGoalErrors({ general: result.message });
    }
    setGoalSaving(false);
  }
  async function deleteGoalRow(goal: GoalEntry) {
    if (goalBusy !== null) return;
    setGoalBusy(goal.id); clearGoal();
    try {
      await deleteGoal(request, person, goal.id);
      setGoals(current => current.filter(item => item.id !== goal.id));
      setGoalStatus(`Deleted “${goal.title}”.`);
    } catch (error) {
      if (error instanceof APIError && error.status === 401) errors(error);
      setGoalProblem(dataProblemText(error));
    } finally { setGoalBusy(null); }
  }

  async function uploadDocument() {
    if (uploading) return;
    const check = validateDocumentUpload(docTitle, docVisibility, docFile);
    setDocErrors(check); setDocProblem(""); setDocStatus("");
    if (Object.keys(check).length || !docFile) return;
    setUploading(true);
    try {
      const document = await uploadHealthDocument({ person, file: docFile, filename: docFile.name, title: docTitle, visibility: docVisibility });
      setDocuments(current => [document, ...current.filter(item => item.id !== document.id)]);
      setDocTitle(""); setDocFile(null); setDocVisibility("private"); setDocErrors({}); setDocInputKey(value => value + 1);
      setDocStatus(document.status === "failed"
        ? `Uploaded “${document.title}”, but text extraction failed${document.error ? `: ${document.error}` : ""}.`
        : `Uploaded “${document.title}”. Indexing runs in the background.`);
    } catch (error) {
      if (error instanceof APIError && error.status === 401) errors(error);
      setDocProblem(dataProblemText(error));
    } finally { setUploading(false); }
  }
  async function removeDocument(document: HealthDocument) {
    if (docBusy !== null) return;
    setDocBusy(document.id); setDocProblem(""); setDocStatus("");
    try {
      await deleteDocument(request, person, document.id);
      setDocuments(current => current.filter(item => item.id !== document.id));
      setDocStatus(`Deleted “${document.title}”.`);
    } catch (error) {
      if (error instanceof APIError && error.status === 401) errors(error);
      setDocProblem(dataProblemText(error));
    } finally { setDocBusy(null); }
  }
  async function submitEntry() {
    if (entryBusy) return;
    const checked = validateEntryDraft(entryKind, entryDraft);
    setEntryErrors(checked.errors); setEntryProblem(""); setEntryStatus("");
    if (!checked.fields) return;
    setEntryBusy(true);
    try {
      const result = await submitHealthEntry({ person, kind: entryKind, fields: checked.fields, idempotencyKey: entryKey.current });
      setEntryStatus(entryResultText(entryKind, result, { locale: locale().region }));
      entryKey.current = newIdempotencyKey();
    } catch (error) {
      if (error instanceof APIError && error.status === 401) errors(error);
      setEntryProblem(dataProblemText(error));
    } finally { setEntryBusy(false); }
  }

  return <>
    <div className="button-line">
      <div className="segmented" role="group" aria-label="My data sections">
        {DATA_SECTIONS.map(item => <button key={item.id} type="button" className={section === item.id ? "active" : undefined}
          aria-pressed={section === item.id} onClick={() => setSection(item.id)}>{item.label}</button>)}
      </div>
      <Button busy={loading} onClick={() => void load()}>Refresh</Button>
    </div>
    {loading && !loaded && <Card title="My data"><p className="helper" role="status">Loading your health data…</p></Card>}
    {loaded && section === "facts" && <Card title="Facts" description="What Hale knows about you. Shared partner facts are read-only."
      actions={<Button variant="primary" onClick={openAddFact}>Add fact</Button>}>
      {factsProblem && <StatusMessage tone="error">{factsProblem}</StatusMessage>}
      {factProblem && <StatusMessage tone="error">{factProblem}</StatusMessage>}
      {factNotice && <StatusMessage tone="warn">{factNotice}</StatusMessage>}
      {factStatus && <StatusMessage tone="ok">{factStatus}</StatusMessage>}
      {factEditor && <div className="reply">
        <h3>{factEditor.mode === "edit" ? "Edit fact" : "Add fact"}</h3>
        {factErrors.general && <StatusMessage tone="error">{factErrors.general}</StatusMessage>}
        <FactFormFields form={factEditor.form} errors={factErrors} disabled={factSaving} onChange={changeFactForm} />
        <div className="button-line"><Button variant="primary" busy={factSaving} onClick={() => void saveFact()}>Save fact</Button>
          <Button disabled={factSaving} onClick={() => { setFactEditor(null); clearFact(); }}>Discard</Button></div>
      </div>}
      <FactGroups facts={facts} personKey={personKey} busyId={factBusy} onEdit={openEditFact}
        onConfirm={fact => void confirmFactRow(fact)} onDelete={fact => void deleteFactRow(fact)} />
    </Card>}
    {loaded && section === "goals" && <Card title="Goals" description="Progress is computed from the latest HealthHub context."
      actions={<Button variant="primary" onClick={openAddGoal}>Add goal</Button>}>
      {goalsProblem && <StatusMessage tone="error">{goalsProblem}</StatusMessage>}
      {goalProblem && <StatusMessage tone="error">{goalProblem}</StatusMessage>}
      {goalNotice && <StatusMessage tone="warn">{goalNotice}</StatusMessage>}
      {goalStatus && <StatusMessage tone="ok">{goalStatus}</StatusMessage>}
      {goalEditor && <div className="reply">
        <h3>{goalEditor.mode === "edit" ? "Edit goal" : "Add goal"}</h3>
        {goalErrors.general && <StatusMessage tone="error">{goalErrors.general}</StatusMessage>}
        <GoalFormFields form={goalEditor.form} errors={goalErrors} disabled={goalSaving} editing={goalEditor.mode === "edit"}
          onChange={changeGoalForm} />
        <div className="button-line"><Button variant="primary" busy={goalSaving} onClick={() => void saveGoal()}>Save goal</Button>
          <Button disabled={goalSaving} onClick={() => { setGoalEditor(null); clearGoal(); }}>Discard</Button></div>
      </div>}
      <GoalList goals={goals} busyId={goalBusy} onEdit={openEditGoal} onDelete={goal => void deleteGoalRow(goal)} />
    </Card>}
    {loaded && section === "documents" && <Card title="Documents" description="Text, Markdown or PDF up to 5 MB. Indexing runs in the background; household and shared documents are read-only here.">
      {documentsProblem && <StatusMessage tone="error">{documentsProblem}</StatusMessage>}
      {docProblem && <StatusMessage tone="error">{docProblem}</StatusMessage>}
      {docStatus && <StatusMessage tone="ok">{docStatus}</StatusMessage>}
      <h3>Upload document</h3>
      <DocumentUploadFields key={docInputKey} title={docTitle} visibility={docVisibility} errors={docErrors} disabled={uploading}
        onTitle={value => { setDocTitle(value); setDocErrors(current => ({ ...current, title: undefined })); }}
        onVisibility={value => { setDocVisibility(value); setDocErrors(current => ({ ...current, visibility: undefined })); }}
        onFile={file => { setDocFile(file); setDocErrors(current => ({ ...current, file: undefined })); }} />
      <div className="button-line"><Button variant="primary" busy={uploading} onClick={() => void uploadDocument()}>
        {uploading ? "Uploading…" : "Upload document"}</Button></div>
      <DocumentTable documents={documents} personKey={personKey} busyId={docBusy} onDelete={document => void removeDocument(document)} />
    </Card>}
    {loaded && section === "entries" && <Card title="Entries" description="Send a manual entry to HealthHub. Weight, blood pressure, body composition and symptoms are validated before sending.">
      <p className="helper">Entries are stored in HealthHub. If it is not connected, <Link to={pathFor("me.accounts")}>connect it under Connected accounts</Link>.</p>
      {entryProblem && <StatusMessage tone="error">{entryProblem}</StatusMessage>}
      {entryStatus && <StatusMessage tone="ok">{entryStatus}</StatusMessage>}
      <EntryFormFields kind={entryKind} draft={entryDraft} errors={entryErrors} disabled={entryBusy}
        onChange={draft => { setEntryDraft(draft); setEntryErrors({}); setEntryStatus(""); }}
        onKind={kind => { setEntryKind(kind); setEntryDraft(emptyEntryDraft()); setEntryErrors({}); setEntryProblem(""); setEntryStatus(""); }} />
      <div className="button-line"><Button variant="primary" busy={entryBusy} onClick={() => void submitEntry()}>Submit entry</Button></div>
    </Card>}
  </>;
}
