// Health › Journal (08 §8.3, 11 §11.5, HG-05): the person's journal entries, newest first with
// keyset paging, add/edit/delete, the linked partner's shared entries (read-only), and the About
// text Hale keeps with its revision history, per-revision diff and revert guarded by expected_rev.
// Reads GET /health/journal, /health/about, /health/about/revisions; writes POST/PUT/DELETE
// /health/journal[/{id}], PUT /health/about and POST /health/about/revert. Untrusted text renders as text.
import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";

import { APIError, type PageProps, type Request } from "../../lib/api";
import { formatDateTime, truncateText } from "../../lib/health-view";
import { locale } from "../../lib/locale";
import { Badge, Button, Card, ConfirmButton, EmptyState, Field, SelectField, StatusMessage } from "../../ui";
import { healthPath, healthProblemLine } from "./overview";

export const JOURNAL_LIMIT = 20;
export const ABOUT_CONFLICT = "The about text changed since you opened it";
const isRecord = (value: unknown): value is Record<string, unknown> => Boolean(value) && typeof value === "object" && !Array.isArray(value);
const str = (value: unknown): string => typeof value === "string" ? value : "";
const strings = (value: unknown): string[] => Array.isArray(value) ? value.filter((item): item is string => typeof item === "string") : [];
const level = (value: unknown): number | null => typeof value === "number" && Number.isInteger(value) && value >= 1 && value <= 5 ? value : null;

export type JournalVisibility = "private" | "partner";
export type JournalEntry = {
  id: number; person_key: string; entry_on: string; entry: string; positives: string[]; negatives: string[];
  symptoms: string[]; mood: number | null; energy: number | null; visibility: JournalVisibility; created_at: string | null;
};
export type About = { text: string; rev: number; updated_by: string | null; updated_at: string | null };
export type AboutRevision = {
  rev: number; text: string; updated_by: string; reason: string | null; reverted_from: number | null;
  created_at: string | null; diff: string;
};

export function journalEntryOf(raw: unknown): JournalEntry | null {
  if (!isRecord(raw) || typeof raw.id !== "number" || !str(raw.entry_on)) return null;
  return { id: raw.id, person_key: str(raw.person_key), entry_on: str(raw.entry_on), entry: str(raw.entry),
    positives: strings(raw.positives), negatives: strings(raw.negatives), symptoms: strings(raw.symptoms),
    mood: level(raw.mood), energy: level(raw.energy), visibility: raw.visibility === "partner" ? "partner" : "private",
    created_at: str(raw.created_at) || null };
}
const entriesOf = (list: unknown): JournalEntry[] =>
  (Array.isArray(list) ? list : []).flatMap(raw => { const entry = journalEntryOf(raw); return entry ? [entry] : []; });

export function aboutOf(raw: unknown): About {
  if (!isRecord(raw)) return { text: "", rev: 0, updated_by: null, updated_at: null };
  return { text: str(raw.text), rev: typeof raw.rev === "number" && raw.rev >= 0 ? raw.rev : 0,
    updated_by: str(raw.updated_by) || null, updated_at: str(raw.updated_at) || null };
}

export function aboutRevisionsOf(payload: unknown): AboutRevision[] {
  const list = isRecord(payload) && Array.isArray(payload.revisions) ? payload.revisions : [];
  return list.flatMap(raw => !isRecord(raw) || typeof raw.rev !== "number" ? [] : [{
    rev: raw.rev, text: str(raw.text), updated_by: str(raw.updated_by) || "unknown", reason: str(raw.reason) || null,
    reverted_from: typeof raw.reverted_from === "number" ? raw.reverted_from : null,
    created_at: str(raw.created_at) || null, diff: str(raw.diff) }]);
}

/** One unified-diff line with its kind, for colouring and screen-reader prefixes. */
export function diffLines(diff: string): { kind: "add" | "remove" | "meta" | "context"; text: string }[] {
  return diff.split("\n").filter(line => line !== "").map(line =>
    line.startsWith("+++") || line.startsWith("---") || line.startsWith("@@") ? { kind: "meta", text: line }
      : line.startsWith("+") ? { kind: "add", text: line }
        : line.startsWith("-") ? { kind: "remove", text: line } : { kind: "context", text: line });
}

