// P05c: what Biflok knows about a person, in three cards — the memories waiting for an
// answer, the memories it keeps, and the instructions the person gave it themselves.
// "Instruction" is the only word for a rule here (swarm plan §2.3). Callers key these by
// person, because a scope change is a different person.
import { useEffect, useState } from "react";
import { Button, Card, ConfirmButton, Field, SelectField, StatusMessage, TextField, useAction } from "../ui";
import { TurnLink } from "../pages/memory/turn-link";
import { appliesTo, isAdmin, personPath, type PersonPanelProps } from "./scope";
import { dateOnly } from "../lib/locale";

type Category = "fact" | "preference" | "event" | "routine";
type Status = "active" | "pending" | "rejected" | "forgotten";

export type Memory = {
  id: number;
  content: string;
  category: Category;
  status: Status;
  sensitivity: "normal" | "private";
  source: string;
  updated_at: string;
  turn?: number | null;
};

const categories: readonly (readonly [Category, string])[] = [
  ["fact", "Fact"], ["preference", "Preference"], ["event", "Event"], ["routine", "Routine"],
];
const categoryLabel = (category: string) =>
  categories.find(([value]) => value === category)?.[1] ?? category;
const statusLabels: Record<string, string> = {
  active: "In use", pending: "Waiting for you", rejected: "Rejected", forgotten: "Forgotten",
};
const statusLabel = (status: string) => statusLabels[status] ?? status;
const sourceLabel = (source: string) => source === "learned" ? "Learned by Biflok" : "Saved by you";

const sensitivityChoices: readonly (readonly [Memory["sensitivity"], string])[] = [
  ["normal", "Use it in replies"],
  ["private", "Only for my own turns"],
];

/** One memory's editor. The household memories page uses it too, with its own path. */
export function MemoryEditForm({ memory, path, request, onSaved, onCancel }: {
  memory: Memory;
  path: string;
  request: PersonPanelProps["request"];
  onSaved: () => void;
  onCancel?: () => void;
}) {
  const [content, setContent] = useState(memory.content);
  const [category, setCategory] = useState<string>(memory.category);
  const [sensitivity, setSensitivity] = useState<string>(memory.sensitivity);
  const save = useAction(() => request<{ id: number }>(path, {
    memory_id: memory.id, updated_at: memory.updated_at, content: content.trim(),
    category, sensitivity,
  }, "PUT"));
  return <form className="memory-editor" onSubmit={event => {
    event.preventDefault();
    if (!content.trim()) return;
    void save.run().then(saved => { if (saved) onSaved(); });
  }}>
    <Field label="Memory">
      <textarea rows={3} required maxLength={2000} value={content} disabled={save.busy}
        onChange={event => setContent(event.target.value)} />
    </Field>
    <SelectField label="Category" value={category} disabled={save.busy}
      options={categories.map(([value, label]) => ({ value, label }))}
      onChange={setCategory} />
    <SelectField label="Sensitivity" value={sensitivity} disabled={save.busy}
      options={sensitivityChoices.map(([value, label]) => ({ value, label }))}
      hint="A private memory is only recalled when it is answering this person." onChange={setSensitivity} />
    <div className="button-line">
      <Button variant="primary" type="submit" busy={save.busy} disabled={!content.trim()}>Save memory</Button>
      {onCancel && <Button variant="secondary" disabled={save.busy} onClick={onCancel}>Cancel</Button>}
    </div>
    {save.error && <StatusMessage tone="error">{save.error}</StatusMessage>}
  </form>;
}

/** Memories it learned and wants an answer on before it uses them. */
export function Suggestions({ scope, request, errors }: PersonPanelProps) {
  const path = personPath(scope, "/memories");
  const [rows, setRows] = useState<Memory[]>();
  const [busy, setBusy] = useState("");
  const [notice, setNotice] = useState("");

  const refresh = () => request<Memory[]>(`${path}?status=pending`).then(rows => { setRows(rows); return rows; });
  useEffect(() => { void refresh().catch(errors); }, [path]);

  async function answer(memory: Memory, action: "approve" | "reject") {
    setBusy(`${action}-${memory.id}`);
    setNotice("");
    try {
      await request(`${path}/${action}`, { memory_id: memory.id, updated_at: memory.updated_at }, "POST");
      setRows(await refresh());
      setNotice(action === "approve" ? "Kept. It is a memory now." : "Rejected. It stays out of the way.");
    } catch (problem) {
      errors(problem);
      // A stale row means somebody answered it first: show what is left.
      await refresh().catch(errors);
    } finally { setBusy(""); }
  }

  return <Card title="Suggestions" appliesTo={appliesTo(scope)}
    description="Memories it noticed and will not use until you answer.">
    {notice && <StatusMessage tone="ok">{notice}</StatusMessage>}
    {!rows && <p className="helper" role="status">Loading suggestions…</p>}
    {rows && !rows.length && <p className="helper">Nothing is waiting for an answer.</p>}
    {!!rows?.length && <ul className="me-rule-list">{rows.map(memory => <li key={memory.id}>
      <p className="memory-content">{memory.content}</p>
      <p className="me-rule-meta"><span>{categoryLabel(memory.category)}</span><span>{sourceLabel(memory.source)}</span></p>
      <div className="button-line">
        <Button variant="primary" disabled={!!busy || memory.status !== "pending"}
          onClick={() => void answer(memory, "approve")}>Keep</Button>
        <Button variant="secondary" disabled={!!busy || memory.status !== "pending"}
          onClick={() => void answer(memory, "reject")}>Reject</Button>
      </div>
    </li>)}</ul>}
  </Card>;
}

