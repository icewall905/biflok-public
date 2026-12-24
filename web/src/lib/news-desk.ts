// The news bees' desk: types, API calls and the small rules the front page follows.
import type { Request } from "./api";

/** The bees that keep a news desk (server: hive/news.py DESKS). */
export const NEWS_BEES: ReadonlySet<string> = new Set(["worldnews", "technews"]);

export type NewsView = "for_you" | "latest" | "liked" | "disliked";
export type Vote = -1 | 0 | 1;
export type Story = {
  id: number; source_id: number | null; url: string; title: string; summary: string; outlet: string;
  published_at: string; found_at: string; image: boolean; vote: Vote; why?: string | null;
};
export type NewsSource = {
  id: number; kind: "feed" | "topic"; name: string; value: string; enabled: boolean; checked_at: string | null;
  problem: string | null; stories: number; liked: number; disliked: number;
};
export type Suggestion = { kind: "feed" | "topic"; name: string; value: string };
export type NewsPage = {
  bee: string; view: NewsView; now: string; stories: Story[]; sources: NewsSource[]; suggestions: Suggestion[];
  votes: { liked: number; disliked: number }; topics: boolean;
};

const base = (bee: string) => `/hive/news/${encodeURIComponent(bee)}`;

export function getNews(request: Request, bee: string, view: NewsView, source: number | null, q: string, stop?: AbortSignal) {
  const query = new URLSearchParams({ view });
  if (source !== null) query.set("source", String(source));
  if (q.trim()) query.set("q", q.trim());
  return request<NewsPage>(`${base(bee)}?${query}`, undefined, undefined, { signal: stop });
}
export const followSource = (request: Request, bee: string, value: string, name?: string) =>
  request<{ id: number; name: string; added: number }>(`${base(bee)}/sources`, name ? { value, name } : { value });
export const switchSource = (request: Request, bee: string, id: number, enabled: boolean) =>
  request<unknown>(`${base(bee)}/sources/${id}`, { enabled }, "PATCH");
export const removeSource = (request: Request, bee: string, id: number) =>
  request<unknown>(`${base(bee)}/sources/${id}`, undefined, "DELETE");
export const checkNews = (request: Request, bee: string) =>
  request<{ checked: number; added: number }>(`${base(bee)}/refresh`, undefined, "POST");
export const voteOn = (request: Request, bee: string, id: number, vote: Vote) =>
  request<unknown>(`${base(bee)}/items/${id}/vote`, { vote }, "PUT");
export const storyPicture = (bee: string, id: number) => `/admin/api${base(bee)}/items/${id}/image`;

/** Pressing the vote you already gave takes it back. */
export const nextVote = (current: Vote, pressed: 1 | -1): Vote => current === pressed ? 0 : pressed;

/** The front page: one lead, a few beside it, the rest below. The lead is the first of the top stories with a picture. */
export function layOut(stories: readonly Story[]): { lead: Story | null; beside: Story[]; rest: Story[] } {
  if (stories.length < 4) return { lead: null, beside: [], rest: [...stories] };
  const at = Math.max(0, stories.slice(0, 5).findIndex(story => story.image));
  const others = stories.filter((_, index) => index !== at);
  return { lead: stories[at], beside: others.slice(0, 3), rest: others.slice(3) };
}

/** When the sources were last read: the newest check. */
export const lastChecked = (sources: readonly NewsSource[]): string | null =>
  sources.reduce<string | null>((latest, source) =>
    source.checked_at && (!latest || Date.parse(source.checked_at) > Date.parse(latest)) ? source.checked_at : latest, null);
