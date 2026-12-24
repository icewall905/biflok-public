// Monitoring › Performance: outcomes and latency over a window, per stage, per day and per source.
import { useCallback, useEffect, useState } from "react";
import { APIError, api, query } from "../lib/api";
import { percent, stageLabel, time } from "../lib/format";
import { Link, pathFor } from "../lib/router";
import type { Dashboard, NoiseCounters } from "../lib/types";
import { Button, Card, DataTable, Page, StatusMessage, type Column } from "../ui";
import { reasonLabel } from "./noise-gate";
import { openTurnsWith } from "./turns";
import { UsageCards } from "./usage";

export const performanceWindows = [1, 7, 30, 90];

type Metrics = { turns: number; failures: number; mean_ms: number | null; max_ms: number | null; p99_ms: number | null };
type DayRow = Metrics & { day: string };
type SourceRow = Metrics & { source: string };
type FailureRow = { outcome: string; turns: number };
type Report = {
  summary: Metrics & {
    first_token_samples: number;
    first_token_p95_ms: number | null;
    fallback_turns: number;
  };
  sources: SourceRow[];
  days: DayRow[];
  failures: FailureRow[];
};

const metric = (key: string, value: number | null | undefined) =>
  value === null || value === undefined ? "No data" : key.endsWith("_ms") ? time(value) : String(value);

const measured = (key: string): Column<Metrics> => ({
  key, header: key === "max_ms" ? "Slowest" : key.replace("_ms", ""), align: "end",
  text: row => metric(key, row[key as keyof Metrics] as number | null),
  render: row => metric(key, row[key as keyof Metrics] as number | null),
});
const count = (key: string, header: string): Column<Metrics> => ({
  key, header, align: "end", text: row => row[key as "turns"], render: row => row[key as "turns"],
});

const trendColumns: readonly Column<Metrics>[] = [
  count("turns", "Turns"),
  { key: "failures", header: "Failed", align: "end", text: row => row.failures, render: row => row.failures },
  measured("mean_ms"),
  measured("p99_ms"),
  measured("max_ms"),
];

const dayColumns: readonly Column<DayRow>[] = [
  { key: "day", header: "Day (UTC)", text: row => row.day },
  ...trendColumns,
];

const sourceColumns: readonly Column<SourceRow>[] = [
  { key: "source", header: "Source", text: row => row.source },
  ...trendColumns,
];

const failureColumns: readonly Column<FailureRow>[] = [
  { key: "outcome", header: "Outcome", text: row => row.outcome.replaceAll("_", " ") },
  { key: "turns", header: "Turns", align: "end", text: row => row.turns },
];

const stageColumns: readonly Column<Dashboard["stages"][number]>[] = [
  { key: "stage", header: "Stage", text: row => stageLabel(row.stage), render: row => stageLabel(row.stage) },
  { key: "samples", header: "Samples", align: "end", text: row => row.samples },
  { key: "p50_ms", header: "p50", align: "end", text: row => time(row.p50_ms), render: row => time(row.p50_ms) },
  { key: "p95_ms", header: "p95", align: "end", text: row => time(row.p95_ms), render: row => time(row.p95_ms) },
  { key: "failures", header: "Failed", align: "end", text: row => row.failures },
  { key: "error_rate", header: "Error rate", align: "end", text: row => percent(row.error_rate),
    render: row => percent(row.error_rate) },
];

type NoiseTile = { label: string; value: string; missed?: boolean; filters?: Parameters<typeof openTurnsWith>[0] };

/** The noise gate's tiles: each target it misses turns amber, and each opens the matching turns. */
export function noiseTiles(noise: NoiseCounters, days: number): NoiseTile[] {
  const perDay = (count: number) => (count / days).toFixed(count / days < 10 ? 1 : 0);
  return [
    { label: "Silent turns", value: String(noise.silent_turns), filters: { silent: "true" } },
    ...Object.entries(noise.silent_by_reason).map(([reason, count]) => ({
      label: `Silent: ${reasonLabel(reason === "unknown" ? null : reason)}`, value: String(count),
      filters: reason === "unknown" ? { silent: "true" } : { silent: "true", routeReason: reason } })),
    { label: "Rescued from the routing model's ignore", value: String(noise.rescued_turns) },
    { label: "Guessed turns that used tools (target 0)", value: `${noise.fallback_tool_turns} of ${noise.fallback_turns}`,
      missed: noise.fallback_tool_turns > 0, filters: { silent: "false", routeReason: "fallback" } },
    { label: "Hand-offs for unknown speakers (target 0)", value: String(noise.unidentified_handoffs),
      missed: noise.unidentified_handoffs > 0 },
    ...noise.false_wakes.map(row => ({ label: `False wakes a day: ${row.satellite.replace(/^assist_satellite\./, "")}`,
      value: perDay(row.turns), filters: { silent: "true" } })),
    ...noise.first_audio.map(row => ({ label: `First audio, ${row.lane}: p50 / p95`,
      value: `${time(row.p50_ms)} / ${time(row.p95_ms)}` })),
  ];
}

