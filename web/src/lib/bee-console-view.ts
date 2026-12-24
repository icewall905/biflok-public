// Pure helpers for the bee pages: tool argument forms from JSON schema, readable tool results and
// the words for a refused call. No imports, so `node --test` loads this file as code.

export type JsonSchema = {
  type?: string | string[];
  title?: string;
  description?: string;
  enum?: unknown[];
  const?: unknown;
  default?: unknown;
  minimum?: number;
  maximum?: number;
  minLength?: number;
  maxLength?: number;
  items?: JsonSchema;
  anyOf?: JsonSchema[];
  properties?: Record<string, JsonSchema>;
  required?: string[];
  $ref?: string;
  $defs?: Record<string, JsonSchema>;
};

export type BeeTool = {
  id: string;
  description: string;
  access: "read" | "write";
  confirmation: boolean;
  /** A write the person makes by clicking on this bee's page; never part of the bee's own runs. */
  page_action: boolean;
  parameters: JsonSchema;
};

export type BeeConsole = {
  bee: string;
  enabled: boolean;
  grants: string[];
  tools: BeeTool[];
  house: { lines: string[] } | null;
  /** The chat endpoint, relative to /admin/api. */
  chat: string;
};

export type ToolDecision = {
  status: "read" | "applied" | "unverified" | "denied" | "error" | "uncertain" | "duplicate" | string;
  reason?: string;
  tool: string;
  target?: string;
  data?: Record<string, unknown>;
  verified?: boolean;
  message?: string;
};

export type FieldKind = "text" | "number" | "integer" | "boolean" | "choice" | "list";

export type ToolField = {
  name: string;
  label: string;
  kind: FieldKind;
  required: boolean;
  description?: string;
  options?: string[];
  defaultValue?: string | boolean;
  min?: number;
  max?: number;
};

const words = (name: string) => {
  const spaced = name.replace(/_/g, " ").trim();
  return spaced === "q" ? "Search" : spaced.charAt(0).toUpperCase() + spaced.slice(1);
};

function resolve(schema: JsonSchema, root: JsonSchema): JsonSchema {
  if (schema.$ref?.startsWith("#/$defs/")) return root.$defs?.[schema.$ref.slice(8)] ?? schema;
  return schema;
}

/** The simplest type a property takes: `X | None` and `list | "all"` collapse to the first useful branch. */
function plain(schema: JsonSchema, root: JsonSchema): JsonSchema {
  const value = resolve(schema, root);
  if (!value.anyOf) return value;
  const branches = value.anyOf.map(item => resolve(item, root)).filter(item => item.type !== "null");
  const literal = branches.find(item => item.const !== undefined || item.enum);
  const best = branches.find(item => item.type && item.type !== "array") ?? literal ?? branches[0] ?? {};
  return { ...best, description: value.description ?? best.description, default: value.default ?? best.default };
}

/** One form field per tool argument, in schema order. */
export function toolFields(schema: JsonSchema): ToolField[] {
  const required = new Set(schema.required ?? []);
  return Object.entries(schema.properties ?? {}).map(([name, raw]) => {
    const prop = plain(raw, schema);
    const type = Array.isArray(prop.type) ? prop.type[0] : prop.type;
    const options = prop.enum ? prop.enum.map(String) : prop.const !== undefined ? [String(prop.const)] : undefined;
    const kind: FieldKind = options ? "choice" : type === "boolean" ? "boolean" : type === "integer" ? "integer"
      : type === "number" ? "number" : type === "array" ? "list" : "text";
    const fallback = prop.default;
    return {
      name, label: words(name), kind, required: required.has(name) && fallback === undefined,
      description: prop.description ?? raw.description, options,
      defaultValue: typeof fallback === "boolean" ? fallback : fallback === undefined || fallback === null ? undefined
        : String(fallback),
      min: prop.minimum, max: prop.maximum,
    };
  });
}

/** The arguments a filled form sends: blanks are left out so the tool's own defaults apply. */
export function toolArguments(fields: ToolField[], values: Record<string, string | boolean>): Record<string, unknown> {
  const out: Record<string, unknown> = {};
  for (const field of fields) {
    const value = values[field.name];
    if (field.kind === "boolean") {
      if (typeof value === "boolean" && value !== field.defaultValue) out[field.name] = value;
      continue;
    }
    const text = typeof value === "string" ? value.trim() : "";
    if (!text) continue;
    if (field.kind === "integer" || field.kind === "number") {
      const number = Number(text);
      if (Number.isFinite(number)) out[field.name] = field.kind === "integer" ? Math.trunc(number) : number;
    } else if (field.kind === "list") {
      out[field.name] = text.split(",").map(item => item.trim()).filter(Boolean)
        .map(item => (/^-?\d+$/.test(item) ? Number(item) : item));
    } else out[field.name] = text;
  }
  return out;
}

/** A tool with nothing required can run straight from a button. */
export function runsWithoutInput(tool: BeeTool): boolean {
  return toolFields(tool.parameters).every(field => !field.required);
}

