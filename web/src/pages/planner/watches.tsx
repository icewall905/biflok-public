import { useEffect, useState, type FormEvent } from "react";

import type { PageProps } from "../../lib/api";
import { date } from "../../lib/format";
import {
  Button, Card, Checkbox, ConfirmButton, DataTable, Field, RepeatPicker, SelectField, StatusMessage, TextField,
  repeatRule, type Column, type RepeatValue,
} from "../../ui";

type WatchStatus = "active" | "paused" | "done" | "failed";
type WatchCondition = "change" | "match" | "always";
type RunOutcome = "success" | "failed" | "budget_exceeded" | "skipped";
type Watch = {
  id: number;
  title: string;
  instruction: string;
  status: WatchStatus;
  condition: WatchCondition;
  tools: string[];
  match_hint: string | null;
  runs: number;
  last_run_at: string | null;
  last_result: string | null;
  schedule_id: number | null;
  rrule: string | null;
  repeats: string | null;
  next_run_at: string | null;
  enabled: boolean | null;
  until: string | null;
  created_at: string;
  updated_at: string;
};
type WatchRun = {
  id: number;
  started_at: string;
  duration_ms: number | null;
  outcome: RunOutcome;
  summary: string | null;
  changed: boolean;
};

const statusLabel: Record<WatchStatus, string> = {
  active: "Active", paused: "Paused", done: "Done", failed: "Failed",
};
const outcomeLabel: Record<RunOutcome, string> = {
  success: "Success", failed: "Failed", budget_exceeded: "Over budget", skipped: "Skipped",
};
const outcomeClass = (outcome: RunOutcome) =>
  outcome === "success" ? "outcome-ok" : outcome === "failed" ? "outcome-bad" : "outcome-warn";

// The three tools a watch may name here; the server also keeps this deployment's own tools,
// which are shown as they are so an edit never quietly drops one.
const toolChoices: readonly string[] = ["web_search", "web.fetch", "hf.search_models"];

const conditions: readonly (readonly [WatchCondition, string])[] = [
  ["change", "When it changes"],
  ["match", "When it matches"],
  ["always", "Every run"],
];
const conditionLabel = (condition: WatchCondition) =>
  conditions.find(([value]) => value === condition)?.[1] ?? condition;

type Template = { key: string; label: string; blurb: string; instruction: string; tools: string[] };
// Starting points the page fills the form from; nothing here exists on the server, which only
// keeps the instruction and tools a person actually saves.
const templates: Template[] = [
  { key: "web-page", label: "Web page change",
    blurb: "Point it at one page, and say what on it matters.",
    instruction: "Check [the page URL] for changes and tell me what changed on it.",
    tools: ["web.fetch", "web_search"] },
  { key: "search-new", label: "Search for new X",
    blurb: "Name the release, model or product you are waiting for.",
    instruction: "Search for [the thing you are waiting for] and tell me when one appears.",
    tools: ["web_search", "hf.search_models"] },
  { key: "package", label: "Package tracking",
    blurb: "A tracking number and the carrier page Biflok should read.",
    instruction: "Track package [the tracking number] on [the carrier site] and tell me when its status changes.",
    tools: ["web_search"] },
  { key: "price", label: "Price drop",
    blurb: "Say which listing you mean and the price you would pay.",
    instruction: "Watch the price of [the item, with its URL] and tell me when it drops below [your price].",
    tools: ["web_search", "web.fetch"] },
  { key: "mail", label: "New email from X",
    blurb: "Until mail tools land, this reads the public web only.",
    instruction: "Tell me when there is new email from [the person or sender].",
    tools: ["web_search"] },
];

type Draft = {
  instruction: string;
  repeat: RepeatValue;
  until: string;
  tools: string[];
  condition: WatchCondition;
  matchHint: string;
};
const blank: Draft = {
  instruction: "",
  repeat: { preset: "daily-09", custom: "" },
  until: "",
  tools: [...toolChoices],
  condition: "change",
  matchHint: "",
};
const draftOf = (watch: Watch): Draft => ({
  ...blank,
  instruction: watch.instruction,
  tools: watch.tools,
  condition: watch.condition,
  matchHint: watch.match_hint ?? "",
});
const orderedTools = (tools: string[]) =>
  [...toolChoices.filter(tool => tools.includes(tool)), ...tools.filter(tool => !toolChoices.includes(tool))];

