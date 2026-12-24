// API client for the Automations pages (UP-63). Every write goes through the same Hive actions
// the chat tools and MCP use; conflicts come back as 409 with the current rev.
import { APIError, type Request } from "./api";
import type { Automation, AutomationRun, RunStep, Trigger } from "./automations-view";

export * from "./automations-view";

export type BeeSummary = { id: string; name: string; role: string; accent?: string | null; avatar?: string | null; tool_grants: string[];
  enabled: boolean };
export type CatalogTool = { id: string; access: string; description: string; confirmation?: boolean };
export type Blueprint = { key: string; title: string; description?: string | null; instruction: string; tools: string[];
  rrule: string | null; condition: "change" | "match" | "always"; kind: string; bee_id: string; trigger?: Trigger };
export type DryRun = { ok: boolean; prompt: string; tools: string[]; next_runs: string[]; webhook_read_only?: boolean };
export type Revision = { id: number; rev: number; op: string; author_kind: string; author_ref?: string | null;
  via?: string | null; reason?: string | null; created_at: string; body: Record<string, unknown>;
  diff?: { changed_fields: string[]; text: string; previous_rev: number } | null };
export type RunDetail = AutomationRun & { automation_title?: string; steps: RunStep[] };
export type Conflict = { message: string; rev?: number; updated_by?: { author_kind?: string; author_ref?: string;
  via?: string; created_at?: string } };

const path = (ref: string | number) => `/hive/automations/${encodeURIComponent(String(ref))}`;

export type ListedAutomation = Automation & { next_run_at?: string | null; last_outcome?: string | null };

export const listAutomations = (request: Request, filters: { owner?: string; bee?: string; status?: string; text?: string } = {}) => {
  const query = Object.entries(filters).filter(([, value]) => value).map(([key, value]) => `${key}=${encodeURIComponent(value!)}`);
  return request<{ automations: ListedAutomation[] }>(`/hive/automations${query.length ? `?${query.join("&")}` : ""}`);
};
export const getAutomation = (request: Request, ref: string | number, options?: { signal?: AbortSignal }) =>
  request<ListedAutomation & { runs?: AutomationRun[] }>(path(ref), undefined, undefined, options);
export const listBees = (request: Request) => request<{ bees: BeeSummary[] }>("/hive/bees");
export const toolCatalog = (request: Request) => request<{ tools: CatalogTool[] }>("/hive/tools");
export const blueprints = (request: Request) => request<{ blueprints: Blueprint[] }>("/hive/blueprints");
export const history = (request: Request, ref: string | number) => request<{ revisions: Revision[] }>(`${path(ref)}/history`);
export const runs = (request: Request, ref: string | number, before?: number) =>
  request<{ runs: AutomationRun[]; more: boolean }>(`${path(ref)}/runs?limit=30${before ? `&before=${before}` : ""}`);
export const runDetail = (request: Request, id: number) => request<RunDetail>(`/hive/runs/${id}`);

export const dryRunNew = (request: Request, definition: Record<string, unknown>) =>
  request<DryRun>("/hive/automations/dry-run", { definition });
export const dryRun = (request: Request, ref: string | number, patch: Record<string, unknown>, baseRev: number) =>
  request<DryRun>(`${path(ref)}/dry-run`, { patch, base_rev: baseRev });
export const createAutomation = (request: Request, definition: Record<string, unknown>) =>
  request<{ id: number; rev: number }>("/hive/automations", { definition });
export const updateAutomation = (request: Request, ref: string | number, baseRev: number, patch: Record<string, unknown>) =>
  request<{ id: number; rev: number }>(path(ref), { base_rev: baseRev, patch }, "PATCH");
export const runNow = (request: Request, ref: string | number) => request<Record<string, unknown>>(`${path(ref)}/run-now`, {});
export const pause = (request: Request, ref: string | number) => request(`${path(ref)}/pause`, {});
export const resume = (request: Request, ref: string | number) => request(`${path(ref)}/resume`, {});
export const remove = (request: Request, ref: string | number) => request(path(ref), undefined, "DELETE");
export const revert = (request: Request, ref: string | number, toRev: number, baseRev: number) =>
  request<{ rev: number }>(`${path(ref)}/revert`, { to_rev: toRev, base_rev: baseRev });
export const makeWebhookSecret = (request: Request, ref: string | number) =>
  request<{ secret: string; secret_ref: string; path: string }>(`${path(ref)}/webhook-secret`, {});

/** A 409 from a write, with the server's current rev and who made it. */
export function conflictOf(error: unknown): Conflict | null {
  if (!(error instanceof APIError) || error.status !== 409) return null;
  const detail = error.detail;
  if (detail && typeof detail === "object") return { ...(detail as Conflict), message: error.message };
  return { message: error.message };
}

/** The server's one-sentence reason for a rejected write (422/403/404), else a generic one. */
export function problemOf(error: unknown): string {
  if (error instanceof APIError) return error.message;
  return "Something went wrong. Try again.";
}
