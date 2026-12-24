// Deep research reports (W2-32 UI; contract in upgrade-plan/wave-2/specs/D-research.md), plus a
// small markdown parser for report bodies. It understands headings, paragraphs, lists, **bold**,
// *italic*, `code`, [text](https://…) links and [n] citations; raw HTML is never interpreted.
import type { Request } from "./api";

export type ResearchStatus = "queued" | "planning" | "gathering" | "writing" | "verifying" | "done" | "partial" | "failed" | "cancelled";
export type ResearchStats = { sources_found?: number; sources_used?: number; claims?: number; claims_dropped?: number;
  model_calls?: number; tool_calls?: number; seconds?: number };
export type ResearchSummary = { id: number; question: string; depth: "quick" | "normal" | "deep"; status: ResearchStatus;
  created_at: string; finished_at?: string | null; stats?: ResearchStats };
export type ResearchSource = { n: number; url: string; title?: string | null; fetched_at?: string | null; notes?: unknown };
export type ResearchReport = ResearchSummary & { body?: string | null; summary?: string | null; error?: string | null };

export const DEPTHS = [
  { id: "quick", label: "Quick", hint: "A few sources, a minute or two." },
  { id: "normal", label: "Normal", hint: "A solid answer with a handful of good sources." },
  { id: "deep", label: "Deep", hint: "Many sources, checked carefully. Takes longer." },
] as const;

export const RUNNING: readonly ResearchStatus[] = ["queued", "planning", "gathering", "writing", "verifying"];
const STEPS: ResearchStatus[] = ["planning", "gathering", "writing", "verifying"];

export function statusText(status: ResearchStatus): string {
  return ({ queued: "Waiting to start", planning: "Planning the questions", gathering: "Reading sources",
    writing: "Writing the report", verifying: "Checking every citation", done: "Done",
    partial: "Partly done: it ran out of time or budget", failed: "Failed", cancelled: "Cancelled" } as const)[status] ?? status;
}

/** Steps done so far, for the hex progress (0–4). */
export function stepIndex(status: ResearchStatus): number {
  if (status === "done" || status === "partial") return STEPS.length;
  const at = STEPS.indexOf(status);
  return at < 0 ? 0 : at;
}

export const listReports = (request: Request, before?: number) =>
  request<{ reports: ResearchSummary[]; more?: boolean }>(`/hive/research${before ? `?before=${before}` : ""}`);
export const getReport = (request: Request, id: number) =>
  request<{ report: ResearchReport; sources: ResearchSource[] }>(`/hive/research/${id}`);
export const startReport = (request: Request, question: string, depth: string) =>
  request<{ report_id: number; status: ResearchStatus }>("/hive/research", { question, depth });
export const cancelReport = (request: Request, id: number) =>
  request<{ status: ResearchStatus }>(`/hive/research/${id}/cancel`, {});
export const deleteReport = (request: Request, id: number) =>
  request<{ ok: boolean }>(`/hive/research/${id}`, undefined, "DELETE");

export type Inline =
  | { t: "text"; v: string } | { t: "b"; v: Inline[] } | { t: "i"; v: Inline[] } | { t: "code"; v: string }
  | { t: "link"; href: string; v: Inline[] } | { t: "cite"; n: number };
export type Block =
  | { t: "h"; level: 2 | 3 | 4; v: Inline[] } | { t: "p"; v: Inline[] } | { t: "ul" | "ol"; items: Inline[][] };

const INLINE = /(\*\*[^*]+\*\*|\*[^*\s][^*]*\*|`[^`]+`|\[(\d{1,3})\]|\[[^\]]+\]\(https?:\/\/[^\s)]+\))/g;

export function parseInline(text: string): Inline[] {
  const out: Inline[] = [];
  let last = 0;
  for (const match of text.matchAll(INLINE)) {
    const at = match.index ?? 0;
    if (at > last) out.push({ t: "text", v: text.slice(last, at) });
    const token = match[0];
    if (match[2]) out.push({ t: "cite", n: Number(match[2]) });
    else if (token.startsWith("**")) out.push({ t: "b", v: parseInline(token.slice(2, -2)) });
    else if (token.startsWith("`")) out.push({ t: "code", v: token.slice(1, -1) });
    else if (token.startsWith("[")) {
      const close = token.indexOf("](");
      out.push({ t: "link", href: token.slice(close + 2, -1), v: parseInline(token.slice(1, close)) });
    } else out.push({ t: "i", v: parseInline(token.slice(1, -1)) });
    last = at + token.length;
  }
  if (last < text.length) out.push({ t: "text", v: text.slice(last) });
  return out;
}

