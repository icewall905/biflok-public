// Health › Activity (08 §8.3): Hale's routine runs and chat turns, newest first with keyset
// paging. "Load more" follows next_cursor, appends and dedupes; untrusted text renders as text.
import { useCallback, useEffect, useRef, useState } from "react";

import { APIError, type PageProps, type Request } from "../../lib/api";
import { formatDateTime, routineStatusLabel, truncateText } from "../../lib/health-view";
import type { ActivityEntry, ActivityPage, ChatTurn, RoutineRun } from "../../lib/health-types";
import { locale } from "../../lib/locale";
import { Link, pathFor } from "../../lib/router";
import { Badge, Button, Card, EmptyState, StatusMessage } from "../../ui";
import { healthPath, healthProblemLine, routineLabel } from "./overview";

export const ACTIVITY_LIMIT = 20;
const isRecord = (value: unknown): value is Record<string, unknown> => Boolean(value) && typeof value === "object" && !Array.isArray(value);

export function activityPath(person?: string | null, cursor?: string | null, limit = ACTIVITY_LIMIT): string {
  const query = `limit=${limit}${cursor ? `&cursor=${encodeURIComponent(cursor)}` : ""}`;
  return healthPath(person, `/health/activity?${query}`);
}

export function entryKey(entry: ActivityEntry): string {
  return entry.kind === "routine_run"
    ? `routine_run:${entry.run?.id ?? "?"}:${entry.at ?? ""}` : `chat_turn:${entry.turn?.id ?? "?"}:${entry.at ?? ""}`;
}

export function sanitizeActivityEntries(payload: unknown): ActivityEntry[] {
  const list = isRecord(payload) && Array.isArray(payload.entries) ? payload.entries : [];
  const entries: ActivityEntry[] = [];
  for (const raw of list) {
    if (!isRecord(raw)) continue;
    if (raw.kind === "routine_run" && isRecord(raw.run)) {
      entries.push({ kind: "routine_run", at: typeof raw.at === "string" ? raw.at : null,
        routine: typeof raw.routine === "string" ? raw.routine : "unknown", run: raw.run as unknown as RoutineRun });
    } else if (raw.kind === "chat_turn" && isRecord(raw.turn)) {
      entries.push({ kind: "chat_turn", at: typeof raw.at === "string" ? raw.at : null,
        turn: raw.turn as unknown as ChatTurn });
    }
  }
  return entries;
}

export function appendActivityEntries(existing: readonly ActivityEntry[], incoming: readonly ActivityEntry[]): ActivityEntry[] {
  const seen = new Set(existing.map(entryKey)), out = [...existing];
  for (const entry of incoming) {
    const key = entryKey(entry);
    if (seen.has(key)) continue;
    seen.add(key); out.push(entry);
  }
  return out;
}

export function writesLines(writes: unknown): string[] {
  if (Array.isArray(writes)) return writes.filter((line): line is string => typeof line === "string")
    .map(line => line.trim()).filter(Boolean);
  if (typeof writes === "string") return writes.split(/\r?\n/).map(line => line.trim()).filter(Boolean);
  return [];
}

export type ActivityLoad = { entries: ActivityEntry[]; nextCursor: string | null; problem: string };
export async function loadActivityPage(request: Request, cursor?: string | null, person?: string | null,
  errors?: (error: unknown) => void): Promise<ActivityLoad> {
  try {
    const raw = await request<ActivityPage>(activityPath(person, cursor));
    const next = isRecord(raw) && typeof raw.next_cursor === "string" && raw.next_cursor && raw.next_cursor !== cursor
      ? raw.next_cursor : null;
    return { entries: sanitizeActivityEntries(raw), nextCursor: next, problem: "" };
  } catch (error) {
    if (error instanceof APIError && error.status === 401) errors?.(error);
    return { entries: [], nextCursor: null, problem: healthProblemLine(error) };
  }
}

function statusTone(status: string): "ok" | "warn" | "bad" | "info" {
  return status === "ok" ? "ok" : status === "failed" ? "bad" : status === "running" ? "info" : "warn";
}