/** Everything it remembers about this person, with edit and forget. A forgotten memory leaves the list. */
export function Memories({ scope, admin, request, errors }: PersonPanelProps) {
  const path = personPath(scope, "/memories");
  const [rows, setRows] = useState<Memory[]>();
  const [status, setStatus] = useState("");
  const [search, setSearch] = useState("");
  const [query, setQuery] = useState("");
  const [editing, setEditing] = useState<number>();
  const [busy, setBusy] = useState("");
  const [notice, setNotice] = useState("");

  const refresh = () => request<Memory[]>(
    `${path}?query=${encodeURIComponent(query)}${status ? `&status=${status}` : ""}`).then(rows => { setRows(rows); return rows; });
  useEffect(() => { void refresh().catch(errors); }, [path, status, query]);

  async function act(memory: Memory, action: "forget") {
    setBusy(`${action}-${memory.id}`);
    setNotice("");
    try {
      await request(`${path}/${action}`, { memory_id: memory.id, updated_at: memory.updated_at }, "POST");
      setRows(await refresh());
      setNotice("Forgotten.");
    } catch (problem) {
      errors(problem);
      await refresh().catch(errors);
    } finally { setBusy(""); }
  }

  return <Card title="Memories" appliesTo={appliesTo(scope)}
    description="The facts it keeps about you.">
    {notice && <StatusMessage tone="ok">{notice}</StatusMessage>}
    <form className="button-line" onSubmit={event => { event.preventDefault(); setQuery(search.trim()); }}>
      <Field label="Search"><input type="search" value={search} placeholder="Search memories"
        onChange={event => setSearch(event.target.value)} /></Field>
      <SelectField label="Status" value={status}
        options={[{ value: "", label: "All statuses" },
          ...(["active", "pending", "rejected"] as const).map(value =>
            ({ value, label: statusLabel(value) }))]}
        onChange={value => { setEditing(undefined); setStatus(value); }} />
      <Button variant="secondary" type="submit">Search</Button>
    </form>
    {!rows && <p className="helper" role="status">Loading memories…</p>}
    {rows && !rows.length && <p className="helper">{query || status
      ? "No memory matches that." : "It has not remembered anything about you yet."}</p>}
    {!!rows?.length && <ul className="me-rule-list">{rows.map(memory => <li key={memory.id}>
      {editing === memory.id
        ? <MemoryEditForm memory={memory} path={path} request={request}
          onSaved={() => { setEditing(undefined); setNotice("Memory saved."); void refresh().catch(errors); }}
          onCancel={() => setEditing(undefined)} />
        : <>
          <p className="memory-content">{memory.content}</p>
          <p className="me-rule-meta">
            <span>{categoryLabel(memory.category)}</span>
            <span>{statusLabel(memory.status)}</span>
            <span>{sourceLabel(memory.source)}</span>
            {isAdmin(scope, admin) && <TurnLink turn={memory.turn} />}
          </p>
          <div className="button-line">
            {["active", "pending"].includes(memory.status) && <Button variant="secondary"
              disabled={!!busy} onClick={() => { setNotice(""); setEditing(memory.id); }}>Edit</Button>}
            {["active", "pending"].includes(memory.status) && <Button variant="secondary"
              busy={busy === `forget-${memory.id}`} disabled={!!busy}
              onClick={() => void act(memory, "forget")}>Forget</Button>}
          </div>
        </>}
    </li>)}</ul>}
  </Card>;
}

type RuleKind = "style" | "like" | "dislike" | "do" | "dont" | "fact_about_me";
type RuleStatus = "active" | "pending" | "rejected";
type Rule = {
  id: number;
  kind: RuleKind;
  text: string;
  source: "explicit" | "learned";
  confidence: number;
  status: RuleStatus;
  valid_until?: string | null;
  updated_at: string;
};

