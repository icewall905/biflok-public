// Assistants › Routing: preview a route, edit the draft, and publish a revision.
import { useRef, useState, type FormEvent } from "react";
import { APIError, api, query } from "../lib/api";
import { date, readable } from "../lib/format";
import type { RouteComparison, RoutingCapability, RoutingExpert, RoutePreview,
  RoutingRevisionEntry } from "../lib/types";
import { Button, Card, Field, NumberField, Page, SaveBar, SelectField, StatusMessage, Tabs,
  TextField } from "../ui";
import { assistantTabs } from "./index";
import { HowRepliesWork } from "./how-replies-work";
import { listLabels, withWords, wordsOf, WordLists, type Definition, type GateWords,
  type Snapshot } from "./words";

export const routingLanes: Record<string, string> = {
  silent: "Silence", tier0: "Direct intent", tier1: "Capability match", tier2: "Model classification",
};

export const routingReasons: Record<string, string> = {
  noise: "Filler or empty input", isolated_word: "Unrecognized standalone word",
  stale_followup: "Follow-up window expired", classifier_ignore: "Background speech",
  deterministic: "Matched a direct intent", keyword: "Matched capability keywords",
  identity_required: "A verified identity is required", target_unresolved: "The target could not be resolved",
  message_retracted: "The message was retracted",
  semantic: "Matched an example by meaning", fallback: "Used the generalist fallback",
  structured_router: "Resolved an ambiguous request",
  not_for_me: "Taken back by the person", reaction: "A reaction to the room, not for the assistant",
  not_household_language: "Not in a language the household speaks", dialogue: "Two people talking to each other",
  fragment: "A sentence that stops mid-clause", overlong_utterance: "Too long to be a request",
  media_unaddressed: "The television, with nobody addressing the assistant",
  unaddressed: "Nobody was addressing the assistant",
  low_confidence_chat: "Small talk the classifier was unsure of",
  classifier_unavailable: "The classifier could not answer in time",
};

export const revisionLabel = (id: number) => id === 0 ? "Baseline" : `Revision ${id}`;

export function prepareRoutingDefinition(definition: Definition): Definition {
  const cleanLines = (values: string[]) => values.map(value => value.trim()).filter(Boolean);
  const capabilities = Object.fromEntries(Object.entries(definition.capabilities).map(([name, value]) => {
    const keywords = cleanLines(value.keyword_phrases);
    const examples = cleanLines(value.examples);
    if ([keywords, examples].some(lines => lines.length > 20 || lines.some(line => line.length > 240))) {
      throw new Error(`${readable(name)} allows up to 20 keywords and 20 examples, each at most 240 characters.`);
    }
    return [name, { ...value, keyword_phrases: keywords, examples }];
  }));
  const experts = Object.fromEntries(Object.entries(definition.experts).map(([name, value]) => {
    const description = value.description.trim();
    if (!description || !Number.isInteger(value.max_iterations) || value.max_iterations < 1 || value.max_iterations > 30) {
      throw new Error(`${readable(name)} needs a description and an iteration limit from 1 to 30.`);
    }
    return [name, { ...value, description }];
  }));
  const words = wordsOf(definition);
  const lists = Object.fromEntries((["standalone", "reactions", "not_for_me", "catchphrases"] as const)
    .map(key => {
      const entries = cleanLines(words[key]);
      if (entries.length > 200 || entries.some(entry => entry.length > 240)) {
        throw new Error(`${listLabels[key]} allows up to 200 entries, each at most 240 characters.`);
      }
      return [key, entries];
    }));
  const aliases = words.aliases
    .map(alias => ({ heard: alias.heard.trim(), spoken: alias.spoken.trim() }))
    .filter(alias => alias.heard && alias.spoken);
  if (aliases.length > 200 || aliases.some(alias => alias.heard.length > 240 || alias.spoken.length > 240)) {
    throw new Error("Name fixes allow up to 200 pairs, each side at most 240 characters.");
  }
  return { ...definition, capabilities, experts, words: { ...lists, aliases } as GateWords };
}

