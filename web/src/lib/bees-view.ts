// Pure helpers for the Bees pages (UP-64): the form ⇄ definition mapping, the smallest patch,
// tool-grant grouping and new-bee ids. No imports, so `node --test` loads this file as code.

export type BeeBudget = { max_seconds?: number; max_output_tokens?: number; max_tool_calls?: number };

export type Bee = {
  id: string;
  name: string;
  role: string;
  mascot: string;
  accent: string;
  description: string;
  skills: string[];
  prompt: string;
  model_role: string;
  tool_grants: string[];
  budget?: BeeBudget | null;
  colony_role?: string | null;
  owner_person?: string | null;
  enabled: boolean;
  seeded_from?: string | null;
  kind?: string | null;
  tool_pack?: string | null;
  avatar?: string | null;
  tagline?: string | null;
  rev: number;
  updated_at?: string | null;
};

export const BEE_ROLES = ["coordinator", "worker", "scout", "archivist", "sentinel", "planner", "verifier", "speaker", "custom"] as const;
export const BEE_MASCOTS = ["coordinator", "worker", "scout", "archivist", "sentinel", "planner", "verifier", "speaker", "bee"] as const;
export const BEE_ACCENTS = ["honey", "bronze", "teal", "hive", "cream"] as const;
export const COLONY_ROLES = ["", "scout", "worker", "archivist", "sentinel", "verifier"] as const;
export const MAX_SKILLS = 3;
/** The server's budget bounds (hive/schema.py); a value outside them is refused on save. */
export const BUDGET_LIMITS = { seconds: [5, 300], output_tokens: [128, 32768], tool_calls: [0, 32] } as const;
export const BEE_ID_PATTERN = /^[a-z][a-z0-9-]{1,39}$/;

export type BeeForm = {
  name: string;
  role: string;
  mascot: string;
  accent: string;
  /** Portrait id from the avatar library; empty means the built-in default. */
  avatar: string;
  /** Tool pack id (W2-01); empty means none. Its grants are added to tool_grants. */
  tool_pack: string;
  tagline: string;
  description: string;
  skills: string[];          // always MAX_SKILLS slots; blanks are dropped on save
  prompt: string;
  model_role: string;
  tool_grants: string[];
  budget_seconds: number | null;
  budget_output_tokens: number | null;
  budget_tool_calls: number | null;
  colony_role: string;
  enabled: boolean;
};

export function beeToForm(bee: Bee): BeeForm {
  const skills = [...(bee.skills ?? [])].slice(0, MAX_SKILLS);
  while (skills.length < MAX_SKILLS) skills.push("");
  return {
    name: bee.name,
    role: bee.role,
    mascot: bee.mascot ?? "bee",
    accent: bee.accent ?? "honey",
    avatar: bee.avatar ?? "",
    tool_pack: bee.tool_pack ?? "",
    tagline: bee.tagline ?? "",
    description: bee.description ?? "",
    skills,
    prompt: bee.prompt ?? "",
    model_role: bee.model_role || "primary",
    tool_grants: [...(bee.tool_grants ?? [])],
    budget_seconds: bee.budget?.max_seconds ?? null,
    budget_output_tokens: bee.budget?.max_output_tokens ?? null,
    budget_tool_calls: bee.budget?.max_tool_calls ?? null,
    colony_role: bee.colony_role ?? "",
    enabled: bee.enabled,
  };
}

/** The definition fields a form stands for, or the first problem in words. */
export function formToBeeFields(form: BeeForm, base: Partial<Bee> | null): { fields?: Partial<Bee>; error?: string } {
  if (!form.name.trim()) return { error: "Give the bee a name." };
  if (!form.description.trim()) return { error: "Say in one line what the bee does." };
  if (form.description.length > 500) return { error: "Keep the description under 500 characters." };
  const skills = form.skills.map(skill => skill.trim()).filter(Boolean);
  const checks: [number | null, readonly [number, number], string][] = [
    [form.budget_seconds, BUDGET_LIMITS.seconds, "the time limit"],
    [form.budget_output_tokens, BUDGET_LIMITS.output_tokens, "output tokens"],
    [form.budget_tool_calls, BUDGET_LIMITS.tool_calls, "tool calls"],
  ];
  for (const [value, [low, high], label] of checks) {
    if (value !== null && (value < low || value > high)) return { error: `Keep ${label} between ${low} and ${high}.` };
  }
  if (skills.some(skill => skill.length > 64)) return { error: "Keep each skill under 64 characters." };
  const anyBudget = form.budget_seconds !== null || form.budget_output_tokens !== null || form.budget_tool_calls !== null;
  const budget: BeeBudget | null = !anyBudget ? (base?.budget ?? null) : {
    ...(base?.budget ?? {}),
    ...(form.budget_seconds !== null ? { max_seconds: form.budget_seconds } : {}),
    ...(form.budget_output_tokens !== null ? { max_output_tokens: form.budget_output_tokens } : {}),
    ...(form.budget_tool_calls !== null ? { max_tool_calls: form.budget_tool_calls } : {}),
  };
  return {
    fields: {
      name: form.name.trim(),
      role: form.role,
      mascot: form.mascot,
      accent: form.accent,
      ...(form.avatar || base?.avatar ? { avatar: form.avatar || null } : {}),
      ...(form.tool_pack || base?.tool_pack ? { tool_pack: form.tool_pack || null } : {}),
      ...(form.tagline.trim() || base?.tagline ? { tagline: form.tagline.trim() || null } : {}),
      description: form.description.trim(),
      skills,
      prompt: form.prompt,
      model_role: form.model_role.trim() || "primary",
      tool_grants: form.tool_grants,
      budget,
      colony_role: form.colony_role || null,
      enabled: form.enabled,
    },
  };
}

