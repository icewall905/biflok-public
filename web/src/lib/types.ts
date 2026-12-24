// Shapes returned by the admin API.

import type { HomeControlPolicy } from "../settings/device-control";

export type User = { username: string; role: "admin" | "viewer" };
export type AssistantProfile = { id: string; name: string };
export type ChatMessage = { role: "user" | "assistant"; content: string };
export type Span = { stage: string; offset_ms: number; duration_ms: number; outcome: string };
export type TurnMessages = {
  input: string;
  output: string;
  progress: string[];
  silent: boolean;
  context?: Record<string, string>;
  models?: Record<string, string>;
  diagnostics?: ({ stage: string } & Record<string, unknown>)[];
};
export type Followup = {
  turn_id: number;
  comment: string | null;
  created_by: string;
  created_at: string;
  updated_at: string;
};
/** Where a turn came from and who wrote it, as the list carries it. */
export type TurnOrigin = {
  conversation?: string;
  satellite?: string;
  device?: string;
  area?: string;
  language?: string;
  bridge?: string;
  agent?: string;
  person?: string;
  trust?: string;
  identity?: string;
  shared?: string;
  voice?: "recognized" | "probable" | "unknown";
  voice_name?: string;
};
export type Trace = {
  id: number;
  turn_id: string;
  created_at: string;
  source: string;
  outcome: string;
  duration_ms: number;
  revision: number;
  spans: Span[];
  messages?: TurnMessages | null;
  /** The saved input and reply, carried by the list so an item shows what was said. */
  input?: string | null;
  output?: string | null;
  origin?: TurnOrigin | null;
  followup?: Followup | null;
  silent?: boolean | null;
  route_reason?: string | null;
  voice?: boolean;
  label?: TurnLabel | null;
};
export type TurnLabel = "addressed" | "overheard";
export type Explanation = { explanation: string; model: string };
export type FollowupRow = {
  id: number;
  created_at: string;
  source: string;
  outcome: string;
  duration_ms: number;
  comment: string | null;
  marked_by: string;
  marked_at: string;
  updated_at: string;
  input: string | null;
  output: string | null;
};
export type Revision = {
  id: number;
  created_at: string;
  author: string;
  assistant_name: string;
  system_prompt: string;
};
export type JobKind = "timer" | "reminder" | "intention";
/** A stored job may also be a mail-triage alert, which only Biflok itself queues. */
export type StoredJobKind = JobKind | "mail_alert";
export type NotifyStatus = "pending" | "sent" | "failed" | "uncertain" | "skipped";
export type Job = {
  id: number;
  kind: StoredJobKind;
  message: string;
  due_at: string;
  status: "queued" | "leased" | "delivered" | "cancelled";
  delivered_at: string | null;
  notify_status: NotifyStatus | null;
  notified_at: string | null;
  notify_error: string | null;
};
export type JobOwner = { owner: string; jobs: number };
export type RoutePreview = {
  lane: string;
  expert: string | null;
  capabilities: string[];
  reason: string;
  routing_revision?: number | null;
  candidate: {
    operation: string;
    target: string | null;
    parameters?: { duration_seconds?: number; local_time?: string; label?: string; level?: number; muted?: boolean; percent?: number };
  } | null;
};
export type RoutingExpert = { description: string; max_iterations: number; persona_tail: string };
export type RoutingCapability = { expert: string; keyword_phrases: string[]; examples: string[]; prompt_fragment: string };
export type RoutingDefinition = { experts: Record<string, RoutingExpert>; capabilities: Record<string, RoutingCapability> };
export type RoutingSnapshot = { id: number; definition: RoutingDefinition };
export type RoutingRevisionEntry = { id: number; created_at: string; author: string };
export type RouteComparison = { baseline: RoutePreview; draft?: RoutePreview; changed?: string[] };
export type StageSummary = {
  stage: string;
  samples: number;
  p50_ms: number;
  p95_ms: number;
  failures: number;
  error_rate: number;
};
export type Dashboard = {
  days: number;
  turns: { turns: number; failed: number; error_rate: number; p50_ms: number | null; p95_ms: number | null };
  stages: StageSummary[];
  noise?: NoiseCounters;
};
export type NoiseCounters = {
  silent_turns: number;
  silent_by_reason: Record<string, number>;
  rescued_turns: number;
  fallback_turns: number;
  fallback_tool_turns: number;
  unidentified_handoffs: number;
  false_wakes: { satellite: string; turns: number; per_hour: number }[];
  first_audio: { lane: string; turns: number; p50_ms: number; p95_ms: number }[];
};
export type HomeAssistantSettings = {
  url: string | null;
  has_token: boolean;
  verify_tls: boolean;
  updated_at: string | null;
  updated_by: string | null;
};
export type MatrixBotSettings = {
  url: string | null;
  enabled: boolean;
  verify_tls: boolean;
  has_token: boolean;
  username: string | null;
  user_id: string | null;
  allowed: string[];
  linked: { mxid: string; person_key: string; display_name: string }[];
  candidates: { id: number; label: string; url: string | null; mxid: string | null; display_name: string | null }[];
  updated_at: string | null;
  updated_by: string | null;
};
export type MatrixBotTest = {
  ok: boolean;
  message: string;
  user_id: string | null;
  pinged?: boolean;
  room_id?: string | null;
  ping_message?: string;
};
export type MatrixBotPing = { ok: boolean; message: string; room_id: string | null; user_id: string | null };
export type MatrixBotInvite = MatrixBotSettings & { invited?: string; room_id?: string | null; message?: string };
export type MatrixAgents = {
  configured: boolean;
  enabled: boolean;
  server_name: string | null;
  push_url: string | null;
  greet: string[];
  agents: { id: string; name: string; enabled: boolean; user_id: string | null; problem: string | null; rooms: number }[];
  updated_at: string | null;
  updated_by: string | null;
};
export type MatrixPersonOption = { key: string; display_name: string };

