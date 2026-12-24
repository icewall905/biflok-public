// Health › Routines (08 §8.3): one row per routine with schedule, delivery, config, last run and
// next due. Save per row with optimistic version (409 reloads and keeps edits), run now with an
// optional dry run, and show the preview or error. Reads /health/routines + /health/overview.
import { useCallback, useEffect, useState } from "react";

import { APIError, type PageProps, type Request } from "../../lib/api";
import { conflictMessage, formatDateTime, formatNextDue, isConflict, routineStatusLabel, truncateText } from "../../lib/health-view";
import type { Delivery, HealthOverview, HealthRoutine, RoutineRunStatus, RoutineSummary, RoutineUpdate } from "../../lib/health-types";
import { locale } from "../../lib/locale";
import { useLeaveGuard } from "../../lib/router";
import { Badge, Button, Card, DataTable, EmptyState, Field, SelectField, StatusMessage, Toggle } from "../../ui";
import { healthPath, healthProblemLine, routineLabel, runRoutineNow, type RoutineRunNotice } from "./overview";

export type RoutineRow = HealthRoutine & { next_due: string | null };
export type RoutineDraft = {
  enabled: boolean; at_time: string; weekday: string; delivery: Delivery; configText: string; version: number;
};
export type RoutineFieldErrors = Partial<Record<"enabled" | "at_time" | "weekday" | "delivery" | "config", string>>;

const WEEKDAY_NAMES = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];
export const ROUTINE_WEEKDAYS = [{ value: "", label: "No weekday" },
  ...WEEKDAY_NAMES.map((label, index) => ({ value: String(index), label }))];
export const DELIVERY_OPTIONS: Array<{ value: Delivery; label: string }> = [
  { value: "notify", label: "Notify (DM)" }, { value: "inbox", label: "Inbox" }, { value: "silent", label: "Silent" },
];
const CONFIG_HINTS: Partial<Record<HealthRoutine["routine"], string>> = { morning: '{"last_weighin_at": null}',
  cycle: '{"auto_log": true}', reminders: '{"grace_min": 2}', sync_pebble: '{"base_url": "http://pebble.example:8790"}',
  finalise: '{"days": 3}', track_guard: '{"last_fired": {}}' };
const CONFIG_KEYS: Partial<Record<HealthRoutine["routine"], string[]>> = { morning: ["last_weighin_at"],
  cycle: ["auto_log"], reminders: ["grace_min"], sync_pebble: ["base_url"], finalise: ["days"], track_guard: ["last_fired"] };
const EMPTY_CONFIG_ROUTINES = new Set(["evening", "dinner", "insights", "weekly", "sync_garmin",
  "lifehub_insights", "journal_summary", "about_reflection", "meal_week"]);
const isRecord = (value: unknown): value is Record<string, unknown> => Boolean(value) && typeof value === "object" && !Array.isArray(value);
const isDay = (value: unknown): value is string => typeof value === "string" && /^\d{4}-\d{2}-\d{2}$/.test(value)
  && new Date(`${value}T00:00:00Z`).toISOString().slice(0, 10) === value;

export function routineScheduleText(row: Pick<HealthRoutine, "at_time" | "weekday" | "delivery">): string {
  const time = row.at_time ? row.at_time.slice(0, 5) : "";
  const weekday = row.weekday === null || row.weekday === undefined ? "" : WEEKDAY_NAMES[row.weekday] ?? `Day ${row.weekday}`;
  return `${[weekday, time].filter(Boolean).join(" ") || "Interval"} · ${row.delivery}`;
}
export function routineConfigSummary(config: Record<string, unknown> | null | undefined): string {
  const entries = Object.entries(isRecord(config) ? config : {});
  if (!entries.length) return "—";
  return truncateText(entries.map(([key, value]) => `${key}: ${typeof value === "string" ? value : JSON.stringify(value) ?? String(value)}`).join(" · "), 100);
}
export function toRoutineDraft(row: HealthRoutine): RoutineDraft {
  return { enabled: row.enabled, at_time: row.at_time ? row.at_time.slice(0, 5) : "",
    weekday: row.weekday === null || row.weekday === undefined ? "" : String(row.weekday),
    delivery: row.delivery, configText: JSON.stringify(row.config ?? {}), version: row.version };
}
export function routineDirty(baseline: RoutineDraft, draft: RoutineDraft): boolean {
  return (Object.keys(draft) as (keyof RoutineDraft)[]).some(key => key !== "version" && draft[key] !== baseline[key]);
}

