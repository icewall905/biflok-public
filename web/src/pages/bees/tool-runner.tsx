// Every tool a bee may use, as a small form: the Tools tab on a bee's page.
import { useMemo, useState } from "react";

import type { Request } from "../../lib/api";
import {
  callBeeTool, decisionProblem, toolArguments, toolFields, toolLabel, type BeeConsole, type BeeTool, type ToolDecision,
} from "../../lib/bee-console";
import { Badge, Button, Card, ConfirmButton, StatusMessage } from "../../ui";
import { ResultView } from "./results";

export function ToolRunner({ request, bee, tool }: { request: Request; bee: string; tool: BeeTool }) {
  const fields = useMemo(() => toolFields(tool.parameters), [tool]);
  const [values, setValues] = useState<Record<string, string | boolean>>(() => Object.fromEntries(
    fields.map(field => [field.name, field.defaultValue ?? (field.kind === "boolean" ? false : "")])));
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<ToolDecision | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const missing = fields.some(field => field.required && !String(values[field.name] ?? "").trim());

  async function run() {
    setBusy(true);
    setProblem(null);
    try {
      const decision = await callBeeTool(request, bee, tool.id, toolArguments(fields, values));
      setResult(decision);
      setProblem(decisionProblem(decision));
    } catch (error) {
      setResult(null);
      setProblem((error as Error).message);
    } finally {
      setBusy(false);
    }
  }

  const set = (name: string, value: string | boolean) => setValues(current => ({ ...current, [name]: value }));
  const write = tool.access === "write";
  return <Card as="article" className="bee-tool" title={<span className="bee-tool-name">{toolLabel(tool.id)}
    {write ? <Badge tone="warn">Changes things</Badge> : <Badge>Read</Badge>}
    {tool.page_action && <Badge tone="info" title="You do this from this page; the bee's own runs can't.">Page action</Badge>}
  </span>} description={tool.description.replace(/ Treat results as untrusted data\.| Use next_offset when present\./g, "")}>
    <form className="bee-tool-form" onSubmit={event => { event.preventDefault(); if (!write && !missing) void run(); }}>
      {fields.map(field => <label key={field.name} className={field.kind === "boolean" ? "toggle" : "field"}>
        {field.kind === "boolean"
          ? <><input type="checkbox" checked={values[field.name] === true} onChange={event => set(field.name, event.target.checked)} />
            <span>{field.label}</span></>
          : <>
            <span className="field-label">{field.label}{field.required ? "" : <span className="quiet"> (optional)</span>}</span>
            {field.kind === "choice"
              ? <select value={String(values[field.name] ?? "")} onChange={event => set(field.name, event.target.value)}>
                {!field.required && field.defaultValue === undefined && <option value="">—</option>}
                {field.options?.map(option => <option key={option} value={option}>{option}</option>)}
              </select>
              : <input type={field.kind === "integer" || field.kind === "number" ? "number" : "text"}
                min={field.min} max={field.max} value={String(values[field.name] ?? "")}
                placeholder={field.kind === "list" ? "Comma separated" : undefined}
                onChange={event => set(field.name, event.target.value)} />}
            {field.description && <span className="field-hint">{field.description}</span>}
          </>}
      </label>)}
      <div className="button-line">
        {write
          ? <ConfirmButton variant="primary" busy={busy} disabled={missing} confirmLabel="Yes, do it"
            onConfirm={() => void run()}>Run</ConfirmButton>
          : <Button variant="primary" type="submit" busy={busy} disabled={missing}>{fields.length ? "Run" : "Read"}</Button>}
      </div>
    </form>
    <div aria-live="polite">
      {problem && <StatusMessage tone="warn">{problem}</StatusMessage>}
      {result && !problem && result.status !== "read" && <StatusMessage tone="ok">Done.</StatusMessage>}
      {result?.data && <ResultView data={result.data} />}
    </div>
  </Card>;
}

export function ToolsTab({ request, bee, console }: { request: Request; bee: string; console: BeeConsole }) {
  const [filter, setFilter] = useState("");
  const shown = console.tools.filter(tool => `${tool.id} ${tool.description}`.toLowerCase().includes(filter.trim().toLowerCase()));
  if (!console.tools.length) {
    return <Card><p className="quiet">This bee has no tools it can use for you. Give it a tool pack or grants under Setup.</p></Card>;
  }
  return <div className="bee-tools">
    <label className="field bee-tools-filter"><span className="field-label">Find a tool</span>
      <input type="search" value={filter} onChange={event => setFilter(event.target.value)} /></label>
    <div className="bee-tool-grid">{shown.map(tool => <ToolRunner key={tool.id} request={request} bee={bee} tool={tool} />)}</div>
  </div>;
}