/** Only the fields that differ from the saved bee. */
export function minimalBeePatch(saved: Bee, fields: Partial<Bee>): Partial<Bee> {
  const patch: Record<string, unknown> = {};
  for (const [key, value] of Object.entries(fields)) {
    if (JSON.stringify((saved as Record<string, unknown>)[key] ?? null) !== JSON.stringify(value ?? null)) patch[key] = value;
  }
  return patch as Partial<Bee>;
}

// ── Tool grants ──────────────────────────────────────────────────────────────────────────────

export type ToolEntry = { id: string; access: string; description: string; confirmation?: boolean };

const ACCESS_ORDER = ["read", "write", "act", "admin"];
const ACCESS_LABELS: Record<string, string> = {
  read: "Read only", write: "Changes things", act: "Acts in the house", admin: "Administration",
};

export function accessLabel(access: string): string {
  return ACCESS_LABELS[access] ?? access.charAt(0).toUpperCase() + access.slice(1);
}

/** The catalog grouped by access level, safest first; tools sorted by id inside a group. */
export function groupTools<T extends ToolEntry>(catalog: readonly T[]): { access: string; tools: T[] }[] {
  const groups = new Map<string, T[]>();
  for (const tool of catalog) groups.set(tool.access, [...(groups.get(tool.access) ?? []), tool]);
  const rank = (access: string) => { const index = ACCESS_ORDER.indexOf(access); return index < 0 ? ACCESS_ORDER.length : index; };
  return [...groups.entries()]
    .sort(([a], [b]) => rank(a) - rank(b) || a.localeCompare(b))
    .map(([access, tools]) => ({ access, tools: [...tools].sort((a, b) => (a.id < b.id ? -1 : a.id > b.id ? 1 : 0)) }));
}

/** Grants the checklist can't show as one tool: wildcards (`web.*`) and ids missing from the catalog. */
export function extraGrants(grants: readonly string[], catalog: readonly ToolEntry[]): string[] {
  const ids = new Set(catalog.map(tool => tool.id));
  return grants.filter(grant => grant.endsWith(".*") || !ids.has(grant));
}

/** Whether a wildcard grant already covers a tool, so its own box shows as included. */
export function coveredBy(grants: readonly string[], tool: string): string | null {
  return grants.find(grant => grant.endsWith(".*") && (tool === grant.slice(0, -2) || tool.startsWith(grant.slice(0, -1)))) ?? null;
}

// ── New bees ─────────────────────────────────────────────────────────────────────────────────

/** A free id like `scout-2` from a name, avoiding the ones taken. */
export function newBeeId(name: string, taken: readonly string[]): string {
  let base = name.toLowerCase().normalize("NFKD").replace(/[̀-ͯ]/g, "")
    .replace(/æ/g, "ae").replace(/ø/g, "o").replace(/å/g, "a")
    .replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "");
  if (!/^[a-z]/.test(base)) base = `bee-${base}`.replace(/-+$/, "");
  base = base.slice(0, 36).replace(/-+$/, "");
  if (base.length < 2) base = "bee";
  const used = new Set(taken);
  if (!used.has(base)) return base;
  for (let index = 2; ; index++) {
    const candidate = `${base}-${index}`;
    if (!used.has(candidate)) return candidate;
  }
}

/** A blank form, or one filled from a brand template (renamed so it doesn't clash). */
export function templateToForm(template: Bee | null): BeeForm {
  if (!template) {
    return beeToForm({ id: "", name: "", role: "custom", mascot: "bee", accent: "honey", description: "", skills: [],
      prompt: "", model_role: "primary", tool_grants: [], budget: null, colony_role: null, enabled: true, rev: 1 });
  }
  return { ...beeToForm(template), name: `${template.name} 2`, enabled: true };
}

/** Lines of a prompt that differ from the template, for the "reset to template" preview. */
export function promptChanges(current: string, template: string): { kind: "same" | "del" | "add"; text: string }[] {
  const a = template.split("\n");
  const b = current.split("\n");
  // Longest common subsequence on lines: prompts are short, so O(n·m) is fine.
  const table = Array.from({ length: a.length + 1 }, () => new Array<number>(b.length + 1).fill(0));
  for (let i = a.length - 1; i >= 0; i--) {
    for (let j = b.length - 1; j >= 0; j--) {
      table[i][j] = a[i] === b[j] ? table[i + 1][j + 1] + 1 : Math.max(table[i + 1][j], table[i][j + 1]);
    }
  }
  const out: { kind: "same" | "del" | "add"; text: string }[] = [];
  let i = 0;
  let j = 0;
  while (i < a.length || j < b.length) {
    if (i < a.length && j < b.length && a[i] === b[j]) { out.push({ kind: "same", text: a[i] }); i++; j++; }
    else if (j < b.length && (i >= a.length || table[i][j + 1] >= table[i + 1][j])) { out.push({ kind: "add", text: b[j] }); j++; }
    else { out.push({ kind: "del", text: a[i] }); i++; }
  }
  return out;
}