/** Mirrors the backend's per-routine config models (models.ROUTINE_CONFIG) before the PUT. */
export function validateRoutineConfig(routine: HealthRoutine["routine"], config: unknown): string {
  if (!isRecord(config)) return "Config must be a JSON object.";
  const allowed = CONFIG_KEYS[routine] ?? [];
  for (const key of Object.keys(config)) {
    if (!allowed.includes(key)) {
      return EMPTY_CONFIG_ROUTINES.has(routine)
        ? `${routineLabel(routine)} has no settings.` : `${routineLabel(routine)} has no setting called ${key}.`;
    }
  }
  const value = config.last_weighin_at;
  if (routine === "morning" && value !== null && value !== undefined
      && (typeof value !== "string" || !/(Z|[+-]\d{2}:\d{2})$/.test(value) || Number.isNaN(Date.parse(value)))) {
    return "last_weighin_at must be an ISO timestamp with a timezone.";
  }
  if (routine === "cycle" && "auto_log" in config && typeof config.auto_log !== "boolean") return "auto_log must be true or false.";
  if (routine === "reminders" && "grace_min" in config && (!Number.isInteger(config.grace_min) || (config.grace_min as number) < 0))
    return "grace_min must be a whole number of minutes (0 or more).";
  if (routine === "sync_pebble" && "base_url" in config && (typeof config.base_url !== "string" || config.base_url.length > 255))
    return "base_url must be a URL up to 255 characters.";
  if (routine === "finalise" && "days" in config && (!Number.isInteger(config.days) || (config.days as number) < 1))
    return "days must be a whole number of at least 1.";
  if (routine === "track_guard" && "last_fired" in config
      && (!isRecord(config.last_fired) || Object.values(config.last_fired).some(day => !isDay(day))))
    return "last_fired must map finding ids to YYYY-MM-DD dates.";
  return "";
}

export function parseRoutineConfigText(routine: HealthRoutine["routine"], text: string): { config: Record<string, unknown> | null; error: string } {
  const trimmed = text.trim();
  if (!trimmed) return { config: {}, error: "" };
  let value: unknown;
  try { value = JSON.parse(trimmed); } catch { return { config: null, error: "Config must be valid JSON." }; }
  const error = validateRoutineConfig(routine, value);
  return error ? { config: null, error } : { config: value as Record<string, unknown>, error: "" };
}
export function parseRoutineDraft(routine: HealthRoutine["routine"], draft: RoutineDraft): { config?: Record<string, unknown>; errors: RoutineFieldErrors } {
  const errors: RoutineFieldErrors = {};
  if (draft.at_time.trim() && !/^([01]\d|2[0-3]):[0-5]\d(:[0-5]\d)?$/.test(draft.at_time.trim())) errors.at_time = "Time must be HH:MM.";
  if (draft.weekday !== "" && !/^[0-6]$/.test(draft.weekday)) errors.weekday = "Weekday must be Monday (0) to Sunday (6).";
  if (!["notify", "inbox", "silent"].includes(draft.delivery)) errors.delivery = "Choose notify, inbox or silent.";
  const parsed = parseRoutineConfigText(routine, draft.configText);
  if (parsed.error) errors.config = parsed.error;
  return { config: parsed.config ?? undefined, errors };
}

export function routinePatch(baseline: RoutineDraft, draft: RoutineDraft, config: Record<string, unknown> | undefined): RoutineUpdate {
  const patch: RoutineUpdate = { version: baseline.version };
  const changed = (key: keyof RoutineDraft) => draft[key] !== baseline[key];
  if (changed("enabled")) patch.enabled = draft.enabled;
  if (changed("at_time")) patch.at_time = draft.at_time.trim() || null;
  if (changed("weekday")) patch.weekday = draft.weekday === "" ? null : Number(draft.weekday);
  if (changed("delivery")) patch.delivery = draft.delivery;
  if (changed("configText")) patch.config = config ?? {};
  return patch;
}

