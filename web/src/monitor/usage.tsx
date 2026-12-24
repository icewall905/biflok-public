// Monitoring › Performance, usage half: model tokens and cost per agent, the agents themselves,
// endpoint traffic and tool calls over the same window as the latency report.
import { useEffect, useMemo, useState } from "react";
import { api, query } from "../lib/api";
import { date, time } from "../lib/format";
import { Button, Card, DataTable, StatusMessage, type Column, type StatusTone } from "../ui";
import { numberFormat } from "../lib/locale";

type Tokens = {
  calls: number; failures: number; prompt_tokens: number; completion_tokens: number;
  estimated: number; mean_ms: number | null; cost: number;
};
type AgentRow = Tokens & { agent_kind: string; agent: string; last_at: string; runs: number };
type ModelRow = Tokens & { endpoint: string; model: string };
type DayRow = Tokens & { day: string; api_calls: number };
type BeeRow = {
  id: string; name: string; role: string; enabled: boolean; runs: number; failures: number;
  tool_calls: number; mean_ms: number | null; last_run_at: string | null; last_outcome: string | null; tokens: number;
};
type TeamRow = { name: string; runs: number; done: number; failures: number; last_run_at: string | null };
type EndpointRow = {
  method: string; route: string; calls: number; client_errors: number | null; server_errors: number | null;
  mean_ms: number | null; max_ms: number | null;
};
type FailureRow = {
  error: string; endpoint: string; model: string; mode: string; agent_kind: string; agent: string;
  calls: number; mean_ms: number | null; last_at: string;
};
type ToolRow = { tool_id: string; calls: number; uncertain: number; running: number };
type Price = { input: number; output: number };
export type UsageReport = {
  summary: {
    calls: number; failures: number; prompt_tokens: number; completion_tokens: number; estimated: number;
    cost: number; api_calls: number; api_server_errors: number; active_bees: number; bees: number;
    bee_runs: number; team_runs: number;
  };
  days: DayRow[]; agents: AgentRow[]; models: ModelRow[]; bees: BeeRow[]; teams: TeamRow[];
  failures: FailureRow[]; endpoints: EndpointRow[]; tools: ToolRow[]; prices: Record<string, Price>;
};

const number = numberFormat();
const compact = numberFormat({ notation: "compact", maximumFractionDigits: 1 });
const count = (value: number | null | undefined) => number.format(value ?? 0);
const usd = (value: number) => value === 0 ? "$0" : value < 0.01 ? `$${value.toFixed(4)}` : `$${value.toFixed(2)}`;
const ms = (value: number | null | undefined) => value == null ? "—" : time(Number(value));
const when = (value: string | null | undefined) => value ? date.format(new Date(value)) : "Never";
const total = (row: Tokens) => row.prompt_tokens + row.completion_tokens;

const kindLabels: Record<string, string> = {
  turn: "Turn", hive: "Bee", team: "Team", colony: "Colony", standing_task: "Standing task",
  matrix: "Matrix", system: "System",
};
const kindLabel = (kind: string) => kindLabels[kind] ?? kind;
const agentLabel = (row: AgentRow) => row.agent_kind === "turn" ? `Turns: ${row.agent || "unknown"}`
  : row.agent || kindLabel(row.agent_kind);

const tokenColumns = <T extends Tokens>(): Column<T>[] => [
  { key: "calls", header: "Calls", align: "end", text: row => row.calls, render: row => count(row.calls) },
  { key: "failures", header: "Failed", align: "end", text: row => row.failures, render: row => row.failures },
  { key: "prompt_tokens", header: "Tokens in", align: "end", text: row => row.prompt_tokens,
    render: row => count(row.prompt_tokens) },
  { key: "completion_tokens", header: "Tokens out", align: "end", text: row => row.completion_tokens,
    render: row => count(row.completion_tokens) },
  { key: "mean_ms", header: "Mean", align: "end", text: row => row.mean_ms, render: row => ms(row.mean_ms) },
  { key: "cost", header: "Cost", align: "end", text: row => row.cost, render: row => usd(row.cost) },
];

const agentColumns: readonly Column<AgentRow>[] = [
  { key: "agent", header: "Agent", text: agentLabel, render: agentLabel },
  { key: "agent_kind", header: "Kind", text: row => kindLabel(row.agent_kind), render: row => kindLabel(row.agent_kind) },
  { key: "runs", header: "Runs", align: "end", text: row => row.runs || "", render: row => row.runs || "" },
  ...tokenColumns<AgentRow>(),
  { key: "last_at", header: "Last call", text: row => when(row.last_at), render: row => when(row.last_at) },
];