export function PerformancePage({ errors }: { errors: (error: unknown) => void }) {
  const [days, setDays] = useState(7);
  const [nonce, setNonce] = useState(0);
  const [dashboard, setDashboard] = useState<Dashboard>();
  const [report, setReport] = useState<Report>();
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState("");

  const reportProblem = useCallback((error: unknown) => {
    if (error instanceof APIError && error.status === 401) errors(error);
    else setProblem((error as Error).message);
  }, [errors]);

  useEffect(() => {
    let active = true;
    const range = query({ days });
    setBusy(true);
    setProblem("");
    void Promise.all([api<Dashboard>(`/dashboards${range}`), api<Report>(`/workbench/analytics${range}`)])
      .then(([next, trends]) => {
        if (!active) return;
        setDashboard(next);
        setReport(trends);
      })
      .catch(error => { if (active) reportProblem(error); })
      .finally(() => { if (active) setBusy(false); });
    return () => { active = false; };
  }, [days, nonce, reportProblem]);

  const turns = dashboard?.turns;
  const totals = report?.summary;
  const tiles: [string, string][] = [
    ["Turns", turns ? String(turns.turns) : "—"],
    ["Failed", turns ? String(turns.failed) : "—"],
    ["Error rate", turns ? percent(turns.error_rate) : "—"],
    ["p50 latency", metric("p50_ms", turns?.p50_ms)],
    ["p95 latency", metric("p95_ms", turns?.p95_ms)],
    ["p99 latency", metric("p99_ms", totals?.p99_ms)],
    ["Slowest turn", metric("max_ms", totals?.max_ms)],
    ["Mean latency", metric("mean_ms", totals?.mean_ms)],
    ["Turns on the fallback model", totals ? String(totals.fallback_turns) : "—"],
    ["p95 first progress cue", metric("first_token_p95_ms", totals?.first_token_p95_ms)],
  ];

  const window = `the last ${days} ${days === 1 ? "day" : "days"}`;
  return <Page title="Performance" actions={<>
    <div className="button-line" role="group" aria-label="Time window">
      {performanceWindows.map(range => <Button key={range} variant={range === days ? "primary" : "secondary"}
        aria-pressed={range === days} disabled={busy}
        onClick={() => setDays(range)}>Last {range} {range === 1 ? "day" : "days"}</Button>)}
    </div>
    <Button variant="secondary" busy={busy} onClick={() => setNonce(value => value + 1)}>Refresh</Button>
  </>}>
    {problem && <StatusMessage tone="error">{problem}</StatusMessage>}

    <Card title="Turns" description={`How many turns ran, how many failed and how long they took over ${window}.`}>
      {turns ? <dl className="stats">
        {tiles.map(([label, value]) => <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}
      </dl> : !problem && <p className="helper" role="status">Reading turn telemetry…</p>}
    </Card>

    <Card title="Noise gate" description={`What the gate did with the voice turns of ${window}. A tile turns amber
      when it misses its target; select one to see its turns.`}>
      {dashboard?.noise ? <dl className="stats">
        {noiseTiles(dashboard.noise, days).map(tile => <div key={tile.label} className={tile.missed ? "missed" : undefined}>
          <dt>{tile.label}</dt>
          <dd>{tile.filters ? <Link to={pathFor("monitor.turns")} onClick={() => openTurnsWith(tile.filters!)}>
            {tile.value}</Link> : tile.value}</dd>
        </div>)}
      </dl> : !problem && <p className="helper" role="status">Reading the noise gate…</p>}
    </Card>

    <Card title="Latency by stage" description="Where the milliseconds went inside each turn.">
      <DataTable columns={stageColumns} rows={dashboard?.stages ?? []} rowKey={row => row.stage}
        loading={busy && !dashboard}
        empty={problem ? "The stage timings could not be loaded." : "No stage was recorded in this window."} />
    </Card>

    <Card title="Day by day" description="Turns per UTC day, with their latency and failures.">
      <DataTable columns={dayColumns} rows={report?.days ?? []} rowKey={row => row.day}
        loading={busy && !report}
        empty={problem ? "The daily totals could not be loaded." : "No turn was recorded in this window."} />
    </Card>

    <Card title="By source" description="Where the turns came from: the console, a streamed reply or the API.">
      <DataTable columns={sourceColumns} rows={report?.sources ?? []} rowKey={row => row.source}
        loading={busy && !report}
        empty={problem ? "The totals per source could not be loaded." : "No turn was recorded in this window."} />
    </Card>

    <Card title="Failures" description="The outcomes of the turns that did not complete.">
      <DataTable columns={failureColumns} rows={report?.failures ?? []} rowKey={row => row.outcome}
        loading={busy && !report}
        empty={problem ? "The failure outcomes could not be loaded." : "No turn failed in this window."} />
    </Card>

    <UsageCards days={days} nonce={nonce} onProblem={reportProblem} />
  </Page>;
}