export function mergeRoutineConflict(baseline: RoutineDraft, draft: RoutineDraft, latest: HealthRoutine) {
  const next = toRoutineDraft(latest), merged = { ...next };
  for (const key of Object.keys(next) as (keyof RoutineDraft)[])
    if (key !== "version" && draft[key] !== baseline[key]) Object.assign(merged, { [key]: draft[key] });
  return { draft: merged, baseline: next };
}
export function mapRoutineProblem(error: unknown): { message: string; fields: RoutineFieldErrors } {
  const message = healthProblemLine(error), fields: RoutineFieldErrors = {}, lower = message.toLowerCase();
  const pairs: Array<[string, keyof RoutineFieldErrors]> = [["config", "config"], ["weekday", "weekday"],
    ["delivery", "delivery"], ["at_time", "at_time"], ["time", "at_time"], ["enabled", "enabled"]];
  for (const [word, field] of pairs) if (lower.includes(word)) { fields[field] = message; break; }
  return { message, fields };
}
export function mergeRoutines(rows: readonly HealthRoutine[], summaries: readonly RoutineSummary[] | null | undefined): RoutineRow[] {
  const due = new Map((Array.isArray(summaries) ? summaries : []).map(item => [item.routine, item.next_due ?? null]));
  return (Array.isArray(rows) ? rows : []).map(row => ({ ...row, next_due: due.get(row.routine) ?? null }));
}
export type RoutinesLoad = { routines?: RoutineRow[]; problem: string; overviewProblem: string };
export async function loadRoutinesTabData(request: Request, person?: string | null, errors?: (error: unknown) => void): Promise<RoutinesLoad> {
  const [routines, overview] = await Promise.allSettled([request<HealthRoutine[]>(healthPath(person, "/health/routines")),
    request<HealthOverview>(healthPath(person, "/health/overview"))]);
  const report = (error: unknown) => { if (error instanceof APIError && error.status === 401) errors?.(error); };
  if (routines.status === "rejected") report(routines.reason);
  if (overview.status === "rejected") report(overview.reason);
  const summaries = overview.status === "fulfilled" ? overview.value.routines : [];
  return { routines: routines.status === "fulfilled" ? mergeRoutines(routines.value, summaries) : undefined,
    problem: routines.status === "rejected" ? healthProblemLine(routines.reason) : "",
    overviewProblem: overview.status === "rejected" ? healthProblemLine(overview.reason) : "" };
}

export type SaveRoutineResult =
  | { ok: true; row: HealthRoutine; draft: RoutineDraft; baseline: RoutineDraft; status: string }
  | { ok: false; error: unknown; message: string; fields: RoutineFieldErrors; conflict: boolean;
      notice?: string; row?: HealthRoutine; draft?: RoutineDraft; baseline?: RoutineDraft };

export async function saveRoutineDraft({ request, row, baseline, draft, person }: {
  request: Request; row: HealthRoutine; baseline: RoutineDraft; draft: RoutineDraft; person?: string | null;
}): Promise<SaveRoutineResult> {
  const parsed = parseRoutineDraft(row.routine, draft);
  if (Object.keys(parsed.errors).length)
    return { ok: false, error: null, message: "Check the highlighted fields.", fields: parsed.errors, conflict: false };
  const patch = routinePatch(baseline, draft, parsed.config);
  if (Object.keys(patch).length <= 1) return { ok: true, row, draft: baseline, baseline, status: "No changes to save." };
  try {
    const saved = await request<HealthRoutine>(healthPath(person, `/health/routines/${encodeURIComponent(row.routine)}`), patch, "PUT");
    const next = toRoutineDraft(saved);
    return { ok: true, row: saved, draft: next, baseline: next, status: "Saved." };
  } catch (error) {
    const mapped = mapRoutineProblem(error);
    if (!isConflict(error)) return { ok: false, error, message: mapped.message, fields: mapped.fields, conflict: false };
    try {
      const rows = await request<HealthRoutine[]>(healthPath(person, "/health/routines"));
      const latest = Array.isArray(rows) ? rows.find(item => item.routine === row.routine) : undefined;
      if (!latest) return { ok: false, error, message: conflictMessage(error), fields: {}, conflict: true };
      const merged = mergeRoutineConflict(baseline, draft, latest);
      return { ok: false, error, message: mapped.message, fields: {}, conflict: true,
        notice: "Changed elsewhere. The latest version was loaded and your edits were kept; review and save again.",
        row: latest, draft: merged.draft, baseline: merged.baseline };
    } catch { return { ok: false, error, message: mapped.message, fields: {}, conflict: true }; }
  }
}