export function journalPath(person?: string | null, cursor?: string | null, limit = JOURNAL_LIMIT): string {
  return healthPath(person, `/health/journal?limit=${limit}${cursor ? `&cursor=${encodeURIComponent(cursor)}` : ""}`);
}

const unauth = (error: unknown, errors?: (error: unknown) => void) => {
  if (error instanceof APIError && error.status === 401) errors?.(error);
};

export type JournalLoad = { entries: JournalEntry[]; partnerEntries: JournalEntry[]; nextCursor: string | null; problem: string };
export async function loadJournalPage(request: Request, cursor?: string | null, person?: string | null,
  errors?: (error: unknown) => void): Promise<JournalLoad> {
  try {
    const raw = await request<unknown>(journalPath(person, cursor));
    const next = isRecord(raw) && typeof raw.next_cursor === "string" && raw.next_cursor && raw.next_cursor !== cursor
      ? raw.next_cursor : null;
    return { entries: entriesOf(isRecord(raw) ? raw.entries : null),
      partnerEntries: entriesOf(isRecord(raw) ? raw.partner_entries : null), nextCursor: next, problem: "" };
  } catch (error) {
    unauth(error, errors);
    return { entries: [], partnerEntries: [], nextCursor: null, problem: healthProblemLine(error) };
  }
}

export type AboutLoad = { about: About | null; revisions: AboutRevision[]; problem: string };
export async function loadAbout(request: Request, person?: string | null,
  errors?: (error: unknown) => void): Promise<AboutLoad> {
  try {
    const [about, revisions] = await Promise.all([request<unknown>(healthPath(person, "/health/about")),
      request<unknown>(healthPath(person, "/health/about/revisions"))]);
    return { about: aboutOf(about), revisions: aboutRevisionsOf(revisions), problem: "" };
  } catch (error) {
    unauth(error, errors);
    return { about: null, revisions: [], problem: healthProblemLine(error) };
  }
}

export function revertAbout(request: Request, rev: number, expectedRev: number, person?: string | null): Promise<unknown> {
  return request(healthPath(person, "/health/about/revert"), { rev, expected_rev: expectedRev }, "POST");
}
export function saveAbout(request: Request, text: string, expectedRev: number, person?: string | null): Promise<unknown> {
  return request(healthPath(person, "/health/about"), { text, expected_rev: expectedRev }, "PUT");
}

export type JournalDraft = {
  entry_on: string; entry: string; positives: string; negatives: string; symptoms: string;
  mood: string; energy: string; visibility: JournalVisibility;
};
export function emptyJournalDraft(today: string): JournalDraft {
  return { entry_on: today, entry: "", positives: "", negatives: "", symptoms: "", mood: "", energy: "", visibility: "private" };
}
export function toJournalDraft(entry: JournalEntry): JournalDraft {
  return { entry_on: entry.entry_on, entry: entry.entry, positives: entry.positives.join("\n"),
    negatives: entry.negatives.join("\n"), symptoms: entry.symptoms.join("\n"),
    mood: entry.mood ? String(entry.mood) : "", energy: entry.energy ? String(entry.energy) : "", visibility: entry.visibility };
}
const lines = (value: string) => value.split("\n").map(line => line.trim()).filter(Boolean);
/** The request body for POST/PUT, or field errors; ``mood``/``energy`` send null when cleared. */
export function journalBody(draft: JournalDraft): { body: Record<string, unknown> | null; errors: Record<string, string> } {
  const errors: Record<string, string> = {};
  if (!/^\d{4}-\d{2}-\d{2}$/.test(draft.entry_on)) errors.entry_on = "Pick a date.";
  if (!draft.entry.trim()) errors.entry = "Write something for the entry.";
  else if (draft.entry.trim().length > 4000) errors.entry = "Keep the entry under 4000 characters.";
  if (Object.keys(errors).length) return { body: null, errors };
  return { errors, body: { entry_on: draft.entry_on, entry: draft.entry.trim(), positives: lines(draft.positives),
    negatives: lines(draft.negatives), symptoms: lines(draft.symptoms), mood: draft.mood ? Number(draft.mood) : null,
    energy: draft.energy ? Number(draft.energy) : null, visibility: draft.visibility } };
}
export function saveJournalEntry(request: Request, body: Record<string, unknown>, id: number | null,
  person?: string | null): Promise<unknown> {
  return id === null ? request(healthPath(person, "/health/journal"), body, "POST")
    : request(healthPath(person, `/health/journal/${id}`), body, "PUT");
}
export function deleteJournalEntry(request: Request, id: number, person?: string | null): Promise<unknown> {
  return request(healthPath(person, `/health/journal/${id}`), undefined, "DELETE");
}