export function parseMarkdown(source: string): Block[] {
  const blocks: Block[] = [];
  let para: string[] = [];
  let list: { t: "ul" | "ol"; items: Inline[][] } | null = null;
  const flush = () => {
    if (para.length) blocks.push({ t: "p", v: parseInline(para.join(" ")) });
    para = [];
    if (list) blocks.push(list);
    list = null;
  };
  for (const raw of source.replace(/\r\n/g, "\n").split("\n")) {
    const line = raw.trimEnd();
    const heading = /^(#{1,4})\s+(.*)$/.exec(line);
    const bullet = /^\s*[-*]\s+(.*)$/.exec(line);
    const numbered = /^\s*\d+[.)]\s+(.*)$/.exec(line);
    if (!line.trim()) { flush(); continue; }
    if (heading) {
      flush();
      blocks.push({ t: "h", level: Math.min(4, Math.max(2, heading[1].length + 1)) as 2 | 3 | 4, v: parseInline(heading[2]) });
    } else if (bullet || numbered) {
      if (para.length) { blocks.push({ t: "p", v: parseInline(para.join(" ")) }); para = []; }
      const kind = bullet ? "ul" : "ol";
      if (!list || list.t !== kind) { if (list) blocks.push(list); list = { t: kind, items: [] }; }
      list.items.push(parseInline((bullet ?? numbered)![1]));
    } else {
      if (list) { blocks.push(list); list = null; }
      para.push(line.trim());
    }
  }
  flush();
  return blocks;
}

/** Citation numbers used in a body that have no source: should be none (G19). */
export function missingCitations(body: string, sources: readonly { n: number }[]): number[] {
  const known = new Set(sources.map(source => source.n));
  const used = [...body.matchAll(/\[(\d{1,3})\]/g)].map(match => Number(match[1]));
  return [...new Set(used.filter(n => !known.has(n)))];
}

export function hostOf(url: string): string {
  try { return new URL(url).hostname.replace(/^www\./, ""); } catch { return url; }
}

// Search settings (which SearXNG engines research uses). Admin routes; empty lists = SearXNG defaults.
export type SearchSettings = {
  engines: string[]; categories: string[]; language: string | null; safesearch: 0 | 1 | 2;
  updated_at?: string | null; updated_by?: string | null; service?: boolean;
};
export type SearchEngine = { name: string; categories: string[] };
export type SearchResult = { url: string; title: string; snippet?: string };

export const SAFESEARCH = [
  { value: "0", label: "Off" }, { value: "1", label: "Moderate" }, { value: "2", label: "Strict" },
] as const;
export const LANGUAGES = [
  { value: "", label: "SearXNG's default" }, { value: "all", label: "Any language" }, { value: "en", label: "English" },
  { value: "da", label: "Danish" }, { value: "sv", label: "Swedish" }, { value: "nb", label: "Norwegian" },
  { value: "de", label: "German" }, { value: "fr", label: "French" }, { value: "es", label: "Spanish" },
] as const;

export const getSearchSettings = (request: Request) => request<SearchSettings>("/hive/research/search-settings");
export const saveSearchSettings = (request: Request, value: SearchSettings) =>
  request<SearchSettings>("/hive/research/search-settings", {
    engines: value.engines, categories: value.categories, language: value.language || null, safesearch: value.safesearch,
  }, "PUT");
export const listSearchEngines = (request: Request) =>
  request<{ engines: SearchEngine[]; categories: string[] }>("/hive/research/search-engines");
export const trySearch = (request: Request, query: string, settings?: SearchSettings) =>
  request<{ results: SearchResult[]; error: string | null }>("/hive/research/search-settings/test", {
    query, ...(settings ? { settings: {
      engines: settings.engines, categories: settings.categories, language: settings.language || null,
      safesearch: settings.safesearch,
    } } : {}),
  });

/** One line describing the settings: "duckduckgo, arxiv · English · safe search moderate". */
export function searchSummary(value: SearchSettings): string {
  const engines = value.engines.length ? value.engines.join(", ") : "SearXNG's default engines";
  const categories = value.categories.length ? ` in ${value.categories.join(", ")}` : "";
  const language = LANGUAGES.find(item => item.value === (value.language ?? ""))?.label ?? value.language;
  const safe = SAFESEARCH.find(item => Number(item.value) === value.safesearch)?.label.toLowerCase();
  return `${engines}${categories} · ${language} · safe search ${safe}`;
}

/** Engines whose name or categories contain the filter text. */
export function filterEngines(engines: readonly SearchEngine[], filter: string): SearchEngine[] {
  const needle = filter.trim().toLowerCase();
  if (!needle) return [...engines];
  return engines.filter(item => item.name.toLowerCase().includes(needle)
    || item.categories.some(category => category.toLowerCase().includes(needle)));
}
