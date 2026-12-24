// API client for the Bees pages (UP-64). Writes go through the Hive bee actions; a stale
// base_rev comes back as 409 with the current rev.
import type { Request } from "./api";
import type { Revision } from "./automations";
import type { Bee } from "./bees-view";

export * from "./bees-view";

export type BeeRun = { id: number; automation_id: number; automation_title: string; bee_id: string; trigger_kind: string;
  started_at: string; finished_at?: string | null; duration_ms?: number | null; outcome: string; changed?: boolean;
  summary?: string | null; delivered?: boolean; error?: string | null };

const path = (id: string) => `/hive/bees/${encodeURIComponent(id)}`;

export const listAllBees = (request: Request) => request<{ bees: Bee[] }>("/hive/bees?include_disabled=true");
export const getBee = (request: Request, id: string) => request<Bee>(path(id));
export const beeTemplates = (request: Request) => request<{ templates: Bee[] }>("/hive/bee-templates");
export const beeHistory = (request: Request, id: string) => request<{ revisions: Revision[] }>(`${path(id)}/history`);
export const beeRuns = (request: Request, id: string, before?: number) =>
  request<{ runs: BeeRun[]; more: boolean }>(`${path(id)}/runs?limit=30${before ? `&before=${before}` : ""}`);
export const createBee = (request: Request, definition: Record<string, unknown>) =>
  request<{ id: string; rev: number }>("/hive/bees", { definition });
export const updateBee = (request: Request, id: string, baseRev: number, patch: Record<string, unknown>) =>
  request<{ id: string; rev: number }>(path(id), { base_rev: baseRev, patch }, "PATCH");
export const revertBee = (request: Request, id: string, toRev: number, baseRev: number) =>
  request<{ rev: number }>(`${path(id)}/revert`, { to_rev: toRev, base_rev: baseRev });