const LEVELS = [{ value: "", label: "Not set" }, ...[1, 2, 3, 4, 5].map(n => ({ value: String(n), label: String(n) }))];
const VISIBILITY = [{ value: "private", label: "Private" }, { value: "partner", label: "Shared with partner" }];

export function JournalForm({ draft, editing, saving = false, errors = {}, onChange, onSave, onCancel }: {
  draft: JournalDraft; editing: boolean; saving?: boolean; errors?: Record<string, string>;
  onChange: (draft: JournalDraft) => void; onSave: () => void; onCancel?: () => void;
}) {
  const set = (patch: Partial<JournalDraft>) => onChange({ ...draft, ...patch });
  const list = (key: "positives" | "negatives" | "symptoms", label: string) =>
    <Field label={label} hint="One per line."><textarea rows={2} value={draft[key]} disabled={saving}
      onChange={event => set({ [key]: event.target.value } as Partial<JournalDraft>)} /></Field>;
  return <form aria-label={editing ? "Edit journal entry" : "New journal entry"}
    onSubmit={event => { event.preventDefault(); onSave(); }}>
    <h3>{editing ? "Edit entry" : "New entry"}</h3>
    <Field label="Date" error={errors.entry_on}><input type="date" value={draft.entry_on} disabled={saving}
      onChange={event => set({ entry_on: event.target.value })} /></Field>
    <Field label="Entry" error={errors.entry}><textarea rows={4} maxLength={4000} value={draft.entry} disabled={saving}
      onChange={event => set({ entry: event.target.value })} /></Field>
    {list("positives", "Good things")}{list("negatives", "Hard things")}{list("symptoms", "Symptoms")}
    <SelectField label="Mood (1–5)" value={draft.mood} options={LEVELS} disabled={saving} onChange={value => set({ mood: value })} />
    <SelectField label="Energy (1–5)" value={draft.energy} options={LEVELS} disabled={saving} onChange={value => set({ energy: value })} />
    <SelectField label="Visibility" value={draft.visibility} options={VISIBILITY} disabled={saving}
      onChange={value => set({ visibility: value === "partner" ? "partner" : "private" })} />
    <div className="button-line">
      <Button type="submit" variant="primary" busy={saving}>{editing ? "Save entry" : "Add entry"}</Button>
      {editing && <Button variant="link" disabled={saving} onClick={onCancel}>Cancel</Button>}
    </div>
  </form>;
}

export function JournalEntryItem({ entry, readOnly = false, busy = false, onEdit, onDelete }: {
  entry: JournalEntry; readOnly?: boolean; busy?: boolean; onEdit?: () => void; onDelete?: () => void;
}) {
  const extra = (label: string, items: string[]) => items.length > 0 &&
    <p className="helper">{label}: {items.map(item => truncateText(item, 200)).join(" · ")}</p>;
  return <li>
    <div><strong><time dateTime={entry.entry_on}>{entry.entry_on}</time></strong>{" "}
      <Badge tone={entry.visibility === "partner" ? "info" : "warn"}>{entry.visibility === "partner" ? "Shared" : "Private"}</Badge>
      {entry.mood !== null && <> · mood {entry.mood}/5</>}{entry.energy !== null && <> · energy {entry.energy}/5</>}</div>
    <p>{truncateText(entry.entry, 1200)}</p>
    {extra("Good", entry.positives)}{extra("Hard", entry.negatives)}{extra("Symptoms", entry.symptoms)}
    {!readOnly && <div className="button-line">
      <Button disabled={busy} onClick={onEdit} aria-label={`Edit entry from ${entry.entry_on}`}>Edit</Button>
      <ConfirmButton busy={busy} confirmLabel="Delete this entry?" aria-label={`Delete entry from ${entry.entry_on}`}
        onConfirm={() => onDelete?.()}>Delete</ConfirmButton>
    </div>}
  </li>;
}

