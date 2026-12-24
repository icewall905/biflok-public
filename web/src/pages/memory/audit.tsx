// Memory › Audit: every stored memory, with the raw edit, the restore and its history.
import { useEffect, useState, type FormEvent } from "react";
import { query, type PageProps, type Request } from "../../lib/api";
import { Badge, Button, Card, Field, NumberField, Page, SelectField, StatusMessage, Tabs,
  TextField } from "../../ui";
import { memoryTabs } from "./index";
import { TurnLink } from "./turn-link";
import { dateTime } from "../../lib/locale";

type Owner = { person: string; active: number; forgotten: number };
type Memory = {
  id: number;
  person: string;
  assistant: string;
  category: string;
  content: string;
  importance: number;
  created_at: string;
  updated_at: string;
  sensitivity: string;
  source: string;
  deleted_at: string | null;
  turn: number | null;
};
type MemoryEvent = { id: number; kind: string; created_at: string; detail: Record<string, unknown> };

const categories = [
  { value: "fact", label: "Fact" },
  { value: "preference", label: "Preference" },
  { value: "event", label: "Event" },
  { value: "routine", label: "Routine" },
];

const eventLabels: Record<string, string> = {
  remember: "Saved", recall: "Recalled", forget: "Removed", curate: "Curated", edit: "Edited",
  restore: "Restored",
};

const pageSize = 25;
const readable = (key: string) => key.replaceAll("_", " ");
const scopeName = (scope: string) => scope.startsWith("person:") ? scope.slice(7) : scope;
const formatDate = (value: string) => dateTime(value);

const eventsPath = (memory: Memory) => `/workbench/memories/${memory.id}/events${query({ person: memory.person })}`;

export function MemoryAuditPage({ request, errors }: PageProps) {
  const [owners, setOwners] = useState<Owner[]>();
  const [person, setPerson] = useState("");
  const [category, setCategory] = useState("");
  const [search, setSearch] = useState("");
  const [applied, setApplied] = useState("");
  const [importance, setImportance] = useState<number | null>(null);
  const [removed, setRemoved] = useState(false);
  const [rows, setRows] = useState<Memory[]>();
  const [more, setMore] = useState(false);
  const [paging, setPaging] = useState(false);
  const [notice, setNotice] = useState("");
  const [problem, setProblem] = useState("");
  const [version, setVersion] = useState(0);
  const selected = owners?.find(owner => owner.person === person);

  useEffect(() => {
    let active = true;
    void request<Owner[]>("/workbench/memory-people").then(items => {
      if (!active) return;
      setOwners(items);
      setPerson(current => current || (items.find(item => item.active > 0) ?? items[0])?.person || "");
    }).catch(error => { if (active) errors(error); });
    return () => { active = false; };
  }, [request, version]);

  const params: Record<string, string | number> = { person, forgotten: String(removed), limit: pageSize };
  if (category) params.category = category;
  if (applied) params.search = applied;
  if (importance !== null) params.importance = importance;
  const endpoint = `/workbench/memories${query(params)}`;

  useEffect(() => {
    let active = true;
    setRows(undefined);
    setMore(false);
    if (person) void request<Memory[]>(endpoint).then(items => {
      if (!active) return;
      setRows(items);
      setMore(items.length === pageSize);
    }).catch(error => {
      if (!active) return;
      setRows([]);
      errors(error);
    });
    return () => { active = false; };
  }, [request, endpoint, person, version]);

  async function mutate(action: () => Promise<unknown>, message: string) {
    setProblem("");
    setNotice("");
    try {
      await action();
      setNotice(message);
      setVersion(value => value + 1);
      return true;
    } catch (error) {
      if ((error as { status?: number }).status === 409) setProblem("That memory changed. Reload before editing it again.");
      else errors(error);
      return false;
    }
  }

  async function loadMore() {
    const last = rows?.at(-1);
    if (!last || paging) return;
    setPaging(true);
    setProblem("");
    try {
      const items = await request<Memory[]>(`${endpoint}&before=${last.id}`);
      setRows(current => [...(current ?? []), ...items]);
      setMore(items.length === pageSize);
    } catch (error) {
      errors(error);
    } finally { setPaging(false); }
  }

  return <Page title="Memory audit">
    <Tabs tabs={memoryTabs} active="memory.audit" />
    <Card title="Find memories" appliesTo="Whole household"
      description="Every stored memory, including the ones replies no longer use. Editing here changes what was stored, not what an assistant was told.">
      <SelectField label="Person or scope" value={person} disabled={!owners}
        options={owners?.map(owner => ({
          value: owner.person,
          label: `${scopeName(owner.person)} · ${owner.active} active${owner.forgotten ? ` · ${owner.forgotten} removed` : ""}`,
        })) ?? []}
        onChange={setPerson} />
      <SelectField label="Kind" value={category}
        options={[{ value: "", label: "All kinds" }, ...categories]}
        onChange={setCategory} />
      <TextField label="Search memory text" value={search} maxLength={128}
        onChange={setSearch} />
      <NumberField label="Minimum importance" value={importance} min={0} max={1} step={0.05}
        hint="From 0 to 1. Leave blank for every memory."
        onChange={setImportance} />
      <div className="button-line">
        <Button variant={removed ? "secondary" : "primary"} aria-pressed={!removed}
          onClick={() => setRemoved(false)}>Active</Button>
        <Button variant={removed ? "primary" : "secondary"} aria-pressed={removed}
          onClick={() => setRemoved(true)}>Removed</Button>
        <Button onClick={() => setApplied(search.trim())}>Search</Button>
      </div>
    </Card>

    <Card title="Stored memories" appliesTo="Whole household"
      description={selected
        ? `${selected.active} active and ${selected.forgotten} removed in ${scopeName(person)}.`
        : "Choose a person or scope to list its memories."}
      actions={<Button disabled={paging || !rows?.length}
        onClick={() => { setNotice(""); setVersion(value => value + 1); }}>Refresh</Button>}>
      {notice && <StatusMessage tone="ok">{notice}</StatusMessage>}
      {problem && <StatusMessage tone="error">{problem}</StatusMessage>}
      {rows === undefined
        ? <StatusMessage tone="info">Loading memories…</StatusMessage>
        : rows.length
          ? <ul className="memory-list">{rows.map(row => <li key={`${row.id}-${row.updated_at}`} className="memory-card">
            <MemoryRow memory={row} request={request} errors={errors} removed={removed}
              onChanged={(action, message) => mutate(action, message)} />
          </li>)}</ul>
          : <p className="helper">{removed ? "Nothing removed in this scope." : "No memories in this scope."}</p>}
      {more && <Button disabled={paging} onClick={() => void loadMore()}>
        {paging ? "Loading…" : "Load older memories"}</Button>}
    </Card>
  </Page>;
}

