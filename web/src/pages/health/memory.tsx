// Health › Memory (08 §8.3): read-only HealthHub memories and the running chat note, with a
// confirmed delete per memory. Reads GET /health/memory; DELETE /health/memory/{key}.
import { useCallback, useEffect, useState } from "react";

import { APIError, type PageProps, type Request } from "../../lib/api";
import { formatDateTime, truncateText } from "../../lib/health-view";
import type { ChatNote, ForgetResult, MemoryItem, MemoryResponse } from "../../lib/health-types";
import { locale } from "../../lib/locale";
import { Link } from "../../lib/router";
import { Badge, Button, Card, ConfirmButton, DataTable, EmptyState, StatusMessage } from "../../ui";
import { healthPath, healthProblemLine } from "./overview";

const isRecord = (value: unknown): value is Record<string, unknown> => Boolean(value) && typeof value === "object" && !Array.isArray(value);

export function memoryItems(payload: unknown): MemoryItem[] {
  const list = isRecord(payload) && Array.isArray(payload.memories) ? payload.memories : [];
  const items: MemoryItem[] = [];
  for (const raw of list) {
    if (!isRecord(raw)) continue;
    const key = typeof raw.key === "string" ? raw.key : "";
    if (!key) continue;
    items.push({ key, value: typeof raw.value === "string" ? raw.value : String(raw.value ?? ""),
      category: typeof raw.category === "string" && raw.category.trim() ? raw.category : "other",
      importance: typeof raw.importance === "number" && Number.isFinite(raw.importance) ? raw.importance : 0,
      updated_at: typeof raw.updated_at === "string" ? raw.updated_at : null });
  }
  return items;
}

export function chatNoteOf(payload: unknown): ChatNote | null {
  const raw = isRecord(payload) && isRecord(payload.note) ? payload.note : null;
  if (!raw) return null;
  const summary = typeof raw.summary === "string" ? raw.summary : "";
  const through = typeof raw.through_turn_id === "number" && Number.isFinite(raw.through_turn_id)
    ? Math.trunc(raw.through_turn_id) : 0;
  if (!summary.trim() && !through) return null;
  return { summary, through_turn_id: through, updated_at: typeof raw.updated_at === "string" ? raw.updated_at : null };
}

export type MemoryLoad = { memories: MemoryItem[]; note: ChatNote | null; problem: string };
export async function loadMemoryTabData(request: Request, person?: string | null,
  errors?: (error: unknown) => void): Promise<MemoryLoad> {
  try {
    const raw = await request<MemoryResponse>(healthPath(person, "/health/memory"));
    return { memories: memoryItems(raw), note: chatNoteOf(raw), problem: "" };
  } catch (error) {
    if (error instanceof APIError && error.status === 401) errors?.(error);
    return { memories: [], note: null, problem: healthProblemLine(error) };
  }
}

export function deleteMemory(request: Request, key: string, person?: string | null): Promise<ForgetResult> {
  return request<ForgetResult>(healthPath(person, `/health/memory/${encodeURIComponent(key)}`), undefined, "DELETE");
}