export function RoutingPage({ errors }: { errors: (error: unknown) => void }) {
  return <Page title="Home Assistant bee">
    <Tabs tabs={assistantTabs} active="assistants.routing" />
    <HowRepliesWork />
    <RoutingPreview errors={errors} />
  </Page>;
}

export function RoutingPreview({ errors }: { errors: (error: unknown) => void }) {
  const [utterance, setUtterance] = useState("");
  const [result, setResult] = useState<RouteComparison>();
  const [busy, setBusy] = useState(false);
  const [saving, setSaving] = useState(false);
  const [problem, setProblem] = useState("");
  const [draft, setDraft] = useState<Snapshot>();
  const [notice, setNotice] = useState("");
  const [changed, setChanged] = useState(false);
  const [stale, setStale] = useState(false);
  const [restoredFrom, setRestoredFrom] = useState<number>();
  const [history, setHistory] = useState<RoutingRevisionEntry[]>();
  const [moreHistory, setMoreHistory] = useState(false);
  const [editing, setEditing] = useState<"capability" | "expert">("capability");
  const [capability, setCapability] = useState("");
  const [expert, setExpert] = useState("");
  const [cloneName, setCloneName] = useState("");
  const importInput = useRef<HTMLInputElement>(null);
  const selected = draft?.definition.capabilities[capability];
  const selectedExpert = draft?.definition.experts[expert];
  const expertInUse = Object.values(draft?.definition.capabilities ?? {}).some(item => item.expert === expert);
  const expertProtected = expert === "home" || expert === "generalist";

  function report(error: unknown) {
    if (error instanceof APIError && error.status === 401) errors(error);
    else setProblem((error as Error).message);
  }

  async function loadDraft(revision?: number) {
    setBusy(true);
    setProblem("");
    setNotice("");
    try {
      const current = await api<Snapshot>("/routing/revision");
      const snapshot = revision === undefined || revision === current.id
        ? current : await api<Snapshot>("/routing/revision" + query({ revision }));
      setRestoredFrom(snapshot.id === current.id ? undefined : snapshot.id);
      setChanged(snapshot.id !== current.id);
      setStale(false);
      setEditing("capability");
      setDraft({ ...snapshot, id: current.id, definition: withWords(snapshot.definition) });
      setCapability(Object.keys(snapshot.definition.capabilities).sort()[0]);
      setExpert(Object.keys(snapshot.definition.experts).sort()[0]);
      setCloneName("");
      setResult(undefined);
    } catch (error) { report(error); }
    finally { setBusy(false); }
  }

  function updateDefinition(definition: Definition) {
    if (!draft) return;
    setDraft({ ...draft, definition });
    setChanged(true);
    setProblem("");
    setResult(undefined);
  }

  function editCapability(patch: Partial<RoutingCapability>) {
    if (!draft || !selected) return;
    updateDefinition({ ...draft.definition, capabilities: {
      ...draft.definition.capabilities, [capability]: { ...selected, ...patch },
    } });
  }

  function editWords(words: GateWords) {
    if (!draft) return;
    updateDefinition({ ...draft.definition, words });
  }

  function editExpert(patch: Partial<RoutingExpert>) {
    if (!draft || !selectedExpert) return;
    updateDefinition({ ...draft.definition, experts: {
      ...draft.definition.experts, [expert]: { ...selectedExpert, ...patch },
    } });
  }

  function cloneExpert() {
    if (!draft || !selectedExpert) return;
    if (!/^[a-z][a-z0-9_]{0,63}$/.test(cloneName) || Object.hasOwn(draft.definition.experts, cloneName)) {
      setProblem("Enter a unique expert ID starting with a lowercase letter. Use lowercase letters, digits, or underscores.");
      return;
    }
    if (Object.keys(draft.definition.experts).length >= 32) {
      setProblem("A routing draft can have up to 32 experts.");
      return;
    }
    updateDefinition({ ...draft.definition, experts: { ...draft.definition.experts, [cloneName]: { ...selectedExpert } } });
    setExpert(cloneName);
    setCloneName("");
  }

  function removeExpert() {
    if (!draft || expertProtected || expertInUse) return;
    const experts = { ...draft.definition.experts };
    delete experts[expert];
    updateDefinition({ ...draft.definition, experts });
    setExpert(Object.keys(experts).sort()[0]);
    setCloneName("");
  }

  async function importDraft(file: File) {
    if (busy || draft) return;
    setBusy(true);
    setProblem("");
    setNotice("");
    try {
      if (file.size > 8 * 1024 * 1024) throw new Error("Choose a routing definition smaller than 8 MB.");
      const imported: unknown = JSON.parse(await file.text());
      if (!imported || typeof imported !== "object" || Array.isArray(imported)) {
        throw new Error("The file must contain a routing definition as a JSON object.");
      }
      const [definition, current] = await Promise.all([
        api<Definition>("/routing/validate", imported),
        api<Snapshot>("/routing/revision"),
      ]);
      setDraft({ id: current.id, definition: withWords(definition) });
      setRestoredFrom(undefined);
      setChanged(true);
      setStale(false);
      setEditing("capability");
      setCapability(Object.keys(definition.capabilities).sort()[0]);
      setExpert(Object.keys(definition.experts).sort()[0]);
      setCloneName("");
      setResult(undefined);
    } catch (error) {
      report(error instanceof SyntaxError ? new Error("The routing draft file contains invalid JSON.") : error);
    } finally {
      setBusy(false);
    }
  }

  function exportDraft() {
    if (!draft) return;
    try {
      const definition = prepareRoutingDefinition(draft.definition);
      const file = new Blob([JSON.stringify(definition, null, 2) + "\n"], { type: "application/json" });
      const url = URL.createObjectURL(file);
      const link = document.createElement("a");
      link.href = url;
      link.download = `biflok-routing-draft-${draft.id}.json`;
      link.click();
      window.setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (error) { report(error); }
  }

  function discardDraft() {
    setDraft(undefined);
    setResult(undefined);
    setProblem("");
    setStale(false);
  }

  async function saveDraft() {
    if (!draft || busy || stale || !changed) return;
    setBusy(true);
    setSaving(true);
    setProblem("");
    try {
      const saved = await api<{ id: number }>("/routing/revisions", {
        base_revision: draft.id, definition: prepareRoutingDefinition(draft.definition),
      });
      discardDraft();
      setHistory(undefined);
      setNotice(`${revisionLabel(saved.id)} is active for routing previews.`);
    } catch (error) {
      if (error instanceof APIError && error.status === 409) {
        setStale(true);
      } else report(error);
    } finally {
      setSaving(false);
      setBusy(false);
    }
  }

  async function loadHistory(before?: number) {
    setBusy(true);
    setProblem("");
    try {
      const rows = await api<RoutingRevisionEntry[]>("/routing/revisions" + (before ? query({ before }) : ""));
      setHistory(before ? [...(history ?? []), ...rows] : rows);
      setMoreHistory(rows.length === 20);
    } catch (error) { report(error); }
    finally { setBusy(false); }
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!utterance.trim() || busy) return;
    setResult(undefined);
    setProblem("");
    setBusy(true);
    try {
      if (draft) {
        setResult(await api<RouteComparison>("/routing/compare", {
          base_revision: draft.id, definition: prepareRoutingDefinition(draft.definition), turn: { text: utterance },
        }));
      } else {
        setResult({ baseline: await api<RoutePreview>("/routing/preview", { text: utterance }) });
      }
    } catch (error) { report(error); }
    finally { setBusy(false); }
  }

  return <>
    <Card title="Preview a route" appliesTo="Whole household"
      description="See which expert and capabilities a request matches. Nothing runs and no device changes.">
      <form onSubmit={submit}>
        <TextField label="Sentence" value={utterance} maxLength={8192} disabled={busy}
          hint="Type what a person would say out loud, without the wake word."
          onChange={value => { setUtterance(value); setResult(undefined); }} />
        <div className="button-line">
          <Button type="submit" variant="primary" busy={busy} disabled={!utterance.trim()}>
            {draft ? "Compare draft" : "Preview route"}
          </Button>
        </div>
      </form>
      {result?.draft && <p className="route-changes">
        {result.changed?.length ? `Changed ${result.changed.map(readable).join(", ")}` : "Same route for this sentence"}
      </p>}
      <div className={result?.draft ? "route-comparison" : undefined} aria-live="polite">
        {result
          ? <>
            <RouteResultPanel result={result.baseline} label={result.draft ? "Base revision" : undefined} />
            {result.draft && <RouteResultPanel result={result.draft} label="Draft" />}
          </>
          : <div className="routing-result"><p>{busy ? "Matching capabilities…" : "Preview a sentence without running any actions."}</p></div>}
      </div>
      {problem && !draft && <StatusMessage tone="error">{problem}</StatusMessage>}
    </Card>

    <Card title="Draft" appliesTo="Whole household"
      description="A draft changes experts, their instructions, and each capability's keywords and instructions. Saving publishes it as a revision."
      actions={draft
        ? <Button disabled={busy} onClick={exportDraft}>Export draft</Button>
        : <>
          <Button disabled={busy} onClick={() => void loadDraft()}>Start draft</Button>
          <Button disabled={busy} onClick={() => importInput.current?.click()}>Import draft</Button>
          <input ref={importInput} type="file" accept=".json,application/json" hidden aria-label="Routing draft JSON"
            onChange={event => {
              const file = event.target.files?.[0];
              event.target.value = "";
              if (file) void importDraft(file);
            }} />
        </>}>
      {draft
        ? <>
          <fieldset className="routing-draft" disabled={busy}>
            <legend>{restoredFrom === undefined
              ? `Unsaved draft from ${revisionLabel(draft.id).toLowerCase()}`
              : `Restoring ${revisionLabel(restoredFrom).toLowerCase()} over ${revisionLabel(draft.id).toLowerCase()}`}</legend>
            <SelectField label="Edit" value={editing}
              options={[{ value: "capability", label: "Capabilities" }, { value: "expert", label: "Experts" }]}
              onChange={value => setEditing(value as "capability" | "expert")} />
            {editing === "capability" && selected &&
            <div className="routing-draft-fields">
              <SelectField label="Capability" value={capability}
                options={Object.keys(draft.definition.capabilities).sort().map(key => ({ value: key, label: readable(key) }))}
                onChange={setCapability} />
              <SelectField label="Expert" value={selected.expert}
                options={Object.keys(draft.definition.experts).sort().map(key => ({ value: key, label: readable(key) }))}
                onChange={value => editCapability({ expert: value })} />
              <Field label="Additional keywords, one per line">
                <textarea rows={3} value={selected.keyword_phrases.join("\n")}
                  onChange={event => editCapability({ keyword_phrases: event.target.value.split("\n") })} />
              </Field>
              <Field label="Examples, one per line">
                <textarea rows={3} value={selected.examples.join("\n")}
                  onChange={event => editCapability({ examples: event.target.value.split("\n") })} />
              </Field>
              <Field label="Capability instructions" className="routing-prompt"
                hint="Added to a reply only when this capability matched the request.">
                <textarea rows={4} maxLength={12000} value={selected.prompt_fragment}
                  onChange={event => editCapability({ prompt_fragment: event.target.value })} />
              </Field>
            </div>}
            {editing === "expert" && selectedExpert && <div className="routing-draft-fields">
              <SelectField label="Expert" value={expert}
                options={Object.keys(draft.definition.experts).sort().map(key => ({ value: key, label: readable(key) }))}
                onChange={setExpert} />
              <NumberField label="Iteration limit" value={selectedExpert.max_iterations} min={1} max={30} step={1}
                onChange={value => editExpert({ max_iterations: value ?? 1 })} />
              <Field label="Description" className="routing-prompt">
                <input maxLength={240} value={selectedExpert.description}
                  onChange={event => editExpert({ description: event.target.value })} />
              </Field>
              <Field label="Expert instructions" className="routing-prompt"
                hint="Added to every reply this expert handles.">
                <textarea rows={4} maxLength={12000} value={selectedExpert.persona_tail}
                  onChange={event => editExpert({ persona_tail: event.target.value })} />
              </Field>
              <TextField label="New expert ID" value={cloneName} maxLength={64}
                onChange={setCloneName} />
              <div className="button-line expert-actions">
                <Button disabled={!cloneName} onClick={cloneExpert}>Clone expert</Button>
                <Button disabled={expertProtected || expertInUse} onClick={removeExpert}
                  title={expertProtected ? "Required expert" : expertInUse ? "Reassign its capabilities first" : undefined}>
                  Remove expert</Button>
              </div>
            </div>}
          </fieldset>
          <fieldset className="routing-draft" disabled={busy}>
            <legend>Words the gate reads</legend>
            <p className="helper">Each list adds to the words Biflok already knows; nothing here replaces them.</p>
            <WordLists key={`${restoredFrom ?? "active"}:${draft.id}`} words={wordsOf(draft.definition)}
              onChange={editWords} />
          </fieldset>
          <fieldset className="routing-draft" disabled={busy}>
            <legend>Try it</legend>
            <p className="helper">One sentence through this draft, to see whether the gate lets it through.</p>
            <TryIt key={`${restoredFrom ?? "active"}:${draft.id}`} baseRevision={draft.id}
              definition={draft.definition} errors={errors} />
          </fieldset>
          {stale && <StatusMessage tone="error">
            The active routing revision changed. Your draft is still open. Discard it when you are ready to start
            from the latest revision.
          </StatusMessage>}
          <SaveBar saving={saving} dirty={changed && !stale} saveLabel="Save routing revision"
            onSave={() => void saveDraft()} onDiscard={discardDraft}
            status={notice} error={problem} />
        </>
        : <>
          {notice && <StatusMessage tone="ok">{notice}</StatusMessage>}
          <p className="helper">No draft is open. Routing keeps answering from the saved revision until you save a
            draft. History loads its revisions, newest first.</p>
        </>}
    </Card>

    <Card title="Routing history" appliesTo="Whole household"
      description="Every published routing revision. Loading one opens it as a draft; saving it makes it active."
      actions={<>
        <Button disabled={busy} aria-expanded={history !== undefined}
          onClick={() => history === undefined ? void loadHistory() : setHistory(undefined)}>
          {history === undefined ? "Show routing history" : "Hide routing history"}
        </Button>
      </>}>
      {history === undefined
        ? <p className="helper">Show the history to load an earlier revision as a draft.</p>
        : <>
          {draft && <p className="helper">Discard the open draft to load a different revision.</p>}
          <ul className="revision-list">
            <li><span>Baseline</span>
              <span className="revision-meta">Default routing</span>
              <Button disabled={busy || !!draft || history.length === 0}
                onClick={() => void loadDraft(0)}>Load baseline</Button>
            </li>
            {history.map(entry => <li key={entry.id}>
              <span>{revisionLabel(entry.id)}</span>
              <span className="revision-meta">{entry.author} · {date.format(new Date(entry.created_at))}</span>
              <Button disabled={busy || !!draft}
                onClick={() => void loadDraft(entry.id)} aria-label={`Load revision ${entry.id} as draft`}>
                Load as draft</Button>
            </li>)}
          </ul>
          {moreHistory && history.length > 0 && <Button disabled={busy}
            onClick={() => void loadHistory(history[history.length - 1].id)}>Load older revisions</Button>}
        </>}
    </Card>
  </>;
}

