// Health › Profile & targets (08 §8.3): one SaveBar over two backends. Biflok fields stay in
// Biflok; coach tone, reply length and the HealthHub targets/flags go to HealthHub too.
// PUT /health/profile is optimistic: 409 reloads the latest row and keeps edits; 422 maps inline.
import { useCallback, useEffect, useState } from "react";
import { APIError, type PageProps, type Request } from "../../lib/api";
import { conflictMessage, errorMessage, goalDirection, isConflict, targetRateWording } from "../../lib/health-view";
import type {
  CoachTone, GoalEntry, HealthHubProfile, HealthProfileUpdate, HealthProfileView, ReplyLength,
} from "../../lib/health-types";
import { healthPath } from "./overview";
import { locale } from "../../lib/locale";
import { Link, pathFor, useLeaveGuard } from "../../lib/router";
import { Button, Card, Field, NumberField, SaveBar, SelectField, StatusMessage, TextField, Toggle } from "../../ui";

export type ProfileDraft = {
  enabled: boolean; partner_person_key: string; matrix_room: string; coach_tone: CoachTone;
  reply_length: ReplyLength; share_with_partner: boolean; quiet_start: string; quiet_end: string;
  notes: string; want_morning_brief: boolean | null; want_evening_review: boolean | null;
  kcal_target: number | null; protein_floor_g: number | null; goal_weight_kg: number | null;
  target_rate_kg_wk: number | null; version: number;
};
export type ProfileFieldErrors = Partial<Record<keyof ProfileDraft | "quiet", string>>;
const TONES: Array<{ value: CoachTone; label: string }> = [
  { value: "gentle", label: "Gentle" }, { value: "balanced", label: "Balanced" }, { value: "direct", label: "Direct" },
];
const LENGTHS: Array<{ value: ReplyLength; label: string }> = [
  { value: "short", label: "Short" }, { value: "normal", label: "Normal" }, { value: "detailed", label: "Detailed" },
];
const clock = (value: string | null | undefined): string => value ? value.slice(0, 5) : "";

export function toProfileDraft(view: HealthProfileView): ProfileDraft {
  const hh = view.healthhub;
  return {
    enabled: view.enabled, partner_person_key: view.partner_person_key ?? "", matrix_room: view.matrix_room ?? "",
    coach_tone: hh?.coach_tone ?? view.coach_tone, reply_length: hh?.reply_length ?? view.reply_length,
    share_with_partner: view.share_with_partner,
    quiet_start: clock(view.quiet_start), quiet_end: clock(view.quiet_end), notes: view.notes ?? "",
    want_morning_brief: hh?.want_morning_brief ?? null, want_evening_review: hh?.want_evening_review ?? null,
    kcal_target: hh?.kcal_target ?? null, protein_floor_g: hh?.protein_floor_g ?? null,
    goal_weight_kg: hh?.goal_weight_kg ?? null, target_rate_kg_wk: hh?.target_rate_kg_wk ?? null,
    version: view.version,
  };
}

export function profileDirty(baseline: ProfileDraft, draft: ProfileDraft): boolean {
  return (Object.keys(draft) as (keyof ProfileDraft)[]).some(key => key !== "version" && draft[key] !== baseline[key]);
}

/** Only changed fields go in the PUT, so untouched values never overwrite another change. */
export function profilePatch(baseline: ProfileDraft, draft: ProfileDraft): HealthProfileUpdate {
  const patch: HealthProfileUpdate = { version: baseline.version };
  const changed = (key: keyof ProfileDraft) => draft[key] !== baseline[key];
  if (changed("enabled")) patch.enabled = draft.enabled;
  if (changed("partner_person_key")) patch.partner_person_key = draft.partner_person_key.trim() || null;
  if (changed("matrix_room")) patch.matrix_room = draft.matrix_room.trim() || null;
  if (changed("coach_tone")) patch.coach_tone = draft.coach_tone;
  if (changed("reply_length")) patch.reply_length = draft.reply_length;
  if (changed("share_with_partner")) patch.share_with_partner = draft.share_with_partner;
  if (changed("quiet_start")) patch.quiet_start = draft.quiet_start || null;
  if (changed("quiet_end")) patch.quiet_end = draft.quiet_end || null;
  if (changed("notes")) patch.notes = draft.notes;
  if (changed("want_morning_brief")) patch.want_morning_brief = draft.want_morning_brief;
  if (changed("want_evening_review")) patch.want_evening_review = draft.want_evening_review;
  if (changed("kcal_target")) patch.kcal_target = draft.kcal_target;
  if (changed("protein_floor_g")) patch.protein_floor_g = draft.protein_floor_g;
  if (changed("goal_weight_kg")) patch.goal_weight_kg = draft.goal_weight_kg;
  if (changed("target_rate_kg_wk")) patch.target_rate_kg_wk = draft.target_rate_kg_wk;
  return patch;
}

