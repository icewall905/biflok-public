// The automation form (UP-63), shared by Edit and New: title, bee, instruction, tools limited to
// the bee's grants, the trigger builder, when to report, delivery and budget. Plus the dry-run
// preview it shows before a save.
import { useEffect, useState } from "react";

import type { Request } from "../../../lib/api";
import {
  formToProbe, grantableTools, problemOf, toolCatalog, type AutomationForm, type ProbeForm, type BeeSummary, type CatalogTool, type DryRun,
} from "../../../lib/automations";
import { clockTime } from "../../../lib/hive-view";
import { Button, Card, Checkbox, NumberField, StatusMessage, TextField } from "../../../ui";
import { TriggerBuilder } from "./trigger-builder";

export function useToolCatalog(request: Request, errors: (error: unknown) => void) {
  const [tools, setTools] = useState<CatalogTool[]>([]);
  useEffect(() => {
    void toolCatalog(request).then(result => setTools(result.tools ?? [])).catch(errors);
  }, [request]);
  return tools;
}

export function AutomationFields({ form, onChange, bees, catalog, slug, request }: {
  /** Enables the probe editor (it needs the server's probe kinds). */
  request?: Request;
  form: AutomationForm;
  onChange: (form: AutomationForm) => void;
  bees: readonly BeeSummary[];
  catalog: readonly CatalogTool[];
  slug: string;
}) {
  const set = (patch: Partial<AutomationForm>) => onChange({ ...form, ...patch });
  const bee = bees.find(item => item.id === form.bee_id);
  const granted = grantableTools(catalog, bee?.tool_grants ?? []);
  const extra = form.tools.filter(tool => !granted.some(item => item.id === tool));
  const toggleTool = (id: string, on: boolean) =>
    set({ tools: on ? [...form.tools, id] : form.tools.filter(tool => tool !== id) });

  return <div className="automation-fields">
    <TextField label="Title" value={form.title} onChange={title => set({ title })} required maxLength={200} />
    <label className="field"><span className="field-label">Bee</span>
      <select value={form.bee_id} onChange={event => set({ bee_id: event.target.value })}>
        {bees.filter(item => item.enabled || item.id === form.bee_id).map(item =>
          <option key={item.id} value={item.id}>{item.name} ({item.role})</option>)}
        {!bee && <option value={form.bee_id}>{form.bee_id}</option>}
      </select>
      <span className="field-hint">The bee decides the voice and which tools are allowed.</span>
    </label>
    <label className="field wide"><span className="field-label">Instruction</span>
      <textarea rows={6} value={form.instruction} maxLength={8000} required
        onChange={event => set({ instruction: event.target.value })} />
      <span className="field-hint">What the bee should do each run, in plain words.</span>
    </label>

    <fieldset className="tool-picker wide">
      <legend>Tools</legend>
      {granted.length === 0 && extra.length === 0 && <p className="field-hint">
        {bee ? `${bee.name} has no tools granted. Grant some on the bee's page.` : "Pick a bee first."}
      </p>}
      <div className="tool-grid">
        {granted.map(tool => <label key={tool.id} className="tool-option">
          <input type="checkbox" checked={form.tools.includes(tool.id)} onChange={event => toggleTool(tool.id, event.target.checked)} />
          <span><code>{tool.id}</code>{tool.access !== "read" && <span className="tool-access"> · {tool.access}</span>}
            <span className="field-hint">{tool.description}</span></span>
        </label>)}
        {extra.map(tool => <label key={tool} className="tool-option not-granted">
          <input type="checkbox" checked onChange={event => toggleTool(tool, event.target.checked)} />
          <span><code>{tool}</code><span className="field-error"> Not granted to this bee. The check will refuse it.</span></span>
        </label>)}
      </div>
    </fieldset>

    <div className="wide"><TriggerBuilder value={form.trigger} onChange={trigger => set({ trigger })} slug={slug} /></div>
    {request && <ProbeFields request={request} value={form.probe ?? null} onChange={probe => set({ probe })} />}

    <label className="field"><span className="field-label">Report</span>
      <select value={form.condition} onChange={event => set({ condition: event.target.value as AutomationForm["condition"] })}>
        <option value="change">When something changed</option>
        <option value="match">When it finds a match</option>
        <option value="always">Every time</option>
      </select>
    </label>
    {form.condition === "match"
      ? <TextField label="What counts as a match" value={form.match_hint} onChange={match_hint => set({ match_hint })} maxLength={500} />
      : <span />}
    <label className="field"><span className="field-label">Deliver</span>
      <select value={form.delivery_mode} onChange={event => set({ delivery_mode: event.target.value as AutomationForm["delivery_mode"] })}>
        <option value="notify">Tell me</option>
        <option value="inbox">Put it in my inbox</option>
        <option value="speak">Say it out loud</option>
        <option value="silent">Keep it quietly</option>
      </select>
    </label>
    <Checkbox label="Hold it during quiet hours" checked={form.quiet_hours} onChange={quiet_hours => set({ quiet_hours })} />
    <NumberField label="Time limit (seconds)" value={form.budget_seconds} min={10} max={3600}
      onChange={budget_seconds => set({ budget_seconds })} hint="Empty uses the bee's budget." />
    <NumberField label="Tool calls at most" value={form.budget_tool_calls} min={1} max={50}
      onChange={budget_tool_calls => set({ budget_tool_calls })} hint="Empty uses the bee's budget." />
  </div>;
}

