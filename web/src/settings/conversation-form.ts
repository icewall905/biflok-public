// The conversation section is one settings row that four settings cards write a few fields
// each. Every one of them reads it first and sends it back whole, so a card never clears a
// field another card owns.
import { api } from "../lib/api";

export type QuietHours = { start: string; end: string };

/** Every field `PUT /settings/conversation` takes, as `conversation_settings.py` validates it. */
export type ConversationRecord = {
  mixed_home_control: boolean;
  lab_assistant: string;
  weather_city: string | null;
  weather_language: string;
  weather_units: "metric" | "imperial" | "standard";
  history_turns: number;
  lab_memory_person: string | null;
  lab_memory_limit: number;
  hold_after_seconds: number;
  acknowledge_after_seconds: number;
  handoff_after_seconds: number;
  background_max_seconds: number;
  household_control: boolean;
  classifier_min_confidence: number;
  addressed_threshold: number;
  media_addressed_threshold: number;
  voice_unidentified_tool_rounds: number;
  confirm_same_place_unidentified: boolean;
  presumed_identity_seconds: number;
  ambient_areas: Record<string, string[]>;
  followup_window_media_seconds: number;
  quiet_hours: QuietHours | null;
  gate_earcon: boolean;
  daily_fun_fact: boolean;
  speculative_prefill: boolean;
};

/** The same object as the server returns it: what it has stored, and who saved it when. */
export type ConversationView = ConversationRecord & {
  has_weather_key: boolean;
  updated_at: string | null;
  updated_by: string | null;
};

/** The body a PUT takes: the stored object without the three fields the console adds. */
export function conversationBody(view: ConversationView): ConversationRecord {
  const { has_weather_key: _stored, updated_at: _at, updated_by: _by, ...values } = view;
  return values;
}

export async function loadConversation(): Promise<ConversationView> {
  const view = await api<{ conversation: ConversationView }>("/settings");
  return view.conversation;
}

/** Read the saved object, change the fields this card owns, and put it back whole. */
export async function saveConversation(change: Partial<ConversationRecord>,
  secret: { key?: string; clear?: boolean } = {}): Promise<ConversationView> {
  const current = conversationBody(await loadConversation());
  return api<ConversationView>("/settings/conversation", {
    ...current, ...change, weather_key: secret.key ?? "", clear_weather_key: secret.clear ?? false,
  }, "PUT");
}