/** A 409 reloads the latest row; fields the user changed keep their draft, the rest take the latest. */
export function mergeProfileConflict(baseline: ProfileDraft, draft: ProfileDraft, latest: HealthProfileView) {
  const next = toProfileDraft(latest), merged = { ...next };
  for (const key of Object.keys(next) as (keyof ProfileDraft)[]) {
    if (key !== "version" && draft[key] !== baseline[key]) Object.assign(merged, { [key]: draft[key] });
  }
  return { draft: merged, baseline: next };
}

const SEX: Record<string, "female" | "male"> = {
  male: "male", man: "male", m: "male", female: "female", woman: "female", f: "female",
};
function ageOn(birthdate: string, now: Date): number | null {
  const born = new Date(birthdate);
  if (Number.isNaN(born.getTime())) return null;
  let age = now.getFullYear() - born.getFullYear();
  const before = now.getMonth() < born.getMonth() || (now.getMonth() === born.getMonth() && now.getDate() < born.getDate());
  if (before) age -= 1;
  return age >= 0 && age <= 120 ? age : null;
}

/** 07 §7.1: never below BMR x 1.1 and never below 1500 (men) / 1300 (women). */
export function safeKcalFloor(profile: HealthHubProfile | null | undefined, now: Date = new Date()): number | null {
  if (!profile) return null;
  const sex = SEX[String(profile.sex ?? "").trim().toLowerCase()];
  const age = profile.birthdate ? ageOn(profile.birthdate, now) : null;
  if (!sex || age === null || typeof profile.height_cm !== "number" || typeof profile.start_weight_kg !== "number") return null;
  const bmr = 10 * profile.start_weight_kg + 6.25 * profile.height_cm - 5 * age + (sex === "male" ? 5 : -161);
  return Math.ceil(Math.max(sex === "female" ? 1300 : 1500, bmr * 1.1));
}

export function hasActiveGainGoal(goals: readonly GoalEntry[] | null | undefined): boolean {
  return (goals ?? []).some(goal => goal.status === "active" && goal.metric === "weight_kg" && goalDirection(goal) === "increase");
}

export function validateProfileDraft(draft: ProfileDraft, healthhub: HealthHubProfile | null,
  options: { baseline?: ProfileDraft; gainGoalActive?: boolean; now?: Date } = {}): ProfileFieldErrors {
  const errors: ProfileFieldErrors = {};
  const changed = (key: keyof ProfileDraft) => !options.baseline || draft[key] !== options.baseline[key];
  if (changed("protein_floor_g") && draft.protein_floor_g !== null && draft.protein_floor_g < 0) {
    errors.protein_floor_g = "Protein floor cannot be negative.";
  }
  if (changed("goal_weight_kg") && draft.goal_weight_kg !== null && (draft.goal_weight_kg < 25 || draft.goal_weight_kg > 300)) {
    errors.goal_weight_kg = "Goal weight must be between 25 and 300 kg.";
  }
  if (changed("kcal_target") && draft.kcal_target !== null) {
    if (!(draft.kcal_target > 0)) errors.kcal_target = "Calorie target must be a positive number of calories.";
    else {
      const floor = safeKcalFloor(healthhub, options.now);
      if (floor === null) {
        errors.kcal_target = "Calorie target needs HealthHub sex, birthdate, height and start weight "
          + "to check the safe floor (never below BMR x 1.1, and never below 1500 for men or 1300 for women).";
      } else if (draft.kcal_target < floor) {
        errors.kcal_target = `Calorie target ${draft.kcal_target} is below the safe floor of ${floor} kcal/day `
          + "(never below BMR x 1.1, and never below 1500 for men or 1300 for women).";
      }
    }
  }
  if (changed("target_rate_kg_wk") && draft.target_rate_kg_wk !== null && draft.target_rate_kg_wk < 0 && !options.gainGoalActive) {
    errors.target_rate_kg_wk = "A negative rate means gaining weight and is refused unless you have an active weight-gain goal.";
  }
  return errors;
}

const FIELD_WORDS: Array<[string, keyof ProfileDraft | "quiet"]> = [
  ["kcal", "kcal_target"], ["calorie", "kcal_target"], ["protein", "protein_floor_g"],
  ["target_rate", "target_rate_kg_wk"], ["kg per week", "target_rate_kg_wk"], ["goal_weight", "goal_weight_kg"],
  ["goal weight", "goal_weight_kg"], ["partner", "partner_person_key"], ["matrix", "matrix_room"],
  ["quiet", "quiet"], ["notes", "notes"],
];