export type JournalViewProps = {
  entries?: readonly JournalEntry[]; partnerEntries?: readonly JournalEntry[]; loading?: boolean; loadingMore?: boolean;
  problem?: string; actionProblem?: string; notice?: string; moreProblem?: string; nextCursor?: string | null;
  busyId?: number | null; form?: ReactNode; onRefresh?: () => void; onLoadMore?: () => void;
  onEdit?: (entry: JournalEntry) => void; onDelete?: (entry: JournalEntry) => void;
};
export function JournalView({ entries = [], partnerEntries = [], loading = false, loadingMore = false, problem = "",
  actionProblem = "", notice = "", moreProblem = "", nextCursor = null, busyId = null, form, onRefresh, onLoadMore,
  onEdit, onDelete }: JournalViewProps) {
  if (loading && entries.length === 0) return <Card title="Journal"><p className="helper" role="status">Loading journal…</p></Card>;
  if (problem && entries.length === 0) return <Card title="Journal"><StatusMessage tone="error">
    Could not load the journal: {problem} {onRefresh && <Button onClick={onRefresh}>Try again</Button>}
  </StatusMessage></Card>;
  return <Card title="Journal" description="Your journal entries, newest first. Hale reads them for the weekly summary."
    actions={<Button busy={loading} onClick={onRefresh}>Refresh</Button>}>
    {problem && <StatusMessage tone="error">{problem}</StatusMessage>}
    {actionProblem && <StatusMessage tone="error">{actionProblem}</StatusMessage>}
    {notice && <StatusMessage tone="ok">{notice}</StatusMessage>}
    {form}
    <h3>Entries</h3>
    {entries.length === 0
      ? <EmptyState title="No journal entries yet">Add one above, or tell Hale about your day in chat.</EmptyState>
      : <ol className="health-activity">{entries.map(entry => <JournalEntryItem key={entry.id} entry={entry}
        busy={busyId === entry.id} onEdit={() => onEdit?.(entry)} onDelete={() => onDelete?.(entry)} />)}</ol>}
    {moreProblem && <StatusMessage tone="error">{moreProblem}</StatusMessage>}
    {nextCursor
      ? <div className="button-line"><Button busy={loadingMore} disabled={loadingMore} onClick={onLoadMore}>Load more</Button></div>
      : entries.length > 0 && <p className="helper">End of journal.</p>}
    {partnerEntries.length > 0 && <>
      <h3>Shared by your partner</h3>
      <p className="helper">Read-only: entries your partner chose to share.</p>
      <ol className="health-activity">{partnerEntries.map(entry => <JournalEntryItem key={`p${entry.id}`} entry={entry} readOnly />)}</ol>
    </>}
  </Card>;
}

const authorLabel = (who: string | null) => who === "hale" ? "Hale" : who === "user" ? "You" : who ?? "—";