export function DryRunPreview({ result, now }: { result: DryRun; now: number }) {
  return <Card title="Check passed" className="dry-run" description="This is what the bee will get. Nothing ran.">
    <dl className="facts">
      <div><dt>Next runs</dt><dd>{result.next_runs?.length
        ? result.next_runs.slice(0, 3).map(at => clockTime(at, now)).join(" · ") : "None scheduled"}</dd></div>
      <div><dt>Tools it gets</dt><dd>{result.tools?.length ? result.tools.join(", ") : "None"}</dd></div>
    </dl>
    {result.webhook_read_only && <StatusMessage tone="info">Webhook runs only get read-only tools.</StatusMessage>}
    <details>
      <summary>Prompt the bee will see</summary>
      <pre className="prompt-preview">{result.prompt}</pre>
    </details>
  </Card>;
}

type ProbeKindInfo = { name: string; fields: { name: string; label: string; kind: "text" | "url" | "number" | "select"; options?: string[] }[];
  rate?: { calls: number; per_seconds: number; scope: string } };

const KIND_LABEL: Record<string, string> = {
  http: "A web page", rss: "A news feed (RSS)", github_release: "GitHub releases", pypi: "A Python package (PyPI)",
  npm: "An npm package", docker_tag: "Docker image tags", ha_state: "A Home Assistant entity", syndex: "Homelab (Syndex)",
};

/**
 * "Watch for changes first" (W2-14): a model-free check that runs before the bee. Only a change
 * wakes the bee, so a quiet day costs nothing. Hidden when the server has no probes yet.
 */
function ProbeFields({ request, value, onChange }: { request: Request; value: ProbeForm | null; onChange: (probe: ProbeForm | null) => void }) {
  const [kinds, setKinds] = useState<ProbeKindInfo[] | null>(null);
  const [test, setTest] = useState<{ busy?: boolean; display?: string; error?: string }>({});
  useEffect(() => {
    request<{ kinds: ProbeKindInfo[] }>("/hive/probes/kinds").then(result => setKinds(result.kinds ?? [])).catch(() => setKinds([]));
  }, [request]);
  if (!kinds?.length) return null;
  const kind = kinds.find(item => item.name === value?.kind);
  const set = (key: string, text: string) => { setTest({}); onChange({ ...(value ?? {}), [key]: text }); };

  async function runTest() {
    const built = formToProbe(value);
    if (built.error || !built.probe) { setTest({ error: built.error ?? "Pick what to watch." }); return; }
    setTest({ busy: true });
    try {
      const result = await request<{ display: string }>("/hive/probes/test", { probe: built.probe });
      setTest({ display: result.display || "(empty)" });
    } catch (failure) {
      setTest({ error: problemOf(failure) });
    }
  }

  return <fieldset className="probe-fields wide">
    <legend>Watch for changes first</legend>
    <Checkbox label="Only wake the bee when something changed" checked={!!value}
      hint="Biflok checks the source itself, without a model, and runs the bee only on a change. Quiet checks cost nothing."
      onChange={on => { setTest({}); onChange(on ? { kind: kinds[0].name } : null); }} />
    {value && <div className="probe-grid">
      <label className="field"><span className="field-label">Watch</span>
        <select value={value.kind} onChange={event => { setTest({}); onChange({ kind: event.target.value, ...(value.every_minutes ? { every_minutes: value.every_minutes } : {}) }); }}>
          {kinds.map(item => <option key={item.name} value={item.name}>{KIND_LABEL[item.name] ?? item.name}</option>)}
        </select></label>
      {kind?.fields.map(field => {
        if (field.name === "selector" && value.mode !== "selector") return null;
        if (field.name === "json_path" && value.mode !== "json_path") return null;
        if (field.name === "pattern" && value.mode !== "regex") return null;
        return <label key={field.name} className="field"><span className="field-label">{field.label}</span>
          {field.kind === "select"
            ? <select value={value[field.name] ?? ""} onChange={event => set(field.name, event.target.value)}>
              <option value="">Choose…</option>
              {field.options?.map(option => <option key={option} value={option}>{option}</option>)}
            </select>
            : <input type={field.kind === "url" ? "url" : field.kind === "number" ? "number" : "text"} value={value[field.name] ?? ""}
              onChange={event => set(field.name, event.target.value)} />}
        </label>;
      })}
      <label className="field"><span className="field-label">Check every (minutes)</span>
        <input type="number" min={5} value={value.every_minutes ?? ""} placeholder="Follow the schedule"
          onChange={event => set("every_minutes", event.target.value)} /></label>
    </div>}
    {value && <div className="button-line">
      <Button busy={test.busy} onClick={() => void runTest()}>Test it</Button>
      <span aria-live="polite">
        {test.display && <span className="probe-result">Sees now: <strong>{test.display}</strong></span>}
        {test.error && <StatusMessage tone="error">{test.error}</StatusMessage>}
      </span>
    </div>}
  </fieldset>;
}