function runTone(status: string): "ok" | "warn" | "bad" | "info" {
  return status === "ok" ? "ok" : status === "failed" ? "bad" : status === "running" ? "info" : "warn";
}

export type RoutineEditorProps = { routine: HealthRoutine["routine"]; draft: RoutineDraft; fields?: RoutineFieldErrors;
  problem?: string; notice?: string; saving?: boolean; onChange: (patch: Partial<RoutineDraft>) => void;
  onSave: () => void; onCancel: () => void };
export function RoutineEditor({ routine, draft, fields = {}, problem = "", notice = "", saving = false,
  onChange, onSave, onCancel }: RoutineEditorProps) {
  return <Card title={`Edit ${routineLabel(routine)}`}
    description="Time, weekday and delivery drive the schedule; config is validated against the routine's settings.">
    {notice && <StatusMessage tone="warn">{notice}</StatusMessage>}
    <Toggle label="Enabled" checked={draft.enabled} disabled={saving}
      hint="Off pauses this routine. Turn it back on to resume." onChange={enabled => onChange({ enabled })} />
    <Field label="Time" error={fields.at_time} hint="HH:MM in your timezone; leave blank for interval routines.">
      <input type="time" value={draft.at_time} disabled={saving} onChange={event => onChange({ at_time: event.target.value })} />
    </Field>
    <SelectField label="Weekday" value={draft.weekday} options={ROUTINE_WEEKDAYS} disabled={saving}
      error={fields.weekday} onChange={weekday => onChange({ weekday })} />
    <SelectField label="Delivery" value={draft.delivery} options={DELIVERY_OPTIONS} disabled={saving}
      error={fields.delivery} onChange={delivery => onChange({ delivery: delivery as Delivery })} />
    <Field label="Config (JSON)" error={fields.config} hint={CONFIG_HINTS[routine] ?? "A JSON object; empty means {}."}>
      <textarea rows={3} value={draft.configText} disabled={saving} onChange={event => onChange({ configText: event.target.value })} />
    </Field>
    {problem && <StatusMessage tone="error">{problem}</StatusMessage>}
    <div className="button-line"><Button variant="primary" busy={saving} onClick={onSave}>Save routine</Button>
      <Button variant="link" disabled={saving} onClick={onCancel}>Cancel</Button></div>
  </Card>;
}

export type RoutinesViewProps = { rows?: readonly RoutineRow[]; loading?: boolean; problem?: string;
  overviewProblem?: string; dryRun?: boolean; onDryRun?: (value: boolean) => void; onRefresh?: () => void;
  editing?: string | null; draft?: RoutineDraft | null; fields?: RoutineFieldErrors; editProblem?: string;
  editNotice?: string; saving?: boolean; onEdit?: (routine: string) => void; onCancelEdit?: () => void;
  onChangeDraft?: (patch: Partial<RoutineDraft>) => void; onSave?: () => void; running?: string | null;
  notice?: RoutineRunNotice | null; runProblem?: string; onRun?: (routine: string) => void; rowNotice?: string };
