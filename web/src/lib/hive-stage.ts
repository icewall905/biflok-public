// The hive stage's model: which place each bee is in, its job in a few words, and short runs held
// on screen long enough to be seen. Pure apart from the type imports, so `node --test` loads it.
import type { HiveBee } from "./hive-view";

export type Place = "out" | "door" | "back" | "comb";
export type Placed<B extends StageBee = StageBee> = { bee: B; place: Place; since: number | null };
type StageBee = Pick<HiveBee, "id" | "state" | "updated_at" | "next_run_at">;

/** A run shorter than this still shows its bee out working, or nobody would ever see it leave. */
export const MIN_OUT_MS = 6_000;
/** After this long, what a bee brought home is old news and it goes back to its cell. */
export const BACK_FOR_MS = 60 * 60_000;
/** A run event we never heard the end of stops counting after this; the poll is the truth. */
const LOST_MS = 20_000;

/** Runs heard on the event stream, by bee: when it left, and when it came home. */
export type Flights = Record<string, { run: unknown; left: number; home?: number }>;

export function applyRunEvent(flights: Flights, kind: string, data: Record<string, unknown>, now: number): Flights {
  const id = typeof data.bee_id === "string" ? data.bee_id : "";
  if (!id) return flights;
  if (kind === "run.started") return { ...flights, [id]: { run: data.run_id, left: now } };
  const flight = flights[id];
  if (kind !== "run.finished" || !flight || flight.run !== data.run_id) return flights;
  // A skipped run did no work, so the bee never left.
  if (data.outcome === "skipped") { const { [id]: _, ...rest } = flights; return rest; }
  return { ...flights, [id]: { ...flight, home: now } };
}

function aloft(flight: Flights[string] | undefined, now: number): boolean {
  if (!flight) return false;
  return now < flight.left + (flight.home === undefined ? LOST_MS : MIN_OUT_MS);
}

/** Flights still worth drawing; the same object when nothing expired, so React can skip a render. */
export function pruneFlights(flights: Flights, now: number): Flights {
  const kept = Object.entries(flights).filter(([, flight]) => aloft(flight, now));
  return kept.length === Object.keys(flights).length ? flights : Object.fromEntries(kept);
}

const OUT = new Set(["running", "probing", "in_team", "researching", "posting", "pottering"]);

function millis(at: string | null | undefined): number | null {
  const ms = at ? Date.parse(at) : NaN;
  return Number.isFinite(ms) ? ms : null;
}

export function placeOf<B extends StageBee>(bee: B, flights: Flights, now: number): Placed<B> {
  const at = millis(bee.updated_at);
  const flight = flights[bee.id];
  if (OUT.has(bee.state)) return { bee, place: "out", since: at };
  if (aloft(flight, now)) return { bee, place: "out", since: flight.left };
  if (bee.state === "needs_you") return { bee, place: "door", since: at };
  if ((bee.state === "done" || bee.state === "probe_changed") && at !== null && now - at < BACK_FOR_MS) return { bee, place: "back", since: at };
  return { bee, place: "comb", since: at };
}

/** Every bee in exactly one place. Just back: newest first. The comb: whoever leaves next first. */
export function stage<B extends StageBee>(bees: readonly B[], flights: Flights, now: number): Record<Place, Placed<B>[]> {
  const places: Record<Place, Placed<B>[]> = { out: [], door: [], back: [], comb: [] };
  for (const bee of bees) { const placed = placeOf(bee, flights, now); places[placed.place].push(placed); }
  places.back.sort((a, b) => (b.since ?? 0) - (a.since ?? 0));
  places.comb.sort((a, b) => (millis(a.bee.next_run_at) ?? Infinity) - (millis(b.bee.next_run_at) ?? Infinity) || 0);
  return places;
}

/** The bee that leaves next: the soonest of all that are home, also one that is just back or needs you. */
export function nextOut<B extends StageBee>(places: Record<Place, Placed<B>[]>): B | undefined {
  let next: B | undefined;
  for (const { bee } of [...places.comb, ...places.back, ...places.door]) {
    const at = millis(bee.next_run_at);
    if (at !== null && at < (millis(next?.next_run_at) ?? Infinity)) next = bee;
  }
  return next;
}

/** "0:42", "12:05", "1:02:05": a stopwatch, never negative. */
export function stopwatch(since: number | null, now: number): string {
  if (since === null) return "";
  const total = Math.max(0, Math.floor((now - since) / 1000));
  const h = Math.floor(total / 3600), m = Math.floor(total / 60) % 60;
  const ss = String(total % 60).padStart(2, "0");
  return h ? `${h}:${String(m).padStart(2, "0")}:${ss}` : `${m}:${ss}`;
}

/** What the bee is for, in one line. */
export function jobLine(bee: { tagline?: string | null; description?: string | null }): string {
  const own = (bee.tagline || "").trim();
  if (own) return own.replace(/\.$/, "");
  return ((bee.description || "").trim().match(/^[^.!?\n]+/)?.[0] ?? "").trim() || "Helps where it can";
}

export type JobIcon = "search" | "eye" | "mail" | "calendar" | "food" | "film" | "server" | "house" | "book"
  | "talk" | "screen" | "heart" | "news" | "hive" | "tool" | "check";

const BY_ID: Record<string, JobIcon> = {
  coordinator: "hive", home: "house", scout: "search", sentinel: "eye", archivist: "book", planner: "calendar",
  kitchen: "food", media: "film", homelab: "server", worker: "tool", "home-assistant": "talk", desktop: "screen",
  postmaster: "mail", health: "heart", worldnews: "news", technews: "news",
};
const BY_ROLE: Record<string, JobIcon> = {
  coordinator: "hive", scout: "search", sentinel: "eye", archivist: "book", planner: "calendar", speaker: "talk",
  verifier: "check", keeper: "house",
};

export function jobIcon(bee: { id: string; role?: string | null }): JobIcon {
  return BY_ID[bee.id] ?? BY_ROLE[(bee.role ?? "").toLowerCase()] ?? "tool";
}