export function AboutRevisionItem({ revision, current, open = false, busy = false, onToggle, onRevert }: {
  revision: AboutRevision; current: boolean; open?: boolean; busy?: boolean; onToggle?: () => void; onRevert?: () => void;
}) {
  const loc = locale(), format = { locale: loc.region, timeZone: loc.timezone }, id = `about-diff-${revision.rev}`;
  return <li>
    <div><strong>Revision {revision.rev}</strong>{current && <> <Badge tone="ok">Current</Badge></>}
      {" · "}{authorLabel(revision.updated_by)}
      {revision.created_at && <> · <time dateTime={revision.created_at}>{formatDateTime(revision.created_at, format)}</time></>}
      {revision.reverted_from !== null && <> · copy of revision {revision.reverted_from}</>}</div>
    {revision.reason && <p className="helper">Reason: {truncateText(revision.reason, 300)}</p>}
    <div className="button-line">
      <Button variant="link" aria-expanded={open} aria-controls={id} onClick={onToggle}>{open ? "Hide changes" : "Show changes"}</Button>
      {!current && <ConfirmButton variant="secondary" busy={busy} confirmLabel={`Revert to revision ${revision.rev}?`}
        aria-label={`Revert to revision ${revision.rev}`} onConfirm={() => onRevert?.()}>Revert</ConfirmButton>}
    </div>
    {open && <pre id={id} className="health-diff" aria-label={`Changes in revision ${revision.rev}`}>
      {revision.diff ? diffLines(revision.diff).map((line, index) =>
        <span key={index} className={`diff-${line.kind}`}>{line.text}{"\n"}</span>) : "No changes from the previous revision."}
    </pre>}
  </li>;
}

export type AboutViewProps = {
  about?: About | null; revisions?: readonly AboutRevision[]; loading?: boolean; problem?: string; actionProblem?: string;
  notice?: string; conflict?: boolean; openRev?: number | null; revertingRev?: number | null; editing?: boolean;
  draft?: string; saving?: boolean; onRefresh?: () => void; onToggle?: (rev: number) => void; onRevert?: (rev: number) => void;
  onEdit?: () => void; onDraft?: (text: string) => void; onSave?: () => void; onCancel?: () => void;
};
export function AboutView({ about = null, revisions = [], loading = false, problem = "", actionProblem = "", notice = "",
  conflict = false, openRev = null, revertingRev = null, editing = false, draft = "", saving = false, onRefresh, onToggle,
  onRevert, onEdit, onDraft, onSave, onCancel }: AboutViewProps) {
  const loc = locale(), format = { locale: loc.region, timeZone: loc.timezone };
  if (loading && !about) return <Card title="About you"><p className="helper" role="status">Loading the about text…</p></Card>;
  if (problem && !about) return <Card title="About you"><StatusMessage tone="error">
    Could not load the about text: {problem} {onRefresh && <Button onClick={onRefresh}>Try again</Button>}
  </StatusMessage></Card>;
  const busy = revertingRev !== null || saving;
  return <Card title="About you" description="Hale's own understanding of you. Hale updates it in the monthly reflection; you can edit or revert it."
    actions={<Button busy={loading} disabled={busy} onClick={onRefresh}>Refresh</Button>}>
    {conflict && <StatusMessage tone="warn">{ABOUT_CONFLICT}. {editing
      ? "Your draft is kept; the latest version is under Revisions. Saving now replaces it."
      : "The latest version is shown below."}</StatusMessage>}
    {problem && <StatusMessage tone="error">{problem}</StatusMessage>}
    {actionProblem && <StatusMessage tone="error">{actionProblem}</StatusMessage>}
    {notice && <StatusMessage tone="ok">{notice}</StatusMessage>}
    {editing
      ? <form aria-label="Edit about text" onSubmit={event => { event.preventDefault(); onSave?.(); }}>
        <Field label="About text"><textarea rows={8} maxLength={3000} value={draft} disabled={saving}
          onChange={event => onDraft?.(event.target.value)} /></Field>
        <div className="button-line"><Button type="submit" variant="primary" busy={saving}>Save about text</Button>
          <Button variant="link" disabled={saving} onClick={onCancel}>Cancel</Button></div>
      </form>
      : <>
        {about?.text ? <div className="reply"><p style={{ whiteSpace: "pre-wrap" }}>{about.text}</p></div>
          : <EmptyState title="No about text yet">Hale writes it after the monthly reflection, or you can write it yourself.</EmptyState>}
        {about && about.rev > 0 && <p className="helper">Revision {about.rev} · {authorLabel(about.updated_by)}
          {about.updated_at && <> · <time dateTime={about.updated_at}>{formatDateTime(about.updated_at, format)}</time></>}</p>}
        <div className="button-line"><Button disabled={busy || !about} onClick={onEdit}>Edit</Button></div>
      </>}
    <h3>Revisions</h3>
    {revisions.length === 0 ? <p className="helper">No revisions yet.</p>
      : <ol className="health-activity">{revisions.map(revision => <AboutRevisionItem key={revision.rev} revision={revision}
        current={about !== null && revision.rev === about.rev} open={openRev === revision.rev} busy={revertingRev === revision.rev}
        onToggle={() => onToggle?.(revision.rev)} onRevert={() => onRevert?.(revision.rev)} />)}</ol>}
  </Card>;
}