export function isVersionConflict(error: unknown): boolean {
  return isConflict(error) && /changed since|version/i.test(errorMessage(error));
}

export function profileErrorText(error: unknown): string {
  const base = isVersionConflict(error) ? conflictMessage(error) : errorMessage(error);
  const trace = error instanceof APIError && error.traceId ? ` (trace ${error.traceId})` : "";
  return `${base}${trace}`;
}

export function clearProfileFieldErrors(fields: ProfileFieldErrors, patch: Partial<ProfileDraft>): ProfileFieldErrors {
  const next = { ...fields };
  for (const key of Object.keys(patch)) {
    delete next[key as keyof ProfileDraft];
    if (key === "quiet_start" || key === "quiet_end") delete next.quiet;
  }
  return next;
}

export type ProfileLoad = {
  profile?: HealthProfileView; gainGoalActive: boolean; goalsProblem: string; problem: string;
};

export async function loadProfileTabData(request: Request, person?: string | null,
  errors?: (error: unknown) => void): Promise<ProfileLoad> {
  const [profile, goals] = await Promise.allSettled([
    request<HealthProfileView>(healthPath(person, "/health/profile")),
    request<GoalEntry[]>(healthPath(person, "/health/goals")),
  ]);
  const report = (error: unknown) => { if (error instanceof APIError && error.status === 401) errors?.(error); };
  if (profile.status === "rejected") report(profile.reason);
  if (goals.status === "rejected") report(goals.reason);
  return {
    profile: profile.status === "fulfilled" ? profile.value : undefined,
    gainGoalActive: goals.status === "fulfilled" && hasActiveGainGoal(goals.value),
    goalsProblem: goals.status === "rejected" ? profileErrorText(goals.reason) : "",
    problem: profile.status === "rejected" ? profileErrorText(profile.reason) : "",
  };
}

export function mapProfileProblem(error: unknown): { message: string; fields: ProfileFieldErrors } {
  const message = profileErrorText(error), fields: ProfileFieldErrors = {}, lower = message.toLowerCase();
  for (const [word, field] of FIELD_WORDS) {
    if (!lower.includes(word)) continue;
    fields[field] = message;
    if (field === "quiet") { fields.quiet_start = message; fields.quiet_end = message; }
    break;
  }
  return { message, fields };
}

export type SaveProfileResult =
  | { ok: true; view: HealthProfileView; draft: ProfileDraft; baseline: ProfileDraft; status: string }
  | { ok: false; error: unknown; message: string; fields: ProfileFieldErrors; conflict: boolean;
      notice?: string; view?: HealthProfileView; draft?: ProfileDraft; baseline?: ProfileDraft };

export async function saveProfileDraft({ request, view, baseline, draft, gainGoalActive = false, now = new Date(),
  person }: {
  request: Request; view: HealthProfileView; baseline: ProfileDraft; draft: ProfileDraft;
  gainGoalActive?: boolean; now?: Date; person?: string | null;
}): Promise<SaveProfileResult> {
  const fields = validateProfileDraft(draft, view.healthhub, { baseline, gainGoalActive, now });
  if (Object.keys(fields).length) return { ok: false, error: null, message: "Check the highlighted fields.", fields, conflict: false };
  const patch = profilePatch(baseline, draft);
  if (Object.keys(patch).length <= 1) return { ok: true, view, draft: baseline, baseline, status: "No changes to save." };
  try {
    const saved = await request<HealthProfileView>(healthPath(person, "/health/profile"), patch, "PUT");
    // A Biflok-only PUT returns healthhub: null because it did not call HealthHub; keep the view we had.
    const nextView: HealthProfileView = { ...saved, healthhub: saved.healthhub ?? view.healthhub };
    const next = toProfileDraft(nextView);
    return { ok: true, view: nextView, draft: next, baseline: next, status: "Saved." };
  } catch (error) {
    const mapped = mapProfileProblem(error);
    if (!isVersionConflict(error)) return { ok: false, error, message: mapped.message, fields: mapped.fields, conflict: false };
    try {
      const latest = await request<HealthProfileView>(healthPath(person, "/health/profile"));
      const merged = mergeProfileConflict(baseline, draft, latest);
      return {
        ok: false, error, message: mapped.message, fields: {}, conflict: true,
        notice: "Changed elsewhere. The latest version was loaded and your edits were kept; review and save again.",
        view: latest, draft: merged.draft, baseline: merged.baseline,
      };
    } catch {
      return { ok: false, error, message: mapped.message, fields: {}, conflict: true };
    }
  }
}