const modelColumns: readonly Column<ModelRow>[] = [
  { key: "model", header: "Model", text: row => row.model || "unknown", render: row => row.model || "unknown" },
  { key: "endpoint", header: "Endpoint", text: row => row.endpoint || "—", render: row => row.endpoint || "—" },
  ...tokenColumns<ModelRow>(),
  { key: "estimated", header: "Estimated", align: "end", text: row => row.estimated, render: row => row.estimated },
];

const beeColumns: readonly Column<BeeRow>[] = [
  { key: "name", header: "Bee", text: row => row.enabled ? row.name : `${row.name} (off)`, render: row => row.enabled ? row.name : `${row.name} (off)` },
  { key: "role", header: "Role", text: row => row.role, render: row => row.role },
  { key: "runs", header: "Runs", align: "end", text: row => row.runs, render: row => row.runs },
  { key: "failures", header: "Failed", align: "end", text: row => row.failures, render: row => row.failures },
  { key: "tool_calls", header: "Tool calls", align: "end", text: row => row.tool_calls, render: row => row.tool_calls },
  { key: "tokens", header: "Tokens", align: "end", text: row => row.tokens, render: row => count(row.tokens) },
  { key: "mean_ms", header: "Mean run", align: "end", text: row => row.mean_ms, render: row => ms(row.mean_ms) },
  { key: "last_outcome", header: "Last outcome", text: row => (row.last_outcome ?? "—").replaceAll("_", " "), render: row => (row.last_outcome ?? "—").replaceAll("_", " ") },
  { key: "last_run_at", header: "Last run", text: row => when(row.last_run_at), render: row => when(row.last_run_at) },
];

const teamColumns: readonly Column<TeamRow>[] = [
  { key: "name", header: "Team", text: row => row.name, render: row => row.name },
  { key: "runs", header: "Runs", align: "end", text: row => row.runs, render: row => row.runs },
  { key: "done", header: "Done", align: "end", text: row => row.done, render: row => row.done },
  { key: "failures", header: "Failed or partial", align: "end", text: row => row.failures, render: row => row.failures },
  { key: "last_run_at", header: "Last run", text: row => when(row.last_run_at), render: row => when(row.last_run_at) },
];

const endpointColumns: readonly Column<EndpointRow>[] = [
  { key: "route", header: "Endpoint", text: row => `${row.method} ${row.route}`, render: row => `${row.method} ${row.route}` },
  { key: "calls", header: "Calls", align: "end", text: row => row.calls, render: row => count(row.calls) },
  { key: "client_errors", header: "4xx", align: "end", text: row => row.client_errors ?? 0, render: row => row.client_errors ?? 0 },
  { key: "server_errors", header: "5xx", align: "end", text: row => row.server_errors ?? 0, render: row => row.server_errors ?? 0 },
  { key: "mean_ms", header: "Mean", align: "end", text: row => row.mean_ms, render: row => ms(row.mean_ms) },
  { key: "max_ms", header: "Slowest", align: "end", text: row => row.max_ms, render: row => ms(row.max_ms) },
];

const reasons: Record<string, string> = {
  connect_error: "Could not connect to the model server",
  slot_wait: "Waited too long for a free model slot",
  transport_error: "The connection failed or timed out while the model worked",
  timeout: "Timed out waiting for the answer",
  empty_response: "The model answered with nothing",
  invalid_response: "The model's answer could not be read",
  incomplete_stream: "The stream stopped before the answer finished",
  cancelled: "Cancelled (the turn moved on, for example to the fallback)",
  output_budget_exceeded: "Ran out of its output-token budget",
};
const reason = (error: string) => reasons[error] ?? (/^upstream_\d+$/.test(error)
  ? `The model server answered HTTP ${error.slice(9)}` : error.replaceAll("_", " "));
const modeLabels: Record<string, string> = {
  complete: "Answer", tools: "Answer with tools", stream: "Streamed answer", stream_tools: "Streamed with tools",
};

const failureColumns: readonly Column<FailureRow>[] = [
  { key: "error", header: "Why", text: row => reason(row.error), render: row => <span title={row.error}>{reason(row.error)}</span> },
  { key: "endpoint", header: "Endpoint", text: row => `${row.endpoint || "—"} · ${row.model || "unknown"}`,
    render: row => `${row.endpoint || "—"} · ${row.model || "unknown"}` },
  { key: "mode", header: "Call", text: row => modeLabels[row.mode] ?? row.mode, render: row => modeLabels[row.mode] ?? row.mode },
  { key: "agent", header: "Caller", text: row => row.agent_kind === "turn" ? `Turn (${row.agent})` : row.agent || kindLabel(row.agent_kind),
    render: row => row.agent_kind === "turn" ? `Turn (${row.agent})` : row.agent || kindLabel(row.agent_kind) },
  { key: "calls", header: "Calls", align: "end", text: row => row.calls, render: row => count(row.calls) },
  { key: "mean_ms", header: "After", align: "end", text: row => row.mean_ms, render: row => ms(row.mean_ms) },
  { key: "last_at", header: "Last seen", text: row => when(row.last_at), render: row => when(row.last_at) },
];