/** One sentence through the open draft: does the gate keep it silent, and why. */
function TryIt({ baseRevision, definition, errors }: {
  baseRevision: number;
  definition: Definition;
  errors: (error: unknown) => void;
}) {
  const [sentence, setSentence] = useState("");
  const [result, setResult] = useState<RoutePreview>();
  const [problem, setProblem] = useState("");
  const [busy, setBusy] = useState(false);

  async function attempt(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!sentence.trim() || busy) return;
    setBusy(true);
    setProblem("");
    setResult(undefined);
    try {
      const comparison = await api<RouteComparison>("/routing/compare", {
        base_revision: baseRevision,
        definition: prepareRoutingDefinition(definition),
        turn: { text: sentence.trim() },
      });
      setResult(comparison.draft ?? comparison.baseline);
    } catch (error) {
      if (error instanceof APIError && error.status === 401) errors(error);
      else setProblem((error as Error).message);
    } finally { setBusy(false); }
  }

  return <>
    <form onSubmit={attempt}>
      <TextField label="A sentence" value={sentence} maxLength={8192} disabled={busy}
        hint="Type it as it would be heard, without the wake word."
        onChange={setSentence} />
      <div className="button-line">
        <Button variant="primary" type="submit" busy={busy} disabled={!sentence.trim()}>Try it</Button>
      </div>
    </form>
    {problem && <StatusMessage tone="error">{problem}</StatusMessage>}
    {result && <div className="routing-result" aria-live="polite">
      <h3>{result.lane === "silent" ? "The gate keeps this silent" : "This reaches the assistant"}</h3>
      <p>{routingReasons[result.reason] ?? readable(result.reason)}</p>
      <p className="helper">
        {routingLanes[result.lane] ?? readable(result.lane)} · reason {result.reason}
        {result.expert ? ` · ${readable(result.expert)}` : ""}
        {result.capabilities.length ? ` · ${result.capabilities.map(readable).join(", ")}` : ""}
      </p>
    </div>}
  </>;
}

