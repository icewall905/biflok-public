// Memory › Household: the facts every assistant may bring up about the house.
import { useEffect, useState, type FormEvent } from "react";
import type { PageProps, Request } from "../../lib/api";
import { Badge, Button, Card, Field, Page, SelectField, StatusMessage, Tabs, TextField } from "../../ui";
import { memoryTabs } from "./index";
import { TurnLink } from "./turn-link";
import { dateTime } from "../../lib/locale";

type Memory = {
  id: number;
  content: string;
  category: string;
  status: string;
  source: string;
  sensitivity: string;
  updated_at: string;
  turn: number | null;
};

const categories = [
  { value: "fact", label: "Fact" },
  { value: "preference", label: "Preference" },
  { value: "event", label: "Event" },
  { value: "routine", label: "Routine" },
];

const label = (kind: string) => categories.find(item => item.value === kind)?.label ?? kind;

const path = "/people/household/memories";

export function HouseholdMemoriesPage({ request, errors }: PageProps) {
  const [rows, setRows] = useState<Memory[]>();
  const [search, setSearch] = useState("");
  const [query, setQuery] = useState("");
  const [adding, setAdding] = useState(false);
  const [edit, setEdit] = useState<Memory>();
  const [saving, setSaving] = useState(false);
  const [notice, setNotice] = useState("");
  const [problem, setProblem] = useState("");

  const refresh = () => request<Memory[]>(
    `${path}?status=active&query=${encodeURIComponent(query)}`);

  useEffect(() => { void refresh().then(setRows).catch(errors); }, [request, query]);

  async function act(action: () => Promise<unknown>, message: string) {
    setSaving(true);
    setNotice("");
    setProblem("");
    try {
      await action();
      setRows(await refresh());
      setNotice(message);
      return true;
    } catch (error) {
      if ((error as { status?: number }).status === 409) setProblem("That memory changed. The list reloaded.");
      else errors(error);
      void refresh().then(setRows).catch(errors);
      return false;
    } finally { setSaving(false); }
  }

  return <Page title="Household memories">
    <Tabs tabs={memoryTabs} active="memory.household" />
    <Card title="Household memories" appliesTo="Whole household"
      description="What every assistant may bring up about the house. Removing one stops replies using it and takes it off this list."
      actions={<>
        <Button disabled={saving} onClick={() => setAdding(true)}>Add memory</Button>
      </>}>
      {notice && <StatusMessage tone="ok">{notice}</StatusMessage>}
      {problem && <StatusMessage tone="error">{problem}</StatusMessage>}
      {adding && <AddMemory request={request} saving={saving}
        onCancel={() => setAdding(false)}
        onSaved={() => {
          setAdding(false);
          setNotice("Household memory saved.");
          void refresh().then(setRows).catch(errors);
        }} />}
      <form onSubmit={(event: FormEvent) => {
        event.preventDefault();
        setQuery(search.trim());
      }}>
        <TextField label="Search" value={search} maxLength={128}
          onChange={setSearch} />
        <Button type="submit" disabled={saving}>Search</Button>
      </form>
      {rows === undefined
        ? <StatusMessage tone="info">Loading household memories…</StatusMessage>
        : rows.length
          ? <ul className="memory-list">{rows.map(memory => <li key={memory.id} className="memory-card">
            {edit?.id === memory.id
              ? <EditMemory memory={edit} saving={saving} onChange={setEdit}
                onCancel={() => setEdit(undefined)}
                onSave={() => void act(() => request(path, {
                  memory_id: memory.id, updated_at: memory.updated_at,
                  category: edit.category, content: edit.content, sensitivity: edit.sensitivity,
                }, "PUT"), "Household memory saved.").then(ok => { if (ok) setEdit(undefined); })} />
              : <>
                <p className="memory-content">{memory.content}</p>
                <p className="memory-meta">
                  <Badge>{label(memory.category)}</Badge>
                  <span>{memory.source}</span>
                  <time dateTime={memory.updated_at}>{dateTime(memory.updated_at)}</time>
                  <TurnLink turn={memory.turn} />
                  {memory.sensitivity !== "normal" && <Badge tone="warn">Not used in replies</Badge>}
                </p>
                <div className="button-line">
                  <Button disabled={saving} onClick={() => setEdit(memory)}>Edit</Button>
                  <Button disabled={saving} onClick={() => void act(
                    () => request(`${path}/forget`, { memory_id: memory.id, updated_at: memory.updated_at }),
                    "Household memory removed.")}>Remove</Button>
                </div>
              </>}
          </li>)}</ul>
          : <p className="helper">{query ? "No household memories match that search."
            : "No household memories yet."}</p>}
    </Card>
  </Page>;
}

function AddMemory({ request, saving, onSaved, onCancel }: {
  request: Request;
  saving: boolean;
  onSaved: () => void;
  onCancel: () => void;
}) {
  const [content, setContent] = useState("");
  const [category, setCategory] = useState("fact");
  const [problem, setProblem] = useState("");
  const [busy, setBusy] = useState(false);

  async function save(event: FormEvent) {
    event.preventDefault();
    if (!content.trim()) return;
    setBusy(true);
    setProblem("");
    try {
      await request(path, { category, content: content.trim(), importance: 0.5 });
      onSaved();
    } catch (error) {
      setProblem((error as Error).message);
    } finally { setBusy(false); }
  }

  return <form onSubmit={save}>
    <Field label="Memory">
      <textarea rows={3} maxLength={2000} value={content} required disabled={saving || busy}
        onChange={event => setContent(event.target.value)} />
    </Field>
    <SelectField label="Kind" value={category} options={categories} disabled={saving || busy}
      onChange={setCategory} />
    {problem && <StatusMessage tone="error">{problem}</StatusMessage>}
    <div className="button-line">
      <Button variant="primary" type="submit" disabled={saving || busy || !content.trim()}>Save memory</Button>
      <Button variant="link" onClick={onCancel} disabled={saving || busy}>Cancel</Button>
    </div>
  </form>;
}

function EditMemory({ memory, saving, onChange, onSave, onCancel }: {
  memory: Memory;
  saving: boolean;
  onChange: (memory: Memory) => void;
  onSave: () => void;
  onCancel: () => void;
}) {
  return <form onSubmit={event => { event.preventDefault(); onSave(); }}>
    <Field label="Memory">
      <textarea rows={3} maxLength={2000} required value={memory.content} disabled={saving}
        onChange={event => onChange({ ...memory, content: event.target.value })} />
    </Field>
    <SelectField label="Kind" value={memory.category} options={categories} disabled={saving}
      onChange={category => onChange({ ...memory, category })} />
    <div className="button-line">
      <Button variant="primary" type="submit" disabled={saving || !memory.content.trim()}>Save memory</Button>
      <Button variant="link" disabled={saving} onClick={onCancel}>Cancel</Button>
    </div>
  </form>;
}