const toolColumns: readonly Column<ToolRow>[] = [
  { key: "tool_id", header: "Tool", text: row => row.tool_id, render: row => row.tool_id },
  { key: "calls", header: "Calls", align: "end", text: row => row.calls, render: row => row.calls },
  { key: "uncertain", header: "Uncertain", align: "end", text: row => row.uncertain, render: row => row.uncertain },
  { key: "running", header: "Still running", align: "end", text: row => row.running, render: row => row.running },
];

/** Tokens per UTC day: one series, so one hue and no legend; hover a bar for its numbers. */
function TokenChart({ days }: { days: DayRow[] }) {
  const [hover, setHover] = useState<number | null>(null);
  if (!days.some(day => total(day) > 0)) return <p className="helper">No model call was recorded in this window.</p>;
  const width = 640, height = 140, gap = 2;
  const peak = Math.max(1, ...days.map(total));
  const slot = width / days.length;
  const bar = Math.max(2, Math.min(36, slot - gap));
  const shown = hover === null ? null : days[hover];
  return <figure className="usage-chart">
    <svg viewBox={`0 0 ${width} ${height + 18}`} role="img"
      aria-label={`Tokens per day, peak ${count(peak)}`} onMouseLeave={() => setHover(null)}>
      <line x1={0} x2={width} y1={height} y2={height} className="usage-axis" />
      {days.map((day, index) => {
        const value = total(day);
        const tall = value ? Math.max(2, (value / peak) * (height - 8)) : 0;
        const x = index * slot + (slot - bar) / 2;
        return <g key={day.day} onMouseEnter={() => setHover(index)}>
          <rect x={index * slot} y={0} width={slot} height={height} fill="transparent" />
          {tall > 0 && <path className={hover === index ? "usage-bar active" : "usage-bar"}
            d={`M${x},${height} V${height - tall + 4} q0,-4 4,-4 h${bar - 8} q4,0 4,4 V${height} Z`} />}
          {(days.length <= 10 || index % Math.ceil(days.length / 8) === 0) &&
            <text x={index * slot + slot / 2} y={height + 14} textAnchor="middle" className="usage-tick">
              {day.day.slice(5)}</text>}
        </g>;
      })}
      <text x={4} y={12} className="usage-tick">{compact.format(peak)} tokens</text>
    </svg>
    <figcaption className="helper" aria-live="polite">
      {shown ? `${shown.day}: ${count(shown.prompt_tokens)} in, ${count(shown.completion_tokens)} out, `
        + `${count(shown.calls)} model calls, ${count(shown.api_calls)} endpoint calls, ${usd(shown.cost)}`
        : "Tokens per UTC day. Hover a bar for its numbers."}
    </figcaption>
  </figure>;
}

function PriceEditor({ report, onSaved }: { report: UsageReport; onSaved: (prices: Record<string, Price>) => void }) {
  const models = useMemo(() => [...new Set([...report.models.map(row => row.model).filter(Boolean),
    ...Object.keys(report.prices)])].sort(), [report]);
  const [draft, setDraft] = useState<Record<string, { input: string; output: string }>>({});
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<{ tone: StatusTone; text: string }>();
  useEffect(() => {
    setDraft(Object.fromEntries(models.map(model => [model, {
      input: String(report.prices[model]?.input ?? 0), output: String(report.prices[model]?.output ?? 0),
    }])));
  }, [models, report.prices]);

  if (!models.length) return <p className="helper">Prices can be set once a model has been called.</p>;
  const save = async () => {
    setBusy(true);
    setMessage(undefined);
    try {
      const payload = Object.fromEntries(Object.entries(draft).map(([model, price]) =>
        [model, { input: Number(price.input) || 0, output: Number(price.output) || 0 }]));
      const saved = await api<{ prices: Record<string, Price> }>("/workbench/usage/prices", { models: payload }, "PUT");
      onSaved(saved.prices);
      setMessage({ tone: "ok", text: "Prices saved. Costs now use them." });
    } catch (error) {
      setMessage({ tone: "error", text: (error as Error).message });
    } finally {
      setBusy(false);
    }
  };
  return <>
    <table className="usage-prices">
      <thead><tr><th>Model</th><th>Input, USD per million</th><th>Output, USD per million</th></tr></thead>
      <tbody>{models.map(model => <tr key={model}>
        <td>{model}</td>
        {(["input", "output"] as const).map(side => <td key={side}>
          <input type="number" min={0} max={1000} step="0.01" aria-label={`${model} ${side} price`}
            value={draft[model]?.[side] ?? "0"}
            onChange={event => setDraft(current => ({ ...current,
              [model]: { ...(current[model] ?? { input: "0", output: "0" }), [side]: event.target.value } }))} />
        </td>)}
      </tr>)}</tbody>
    </table>
    <div className="button-line">
      <Button busy={busy} onClick={() => void save()}>Save prices</Button>
    </div>
    {message && <StatusMessage tone={message.tone}>{message.text}</StatusMessage>}
  </>;
}