export function RouteResultPanel({ result, label }: { result: RoutePreview; label?: string }) {
  return <div className="routing-result">
    {label && <p className="route-result-label">{label}</p>}
    <h3>{result.lane === "tier0" && !result.candidate ? "Proposal withheld" : routingLanes[result.lane] ?? readable(result.lane)}</h3>
    <p>{routingReasons[result.reason] ?? readable(result.reason)}</p>
    <dl>
      {result.routing_revision != null && <div><dt>Routing revision</dt>
        <dd>{result.routing_revision === 0 ? "Baseline" : result.routing_revision}</dd></div>}
      {result.expert && <>
        <div><dt>Expert</dt><dd>{readable(result.expert)}</dd></div>
        <div><dt>Capabilities</dt><dd>{result.capabilities.map(readable).join(", ")}</dd></div>
      </>}
      {result.candidate && <div><dt>Proposed action</dt><dd>{result.candidate.operation}
        {result.candidate.target && <span>{result.candidate.target}</span>}</dd></div>}
      {result.candidate?.parameters?.duration_seconds !== undefined &&
        <div><dt>Duration</dt><dd>{result.candidate.parameters.duration_seconds} s</dd></div>}
      {result.candidate?.parameters?.local_time &&
        <div><dt>Local time</dt><dd>{result.candidate.parameters.local_time}</dd></div>}
      {result.candidate?.parameters?.label &&
        <div><dt>Label</dt><dd>{result.candidate.parameters.label}</dd></div>}
      {result.candidate?.parameters?.level !== undefined &&
        <div><dt>Volume</dt><dd>{(result.candidate.parameters.level * 100).toLocaleString()}%</dd></div>}
      {result.candidate?.parameters?.muted !== undefined &&
        <div><dt>Sound</dt><dd>{result.candidate.parameters.muted ? "Mute" : "Unmute"}</dd></div>}
      {result.candidate?.parameters?.percent !== undefined &&
        <div><dt>Brightness</dt><dd>{result.candidate.parameters.percent}%</dd></div>}
    </dl>
  </div>;
}