export type NotificationSettings = {
  enabled: boolean;
  targets: Record<string, string>;
  tts_entity: string | null;
  all_speakers: boolean;
  confirm_spoken: boolean;
  excluded_speakers: string[];
  updated_at: string | null;
  updated_by: string | null;
};
export type CurationSettings = {
  enabled: boolean;
  interval_hours: number;
  last_run_at: string | null;
  removed: number;
  decisions: number;
  updated_at: string | null;
  updated_by: string | null;
};
/** `reasoning_effort` sent to a thinking model; `null` leaves it to the model. */
export type ThinkingEffort = "low" | "high" | "xhigh";
export type ModelBackend = {
  url: string;
  model: string;
  has_key: boolean;
  disable_thinking: boolean;
  thinking_effort: ThinkingEffort | null;
  max_streams: number;
  deployment_max_streams: number;
  stream_override: number | null;
};
/** One endpoint colony work may use, and the capacity pool it draws on. */
export type ColonyEndpoint = {
  role: "primary" | "fallback";
  /** The endpoint's own role, except a fallback on the primary's endpoint reports "primary". */
  pool: "primary" | "fallback";
  /** The effective limit, the lower of the pair when both share an endpoint. */
  max_streams: number;
  /** Trusted deployment approval; a hostname or a passing probe never sets it. */
  privacy_class: "unapproved" | "local_approved" | "public_only_approved";
  /** The colony capabilities approved here, in stable lexical order. */
  capabilities: string[];
};
/** The ceilings one colony mission runs under, read from the server's colony constants. */
export type ColonyMissionBudget = {
  max_model_calls: number;
  max_tool_calls: number;
  max_output_tokens: number;
  deadline_seconds: number;
};
/** Configured colony limits, never live usage. */
export type ColonyCapacity = { endpoints: ColonyEndpoint[]; mission_budget: ColonyMissionBudget };
export type ModelRoleMap = Record<string, "primary" | "fallback">;
export type ModelEndpoints = {
  primary: ModelBackend;
  fallback: ModelBackend | null;
  primary_overridden: boolean;
  fallback_mode: "deployment" | "custom" | "disabled";
  has_deployment_fallback: boolean;
  /** The read-only colony projection; a server that predates it omits the member. */
  colony?: ColonyCapacity;
  attempt_timeout: number;
  timeout_override: number | null;
  deployment_timeout: number;
  tools_enabled: boolean;
  tools_override: boolean | null;
  deployment_tools_enabled: boolean;
  tool_selection: "keywords" | "all" | "decay";
  tool_selection_override: "keywords" | "all" | "decay" | null;
  deployment_tool_selection: "keywords" | "all" | "decay";
  /** Role name → the endpoint slot it answers on; a bee's `model_role` is a key here. */
  role_endpoints?: ModelRoleMap;
  /** The built-in `primary`/`fallback` defaults a newer server reports. */
  deployment_role_endpoints?: ModelRoleMap;
  warning: string;
  updated_at: string | null;
  updated_by: string | null;
};
export type ConversationSettings = {
  mixed_home_control: boolean;
  lab_assistant: string;
  weather_city: string | null;
  weather_language: string;
  weather_units: "metric" | "imperial" | "standard";
  has_weather_key: boolean;
  history_turns: number;
  lab_memory_person: string | null;
  lab_memory_limit: number;
  hold_after_seconds: number;
  acknowledge_after_seconds: number;
  handoff_after_seconds: number;
  background_max_seconds: number;
};
/** The memory v2 switches, clamped by the server to the ranges in `memory_v2_settings.py`. */
export type MemoryV2Settings = {
  enabled: boolean;
  session_gap_min: number;
  personal_history_turns: number;
  satellite_thread_turns: number;
  satellite_window_min: number;
  sticky_seconds: number;
  recall_budget_chars: number;
  recall_max_items: number;
  recall_min_score: number;
  episode_min_turns: number;
  updated_at: string | null;
  updated_by: string | null;
};
export type SettingsView = {
  home_assistant: HomeAssistantSettings;
  home_assistant_control: HomeControlPolicy;
  music_assistant: MusicAssistantSettings;
  conversation: ConversationSettings;
  memory_v2: MemoryV2Settings;
  matrix: MatrixBotSettings;
  notifications: NotificationSettings;
  curation: CurationSettings;
  biflok: { api_key: string; tools_enabled: boolean };
  models: ModelEndpoints;
  secret_storage: boolean;
  integration: { download: string; version: string };
};
export type ConnectionTest = {
  ok: boolean;
  message: string;
  version: string | null;
  location_name: string | null;
  entity_count: number | null;
};
export type SettingRevision = { id: number; created_at: string; author: string; section: string };

export type MusicFavoriteKind = "playlist" | "radio" | "artist" | "album" | "track";
export type MusicFavorite = { name: string; uri: string; kind: MusicFavoriteKind };
export type MusicAssistantSettings = {
  enabled: boolean;
  player: string | null;
  rooms: Record<string, string>;
  favorites: MusicFavorite[];
  radio: boolean;
  volume: number | null;
  updated_at: string | null;
  updated_by: string | null;
};