export function UsageCards({ days, nonce, onProblem }: {
  days: number; nonce: number; onProblem: (error: unknown) => void;
}) {
  const [report, setReport] = useState<UsageReport>();
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);
  const [saved, setSaved] = useState(0);

  useEffect(() => {
    let active = true;
    setBusy(true);
    setFailed(false);
    void api<UsageReport>(`/workbench/usage${query({ days })}`)
      .then(next => { if (active) setReport(next); })
      .catch(error => { if (active) { setFailed(true); onProblem(error); } })
      .finally(() => { if (active) setBusy(false); });
    return () => { active = false; };
  }, [days, nonce, saved, onProblem]);

  const summary = report?.summary;
  const loading = busy && !report;
  const empty = (what: string) => failed ? `The ${what} could not be loaded.` : `No ${what} in this window.`;
  const tiles: [string, string][] = summary ? [
    ["Model calls", count(summary.calls)],
    ["Failed model calls", count(summary.failures)],
    ["Tokens in", compact.format(summary.prompt_tokens)],
    ["Tokens out", compact.format(summary.completion_tokens)],
    ["Estimated cost", usd(summary.cost)],
    ["Active bees", `${summary.active_bees} of ${summary.bees}`],
    ["Bee runs", count(summary.bee_runs)],
    ["Team runs", count(summary.team_runs)],
    ["Endpoint calls", count(summary.api_calls)],
    ["Endpoint 5xx", count(summary.api_server_errors)],
  ] : [];

  return <>
    <Card title="Model usage" description={`Model calls, tokens and cost across turns and agents. Streamed replies
      report no counts, so their tokens are estimated (${summary ? count(summary.estimated) : "—"} calls).`}>
      {summary ? <dl className="stats">
        {tiles.map(([label, value]) => <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}
      </dl> : !failed && <p className="helper" role="status">Reading model usage…</p>}
      {report && <TokenChart days={report.days} />}
    </Card>

    {(report?.failures.length ?? 0) > 0 && <Card title="Failed model calls" description="Why model calls failed,
      grouped by reason, endpoint and caller. A failed call is often retried on the fallback, so the turn can
      still answer.">
      <DataTable columns={failureColumns} rows={report?.failures ?? []}
        rowKey={row => [row.error, row.endpoint, row.model, row.mode, row.agent_kind, row.agent].join("|")}
        loading={loading} empty={empty("failed model calls")} />
    </Card>}

    <Card title="Tokens by agent" description="Who used the models: turns by source, each bee, team and mission.">
      <DataTable columns={agentColumns} rows={report?.agents ?? []} rowKey={row => `${row.agent_kind}:${row.agent}`}
        loading={loading} empty={empty("model calls")} />
    </Card>

    <Card title="Bees" description="Every bee, its automation runs and the tokens those runs used.">
      <DataTable columns={beeColumns} rows={report?.bees ?? []} rowKey={row => row.id}
        loading={loading} empty={failed ? "The bees could not be loaded." : "No bee exists yet."} />
    </Card>

    {(report?.teams.length ?? 0) > 0 && <Card title="Teams" description="Team runs and how they ended.">
      <DataTable columns={teamColumns} rows={report?.teams ?? []} rowKey={row => row.name}
        loading={loading} empty={empty("team runs")} />
    </Card>}

    <Card title="Models" description="Calls, tokens and cost per model and endpoint.">
      <DataTable columns={modelColumns} rows={report?.models ?? []} rowKey={row => `${row.endpoint}:${row.model}`}
        loading={loading} empty={empty("model calls")} />
    </Card>

    <Card title="Endpoints" description="The busiest HTTP endpoints, with their errors and latency.">
      <DataTable columns={endpointColumns} rows={report?.endpoints ?? []} rowKey={row => `${row.method} ${row.route}`}
        loading={loading} empty={empty("endpoint calls")} />
    </Card>

    <Card title="Tool calls" description="Tools with side effects, from the action ledger.">
      <DataTable columns={toolColumns} rows={report?.tools ?? []} rowKey={row => row.tool_id}
        loading={loading} empty={empty("tool calls")} />
    </Card>

    {report && <Card title="Model prices" description="What each model costs, to turn tokens into an estimated
      cost. Local models cost nothing; leave them at 0.">
      <PriceEditor report={report} onSaved={() => setSaved(value => value + 1)} />
    </Card>}
  </>;
}
