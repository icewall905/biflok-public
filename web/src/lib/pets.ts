// Pets (W2-51..53 UI; contract in upgrade-plan/wave-2/specs/F-pets.md). A pet is a bee with no
// practical job: it starts from the owner's kick-off personality (`seed`) and evolves its own
// `self` over time. The seed never changes; every change to `self` is a revision with a reason.
import type { Request } from "./api";

export const SPECIES = [
  { id: "bumblebee", label: "Bumblebee" }, { id: "honeybee", label: "Honeybee" },
  { id: "carpenter_bee", label: "Carpenter bee" }, { id: "mason_bee", label: "Mason bee" }, { id: "queen", label: "Queen" },
] as const;

export type Opinion = { topic: string; view: string };
export type Relationship = { who: string; feeling: string };
export type PetSelf = {
  summary: string; traits: string[]; likes: string[]; dislikes: string[]; quirks: string[]; voice: string;
  backstory: string; goals: string[]; opinions: Opinion[]; relationships: Relationship[];
};
export type Cadence = { per: "day" | "hour"; turns: number };
export type QuietHours = { from: string; to: string; timezone?: string } | null;
export type JournalEntry = { kind: string; text: string; created_at: string; run_id?: number | null };
export type PetSummary = { id: string; name: string; species: string; avatar?: string | null; mood?: string | null; enabled: boolean;
  last_activity?: { kind: string; text: string; at: string } | null };
export type Pet = PetSummary & { rev: number; owner_person: string; seed: PetSelf; self: PetSelf; self_rev: number; frozen: boolean;
  cadence: Cadence; quiet_hours: QuietHours; journal?: JournalEntry[] };
export type SelfChange = { field: string; op?: string; before?: unknown; after?: unknown; value?: unknown; why?: string };
export type SelfRevision = { rev: number; author: "seed" | "pet" | "owner" | "reset"; changes: SelfChange[]; created_at: string };

/** Field limits from the PetSelf schema (kept in step with hive/pets.py). */
export const LIMITS = {
  summary: 300, voice: 200, backstory: 600,
  traits: [8, 40], likes: [10, 60], dislikes: [10, 60], quirks: [6, 80], goals: [5, 100],
} as const;
export const LIST_FIELDS = ["traits", "likes", "dislikes", "quirks", "goals"] as const;
export type ListField = typeof LIST_FIELDS[number];

export const FIELD_LABEL: Record<string, string> = {
  summary: "Who they are", traits: "Traits", likes: "Likes", dislikes: "Dislikes", quirks: "Quirks", voice: "How they talk",
  backstory: "Backstory", goals: "Goals", opinions: "Opinions", relationships: "Feelings about others",
};

export function emptySelf(): PetSelf {
  return { summary: "", traits: [], likes: [], dislikes: [], quirks: [], voice: "", backstory: "", goals: [], opinions: [], relationships: [] };
}

/** "a, b , ,c" → ["a", "b", "c"], trimmed, deduplicated and capped to the field's limits. */
export function splitList(text: string, field: ListField): string[] {
  const [count, length] = LIMITS[field];
  const items = text.split(/[,\n]/).map(item => item.trim().slice(0, length)).filter(Boolean);
  return [...new Set(items)].slice(0, count);
}

/** The first problem with a kick-off personality, in words; empty when it can be saved. */
export function seedProblem(seed: PetSelf): string {
  if (!seed.summary.trim()) return "Say in a sentence or two who they are.";
  if (seed.summary.length > LIMITS.summary) return "Keep “who they are” under 300 characters.";
  if (!seed.traits.length) return "Give them at least one trait.";
  if (!seed.likes.length) return "Give them at least one thing they like.";
  if (seed.voice.length > LIMITS.voice) return "Keep “how they talk” under 200 characters.";
  if (seed.backstory.length > LIMITS.backstory) return "Keep the backstory under 600 characters.";
  return "";
}

/** Cadence in words: "3 turns a day", "every 30 minutes". */
export function cadenceWords(cadence: Cadence | null | undefined): string {
  if (!cadence) return "Not scheduled";
  if (cadence.per === "hour") return cadence.turns === 1 ? "Once an hour" : `Every ${Math.round(60 / cadence.turns)} minutes`;
  return cadence.turns === 1 ? "Once a day" : `${cadence.turns} turns a day`;
}

export function clampCadence(cadence: Cadence): Cadence {
  const max = cadence.per === "hour" ? 4 : 24;
  return { per: cadence.per, turns: Math.min(max, Math.max(1, Math.round(cadence.turns || 1))) };
}

/** What grew since kick-off: list items in `self` that weren't in `seed`, and ones that were dropped. */
export function growth(seed: PetSelf, self: PetSelf): { field: ListField; added: string[]; dropped: string[] }[] {
  return LIST_FIELDS.map(field => ({
    field,
    added: (self[field] ?? []).filter(item => !(seed[field] ?? []).includes(item)),
    dropped: (seed[field] ?? []).filter(item => !(self[field] ?? []).includes(item)),
  })).filter(item => item.added.length || item.dropped.length);
}

export function changeLine(change: SelfChange): string {
  const label = (FIELD_LABEL[change.field] ?? change.field).toLowerCase();
  const show = (value: unknown) => typeof value === "string" ? `“${value}”`
    : value && typeof value === "object" ? `“${Object.values(value as Record<string, unknown>).join(": ")}”` : "";
  const value = change.value ?? change.after;
  const verb = change.op === "remove" ? `dropped ${show(change.value ?? change.before)} from ${label}`
    : change.op === "add" ? `added ${show(value)} to ${label}` : `changed ${label}${value !== undefined ? ` to ${show(value)}` : ""}`;
  return change.why ? `${verb}, because ${change.why.replace(/^because\s+/i, "")}` : verb;
}

const base = (id: string) => `/hive/pets/${encodeURIComponent(id)}`;
export const listPets = (request: Request) => request<{ pets: PetSummary[] }>("/hive/pets");
export const getPet = (request: Request, id: string) => request<Pet>(base(id));
export const createPet = (request: Request, body: { id: string; name: string; species: string; avatar?: string | null;
  owner_person: string; seed: PetSelf; cadence: Cadence; quiet_hours: QuietHours; enabled?: boolean }) =>
  request<{ id: string; rev: number }>("/hive/pets", body);
export const updatePet = (request: Request, id: string, baseRev: number, patch: Record<string, unknown>) =>
  request<{ id: string; rev: number }>(base(id), { base_rev: baseRev, patch }, "PUT");
export const chatWithPet = (request: Request, id: string, text: string, conversationId?: string | null) =>
  request<{ reply: string; conversation_id: string }>(`${base(id)}/chat`, { text, ...(conversationId ? { conversation_id: conversationId } : {}) });
export const selfHistory = (request: Request, id: string) => request<{ revisions: SelfRevision[] }>(`${base(id)}/self/history`);
export const freezePet = (request: Request, id: string, frozen: boolean) =>
  request<{ self: PetSelf; self_rev: number }>(`${base(id)}/freeze`, { frozen });
export const revertSelf = (request: Request, id: string, toRev: number) =>
  request<{ self: PetSelf; self_rev: number }>(`${base(id)}/self/revert`, { to_rev: toRev });
export const resetSelf = (request: Request, id: string) =>
  request<{ self: PetSelf; self_rev: number }>(`${base(id)}/self/reset`, {});
export const editSelf = (request: Request, id: string, baseRev: number, patch: Partial<PetSelf>) =>
  request<{ self: PetSelf; self_rev: number }>(`${base(id)}/self`, { base_rev: baseRev, patch }, "PUT");