export function RoutinesView({
  rows = [], loading = false, problem = "", overviewProblem = "", dryRun = false, onDryRun, onRefresh,
  editing = null, draft = null, fields = {}, editProblem = "", editNotice = "", saving = false,
  onEdit, onCancelEdit, onChangeDraft, onSave, running = null, notice = null, runProblem = "", onRun, rowNotice = "",
}: RoutinesViewProps) {
  const loc = locale(), format = { locale: loc.region, timeZone: loc.timezone };
  if (loading && rows.length === 0) return <Card title="Routines"><p className="helper" role="status">Loading routines…</p></Card>;
  if (problem && rows.length === 0) return <Card title="Routines"><StatusMessage tone="error">
    Could not load routines: {problem} {onRefresh && <Button onClick={onRefresh}>Try again</Button>}
  </StatusMessage></Card>;
  const editingRow = editing ? rows.find(row => row.routine === editing) : undefined;
  return <>
    <Card title="Routines" description="Hale's scheduled routines: schedule, delivery, last run and next due."
      actions={<span className="button-line">
        <Toggle label="Dry run" checked={dryRun} onChange={value => onDryRun?.(value)}
          hint="Preview the next run without logging or sending." />
        <Button busy={loading} onClick={onRefresh}>Refresh</Button>
      </span>}>
      {problem && <StatusMessage tone="error">{problem}</StatusMessage>}
      {overviewProblem && <StatusMessage tone="warn">Next due unavailable: {overviewProblem}</StatusMessage>}
      {rowNotice && <StatusMessage tone="ok">{rowNotice}</StatusMessage>}
      {runProblem && <StatusMessage tone="error">{runProblem}</StatusMessage>}
      {notice && <StatusMessage tone={notice.status === "ok" ? "ok" : "warn"}>
        {dryRun ? "Dry run" : "Ran"} {routineLabel(notice.routine)}: {routineStatusLabel(notice.status) || notice.status}
        {notice.preview && <span className="reply"><p>{notice.preview}</p></span>}
      </StatusMessage>}
      {loading && rows.length > 0 && <p className="helper" role="status">Refreshing…</p>}
      {rows.length === 0
        ? <EmptyState title="No routines yet">Routines appear here once your health profile exists.</EmptyState>
        : <DataTable rows={rows} rowKey={row => row.routine} columns={[
          { key: "routine", header: "Routine", render: row => <>
            <strong>{routineLabel(row.routine)}</strong>{!row.enabled && <> <Badge>Paused</Badge></>}
            {row.last_error && <small className="field-hint">{truncateText(row.last_error, 120)}</small>}
          </> },
          { key: "schedule", header: "Schedule", render: row => <>
            {routineScheduleText(row)}
            <small className="field-hint">Config: {routineConfigSummary(row.config)}</small>
          </> },
          { key: "last", header: "Last run", render: row => <>
            <Badge tone={row.last_status ? runTone(row.last_status) : "muted"}>
              {routineStatusLabel(row.last_status) || "Never"}</Badge>
            <small className="field-hint">{row.last_run_at ? formatDateTime(row.last_run_at, format) : "No runs yet"}
              {row.failures > 0 ? ` · ${row.failures} failure${row.failures === 1 ? "" : "s"}` : ""}</small>
          </> },
          { key: "next", header: "Next due", render: row =>
            formatNextDue({ next_due: row.next_due, enabled: row.enabled }, format) },
          { key: "actions", header: "", align: "end", render: row => <span className="button-line">
            <Button aria-label={`Edit ${routineLabel(row.routine)}`} disabled={saving && editing === row.routine}
              onClick={() => onEdit?.(row.routine)}>Edit</Button>
            <Button busy={running === row.routine} disabled={Boolean(running) && running !== row.routine}
              aria-label={`Run ${routineLabel(row.routine)} now`} onClick={() => onRun?.(row.routine)}>Run now</Button>
          </span> },
        ]} />}
    </Card>
    {editing && draft && <RoutineEditor routine={editing as HealthRoutine["routine"]} draft={draft} fields={fields}
      problem={editProblem} notice={editNotice} saving={saving}
      onChange={patch => onChangeDraft?.(patch)} onSave={() => onSave?.()} onCancel={() => onCancelEdit?.()} />}
    {editingRow && !editingRow.enabled && <p className="helper">This routine is paused; turn Enabled on and save to resume it.</p>}
  </>;
}