export type ProfileEditorProps = {
  view: HealthProfileView; draft: ProfileDraft; baseline: ProfileDraft; fields?: ProfileFieldErrors;
  problem?: string; notice?: string; goalsProblem?: string; status?: string; saving?: boolean;
  onChange: (patch: Partial<ProfileDraft>) => void; onSave: () => void; onDiscard: () => void;
};

export function ProfileEditor({
  view, draft, baseline, fields = {}, problem = "", notice = "", goalsProblem = "", status = "", saving = false,
  onChange, onSave, onDiscard,
}: ProfileEditorProps) {
  const loc = locale(), hh = view.healthhub, locked = hh === null || saving;
  return <Card title="Profile & targets"
    description="Biflok and HealthHub settings for how Hale coaches you. Changes to HealthHub fields sync to HealthHub.">
    <Field label="Person"><input value={view.person_key} readOnly /></Field>
    {hh ? <StatusMessage tone="ok">Connected to HealthHub{view.healthhub_subject ? ` as ${view.healthhub_subject}` : ""}.</StatusMessage>
      : <StatusMessage tone="warn">HealthHub is not connected.{" "}
        <Link to={pathFor("me.accounts")}>Connect it under Connected accounts</Link> to load these fields and change targets.
      </StatusMessage>}
    {notice && <StatusMessage tone="warn">{notice}</StatusMessage>}
    {goalsProblem && <StatusMessage tone="warn">Could not check active weight-gain goals: {goalsProblem}</StatusMessage>}
    <h3>Biflok profile</h3>
    <Toggle label="Health coaching on" checked={draft.enabled} disabled={saving}
      hint="Off keeps your data but pauses Hale's routines." onChange={enabled => onChange({ enabled })} />
    <SelectField label="Coach tone" value={draft.coach_tone} options={TONES} disabled={locked}
      hint="Saved to both Biflok and HealthHub." onChange={value => onChange({ coach_tone: value as CoachTone })} />
    <SelectField label="Reply length" value={draft.reply_length} options={LENGTHS} disabled={locked}
      hint="Saved to both Biflok and HealthHub." onChange={value => onChange({ reply_length: value as ReplyLength })} />
    <Field label="Quiet hours start" error={fields.quiet_start ?? fields.quiet}><input type="time" value={draft.quiet_start}
      disabled={saving} onChange={event => onChange({ quiet_start: event.target.value })} /></Field>
    <Field label="Quiet hours end" error={fields.quiet_end ?? fields.quiet}><input type="time" value={draft.quiet_end}
      disabled={saving} onChange={event => onChange({ quiet_end: event.target.value })} /></Field>
    <Toggle label="Share with partner by default" checked={draft.share_with_partner} disabled={saving}
      hint="New facts and documents default to partner-visible when on." onChange={share_with_partner => onChange({ share_with_partner })} />
    <TextField label="Partner person key" value={draft.partner_person_key} maxLength={128} disabled={saving}
      error={fields.partner_person_key} hint="The household person whose shared health data you can read. Leave blank for none."
      onChange={partner_person_key => onChange({ partner_person_key })} />
    <TextField label="Health Matrix room id" value={draft.matrix_room} maxLength={255} disabled={saving}
      error={fields.matrix_room} hint="The room Hale answers health chat in for you." onChange={matrix_room => onChange({ matrix_room })} />
    <Field label="How I want to be coached" hint="Notes Hale reads for your coaching." error={fields.notes}>
      <textarea rows={3} maxLength={2000} value={draft.notes} disabled={saving} onChange={event => onChange({ notes: event.target.value })} />
    </Field>
    <h3>HealthHub profile</h3>
    {!hh && <p className="helper">Connect HealthHub under Connected accounts to edit the fields below.</p>}
    <Toggle label="Morning brief" checked={draft.want_morning_brief ?? false} disabled={locked}
      onChange={want_morning_brief => onChange({ want_morning_brief })} />
    <Toggle label="Evening review" checked={draft.want_evening_review ?? false} disabled={locked}
      onChange={want_evening_review => onChange({ want_evening_review })} />
    <NumberField label="Calorie target (kcal)" value={draft.kcal_target} min={0} step={1} disabled={locked}
      error={fields.kcal_target} onChange={kcal_target => onChange({ kcal_target })} />
    <NumberField label="Protein floor (g)" value={draft.protein_floor_g} min={0} step={1} disabled={locked}
      error={fields.protein_floor_g} onChange={protein_floor_g => onChange({ protein_floor_g })} />
    <NumberField label="Goal weight (kg)" value={draft.goal_weight_kg} min={25} max={300} step={0.1} disabled={locked}
      error={fields.goal_weight_kg} onChange={goal_weight_kg => onChange({ goal_weight_kg })} />
    <NumberField label="Target rate (kg per week)" value={draft.target_rate_kg_wk} step={0.05} disabled={locked}
      error={fields.target_rate_kg_wk} onChange={target_rate_kg_wk => onChange({ target_rate_kg_wk })}
      hint={`Positive means losing weight: ${targetRateWording(draft.target_rate_kg_wk, { locale: loc.region })}.`} />
    {hh && <p className="helper">From HealthHub (read-only here): sex {hh.sex ?? "—"} · born {hh.birthdate ?? "—"} ·
      {" "}height {hh.height_cm ?? "—"} cm · start weight {hh.start_weight_kg ?? "—"} kg · activity {hh.activity_level ?? "—"} ·
      {" "}show macros {hh.show_day_macros ? "yes" : "no"} · show left-to-plan {hh.show_left_to_plan ? "yes" : "no"} ·
      {" "}show movement {hh.show_movement ? "yes" : "no"}</p>}
    <SaveBar saving={saving} dirty={profileDirty(baseline, draft)} onSave={onSave} onDiscard={onDiscard}
      status={status} error={problem} at={view.updated_at} />
  </Card>;
}

