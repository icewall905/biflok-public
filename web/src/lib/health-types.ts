// Health Bee console API shapes, mirroring the JSON returned by server/biflok/health/api.py
// (+ models.py, routines.py, webhooks.py). Types only; no runtime code.
export type CoachTone = "gentle" | "balanced" | "direct";
export type ReplyLength = "short" | "normal" | "detailed";
export type RoutineName = "morning" | "evening" | "dinner" | "insights" | "reminders" | "cycle" | "track_guard" | "weekly" | "sync_garmin" | "sync_pebble" | "finalise" | "lifehub_insights" | "journal_summary" | "about_reflection" | "meal_week";
export type Delivery = "notify" | "inbox" | "silent";
export type RoutineLastStatus = "ok" | "skipped" | "failed";
export type RunStatus = "running" | "ok" | "skipped" | "failed";
export type RoutineRunStatus = "ok" | "skipped" | "failed";
export type DocumentMime = "text/plain" | "text/markdown" | "application/pdf";
export type DocumentVisibility = "private" | "partner" | "household";
export type DocumentStatus = "pending" | "indexed" | "failed";
export type DocumentSource = "upload" | "qdrant_import" | "principle";
export type PrincipleKind = "builtin" | "custom";
export type PrincipleCategory = "diet" | "training" | "sleep" | "heart" | "gut" | "metabolic" | "mindset" | "other";
export type Strictness = "guide" | "firm";
export type FactKind = "goal" | "condition" | "allergy" | "intolerance" | "medication" | "supplement" | "injury" | "lab_result" | "clinician_advice" | "preference" | "note";
export type Severity = "low" | "medium" | "high";
export type FactVisibility = "private" | "partner";
export type FactSource = "user" | "hale";
export type GoalMetric = "weight_kg" | "protein_g_avg" | "fiber_g_avg" | "steps_avg" | "sessions_per_week" | "sleep_score_avg" | "bp_systolic_avg" | "custom";
export type GoalStatus = "active" | "met" | "dropped";
export type RuleKind = "do" | "avoid" | "target" | "measure";
export type EntryKind = "bp" | "body-comp" | "symptom" | "weight";
/** health_profiles row (`profile.model_dump(mode="json")`). */
export type HealthProfile = {
  person_key: string; enabled: boolean; healthhub_account_id: number | null; lifehub_account_id: number | null; healthhub_subject: string | null;
  partner_person_key: string | null; matrix_room: string | null; coach_tone: CoachTone; reply_length: ReplyLength; share_with_partner: boolean;
  quiet_start: string | null; quiet_end: string | null; notes: string; version: number; created_at: string | null; updated_at: string | null;
};
/** GET/PATCH /profile on HealthHub (32-key settings object; never a secret). */
export type HealthHubProfile = {
  activity_level: string | null; avoid_topics: string | null; birthdate: string | null; calendar_entities: string[] | null; coach_notes: string | null;
  coach_tone: CoachTone | null; display_name: string | null; garmin_prefix: string | null; goal_weight_kg: number | null; height_cm: number | null;
  kcal_target: number | null; latitude: number | null; longitude: number | null; matrix_user_id: string | null; notes: string | null; onboarded: boolean;
  onboarded_at: string | null; person: string | null; protein_floor_g: number | null; reply_length: ReplyLength | null; room_id: string | null;
  sex: string | null; show_day_macros: boolean | null; show_left_to_plan: boolean | null; show_movement: boolean | null; start_weight_kg: number | null;
  target_rate_kg_wk: number | null; timezone: string | null; training_calendar: string | null; want_evening_review: boolean | null;
  want_morning_brief: boolean | null; weigh_in_entity: string | null;
};
/** GET /profile: Biflok row merged with the live HealthHub profile, or null when not connected. */
export type HealthProfileView = HealthProfile & { healthhub: HealthHubProfile | null };
/** PUT /profile body (ProfileUpdate): `version` required; unset fields stay unchanged. */
export type HealthProfileUpdate = {
  version: number; enabled?: boolean | null; partner_person_key?: string | null; matrix_room?: string | null; coach_tone?: CoachTone | null;
  reply_length?: ReplyLength | null; share_with_partner?: boolean | null; quiet_start?: string | null; quiet_end?: string | null;
  notes?: string | null; want_morning_brief?: boolean | null; want_evening_review?: boolean | null; kcal_target?: number | null;
  protein_floor_g?: number | null; goal_weight_kg?: number | null; target_rate_kg_wk?: number | null;
};
export type HealthConnectionMap = {
  healthhub: boolean; lifehub_mcp: boolean; home_assistant: boolean; pantry: boolean; recipes: boolean; calendar: boolean; weather: boolean; matrix_room: boolean;
};
/** Today's numbers from HealthHub /context; null means not measured. */
export type HealthToday = { weight: number | null; kcal_in: number | null; kcal_target: number | null; protein: number | null; steps: number | null; sleep_score: number | null };
/** Track guard Finding (05 §5.9): the evidence bag is open and untrusted. */
export type TrackGuardFinding = { id: string; severity: 1 | 2 | 3; evidence: Record<string, unknown> };
export type RoutineSummary = { routine: RoutineName; enabled: boolean; last_status: RoutineLastStatus | null; next_due: string | null };
export type HealthOverview = { profile: HealthProfile; connection: HealthConnectionMap; today: HealthToday; track_guard: TrackGuardFinding[]; routines: RoutineSummary[]; goals: GoalEntry[] };
/** health_routines row (GET /routines, PUT /routines/{routine}). */
export type HealthRoutine = {
  id: number; person_key: string; routine: RoutineName; enabled: boolean; at_time: string | null; weekday: number | null;
  config: Record<string, unknown>; delivery: Delivery; last_run_at: string | null; last_ok_at: string | null; last_status: RoutineLastStatus | null;
  last_error: string | null; failures: number; version: number;
};
export type RoutineUpdate = { version: number; enabled?: boolean | null; at_time?: string | null; weekday?: number | null; config?: Record<string, unknown> | null; delivery?: Delivery | null };
export type RoutineRunRequest = { dry_run?: boolean };
/** POST /routines/{routine}/run; preview_md only for dry_run. */
export type RoutineRunResult = { run_id: number | null; status: RoutineRunStatus | string; preview_md?: string };
/** health_routine_runs row. */
export type RoutineRun = { id: number; routine_id: number; slot: string; status: RunStatus; reason: string | null; trace_id: number | null; message_md: string | null; job_id: number | null; started_at: string | null; finished_at: string | null };
export type ConnectionTestResult = { ok: boolean; message?: string; subject?: string; [key: string]: unknown };
export type ConnectionTestResponse = {
  healthhub: ConnectionTestResult; lifehub_mcp: ConnectionTestResult; home_assistant: ConnectionTestResult; pantry: ConnectionTestResult;
  recipes: ConnectionTestResult; calendar: ConnectionTestResult; weather: ConnectionTestResult; matrix_room: ConnectionTestResult;
};
/** HealthHub /chat/turns row inside GET /activity. */
export type ChatTurn = { id: number; sent_at?: string | null; user_text?: string | null; reply_text?: string | null; writes?: string | null; photo_note?: string | null; run_ref?: string | null; [key: string]: unknown };
export type RoutineRunActivity = { kind: "routine_run"; at: string | null; routine: RoutineName | string; run: RoutineRun };
export type ChatTurnActivity = { kind: "chat_turn"; at: string | null; turn: ChatTurn };
export type ActivityEntry = RoutineRunActivity | ChatTurnActivity;
export type ActivityPage = { entries: ActivityEntry[]; next_cursor: string | null };
/** One HealthHub memory row from /memories. */
export type MemoryItem = { key: string; value: string; category: string; importance: number; updated_at?: string | null };
export type ChatNote = { summary: string; through_turn_id: number; updated_at?: string | null };
export type MemoryResponse = { memories: MemoryItem[]; note: ChatNote | null };
export type ForgetResult = { forgotten: string };
export type PrincipleRule = { id: string; text: string; kind: RuleKind; weight: number };
export type PrincipleSource = { title: string; url?: string | null; document_id?: number | null };
export type PrincipleTargets = Record<string, number>;
export type HealthPrinciple = {
  id: string; kind: PrincipleKind; owner_person: string | null; title: string; summary: string; category: PrincipleCategory; rules: PrincipleRule[];
  targets: PrincipleTargets; scoring: Record<string, unknown> | null; sources: PrincipleSource[]; source_document_id: number | null; seeded_rev: number | null;
  rev: number; created_at: string | null; updated_at: string | null; deleted_at: string | null;
};
/** health_person_principles row (GET /principles active[]). */
export type PersonPrinciple = { person_key: string; principle_id: string; position: number; strictness: Strictness; note: string };
export type PrinciplesResponse = { library: HealthPrinciple[]; active: PersonPrinciple[] };
export type PrincipleCreate = { title: string; summary?: string; category: PrincipleCategory; rules?: PrincipleRule[]; targets?: PrincipleTargets; sources?: PrincipleSource[] };
/** POST /principles/draft-from-document: a validated PrincipleCreate, not saved. */
export type PrincipleDraft = { title: string; summary: string; category: PrincipleCategory; rules: PrincipleRule[]; targets: PrincipleTargets; sources: PrincipleSource[] };
export type PrincipleDraftRequest = { document_id: number };
export type PrincipleUpdate = { rev: number; title?: string | null; summary?: string | null; category?: PrincipleCategory | null; rules?: PrincipleRule[] | null; targets?: PrincipleTargets | null; sources?: PrincipleSource[] | null };
export type ActivePrincipleInput = { principle_id: string; position?: number; strictness?: Strictness; note?: string };
/** health_facts row. A Hale proposal has source "hale" and confirmed_at null. */
export type HealthFact = {
  id: number; person_key: string; kind: FactKind; title: string; detail: string; value_num: number | null; unit: string | null; observed_on: string | null;
  valid_until: string | null; severity: Severity | null; visibility: FactVisibility; source: FactSource; confirmed_at: string | null; version: number;
  created_at: string | null; updated_at: string | null; deleted_at: string | null;
};
export type FactProposal = HealthFact & { source: "hale"; confirmed_at: null };
export type FactCreate = { kind: FactKind; title: string; detail?: string; value_num?: number | null; unit?: string | null; observed_on?: string | null; valid_until?: string | null; severity?: Severity | null; visibility?: FactVisibility };
export type FactUpdate = { version: number; title?: string | null; detail?: string | null; value_num?: number | null; unit?: string | null; observed_on?: string | null; valid_until?: string | null; severity?: Severity | null; visibility?: FactVisibility | null };
/** health_goals row; GET/POST/PUT /goals adds current_value and 0–100 progress_pct. */
export type HealthGoal = { id: number; person_key: string; metric: GoalMetric; title: string; start_value: number | null; target_value: number | null; start_on: string; target_on: string; status: GoalStatus; version: number; created_at: string | null; updated_at: string | null };
export type GoalEntry = HealthGoal & { current_value: number | null; progress_pct: number };
export type GoalCreate = { metric: GoalMetric; title: string; start_value?: number | null; target_value?: number | null; start_on: string; target_on: string };
export type GoalUpdate = { version: number; title?: string | null; start_value?: number | null; target_value?: number | null; start_on?: string | null; target_on?: string | null; status?: GoalStatus | null };
/** Document metadata from GET/POST /documents; extracted `text` is never sent. */
export type HealthDocument = {
  id: number; person_key: string | null; title: string; mime: DocumentMime; bytes: number; visibility: DocumentVisibility; status: DocumentStatus;
  error: string | null; chunk_count: number; source: DocumentSource; created_at: string | null; updated_at: string | null; deleted_at: string | null;
};
export type DocumentUpload = { title: string; visibility?: DocumentVisibility };
export type BpEntry = { measured_at: string; systolic: number; diastolic: number; pulse?: number | null };
export type BodyCompEntry = { date: string; body_fat_pct?: number | null; muscle_mass_kg?: number | null };
export type SymptomEntry = { date: string; symptom: string; severity: number; notes?: string };
export type WeightEntry = { date: string; weight_kg: number; source?: string };
export type BpEntryResult = { date: string; measured_at: string; systolic: number; diastolic: number; pulse: number | null; readings: number };
export type BodyCompEntryResult = { date: string; body_fat_pct: number | null; muscle_mass_kg: number | null; fat_mass_kg: number | null; fat_free_mass_kg: number | null; body_water_pct: number | null; bone_mass_kg: number | null; body_composition_source: string | null };
export type SymptomEntryResult = { id: string; symptom: string; severity: number; notes: string | null; onset_at: string };
export type WeightEntryResult = { date: string; matrix_user_id: string; recorded_at: string | null; weight_kg: number };
export type EntryResult = BpEntryResult | BodyCompEntryResult | SymptomEntryResult | WeightEntryResult;
export type DeleteResult<T = number> = { deleted: T };
export type ChatHistoryMessage = { role: string; content: string };
export type HealthChatRequest = { text: string; history?: ChatHistoryMessage[]; images?: string[] };
export type HealthChatDeltaEvent = { event: "delta"; data: { text: string; phase?: "progress" } };
export type HealthChatDoneEvent = { event: "done"; data: { trace_id: number | null; silent: boolean } };
export type HealthChatErrorEvent = { event: "error"; data: { message: string } };
export type HealthChatEvent = HealthChatDeltaEvent | HealthChatDoneEvent | HealthChatErrorEvent;
export type HealthWebhook = { name: string; methods: string[]; path: string; url: string; configured: boolean; rotated_at: string | null };
export type HealthWebhooksResponse = { webhooks: HealthWebhook[] };
export type HealthWebhookRotateResult = { name: string; token: string; url: string; path: string; rotated_at: string };
export type ApiValidationIssue = { loc?: (string | number)[]; msg?: string; type?: string };
export type HealthErrorBody = { detail: string | ApiValidationIssue[] | { message?: string; trace_id?: number }; trace_id?: number };
/** 409 answer from every versioned PUT/PATCH: `{detail, current}`. */
export type HealthConflict<T = unknown> = { detail: string; current: T | null };
