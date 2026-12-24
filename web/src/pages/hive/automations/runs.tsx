// Automation Runs tab (UP-63): every run, newest first, and a run replay: the timeline of its
// steps (model call, tool, condition, delivery) with durations and the stored, redacted details.
import { useEffect, useState } from "react";

import type { PageProps } from "../../../lib/api";
import { duration, runDetail, runs as listRuns, stepLabel, type AutomationRun, type RunDetail } from "../../../lib/automations";
import { relativeTime, runOutcome } from "../../../lib/hive-view";
import { Link, pathFor } from "../../../lib/router";
import { Badge, Button, Card, StatusMessage } from "../../../ui";
import { AutomationFrame, BeeChip, useAutomation, useBees } from "./shared";
import { dateTime } from "../../../lib/locale";

export function AutomationRunsPage({ request, errors, id, run }: PageProps & { id: string; run?: string }) {
  const bees = useBees(request, errors);
  const { automation, missing } = useAutomation(request, errors, id);
  const [items, setItems] = useState<AutomationRun[] | null>(null);
  const [more, setMore] = useState(false);
  const [loading, setLoading] = useState(false);
  const now = Date.now();

  async function load(before?: number) {
    setLoading(true);
    try {
      const page = await listRuns(request, id, before);
      setItems(current => before ? [...(current ?? []), ...page.runs] : page.runs);
      setMore(page.more);
    } catch (error) {
      errors(error);
    } finally {
      setLoading(false);
    }
  }
  useEffect(() => { void load(); }, [request, id]);

  const runHref = (runId: number) => pathFor("hive.automation.run", { id, run: String(runId) });
  return <AutomationFrame automation={automation} missing={missing} tab="runs">
    <div className={run ? "runs-layout with-replay" : "runs-layout"}>
      <Card title="Runs" className="runs-card">
        {items === null ? <p className="quiet" role="status">Loading…</p>
          : items.length === 0 ? <p className="quiet">No runs yet. Use Run now on the Overview.</p>
            : <ol className="run-list" role="list">{items.map(item => {
              const outcome = runOutcome(item.outcome);
              return <li key={item.id}>
                <Link to={runHref(item.id)} className="run-row" aria-current={String(item.id) === run ? "page" : undefined}>
                  <Badge tone={outcome.tone || "muted"}>{outcome.label}</Badge>
                  <span className="run-summary">{item.summary || item.error || "No summary"}</span>
                  <span className="quiet run-meta">
                    <time dateTime={item.started_at}>{relativeTime(item.started_at, now)}</time>
                    {item.duration_ms ? ` · ${duration(item.duration_ms)}` : ""}
                    {item.trigger_kind !== "schedule" ? ` · ${item.trigger_kind}` : ""}
                  </span>
                </Link>
              </li>;
            })}</ol>}
        {more && <Button busy={loading} onClick={() => void load(items?.at(-1)?.id)}>Older runs</Button>}
      </Card>
      {run && <RunReplay request={request} errors={errors} runId={Number(run)} bees={bees} backTo={pathFor("hive.automation.runs", { id })} />}
    </div>
  </AutomationFrame>;
}

function RunReplay({ request, errors, runId, bees, backTo }: PageProps & {
  runId: number; bees: Parameters<typeof BeeChip>[0]["bees"]; backTo: string;
}) {
  const [detail, setDetail] = useState<RunDetail | null>(null);
  const [missing, setMissing] = useState(false);
  useEffect(() => {
    setDetail(null);
    setMissing(false);
    void runDetail(request, runId).then(setDetail).catch(error => {
      if ((error as { status?: number }).status === 404) setMissing(true); else errors(error);
    });
  }, [request, runId]);

  if (missing) return <Card title="Run not found"><Link to={backTo}>Back to runs</Link></Card>;
  if (!detail) return <Card title="Run replay"><p className="quiet" role="status">Loading…</p></Card>;
  const outcome = runOutcome(detail.outcome);
  const total = Math.max(1, detail.duration_ms ?? detail.steps.reduce((sum, step) => sum + (step.ms ?? 0), 0));
  return <Card title={`Run ${detail.id}`} className="run-replay"
    description={<>{dateTime(detail.started_at)} · <BeeChip bees={bees} id={detail.bee_id} /></>}
    actions={<Link to={backTo} aria-label="Close run replay">Close</Link>}>
    <div className="replay-head">
      <Badge tone={outcome.tone || "muted"}>{outcome.label}</Badge>
      <span>{duration(detail.duration_ms)}</span>
      {detail.tool_calls !== undefined && <span>{detail.tool_calls} tool call{detail.tool_calls === 1 ? "" : "s"}</span>}
      {(detail.tokens_in || detail.tokens_out) ? <span>{detail.tokens_in ?? 0} in / {detail.tokens_out ?? 0} out tokens</span> : null}
      <span>{detail.changed ? "Something changed" : "Nothing new"}{detail.delivered ? ", delivered" : ""}</span>
    </div>
    {detail.summary && <p className="replay-summary">{detail.summary}</p>}
    {detail.error && <StatusMessage tone="error">{detail.error}</StatusMessage>}
    {detail.steps.length === 0 ? <p className="quiet">This run recorded no steps.</p>
      : <ol className="replay-timeline">{detail.steps.map(step => <li key={step.id} className={`replay-step kind-${step.kind} ${step.ok === false ? "failed" : ""}`}>
        <div className="replay-step-head">
          <span className="replay-dot" aria-hidden="true" />
          <strong>{stepLabel(step)}</strong>
          {step.ok === false && <Badge tone="bad">Failed</Badge>}
          <span className="quiet">{duration(step.ms)}</span>
        </div>
        <div className="replay-bar" aria-hidden="true"><span style={{ width: `${Math.min(100, Math.max(1, ((step.ms ?? 0) / total) * 100))}%` }} /></div>
        {step.detail != null && <details>
          <summary>Details</summary>
          <pre>{typeof step.detail === "string" ? step.detail : JSON.stringify(step.detail, null, 2)}</pre>
        </details>}
      </li>)}</ol>}
  </Card>;
}