export function ActivityEntryItem({ entry, admin = false }: { entry: ActivityEntry; admin?: boolean }) {
  const loc = locale(), format = { locale: loc.region, timeZone: loc.timezone };
  if (entry.kind === "routine_run") {
    const run = entry.run, at = entry.at ?? run.started_at ?? run.finished_at, trace = run.trace_id;
    return <li>
      <div><Badge tone="info">Routine run</Badge>{" "}
        <Badge tone={statusTone(run.status)}>{routineStatusLabel(run.status) || run.status}</Badge>{" "}
        <strong>{routineLabel(entry.routine)}</strong> · <span className="quiet">slot {run.slot}</span>{" · "}
        <time dateTime={at ?? undefined}>{at ? formatDateTime(at, format) : "—"}</time>
        {run.finished_at && run.finished_at !== at && <> · finished {formatDateTime(run.finished_at, format)}</>}
        {typeof trace === "number" && <> · {admin
          ? <Link to={pathFor("monitor.turn", { turn: String(trace) })}>Trace #{trace}</Link>
          : <span>Trace #{trace}</span>}</>}
      </div>
      {run.reason && <p className="helper">Error: {truncateText(run.reason, 300)}</p>}
      {run.message_md && <div className="reply"><p>{truncateText(run.message_md, 600)}</p></div>}
    </li>;
  }
  const turn = entry.turn, at = entry.at ?? turn.sent_at, writes = writesLines(turn.writes);
  return <li>
    <div><Badge tone="info">Chat turn</Badge>{" "}
      <time dateTime={at ?? undefined}>{at ? formatDateTime(at, format) : "—"}</time></div>
    {turn.user_text && <p><strong>You:</strong> {truncateText(turn.user_text, 200)}</p>}
    {turn.reply_text && <p><strong>Hale:</strong> {truncateText(turn.reply_text, 280)}</p>}
    {turn.photo_note && <p className="helper">Picture: {truncateText(turn.photo_note, 200)}</p>}
    {writes.length > 0 && <ul className="helper">{writes.map((line, index) =>
      <li key={index}>{truncateText(line, 200)}</li>)}</ul>}
  </li>;
}

export type ActivityViewProps = {
  entries?: readonly ActivityEntry[]; loading?: boolean; loadingMore?: boolean; problem?: string;
  moreProblem?: string; nextCursor?: string | null; admin?: boolean;
  onRefresh?: () => void; onLoadMore?: () => void;
};
export function ActivityView({ entries = [], loading = false, loadingMore = false, problem = "",
  moreProblem = "", nextCursor = null, admin = false, onRefresh, onLoadMore }: ActivityViewProps) {
  if (loading && entries.length === 0) return <Card title="Activity"><p className="helper" role="status">Loading activity…</p></Card>;
  if (problem && entries.length === 0) return <Card title="Activity"><StatusMessage tone="error">
    Could not load activity: {problem} {onRefresh && <Button onClick={onRefresh}>Try again</Button>}
  </StatusMessage></Card>;
  return <Card title="Activity" description="Hale's routine runs and chat turns, newest first."
    actions={<Button busy={loading} onClick={onRefresh}>Refresh</Button>}>
    {problem && <StatusMessage tone="error">{problem}</StatusMessage>}
    {loading && entries.length > 0 && <p className="helper" role="status">Refreshing…</p>}
    {entries.length === 0
      ? <EmptyState title="No activity yet">Routine runs and chat turns appear here as Hale works.</EmptyState>
      : <ol className="health-activity">{entries.map(entry => <ActivityEntryItem key={entryKey(entry)} entry={entry} admin={admin} />)}</ol>}
    {moreProblem && <StatusMessage tone="error">{moreProblem}</StatusMessage>}
    {nextCursor
      ? <div className="button-line"><Button busy={loadingMore} disabled={loadingMore} onClick={onLoadMore}>Load more</Button></div>
      : entries.length > 0 && <p className="helper">End of activity.</p>}
  </Card>;
}

export function HealthActivityTab({ request, errors, person, admin = false }: PageProps & { person?: string; admin?: boolean }) {
  const [entries, setEntries] = useState<ActivityEntry[]>([]), [nextCursor, setNextCursor] = useState<string | null>(null);
  const [loading, setLoading] = useState(true), [loadingMore, setLoadingMore] = useState(false);
  const [problem, setProblem] = useState(""), [moreProblem, setMoreProblem] = useState("");
  const seenCursors = useRef<Set<string>>(new Set());

  const load = useCallback(async () => {
    setLoading(true); setProblem(""); setMoreProblem(""); seenCursors.current = new Set();
    const result = await loadActivityPage(request, null, person, errors);
    if (result.problem) { setEntries([]); setNextCursor(null); setProblem(result.problem); }
    else { setEntries(result.entries); setNextCursor(result.nextCursor); }
    setLoading(false);
  }, [request, errors, person]);

  useEffect(() => { void load(); }, [load]);

  async function more() {
    if (!nextCursor || loadingMore) return;
    if (seenCursors.current.has(nextCursor)) { setNextCursor(null); return; }
    const cursor = nextCursor;
    setLoadingMore(true); setMoreProblem("");
    const result = await loadActivityPage(request, cursor, person, errors);
    if (result.problem) setMoreProblem(result.problem);
    else {
      seenCursors.current.add(cursor);
      setEntries(rows => appendActivityEntries(rows, result.entries));
      setNextCursor(result.nextCursor && !seenCursors.current.has(result.nextCursor) ? result.nextCursor : null);
    }
    setLoadingMore(false);
  }

  return <ActivityView entries={entries} loading={loading} loadingMore={loadingMore} problem={problem}
    moreProblem={moreProblem} nextCursor={nextCursor} admin={admin}
    onRefresh={() => void load()} onLoadMore={() => void more()} />;
}
