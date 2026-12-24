// Pure helpers for the Changes feed (UP-65): day groups and labels. No imports, so `node --test`
// loads this file as code.

/** Local calendar day key, e.g. "2026-12-15". */
export function dayKey(at: string | number | Date): string {
  const date = new Date(at);
  return `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, "0")}-${String(date.getDate()).padStart(2, "0")}`;
}

/** "Today", "Yesterday", or a short date like "Mon 14 Dec" (with the year when it isn't this one). */
export function dayLabel(at: string | number | Date, now: number): string {
  const key = dayKey(at);
  if (key === dayKey(now)) return "Today";
  const yesterday = new Date(now);
  yesterday.setDate(yesterday.getDate() - 1);
  if (key === dayKey(yesterday)) return "Yesterday";
  const date = new Date(at);
  const sameYear = date.getFullYear() === new Date(now).getFullYear();
  return date.toLocaleDateString("en-GB", { weekday: "short", day: "numeric", month: "short", ...(sameYear ? {} : { year: "numeric" }) });
}

/** Consecutive items grouped by local day, newest group first (the input is already newest first). */
export function groupByDay<T extends { created_at: string }>(items: readonly T[], now: number): { key: string; label: string; items: T[] }[] {
  const groups: { key: string; label: string; items: T[] }[] = [];
  for (const item of items) {
    const key = dayKey(item.created_at);
    const last = groups.at(-1);
    if (last && last.key === key) last.items.push(item);
    else groups.push({ key, label: dayLabel(item.created_at, now), items: [item] });
  }
  return groups;
}

/** Where a change's target lives in the console. */
export function changeTarget(kind: string, ref: string): string | null {
  if (kind === "automation") return `/hive/automations/${encodeURIComponent(ref)}`;
  if (kind === "bee") return `/hive/bees/${encodeURIComponent(ref)}`;
  if (kind === "prompt") return "/settings/prompts";
  return null;
}
