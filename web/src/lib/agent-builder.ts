// Agent builder API (W2-03): roles, tool packs, a dry-run preview of a draft, a test turn
// whose write tools never run, and reset of a built-in agent.
import type { Request } from "./api";

export type ToolPack = { id: string; name: string; description: string; grants: string[]; rev: number; seeded: boolean };
export type RoleTemplate = { id: string; name: string; mascot: string; accent: string };
export type Rejected = { grant: string; reason: string };
export type DraftPreview = {
  preview: { bee: Record<string, unknown> };
  effective_grants: string[];
  rejected: Rejected[];
  warnings: string[];
};
export type TryCall = { tool: string; arguments: Record<string, unknown>; executed: boolean };
export type TryResult = { reply: string; calls: TryCall[] };

export const listPacks = (request: Request) => request<{ packs: ToolPack[] }>("/hive/packs");
export const listRoles = (request: Request) => request<{ roles: RoleTemplate[] }>("/hive/roles");
export const previewDraft = (request: Request, draft: Record<string, unknown>, signal?: AbortSignal) =>
  request<DraftPreview>("/hive/bees/preview", draft, "POST", { signal });
export const tryAgent = (request: Request, target: { bee: string } | { draft: Record<string, unknown> }, message: string) =>
  request<TryResult>("/hive/bees/try", { ...target, message });
export const resetAgent = (request: Request, id: string, baseRev: number) =>
  request<{ id: string; rev: number }>(`/hive/bees/${encodeURIComponent(id)}/reset`, { base_rev: baseRev });

/** A starter prompt from a plain-language description ("Describe it" start). */
export function promptFromDescription(text: string): string {
  const job = text.trim().replace(/\s+/g, " ");
  if (!job) return "";
  return `You are a helpful agent in the Biflok household hive.\n\nYour job: ${job}\n\n` +
    "Be brief and friendly. Use only the tools you have. When something needs a person's decision, say so instead of guessing.";
}

/** Grants a pack adds that the bee doesn't already list itself. */
export function packOnlyGrants(pack: ToolPack | undefined, own: readonly string[]): string[] {
  return pack ? pack.grants.filter(grant => !own.includes(grant)) : [];
}

/** "Would call" text for a test-turn tool call. */
export function callLine(call: TryCall): string {
  const args = Object.entries(call.arguments ?? {}).map(([key, value]) => `${key}: ${JSON.stringify(value)}`).join(", ");
  return `${call.executed ? "Called" : "Would call"} ${call.tool}${args ? ` (${args})` : ""}`;
}