export function HealthProfileTab({ request, errors, person }: PageProps & { person?: string }) {
  const [view, setView] = useState<HealthProfileView | null>(null);
  const [draft, setDraft] = useState<ProfileDraft | null>(null);
  const [baseline, setBaseline] = useState<ProfileDraft | null>(null);
  const [gainGoalActive, setGainGoalActive] = useState(false);
  const [fields, setFields] = useState<ProfileFieldErrors>({});
  const [problem, setProblem] = useState(""), [notice, setNotice] = useState("");
  const [goalsProblem, setGoalsProblem] = useState("");
  const [status, setStatus] = useState(""), [loading, setLoading] = useState(true), [saving, setSaving] = useState(false);

  const load = useCallback(async () => {
    setLoading(true); setProblem(""); setNotice(""); setGoalsProblem(""); setStatus(""); setFields({});
    const result = await loadProfileTabData(request, person, errors);
    if (!result.profile) setProblem(result.problem);
    else {
      setView(result.profile);
      const next = toProfileDraft(result.profile);
      setDraft(next); setBaseline(next);
      setGainGoalActive(result.gainGoalActive);
    }
    setGoalsProblem(result.goalsProblem);
    setLoading(false);
  }, [request, errors, person]);

  useEffect(() => { void load(); }, [load]);
  const dirty = Boolean(draft && baseline && profileDirty(baseline, draft));
  useLeaveGuard(dirty && !saving, "You have unsaved profile changes. Leave this page?");

  function change(patch: Partial<ProfileDraft>) {
    setDraft(current => current ? { ...current, ...patch } : current);
    setFields(current => clearProfileFieldErrors(current, patch));
    setProblem(""); setNotice(""); setStatus("");
  }

  async function save() {
    if (!view || !draft || !baseline || saving) return;
    setSaving(true); setProblem(""); setNotice(""); setStatus(""); setFields({});
    const result = await saveProfileDraft({ request, view, baseline, draft, gainGoalActive, person });
    if (result.ok) {
      setView(result.view); setDraft(result.draft); setBaseline(result.baseline); setStatus(result.status);
    } else {
      if (result.error instanceof APIError && result.error.status === 401) errors(result.error);
      setProblem(result.message); setFields(result.fields);
      if (result.notice) setNotice(result.notice);
      if (result.view) setView(result.view);
      if (result.draft) setDraft(result.draft);
      if (result.baseline) setBaseline(result.baseline);
    }
    setSaving(false);
  }

  function discard() {
    if (!baseline) return;
    setDraft(baseline); setProblem(""); setNotice(""); setStatus(""); setFields({});
  }

  if (loading && !view) return <Card title="Profile & targets"><p className="helper" role="status">Loading your health profile…</p></Card>;
  if (!view) return <Card title="Profile & targets"><StatusMessage tone="error">
    Could not load your health profile: {problem} <Button onClick={() => void load()}>Try again</Button>
  </StatusMessage></Card>;
  if (!draft || !baseline) return null;
  return <ProfileEditor view={view} draft={draft} baseline={baseline} fields={fields} problem={problem}
    notice={notice} goalsProblem={goalsProblem} status={status} saving={saving} onChange={change}
    onSave={() => void save()} onDiscard={discard} />;
}