export function HealthRoutinesTab({ request, errors, person }: PageProps & { person?: string }) {
  const [rows, setRows] = useState<RoutineRow[]>([]), [loading, setLoading] = useState(true);
  const [problem, setProblem] = useState(""), [overviewProblem, setOverviewProblem] = useState("");
  const [dryRun, setDryRun] = useState(false), [running, setRunning] = useState<string | null>(null);
  const [notice, setNotice] = useState<RoutineRunNotice | null>(null);
  const [runProblem, setRunProblem] = useState(""), [rowNotice, setRowNotice] = useState("");
  const [editing, setEditing] = useState<string | null>(null);
  const [draft, setDraft] = useState<RoutineDraft | null>(null), [baseline, setBaseline] = useState<RoutineDraft | null>(null);
  const [fields, setFields] = useState<RoutineFieldErrors>({}), [saving, setSaving] = useState(false);
  const [editProblem, setEditProblem] = useState(""), [editNotice, setEditNotice] = useState("");

  const load = useCallback(async () => {
    setLoading(true); setProblem(""); setOverviewProblem("");
    const result = await loadRoutinesTabData(request, person, errors);
    if (result.routines) setRows(result.routines);
    setProblem(result.problem); setOverviewProblem(result.overviewProblem);
    if (result.routines) {
      setEditing(current => {
        if (!current) return current;
        const row = result.routines?.find(item => item.routine === current);
        return row ? current : null;
      });
    }
    setLoading(false);
  }, [request, errors, person]);

  useEffect(() => { void load(); }, [load]);
  const dirty = Boolean(draft && baseline && routineDirty(baseline, draft));
  useLeaveGuard(Boolean(editing && dirty && !saving), "You have unsaved routine changes. Leave this page?");

  function edit(routine: string) {
    const row = rows.find(item => item.routine === routine);
    if (!row) return;
    const next = toRoutineDraft(row);
    setEditing(routine); setDraft({ ...next }); setBaseline(next);
    setFields({}); setEditProblem(""); setEditNotice(""); setRowNotice("");
  }

  function change(patch: Partial<RoutineDraft>) {
    setDraft(current => current ? { ...current, ...patch } : current);
    setFields(current => {
      const next = { ...current };
      for (const key of Object.keys(patch)) delete next[key as keyof RoutineFieldErrors];
      return next;
    });
    setEditProblem(""); setEditNotice("");
  }

  async function save() {
    if (!editing || !draft || !baseline || saving) return;
    const row = rows.find(item => item.routine === editing);
    if (!row) return;
    setSaving(true); setEditProblem(""); setEditNotice("");
    const result = await saveRoutineDraft({ request, row, baseline, draft, person });
    if (result.ok) {
      setRows(current => current.map(item => item.routine === row.routine
        ? { ...result.row, next_due: item.next_due } : item));
      setEditing(null); setDraft(null); setBaseline(null); setFields({});
      setRowNotice(`${routineLabel(row.routine)}: ${result.status}`);
    } else {
      if (result.error instanceof APIError && result.error.status === 401) errors(result.error);
      setEditProblem(result.message); setFields(result.fields);
      if (result.notice) setEditNotice(result.notice);
      if (result.row) setRows(current => current.map(item => item.routine === row.routine
        ? { ...result.row!, next_due: item.next_due } : item));
      if (result.draft) setDraft(result.draft);
      if (result.baseline) setBaseline(result.baseline);
    }
    setSaving(false);
  }

  async function run(routine: string) {
    if (running) return;
    setRunning(routine); setRunProblem(""); setNotice(null); setRowNotice("");
    try {
      const result = await runRoutineNow(request, routine, dryRun, person);
      setNotice({ routine, status: result.status as RoutineRunStatus, preview: result.preview_md });
      if (!dryRun) await load();
    } catch (error) {
      if (error instanceof APIError && error.status === 401) errors(error);
      setRunProblem(healthProblemLine(error));
    } finally { setRunning(null); }
  }

  return <RoutinesView rows={rows} loading={loading} problem={problem} overviewProblem={overviewProblem}
    dryRun={dryRun} onDryRun={value => { setDryRun(value); setNotice(null); }} onRefresh={() => void load()}
    editing={editing} draft={draft} fields={fields} editProblem={editProblem} editNotice={editNotice} saving={saving}
    onEdit={edit} onCancelEdit={() => { setEditing(null); setDraft(null); setBaseline(null); setFields({});
      setEditProblem(""); setEditNotice(""); }}
    onChangeDraft={change} onSave={() => void save()} running={running} notice={notice} runProblem={runProblem}
    onRun={routine => void run(routine)} rowNotice={rowNotice} />;
}
