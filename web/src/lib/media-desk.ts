// The Media bee's page data: types, its API calls and the words for a title's state.
import type { Request } from "./api";

export type TitleKind = "movie" | "tv";
export type TitleCard = {
  tmdb_id: number; type: TitleKind; title: string; year?: number; status: string; about?: string | null;
  poster: string | null; backdrop: string | null; rating: number | null; library_id?: string | null;
};
export type LibraryItem = {
  id: string; title: string; type: string; series?: string; episode?: string; year?: number; rating?: number;
  minutes?: number; progress_percent?: number; about?: string; genres?: string[]; poster: string | null;
  watched: boolean; favourite: boolean; unwatched_episodes?: number | null; tmdb_id: number | null;
};
export type Playing = { title: string; series?: string; episode?: string; user?: string; device?: string; paused?: boolean; minutes_left?: number };
export type Shelf<T> = { items: T[]; problem: string | null };
export type MediaHome = {
  connected: boolean; problem: string | null; jellyfin_url: string | null;
  playing?: Shelf<Playing>; resume?: Shelf<LibraryItem>; next_up?: Shelf<LibraryItem>; latest?: Shelf<LibraryItem>;
};
export type Trailer = { key: string; name: string; type: string };
export type Season = { number: number; episodes?: number | null; status: string };
export type TitleDetails = TitleCard & {
  tagline: string | null; minutes: number | null; genres: string[]; makers: string[];
  cast: Array<{ name: string; as?: string | null; photo: string | null }>;
  seasons: Season[]; trailers: Trailer[]; similar: TitleCard[]; jellyfin_url: string | null;
};
export type MediaRequest = {
  id: number; type: TitleKind; tmdb_id: number | null; title: string; year: number | null; poster: string | null;
  requested_by: string | null; requested_at: string | null; request: string | null; library: string | null;
  seasons: number[]; progress: number | null; mine: boolean;
};
export type RequestPage = { requests: MediaRequest[]; total: number; more: boolean; may_manage: boolean };
export type DiscoverShelf = "trending" | "movies" | "series" | "upcoming_movies" | "upcoming_series";
export type LibraryQuery = { kind: "any" | "movie" | "series"; show: "all" | "unwatched" | "favourites";
  sort: "added" | "title" | "rating" | "year"; q: string };
export type LibraryPage = { items: LibraryItem[]; total: number; start: number; jellyfin_url: string };

const base = "/hive/media";
const signal = (value?: AbortSignal) => [undefined, undefined, { signal: value }] as const;

export const getMediaHome = (request: Request) => request<MediaHome>(`${base}/home`);
export const discover = (request: Request, shelf: DiscoverShelf, page = 1) =>
  request<{ results: TitleCard[]; more: boolean }>(`${base}/discover/${shelf}?page=${page}`);
export const searchTitles = (request: Request, q: string, stop?: AbortSignal) =>
  request<{ results: TitleCard[] }>(`${base}/search?q=${encodeURIComponent(q)}`, ...signal(stop));
export const getTitle = (request: Request, kind: TitleKind, id: number, stop?: AbortSignal) =>
  request<TitleDetails>(`${base}/title/${kind}/${id}`, ...signal(stop));
export const getLibrary = (request: Request, query: LibraryQuery, start = 0, stop?: AbortSignal) =>
  request<LibraryPage>(`${base}/library?${new URLSearchParams({ ...query, start: String(start) })}`, ...signal(stop));
export const markItem = (request: Request, id: string, mark: "watched" | "favourite", on: boolean) =>
  request<unknown>(`${base}/library/${id}/${mark}`, { on }, "PUT");
export const getRequests = (request: Request, show: string, skip = 0) =>
  request<RequestPage>(`${base}/requests?show=${show}&skip=${skip}`);
export const answerRequest = (request: Request, id: number, answer: "approve" | "decline" | "retry") =>
  request<unknown>(`${base}/requests/${id}/${answer}`, undefined, "POST");
export const cancelRequest = (request: Request, id: number) => request<unknown>(`${base}/requests/${id}`, undefined, "DELETE");

export const picture = (path: string | null | undefined) => path ? `/admin/api${path}` : undefined;
export const jellyfinLink = (url: string | null | undefined, id: string | null | undefined) =>
  url && id ? `${url}/web/#/details?id=${encodeURIComponent(id)}` : null;
export const trailerAddress = (key: string) =>
  `https://www.youtube-nocookie.com/embed/${encodeURIComponent(key)}?autoplay=1&rel=0`;

/** What a poster says about having the title; nothing when nobody asked for it. */
export function statusWords(status: string | null | undefined): { text: string; tone: "ok" | "info" | "bad" } | null {
  switch (status) {
    case "available": return { text: "In the library", tone: "ok" };
    case "partly available": return { text: "Partly in the library", tone: "ok" };
    case "processing": return { text: "Downloading", tone: "info" };
    case "pending": return { text: "Requested", tone: "info" };
    default: return null;
  }
}

/** Whether there is anything left to ask for. */
export const canRequest = (title: Pick<TitleDetails, "type" | "status"> & { seasons?: Season[] }): boolean =>
  title.type === "tv" && title.seasons?.length
    ? title.seasons.some(season => season.status === "not requested")
    : !statusWords(title.status);

/** One line on how far a request got. */
export function requestWords(item: Pick<MediaRequest, "request" | "library" | "progress">): { text: string; tone: "ok" | "info" | "warn" | "bad" | "muted" } {
  if (item.request === "declined") return { text: "Declined", tone: "muted" };
  if (item.request === "failed") return { text: "Failed", tone: "bad" };
  if (item.request === "waiting for approval") return { text: "Waiting for approval", tone: "warn" };
  if (item.library === "available") return { text: "In the library", tone: "ok" };
  if (item.progress !== null) return { text: `Downloading, ${item.progress}%`, tone: "info" };
  if (item.library === "partly available") return { text: "Partly in the library", tone: "ok" };
  return { text: "Looking for a copy", tone: "info" };
}

export function runtime(minutes: number | null | undefined): string | null {
  if (!minutes) return null;
  const hours = Math.floor(minutes / 60);
  return hours ? `${hours} h${minutes % 60 ? ` ${minutes % 60} min` : ""}` : `${minutes} min`;
}

/** The title that opens the page: the first with a wide picture that the house doesn't have yet. */
export const billboard = (titles: readonly TitleCard[]): TitleCard | null =>
  titles.find(title => title.backdrop && !statusWords(title.status)) ?? titles.find(title => title.backdrop) ?? null;
