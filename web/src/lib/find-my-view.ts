// Pure helpers for the Tracker page: labels, ordering and map points. No imports, so
// `node --test` loads this file as code.

export type FindPerson = {
  key: string;
  name: string;
  self?: boolean;
  lat: number;
  lon: number;
  accuracy_m?: number | null;
  battery_pct?: number | null;
  recorded_at: string;
  at_home?: boolean | null;
  distance_home_m?: number | null;
};

export type HomeZone = { lat: number; lon: number; radius_m: number };

export type FindResponse = { people: FindPerson[]; home: HomeZone | null };

export type LocationSettings = {
  sharing: boolean;
  share_assistant: boolean;
  share_ha: boolean;
  viewers: string[];
};

export type LastLocation = {
  lat: number;
  lon: number;
  accuracy_m?: number | null;
  altitude_m?: number | null;
  speed_mps?: number | null;
  battery_pct?: number | null;
  recorded_at: string;
  received_at?: string | null;
};

export type LocationResponse = {
  settings: LocationSettings;
  last: LastLocation | null;
  people: { key: string; name: string }[];
  home: HomeZone | null;
};

/** "40 m", "850 m", "1.2 km", "12 km". */
export function formatDistance(metres: number): string {
  if (!Number.isFinite(metres) || metres < 0) return "";
  if (metres < 100) return `${Math.round(metres)} m`;
  if (metres < 1000) return `${Math.round(metres / 10) * 10} m`;
  const km = metres / 1000;
  if (km < 10) return `${km.toFixed(1)} km`;
  return `${Math.round(km).toLocaleString("en-GB")} km`;
}

/** "At home", "1.2 km from home", or "" when Biflok does not know where home is. */
export function placeLabel(person: Pick<FindPerson, "at_home" | "distance_home_m">): string {
  if (person.at_home) return "At home";
  if (person.distance_home_m == null) return "";
  return `${formatDistance(person.distance_home_m)} from home`;
}

/** "just now", "4 min ago", "3 h ago", "2 d ago"; "" for a time that does not parse. */
export function ageLabel(at: string | null | undefined, now: number): string {
  if (!at) return "";
  const then = Date.parse(at);
  if (Number.isNaN(then)) return "";
  const minutes = Math.floor(Math.max(0, now - then) / 60_000);
  if (minutes < 1) return "just now";
  if (minutes < 60) return `${minutes} min ago`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return `${hours} h ago`;
  return `${Math.floor(hours / 24)} d ago`;
}

/** A point older than this is drawn faded: the phone has probably stopped reporting. */
export const STALE_AFTER_MS = 2 * 60 * 60_000;

export function isStale(at: string, now: number): boolean {
  const then = Date.parse(at);
  return Number.isNaN(then) || now - then > STALE_AFTER_MS;
}

export function batteryLabel(pct: number | null | undefined): string {
  return pct == null ? "" : `${Math.round(pct)}% battery`;
}

/** The first letter of a name, upper-cased, for the map marker. */
export function initial(name: string): string {
  const first = Array.from(name.trim())[0];
  return first ? first.toLocaleUpperCase() : "?";
}

/** The signed-in person first, then everyone else by name. */
export function orderPeople<T extends Pick<FindPerson, "name" | "self" | "key">>(people: readonly T[]): T[] {
  return [...people].sort((a, b) => {
    if (Boolean(a.self) !== Boolean(b.self)) return a.self ? -1 : 1;
    return a.name.localeCompare(b.name, undefined, { sensitivity: "base" }) || a.key.localeCompare(b.key);
  });
}

/** One line under a person's name: place, battery and age, joined by " · ". */
export function personSummary(person: FindPerson, now: number): string {
  return [placeLabel(person), batteryLabel(person.battery_pct), ageLabel(person.recorded_at, now)]
    .filter(Boolean).join(" · ");
}

/** Every point the map should fit: each person and, when known, home. */
export function mapPoints(people: readonly FindPerson[], home: HomeZone | null): [number, number][] {
  const points = people.map(person => [person.lat, person.lon] as [number, number]);
  if (home) points.push([home.lat, home.lon]);
  return points;
}

/** Add or remove a viewer, keeping the list in the order `people` gives and dropping unknown keys. */
export function toggleViewer(viewers: readonly string[], key: string, on: boolean,
  people: readonly { key: string }[]): string[] {
  const chosen = new Set(viewers);
  if (on) chosen.add(key); else chosen.delete(key);
  // Only keys the server lists: an unknown key would make the save fail with 422.
  return people.map(person => person.key).filter(id => chosen.has(id));
}