const columns: readonly Column<Watch>[] = [
  { key: "title", header: "Watch", render: row => <>
    <strong className="watch-title" title={row.instruction}>{row.title}</strong>
    {row.instruction !== row.title && <small className="field-hint">{row.instruction}</small>}
  </> },
  { key: "status", header: "Status", render: row => <>
    {statusLabel[row.status]}
    <small className="field-hint">{conditionLabel(row.condition)}</small>
  </> },
  { key: "repeats", header: "Repeats", render: row => <>
    {row.repeats || "No repeat"}
    {row.until && <small className="field-hint">until {date.format(new Date(row.until))}</small>}
  </> },
  { key: "next_run_at", header: "Next run", render: row => <>
    {row.next_run_at ? date.format(new Date(row.next_run_at)) : "No schedule"}
    {row.enabled === false && <small className="field-hint">schedule off</small>}
  </> },
  { key: "runs", header: "Runs", render: row => <>
    {row.runs}
    <small className="field-hint">
      {row.last_run_at ? `last ${date.format(new Date(row.last_run_at))}` : "never run"}
    </small>
  </> },
  { key: "last_result", header: "Last result", render: row =>
    (row.last_result || <span className="helper">No result yet</span>) },
];

const runColumns: readonly Column<WatchRun>[] = [
  { key: "started_at", header: "Run", render: row => date.format(new Date(row.started_at)) },
  { key: "outcome", header: "Outcome",
    render: row => <span className={outcomeClass(row.outcome)}>{outcomeLabel[row.outcome]}</span> },
  { key: "changed", header: "Changed", render: row => (row.changed ? "Yes" : "No") },
  { key: "duration_ms", header: "Took",
    render: row => (row.duration_ms === null ? "—" : `${(row.duration_ms / 1000).toFixed(1)} s`) },
  { key: "summary", header: "Summary", render: row => row.summary || "No summary kept." },
];