const todayIso = () => { const now = new Date(); now.setMinutes(now.getMinutes() - now.getTimezoneOffset()); return now.toISOString().slice(0, 10); };

export function HealthJournalTab({ request, errors, person }: PageProps & { person?: string }) {
  const [entries, setEntries] = useState<JournalEntry[]>([]), [partnerEntries, setPartnerEntries] = useState<JournalEntry[]>([]);
  const [nextCursor, setNextCursor] = useState<string | null>(null), [loading, setLoading] = useState(true);
  const [loadingMore, setLoadingMore] = useState(false), [problem, setProblem] = useState(""), [moreProblem, setMoreProblem] = useState("");
  const [actionProblem, setActionProblem] = useState(""), [notice, setNotice] = useState("");
  const [draft, setDraft] = useState<JournalDraft>(() => emptyJournalDraft(todayIso()));
  const [editingId, setEditingId] = useState<number | null>(null), [formErrors, setFormErrors] = useState<Record<string, string>>({});
  const [saving, setSaving] = useState(false), [busyId, setBusyId] = useState<number | null>(null);
  const seenCursors = useRef<Set<string>>(new Set());

  const [about, setAbout] = useState<About | null>(null), [revisions, setRevisions] = useState<AboutRevision[]>([]);
  const [aboutLoading, setAboutLoading] = useState(true), [aboutProblem, setAboutProblem] = useState("");
  const [aboutAction, setAboutAction] = useState(""), [aboutNotice, setAboutNotice] = useState("");
  const [conflict, setConflict] = useState(false), [openRev, setOpenRev] = useState<number | null>(null);
  const [revertingRev, setRevertingRev] = useState<number | null>(null);
  const [aboutEditing, setAboutEditing] = useState(false), [aboutDraft, setAboutDraft] = useState(""), [aboutSaving, setAboutSaving] = useState(false);

  const loadEntries = useCallback(async () => {
    setLoading(true); setProblem(""); setMoreProblem(""); seenCursors.current = new Set();
    const result = await loadJournalPage(request, null, person, errors);
    if (result.problem) { setEntries([]); setPartnerEntries([]); setNextCursor(null); setProblem(result.problem); }
    else { setEntries(result.entries); setPartnerEntries(result.partnerEntries); setNextCursor(result.nextCursor); }
    setLoading(false);
  }, [request, errors, person]);

  const reloadAbout = useCallback(async () => {
    setAboutLoading(true); setAboutProblem("");
    const result = await loadAbout(request, person, errors);
    if (result.problem) setAboutProblem(result.problem);
    else { setAbout(result.about); setRevisions(result.revisions); }
    setAboutLoading(false);
  }, [request, errors, person]);

  useEffect(() => { void loadEntries(); void reloadAbout(); }, [loadEntries, reloadAbout]);

  async function more() {
    if (!nextCursor || loadingMore) return;
    if (seenCursors.current.has(nextCursor)) { setNextCursor(null); return; }
    const cursor = nextCursor;
    setLoadingMore(true); setMoreProblem("");
    const result = await loadJournalPage(request, cursor, person, errors);
    if (result.problem) setMoreProblem(result.problem);
    else {
      seenCursors.current.add(cursor);
      setEntries(rows => [...rows, ...result.entries.filter(entry => !rows.some(row => row.id === entry.id))]);
      setNextCursor(result.nextCursor && !seenCursors.current.has(result.nextCursor) ? result.nextCursor : null);
    }
    setLoadingMore(false);
  }

  async function save() {
    if (saving) return;
    const { body, errors: problems } = journalBody(draft);
    setFormErrors(problems);
    if (!body) return;
    setSaving(true); setActionProblem(""); setNotice("");
    try {
      const saved = journalEntryOf(await saveJournalEntry(request, body, editingId, person));
      setNotice(editingId === null ? "Added the journal entry." : "Saved the journal entry.");
      if (saved && editingId !== null) setEntries(rows => rows.map(row => row.id === saved.id ? saved : row));
      else await loadEntries();
      setEditingId(null); setDraft(emptyJournalDraft(todayIso()));
    } catch (error) {
      unauth(error, errors);
      setActionProblem(healthProblemLine(error));
    } finally { setSaving(false); }
  }

  async function remove(entry: JournalEntry) {
    if (busyId !== null) return;
    setBusyId(entry.id); setActionProblem(""); setNotice("");
    try {
      await deleteJournalEntry(request, entry.id, person);
      setNotice(`Deleted the entry from ${entry.entry_on}.`);
      setEntries(rows => rows.filter(row => row.id !== entry.id));
    } catch (error) {
      unauth(error, errors);
      if (error instanceof APIError && error.status === 404) {
        setEntries(rows => rows.filter(row => row.id !== entry.id));
        setNotice("That entry was not found; it may already have been deleted.");
      } else setActionProblem(healthProblemLine(error));
    } finally {
      setBusyId(null);
      if (editingId === entry.id) { setEditingId(null); setDraft(emptyJournalDraft(todayIso())); }
    }
  }

  async function aboutWrite(write: () => Promise<unknown>, done: string) {
    setAboutAction(""); setAboutNotice(""); setConflict(false);
    try {
      await write();
      setAboutNotice(done); setAboutEditing(false);
      await reloadAbout();
    } catch (error) {
      unauth(error, errors);
      if (error instanceof APIError && error.status === 409) { setConflict(true); await reloadAbout(); } // an open draft stays open
      else setAboutAction(healthProblemLine(error));
    }
  }

  async function revert(rev: number) {
    if (!about || revertingRev !== null) return;
    setRevertingRev(rev);
    await aboutWrite(() => revertAbout(request, rev, about.rev, person), `Reverted to revision ${rev}.`);
    setRevertingRev(null);
  }

  async function saveAboutText() {
    if (!about || aboutSaving) return;
    setAboutSaving(true);
    await aboutWrite(() => saveAbout(request, aboutDraft, about.rev, person), "Saved the about text.");
    setAboutSaving(false);
  }

  const form = <JournalForm draft={draft} editing={editingId !== null} saving={saving} errors={formErrors}
    onChange={setDraft} onSave={() => void save()}
    onCancel={() => { setEditingId(null); setFormErrors({}); setDraft(emptyJournalDraft(todayIso())); }} />;
  return <>
    <JournalView entries={entries} partnerEntries={partnerEntries} loading={loading} loadingMore={loadingMore}
      problem={problem} actionProblem={actionProblem} notice={notice} moreProblem={moreProblem} nextCursor={nextCursor}
      busyId={busyId} form={form} onRefresh={() => void loadEntries()} onLoadMore={() => void more()}
      onEdit={entry => { setEditingId(entry.id); setFormErrors({}); setDraft(toJournalDraft(entry)); }}
      onDelete={entry => void remove(entry)} />
    <AboutView about={about} revisions={revisions} loading={aboutLoading} problem={aboutProblem} actionProblem={aboutAction}
      notice={aboutNotice} conflict={conflict} openRev={openRev} revertingRev={revertingRev} editing={aboutEditing}
      draft={aboutDraft} saving={aboutSaving} onRefresh={() => { setConflict(false); void reloadAbout(); }}
      onToggle={rev => setOpenRev(current => current === rev ? null : rev)} onRevert={rev => void revert(rev)}
      onEdit={() => { setAboutDraft(about?.text ?? ""); setAboutEditing(true); setConflict(false); }}
      onDraft={setAboutDraft} onSave={() => void saveAboutText()} onCancel={() => setAboutEditing(false)} />
  </>;
}