function MemoryRow({ memory, request, errors, removed, onChanged }: {
  memory: Memory;
  request: Request;
  errors: (error: unknown) => void;
  removed: boolean;
  onChanged: (action: () => Promise<unknown>, message: string) => Promise<boolean>;
}) {
  const [draft, setDraft] = useState({
    category: memory.category, content: memory.content, importance: memory.importance,
  });
  const [editing, setEditing] = useState(false);
  const [history, setHistory] = useState<MemoryEvent[]>();
  const [busy, setBusy] = useState(false);
  const person = query({ person: memory.person });

  async function loadHistory() {
    if (history) { setHistory(undefined); return; }
    setBusy(true);
    try {
      setHistory(await request<MemoryEvent[]>(eventsPath(memory)));
    } catch (error) {
      errors(error);
    } finally { setBusy(false); }
  }

  async function save(event: FormEvent) {
    event.preventDefault();
    if (!draft.content.trim()) return;
    const saved = await onChanged(() => request<Memory>(`/workbench/memories/${memory.id}${person}`, {
      category: draft.category, content: draft.content.trim(), importance: draft.importance,
      expected_updated_at: memory.updated_at,
    }, "PUT"), "Memory saved.");
    if (saved) setEditing(false);
  }

  return <>
    <p className="memory-content">{memory.content}</p>
    <p className="memory-meta">
      <Badge>{categories.find(item => item.value === memory.category)?.label ?? memory.category}</Badge>
      <span>{Math.round(memory.importance * 100)}% importance</span>
      <span>{memory.source}</span>
      {memory.sensitivity !== "normal" && <Badge tone="warn">Private</Badge>}
      <time dateTime={memory.updated_at}>Updated {formatDate(memory.updated_at)}</time>
      {memory.deleted_at && <Badge tone="bad">Removed {formatDate(memory.deleted_at)}</Badge>}
      <TurnLink turn={memory.turn} />
    </p>
    {editing
      ? <form onSubmit={save}>
        <Field label="Memory">
          <textarea rows={3} maxLength={2000} value={draft.content} disabled={busy}
            onChange={event => setDraft({ ...draft, content: event.target.value })} />
        </Field>
        <SelectField label="Kind" value={draft.category} options={categories} disabled={busy}
          onChange={value => setDraft({ ...draft, category: value })} />
        <NumberField label="Importance" value={draft.importance} min={0} max={1} step={0.05} disabled={busy}
          hint="How readily a reply may bring this up, from 0 to 1."
          onChange={value => setDraft({ ...draft, importance: value ?? 0 })} />
        <div className="button-line">
          <Button variant="primary" type="submit" disabled={busy || !draft.content.trim()}>Save memory</Button>
          <Button variant="link" disabled={busy} onClick={() => {
            setDraft({ category: memory.category, content: memory.content, importance: memory.importance });
            setEditing(false);
          }}>Cancel</Button>
        </div>
      </form>
      : <div className="button-line">
        {removed
          ? <Button disabled={busy} onClick={() => void onChanged(
            () => request(`/workbench/memories/${memory.id}/restore${person}`,
              { expected_updated_at: memory.updated_at }), "Memory restored.")}>Restore</Button>
          : <Button disabled={busy} onClick={() => setEditing(true)}>Edit memory</Button>}
        <Button disabled={busy} aria-expanded={history !== undefined}
          onClick={() => void loadHistory()}>{history === undefined ? "Memory history" : "Hide history"}</Button>
      </div>}
    {history && <ol className="event-list">{history.map(event => <li key={event.id}>
      <span className="event-kind">{eventLabels[event.kind] ?? readable(event.kind)}</span>
      <span className="event-detail">{Object.entries(event.detail)
        .map(([key, value]) => `${readable(key)} ${typeof value === "string" ? value : JSON.stringify(value)}`)
        .join(" · ") || "No further detail"}</span>
      <time className="event-time" dateTime={event.created_at}>{formatDate(event.created_at)}</time>
    </li>)}</ol>}
    {history && !history.length && <p className="helper">No events recorded for this memory.</p>}
  </>;
}
