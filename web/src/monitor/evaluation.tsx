// Monitoring › Evaluation: run synthetic fixtures through routing or tool policy.
import { useState, type FormEvent } from "react";
import { APIError, api } from "../lib/api";
import { capitalised } from "../lib/format";
import { Button, Card, DataTable, Field, Page, SelectField, StatusMessage, type Column } from "../ui";

const samples = {
  routes: { cases: [{ turn: { text: "Pause" }, expert: "media", lane: "tier0" }] },
  policy: { cases: [{ utterance: "Turn on the light", role: "adult", allow_writes: false }] },
};
type Mode = keyof typeof samples;
type Result = { cases: Record<string, unknown>[]; [key: string]: unknown };

function cell(value: unknown): string {
  if (value == null) return "";
  if (Array.isArray(value)) return value.join(", ");
  if (typeof value === "object") return JSON.stringify(value);
  return String(value);
}

type Cells = { index: number; cells: Record<string, unknown> };

/** One table per shape of row: the columns come from the report itself. */
function RecordTable({ rows }: { rows: readonly Record<string, unknown>[] }) {
  const keys = [...new Set(rows.flatMap(row => Object.keys(row)))];
  const keyed: Cells[] = rows.map((cells, index) => ({ index, cells }));
  const columns: Column<Cells>[] = keys.map(key => ({
    key, header: capitalised(key.replaceAll("_", " ")), text: row => cell(row.cells[key]),
  }));
  return <DataTable columns={columns} rows={keyed} rowKey={row => row.index} empty="No row was reported." />;
}

function save(name: string, value: unknown) {
  const url = URL.createObjectURL(new Blob([JSON.stringify(value, null, 2) + "\n"], { type: "application/json" }));
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = name;
  anchor.click();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export function EvaluationPage({ errors }: { errors: (error: unknown) => void }) {
  const [mode, setMode] = useState<Mode>("routes");
  const [input, setInput] = useState(() => JSON.stringify(samples.routes, null, 2));
  const [result, setResult] = useState<Result>();
  const [problem, setProblem] = useState("");
  const [busy, setBusy] = useState(false);

  function switchMode(next: Mode) {
    setMode(next);
    setInput(JSON.stringify(samples[next], null, 2));
    setResult(undefined);
    setProblem("");
  }

  async function run(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    let fixtures: unknown;
    try {
      fixtures = JSON.parse(input);
    } catch {
      setProblem("The fixtures are not valid JSON.");
      return;
    }
    setBusy(true);
    setProblem("");
    setResult(undefined);
    try {
      setResult(await api<Result>(`/workbench/evaluate/${mode}`, fixtures as object));
    } catch (error) {
      if (error instanceof APIError && error.status === 401) errors(error);
      else setProblem((error as Error).message);
    } finally { setBusy(false); }
  }

  const summary = result
    ? [Object.fromEntries(Object.entries(result).filter(([key]) => key !== "cases"))]
    : [];

  return <Page title="Evaluation">
    <Card title="Run fixtures" description="Up to 30 synthetic cases go through the saved routing or the policy checks.">
      <form onSubmit={run}>
        <div className="workbench-filters">
          <SelectField label="Evaluation type" value={mode} disabled={busy}
            options={[{ value: "routes", label: "Routing fixtures" }, { value: "policy", label: "Policy fixtures" }]}
            onChange={value => switchMode(value as Mode)} />
        </div>
        <Field label="Fixture JSON" hint={mode === "routes"
          ? "Add a draft definition to a case set to compare it with the saved revision."
          : "Writes run against in-memory fixtures, never a real device."}>
          <textarea rows={10} value={input} disabled={busy} maxLength={1200000} spellCheck={false}
            onChange={event => setInput(event.target.value)} />
        </Field>
        <div className="button-line">
          <Button variant="primary" type="submit" busy={busy} disabled={!input.trim()}>
            {busy ? "Evaluating…" : "Run evaluation"}</Button>
        </div>
      </form>
      {problem && <StatusMessage tone="error">{problem}</StatusMessage>}
    </Card>

    {result && <Card title="Result" description="One row per case, and the totals the server counted."
      actions={<>
        <Button variant="secondary" onClick={() => save("biflok-evaluation.json", result)}>Download JSON</Button>
      </>}>
      <RecordTable rows={summary} />
      <RecordTable rows={result.cases} />
    </Card>}
  </Page>;
}