const REASONS: Record<string, string> = {
  confirmation_required: "This needs a spoken confirmation. Ask for it in Chat, where you can confirm it.",
  invalid_arguments: "Something in the form isn't right.",
  identity_required: "Link your sign-in to a person under People first.",
  role_forbidden: "Your role may not use this.",
  writes_disabled: "Your permissions don't allow changes like this.",
  target_forbidden: "That target is blocked for changes.",
  budget_exhausted: "Too many calls at once. Try again.",
  unknown_tool: "This tool isn't available right now.",
  read_failed: "The service didn't answer.",
  write_result_unknown: "It may or may not have gone through. Check before trying again.",
};

/** What to tell the person when a call did not do what they asked, or null when it did. */
export function decisionProblem(decision: ToolDecision): string | null {
  if (["read", "applied", "unverified"].includes(decision.status)) {
    const data = decision.data ?? {};
    // Services report "not connected" or "down" as data, not as a refusal.
    if (decision.verified === false && typeof data.message === "string") return data.message;
    // A read with nothing but a message is the service saying why it has no data ("Connect PantryNanny…").
    if (typeof data.message === "string" && Object.keys(data).every(key => ["message", "outcome", "service"].includes(key))) {
      return data.message;
    }
    if (typeof data.outcome === "string" && /unavailable|error|failed/.test(data.outcome)) {
      return typeof data.message === "string" ? data.message : "The service didn't answer.";
    }
    return null;
  }
  if (decision.status === "duplicate") return "That was just done. Nothing was repeated.";
  const reason = REASONS[decision.reason ?? ""] ?? "That didn't work.";
  return decision.message ? `${reason} ${decision.message}` : reason;
}

const TITLE_KEYS = ["title", "name", "summary", "subject", "text", "label", "item", "product", "host", "ticket", "id"];
const HIDDEN_KEYS = new Set(["url", "image", "poster", "thumbnail"]);

/** The headline of one result item. */
export function itemTitle(item: Record<string, unknown>): string {
  for (const key of TITLE_KEYS) {
    const value = item[key];
    if (typeof value === "string" && value.trim()) return value.trim();
    if (typeof value === "number") return String(value);
  }
  const first = Object.values(item).find(value => typeof value === "string" && value.trim());
  return typeof first === "string" ? first : "Item";
}

/** Short "key: value" facts for one result item, leaving out its title and anything nested deeply. */
export function itemFacts(item: Record<string, unknown>, limit = 6): Array<[string, string]> {
  const title = itemTitle(item);
  const facts: Array<[string, string]> = [];
  for (const [key, value] of Object.entries(item)) {
    if (HIDDEN_KEYS.has(key) || value === null || value === undefined || value === "") continue;
    const text = scalar(value);
    if (text === null || text === title) continue;
    facts.push([words(key), text]);
    if (facts.length >= limit) break;
  }
  return facts;
}

export function scalar(value: unknown): string | null {
  if (typeof value === "string") return value.length > 240 ? `${value.slice(0, 237)}…` : value;
  if (typeof value === "number") return String(value);
  if (typeof value === "boolean") return value ? "Yes" : "No";
  if (Array.isArray(value) && value.every(item => ["string", "number"].includes(typeof item))) {
    return value.length ? value.join(", ") : null;
  }
  return null;
}

export type ResultSection = { label: string; items: Array<Record<string, unknown>> };
export type ResultView = { sections: ResultSection[]; facts: Array<[string, string]>; note?: string };

/** A tool result as lists of items and loose facts, whatever its shape. */
export function resultView(data: Record<string, unknown> | undefined): ResultView {
  const view: ResultView = { sections: [], facts: [] };
  if (!data) return view;
  for (const [key, value] of Object.entries(data)) {
    if (key === "note" && typeof value === "string") { view.note = value; continue; }
    if (Array.isArray(value) && value.some(item => item && typeof item === "object")) {
      view.sections.push({ label: words(key), items: value.filter(item => item && typeof item === "object" && !Array.isArray(item)) as Array<Record<string, unknown>> });
    } else if (value && typeof value === "object" && !Array.isArray(value)) {
      const nested = resultView(value as Record<string, unknown>);
      view.sections.push(...nested.sections.map(section => ({ ...section, label: `${words(key)} · ${section.label}` })));
      view.facts.push(...nested.facts.map(([name, text]): [string, string] => [`${words(key)} ${name.toLowerCase()}`, text]));
    } else {
      const text = scalar(value);
      if (text !== null && !["next_offset", "offset", "returned"].includes(key)) view.facts.push([words(key), text]);
    }
  }
  return view;
}

/** The first list in a result, for panels that only show items. */
export function resultItems(data: Record<string, unknown> | undefined): Array<Record<string, unknown>> {
  return resultView(data).sections[0]?.items ?? [];
}

/** A tool id as a person reads it: `jellyseerr.search` → `Jellyseerr search`. */
export function toolLabel(id: string): string {
  const [service, ...rest] = id.split(".");
  const name = service.charAt(0).toUpperCase() + service.slice(1);
  return rest.length ? `${name} ${rest.join(" ").replace(/_/g, " ")}` : name.replace(/_/g, " ");
}