export function WatchesPage({ request, errors }: PageProps) {
  const [watches, setWatches] = useState<Watch[]>();
  const [failed, setFailed] = useState(false);
  const [draft, setDraft] = useState<Draft>(blank);
  const [editing, setEditing] = useState<number>();
  const [saving, setSaving] = useState(false);
  const [busy, setBusy] = useState("");
  const [notice, setNotice] = useState("");
  const [problem, setProblem] = useState("");
  const [openId, setOpenId] = useState<number>();
  const [history, setHistory] = useState<Record<number, WatchRun[]>>({});
  const [historyBusy, setHistoryBusy] = useState<number>();
  const [historyProblem, setHistoryProblem] = useState("");

  const load = () => request<Watch[]>("/me/watches")
    .then(loaded => { setWatches(loaded); setFailed(false); })
    .catch(error => { setFailed(true); setWatches([]); errors(error); });
  useEffect(() => { void load(); }, [request]);

  const locked = saving || !!busy;
  const edited = watches?.find(watch => watch.id === editing);
  const opened = watches?.find(watch => watch.id === openId);
  const update = (changes: Partial<Draft>) => setDraft(current => ({ ...current, ...changes }));
  const reset = () => { setEditing(undefined); setDraft(blank); setNotice(""); setProblem(""); };

  function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const instruction = draft.instruction.trim();
    const hint = draft.matchHint.trim();
    const every = repeatRule(draft.repeat);
    if (!instruction) {
      setProblem("Say what Biflok should watch.");
      return;
    }
    if (!draft.tools.length) {
      setProblem("Choose at least one tool, or the watch has nothing to look with.");
      return;
    }
    if (draft.condition === "match" && !hint) {
      setProblem("Say what counts as a match, or choose another condition.");
      return;
    }
    if (editing !== undefined) {
      setSaving(true);
      setProblem("");
      setNotice("");
      const body = {
        instruction, condition: draft.condition, tools: orderedTools(draft.tools),
        match_hint: draft.condition === "match" ? hint : null,
      };
      void request<Watch>(`/me/watches/${editing}`, body, "PATCH")
        .then(() => {
          reset();
          setNotice("Watch saved.");
          return load();
        })
        .catch(errors)
        .finally(() => setSaving(false));
      return;
    }
    if (!every) {
      setProblem("Describe how often this watch should run, or pick one of the presets.");
      return;
    }
    setSaving(true);
    setProblem("");
    setNotice("");
    const body: Record<string, unknown> = {
      instruction, every, condition: draft.condition, tools: orderedTools(draft.tools),
    };
    if (draft.until.trim()) body.until = draft.until.trim();
    if (draft.condition === "match") body.match_hint = hint;
    void request<Watch>("/me/watches", body)
      .then(created => {
        reset();
        setNotice(`Kept. Biflok runs “${created.title}” ${created.repeats ?? "on its schedule"}.`);
        return load();
      })
      .catch(errors)
      .finally(() => setSaving(false));
  }

  function forget(id: number) {
    setOpenId(current => (current === id ? undefined : current));
    setHistoryProblem("");
    setHistory(current => {
      const next = { ...current };
      delete next[id];
      return next;
    });
  }

  function setStatus(watch: Watch, status: "active" | "paused") {
    setBusy(`status-${watch.id}`);
    setNotice("");
    setProblem("");
    forget(watch.id);
    void request<Watch>(`/me/watches/${watch.id}`, { status }, "PATCH")
      .then(() => {
        setNotice(status === "active"
          ? "Resumed. It runs on its schedule again."
          : "Paused. Its history stays here.");
        return load();
      })
      .catch(errors)
      .finally(() => setBusy(""));
  }

  function runNow(watch: Watch) {
    setBusy(`run-${watch.id}`);
    setNotice("");
    setProblem("");
    forget(watch.id);
    void request<{ echo: string }>(`/me/watches/${watch.id}/run-now`, {})
      .then(result => { setNotice(result.echo); return load(); })
      .catch(errors)
      .finally(() => setBusy(""));
  }

  function remove(watch: Watch) {
    setBusy(`delete-${watch.id}`);
    setNotice("");
    setProblem("");
    void request(`/me/watches/${watch.id}`, {}, "DELETE")
      .then(() => {
        if (editing === watch.id) reset();
        forget(watch.id);
        setNotice("Watch deleted.");
        return load();
      })
      .catch(errors)
      .finally(() => setBusy(""));
  }

  function toggleHistory(watch: Watch) {
    if (openId === watch.id) {
      setOpenId(undefined);
      return;
    }
    setOpenId(watch.id);
    setHistoryProblem("");
    if (history[watch.id]) return;
    setHistoryBusy(watch.id);
    void request<WatchRun[]>(`/me/watches/${watch.id}/runs`)
      .then(kept => setHistory(current => ({ ...current, [watch.id]: kept })))
      .catch(error => {
        setHistoryProblem("These runs could not be loaded. Try again in a moment.");
        errors(error);
      })
      .finally(() => setHistoryBusy(undefined));
  }

  const actions = (watch: Watch) => <>
    <Button variant="link" disabled={locked || watch.status !== "active"}
      title={watch.status === "active"
        ? "Make this watch due now, so the worker runs it within a tick"
        : "Resume this watch before running it"}
      busy={busy === `run-${watch.id}`} onClick={() => runNow(watch)}>Run now</Button>
    {watch.status === "active"
      ? <Button variant="link" disabled={locked} busy={busy === `status-${watch.id}`}
        onClick={() => setStatus(watch, "paused")}>Pause</Button>
      : <Button variant="link" disabled={locked} busy={busy === `status-${watch.id}`}
        onClick={() => setStatus(watch, "active")}>Resume</Button>}
    <Button variant="link" disabled={locked} onClick={() => {
      setEditing(watch.id);
      setDraft(draftOf(watch));
      setNotice("");
      setProblem("");
    }}>Edit</Button>
    <Button variant="link" disabled={locked} aria-expanded={openId === watch.id}
      onClick={() => toggleHistory(watch)}>{openId === watch.id ? "Hide history" : "Run history"}</Button>
    <ConfirmButton variant="link" onConfirm={() => remove(watch)} busy={busy === `delete-${watch.id}`}
      confirmLabel="Delete watch">Delete</ConfirmButton>
  </>;

  return <>
    <Card title="Your watches" appliesTo="You"
      description="Repeating checks that tell you what changed."
      actions={editing !== undefined && <Button onClick={reset}>New watch</Button>}>
      {notice && <StatusMessage tone="ok">{notice}</StatusMessage>}
      <DataTable className="me-watches" columns={columns} rows={watches ?? []} rowKey={row => row.id}
        actions={actions} loading={!watches} empty={failed
          ? "Your watches could not be loaded. Reload the page to try again."
          : "No watches yet. Start from one of the starting points below, or ask Biflok by voice."} />
    </Card>

    {opened && <Card title={`Runs of “${opened.title}”`} appliesTo="You"
      description="Each run keeps its outcome, whether it changed and its summary."
      actions={<Button onClick={() => setOpenId(undefined)}>Hide history</Button>}>
      {historyProblem && <StatusMessage tone="warn">{historyProblem}</StatusMessage>}
      <DataTable className="me-watch-runs" columns={runColumns} rows={(history[opened.id] ?? []).slice(0, 20)}
        rowKey={row => row.id} loading={historyBusy === opened.id}
        empty="No runs kept yet. Biflok records one each time this watch runs." />
      {(history[opened.id]?.length ?? 0) > 20 &&
        <p className="helper">Showing the newest 20 of {history[opened.id].length} runs.</p>}
    </Card>}

    <Card title={editing !== undefined ? "Edit watch" : "New watch"} appliesTo="You"
      description="What to check, how often, and when it should tell you.">
      <p className="helper">These are starting points, not templates kept on the server: each one fills the
        instruction and ticks the tools below, and you can change both before you save. Replace what is in
        square brackets.</p>
      <div className="me-templates">
        {templates.map(template => <Button key={template.key} disabled={saving} title={template.blurb}
          onClick={() => update({ instruction: template.instruction, tools: [...template.tools] })}>
          {template.label}</Button>)}
      </div>
      <form onSubmit={save}>
        {problem && <StatusMessage tone="warn">{problem}</StatusMessage>}
        <Field label="What should Biflok watch?">
          <textarea rows={3} required maxLength={1000} value={draft.instruction} disabled={saving}
            placeholder="Check Hugging Face for a Qwen4 27B release and tell me when one appears."
            onChange={event => update({ instruction: event.target.value })} />
        </Field>
        {editing === undefined ? <>
          <RepeatPicker value={draft.repeat} disabled={saving} label="How often"
            onChange={repeat => update({ repeat })} />
          <TextField label="Stop watching after" value={draft.until} maxLength={200} disabled={saving}
            placeholder="next week or 2027-01-31"
            hint="Optional. Leave it empty to keep the watch until you pause or delete it."
            onChange={until => update({ until })} />
        </> : <p className="helper">Its schedule stays as it is: {edited?.repeats ?? "no repeat kept"}
          {edited?.until ? `, until ${date.format(new Date(edited.until))}` : ""}. To change when it runs, delete
          this watch and create another.</p>}
        <fieldset className="me-watch-tools" disabled={saving}>
          <legend>Tools it may use</legend>
          {[...toolChoices, ...draft.tools.filter(tool => !toolChoices.includes(tool))].map(tool =>
            <Checkbox key={tool} label={tool} checked={draft.tools.includes(tool)}
              onChange={checked => update({
                tools: checked ? [...draft.tools, tool] : draft.tools.filter(item => item !== tool),
              })} />)}
        </fieldset>
        <SelectField label="When to tell me" value={draft.condition} disabled={saving}
          options={conditions.map(([value, label]) => ({ value, label }))}
          hint="When it changes tells you once what it found is new. When it matches waits for your hint to appear, and tells you once per answer. Every run tells you what it found each time."
          onChange={condition => update({ condition: condition as WatchCondition })} />
        {draft.condition === "match" && <TextField label="Match hint" value={draft.matchHint} maxLength={500}
          disabled={saving} placeholder="Qwen4 27B"
          hint="Words that count as a match. A hint that keeps matching the same answer is not news twice."
          onChange={matchHint => update({ matchHint })} />}
        <div className="button-line">
          <Button variant="primary" type="submit" busy={saving}>
            {editing !== undefined ? "Save watch" : "Create watch"}
          </Button>
          {editing !== undefined && <Button disabled={saving} onClick={reset}>Cancel</Button>}
        </div>
      </form>
    </Card>
  </>;
}