export type MemoryViewProps = {
  memories?: readonly MemoryItem[]; note?: ChatNote | null; loaded?: boolean; loading?: boolean; problem?: string;
  actionProblem?: string; notice?: string; deleting?: string | null; onRefresh?: () => void; onDelete?: (key: string) => void;
};
export function MemoryView({ memories = [], note = null, loaded = false, loading = false, problem = "",
  actionProblem = "", notice = "", deleting = null, onRefresh, onDelete }: MemoryViewProps) {
  const loc = locale(), format = { locale: loc.region, timeZone: loc.timezone };
  if (loading && !loaded) return <Card title="Memory"><p className="helper" role="status">Loading memories…</p></Card>;
  if (problem && !loaded) return <Card title="Memory"><StatusMessage tone="error">
    Could not load memory: {problem} {onRefresh && <Button onClick={onRefresh}>Try again</Button>}
  </StatusMessage></Card>;
  return <Card title="Memory" description="What Hale remembers about you, kept in HealthHub, and the running chat note."
    actions={<Button busy={loading} onClick={onRefresh}>Refresh</Button>}>
    {problem && <StatusMessage tone="error">{problem}</StatusMessage>}
    {actionProblem && <StatusMessage tone="error">{actionProblem}</StatusMessage>}
    {notice && <StatusMessage tone="ok">{notice}</StatusMessage>}
    {loading && loaded && <p className="helper" role="status">Refreshing…</p>}
    <h3>Running note</h3>
    {note
      ? <div className="reply"><p>{truncateText(note.summary, 1200) || "No summary yet."}</p></div>
      : <p className="helper">No running note yet.</p>}
    {note && <p className="helper">
      {note.through_turn_id > 0 && <>Through turn #{note.through_turn_id} · </>}
      {note.updated_at && <>Updated <time dateTime={note.updated_at}>{formatDateTime(note.updated_at, format)}</time> · </>}
      <Link to="/health/activity">Recent turns are in Activity</Link>
    </p>}
    <h3>Memories</h3>
    {memories.length === 0
      ? <EmptyState title="No memories yet">Hale saves memories as you chat and notes what helps your coaching.
        {" "}<Link to="/health">Talk to Hale</Link></EmptyState>
      : <DataTable rows={memories} rowKey={row => row.key} columns={[
        { key: "value", header: "Memory", render: row => <span>{truncateText(row.value, 400)}</span> },
        { key: "category", header: "Category", render: row => <Badge>{row.category}</Badge> },
        { key: "importance", header: "Importance", render: row => row.importance },
        { key: "updated", header: "Updated", render: row => row.updated_at
          ? <time dateTime={row.updated_at}>{formatDateTime(row.updated_at, format)}</time> : "—" },
        { key: "actions", header: "", align: "end", render: row => <ConfirmButton
          busy={deleting === row.key} disabled={Boolean(deleting) && deleting !== row.key}
          confirmLabel={`Delete "${row.key}"?`} aria-label={`Delete memory ${row.key}`}
          onConfirm={() => onDelete?.(row.key)}>Delete</ConfirmButton> },
      ]} />}
  </Card>;
}

export function HealthMemoryTab({ request, errors, person }: PageProps & { person?: string }) {
  const [memories, setMemories] = useState<MemoryItem[]>([]);
  const [note, setNote] = useState<ChatNote | null>(null);
  const [loaded, setLoaded] = useState(false), [loading, setLoading] = useState(true);
  const [problem, setProblem] = useState(""), [actionProblem, setActionProblem] = useState("");
  const [notice, setNotice] = useState(""), [deleting, setDeleting] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true); setProblem(""); setActionProblem(""); setNotice("");
    const result = await loadMemoryTabData(request, person, errors);
    if (!result.problem) { setMemories(result.memories); setNote(result.note); setLoaded(true); }
    else if (!loaded) { setMemories([]); setNote(null); }
    setProblem(result.problem); setLoading(false);
  }, [request, errors, person, loaded]);

  useEffect(() => { void load(); /* eslint-disable-line react-hooks/exhaustive-deps */ }, [request, errors, person]);

  async function remove(key: string) {
    if (deleting) return;
    setDeleting(key); setActionProblem(""); setNotice("");
    try {
      const result = await deleteMemory(request, key, person);
      setMemories(rows => rows.filter(row => row.key !== key));
      setNotice(`Deleted memory "${result?.forgotten || key}".`);
    } catch (error) {
      if (error instanceof APIError && error.status === 401) errors(error);
      if (error instanceof APIError && error.status === 404) {
        setMemories(rows => rows.filter(row => row.key !== key));
        setNotice(`Memory "${key}" was not found; it may already have been deleted.`);
      } else setActionProblem(healthProblemLine(error));
    } finally { setDeleting(null); }
  }

  return <MemoryView memories={memories} note={note} loaded={loaded} loading={loading} problem={problem}
    actionProblem={actionProblem} notice={notice} deleting={deleting}
    onRefresh={() => void load()} onDelete={key => void remove(key)} />;
}