/** The day a rule stops holding, as the date input reads it: yyyy-mm-dd in local time. */
const untilDay = (value?: string | null) => {
  if (!value) return "";
  const at = new Date(value);
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${at.getFullYear()}-${pad(at.getMonth() + 1)}-${pad(at.getDate())}`;
};
const untilLabel = (value: string) => dateOnly(value,
  { day: "numeric", month: "long", year: "numeric" });

const kindGroups: readonly { kind: RuleKind; heading: string; blurb: string; example: string }[] = [
  { kind: "style", heading: "How it should talk to you", example: "Keep answers short and skip the preamble",
    blurb: "The voice you want to hear, in the words you would use yourself." },
  { kind: "like", heading: "Things you like", example: "Strong coffee and quiet mornings",
    blurb: "What to lean on when Biflok suggests something for you." },
  { kind: "dislike", heading: "Things you dislike", example: "Loud notifications after nine",
    blurb: "What to keep out of your way." },
  { kind: "do", heading: "Always do", example: "Remind me the night before bin day",
    blurb: "Standing instructions it follows without asking again." },
  { kind: "dont", heading: "Never do", example: "Read my messages aloud in the kitchen",
    blurb: "Instructions it should not break." },
  { kind: "fact_about_me", heading: "About you", example: "I work from home on Thursdays",
    blurb: "Facts worth knowing, such as names, places and habits." },
];

/** The instructions the person gave Biflok themselves, grouped by what they are about. */
export function Instructions({ scope, request, errors }: PersonPanelProps) {
  const path = personPath(scope, "/rules");
  const [rules, setRules] = useState<Rule[]>();
  const [kind, setKind] = useState<RuleKind>("style");
  const [text, setText] = useState("");
  const [saving, setSaving] = useState(false);
  const [busy, setBusy] = useState("");
  const [editing, setEditing] = useState<{ id: number; kind: RuleKind; text: string; until: string }>();
  const [notice, setNotice] = useState("");

  const refresh = () => request<Rule[]>(path).then(setRules);
  useEffect(() => { void refresh().catch(errors); }, [path]);

  const locked = saving || !!busy;
  const example = kindGroups.find(group => group.kind === kind)?.example ?? "";
  const headingOf = (value: RuleKind) => kindGroups.find(group => group.kind === value)?.heading ?? value;
  const rowsOf = (value: RuleKind, rejected: boolean) => (rules ?? []).filter(rule =>
    rule.kind === value && (rejected ? rule.status === "rejected" : rule.status !== "rejected"));

  async function add() {
    const instruction = text.trim();
    if (!instruction) return;
    setSaving(true);
    setNotice("");
    try {
      await request(path, { kind, text: instruction });
      setText("");
      setNotice(`Kept under ${headingOf(kind)}.`);
      await refresh();
    } catch (problem) { errors(problem); }
    finally { setSaving(false); }
  }

  async function save(rule: Rule) {
    if (!editing) return;
    const instruction = editing.text.trim();
    if (!instruction) return;
    const change: { text?: string; kind?: RuleKind; valid_until?: string | null } = {};
    if (instruction !== rule.text) change.text = instruction;
    if (editing.kind !== rule.kind) change.kind = editing.kind;
    // The rule stops holding at the start of the chosen day; an empty day holds for good.
    if (editing.until !== untilDay(rule.valid_until))
      change.valid_until = editing.until ? new Date(`${editing.until}T00:00`).toISOString() : null;
    if (!Object.keys(change).length) { setEditing(undefined); return; }
    setBusy(`edit-${rule.id}`);
    setNotice("");
    try {
      await request(`${path}/${rule.id}`, change, "PUT");
      setEditing(undefined);
      setNotice("Saved.");
      await refresh();
    } catch (problem) { errors(problem); }
    finally { setBusy(""); }
  }

  async function changeStatus(rule: Rule, status: RuleStatus, message: string) {
    setBusy(`status-${rule.id}`);
    setNotice("");
    try {
      await request(`${path}/${rule.id}`, { status }, "PUT");
      setNotice(message);
      await refresh();
    } catch (problem) { errors(problem); }
    finally { setBusy(""); }
  }

  async function remove(rule: Rule) {
    setBusy(`delete-${rule.id}`);
    setNotice("");
    try {
      await request(`${path}/${rule.id}`, {}, "DELETE");
      setNotice("Deleted.");
      await refresh();
    } catch (problem) { errors(problem); }
    finally { setBusy(""); }
  }

  const actions = (rule: Rule, rejected: boolean) => <div className="row-actions">
    {!rejected && rule.status === "pending" && <>
      <Button variant="secondary" disabled={locked}
        onClick={() => void changeStatus(rule, "active", "Approved. Biflok will keep this.")}>Approve</Button>
      <Button variant="secondary" disabled={locked}
        onClick={() => void changeStatus(rule, "rejected", "Rejected. It stays here in case you change your mind.")}>
        Reject</Button>
    </>}
    {rejected && <Button variant="secondary" disabled={locked}
      onClick={() => void changeStatus(rule, "active", "Restored.")}>Restore</Button>}
    {!rejected && <Button variant="link" disabled={locked} onClick={() => {
      setEditing({ id: rule.id, kind: rule.kind, text: rule.text, until: untilDay(rule.valid_until) });
      setNotice("");
    }}>Edit</Button>}
    <ConfirmButton confirmLabel="Delete it" busy={busy === `delete-${rule.id}`} disabled={locked}
      onConfirm={() => void remove(rule)}>Delete</ConfirmButton>
  </div>;

  const row = (rule: Rule, rejected = false) => <li key={rule.id}
    className={rule.status === "pending" ? "pending" : ""}>
    {editing?.id === rule.id
      ? <form className="me-rule-edit" onSubmit={event => { event.preventDefault(); void save(rule); }}>
        <SelectField label="Grouping" value={editing.kind} disabled={locked}
          options={kindGroups.map(group => ({ value: group.kind, label: group.heading }))}
          onChange={value => setEditing(current => current && ({ ...current, kind: value as RuleKind }))} />
        <Field label="In your own words">
          <textarea rows={2} required maxLength={500} value={editing.text} disabled={locked}
            onChange={event => setEditing(current => current && ({ ...current, text: event.target.value }))} />
        </Field>
        <Field label="Stops holding on" hint="For something true only for a while. Leave empty to keep it.">
          <input type="date" value={editing.until} disabled={locked}
            onChange={event => setEditing(current => current && ({ ...current, until: event.target.value }))} />
        </Field>
        <div className="row-actions">
          <Button variant="primary" type="submit" disabled={locked}>Save</Button>
          <Button variant="secondary" disabled={locked} onClick={() => setEditing(undefined)}>Cancel</Button>
        </div>
      </form>
      : <>
        <p className="me-rule-text">{rule.text}</p>
        <p className="me-rule-meta">
          <span>{rule.source === "learned" ? "Learned by Biflok" : "You said this"}</span>
          <span>{Math.round(rule.confidence * 100)}% confident</span>
          {rule.valid_until && <span>Until {untilLabel(rule.valid_until)}</span>}
          {rule.status === "pending" && <span className="pending">Waiting for your answer</span>}
        </p>
        {actions(rule, rejected)}
      </>}
  </li>;

  return <Card title="Your instructions" appliesTo={appliesTo(scope)}
    description="Things you told Biflok about yourself and about how it should answer you.">
    {notice && <StatusMessage tone="ok">{notice}</StatusMessage>}
    <form className="people-fields" onSubmit={event => { event.preventDefault(); void add(); }}>
      <SelectField label="What is it about?" value={kind} disabled={saving}
        options={kindGroups.map(group => ({ value: group.kind, label: group.heading }))}
        onChange={value => setKind(value as RuleKind)} />
      <TextField label="In your own words" value={text} maxLength={500} disabled={saving}
        placeholder={example} hint="One instruction at a time, the way you would say it."
        onChange={setText} />
      <div className="button-line">
        <Button variant="primary" type="submit" busy={saving} disabled={!text.trim()}>Keep this instruction</Button>
      </div>
    </form>
    {!rules && <p className="helper" role="status">Loading your instructions…</p>}
    {rules && kindGroups.map(group => {
      const kept = rowsOf(group.kind, false);
      const rejected = rowsOf(group.kind, true);
      return <div key={group.kind}>
        <h3 className="subheading">{group.heading}</h3>
        <p className="helper">{group.blurb}</p>
        {kept.length
          ? <ul className="me-rule-list">{kept.map(rule => row(rule))}</ul>
          : <p className="helper">Nothing here yet.</p>}
        {rejected.length > 0 && <details className="me-rejected">
          <summary>Rejected · {rejected.length}</summary>
          <ul className="me-rule-list">{rejected.map(rule => row(rule, true))}</ul>
        </details>}
      </div>;
    })}
  </Card>;
}

/** The three cards "My assistant › What it knows" shows. */
export function KnowledgePanels(props: PersonPanelProps) {
  return <>
    <Suggestions {...props} />
    <Memories {...props} />
    <Instructions {...props} />
  </>;
}
