// Automation Overview tab (UP-63): the plain-language summary, Run now / Pause / Resume / Remove,
// and the last five runs.
import { useState } from "react";

import type { PageProps } from "../../../lib/api";
import {
  pause, plainSummary, problemOf, recentRuns, remove, resume, runNow, triggerWords,
} from "../../../lib/automations";
import { clockTime, relativeTime, runOutcome } from "../../../lib/hive-view";
import { Link, navigate, pathFor } from "../../../lib/router";
import { Badge, Button, Card, ConfirmButton, StatusMessage } from "../../../ui";
import { AutomationFrame, BeeChip, beeName, useAutomation, useBees } from "./shared";

export function AutomationOverviewPage({ request, errors, id }: PageProps & { id: string }) {
  const bees = useBees(request, errors);
  const { automation, missing, reload } = useAutomation(request, errors, id);
  const [busy, setBusy] = useState("");
  const [notice, setNotice] = useState<{ tone: "ok" | "error" | "warn"; text: string } | null>(null);
  const now = Date.now();

  async function act(name: string, work: () => Promise<unknown>, done: string) {
    setBusy(name);
    setNotice(null);
    try {
      await work();
      setNotice({ tone: "ok", text: done });
      await reload();
    } catch (error) {
      setNotice({ tone: "error", text: problemOf(error) });
    } finally {
      setBusy("");
    }
  }

  const paused = automation?.status === "paused";
  const actions = automation && <>
    <Button variant="primary" busy={busy === "run"} disabled={paused || !!busy}
      title={paused ? "Resume it first" : undefined}
      onClick={() => void act("run", () => runNow(request, automation.id), "Started. The run shows up below when it finishes.")}>Run now</Button>
    {paused
      ? <Button busy={busy === "resume"} disabled={!!busy} onClick={() => void act("resume", () => resume(request, automation.id), "Resumed.")}>Resume</Button>
      : <Button busy={busy === "pause"} disabled={!!busy} onClick={() => void act("pause", () => pause(request, automation.id), "Paused. It won't run until you resume it.")}>Pause</Button>}
    <ConfirmButton busy={busy === "remove"} confirmLabel="Remove it" onConfirm={() => void act("remove", async () => {
      await remove(request, automation.id);
      navigate("/hive/automations");
    }, "Removed.")}>Remove</ConfirmButton>
  </>;

  const runs = recentRuns(automation).slice(0, 5);
  return <AutomationFrame automation={automation} missing={missing} tab="overview" actions={actions}>
    {automation && <div className="automation-overview">
      <div aria-live="polite">{notice && <StatusMessage tone={notice.tone}>{notice.text}</StatusMessage>}</div>
      <Card title="What it does">
        <p className="automation-summary">{plainSummary(automation, beeName(bees, automation.bee_id))}</p>
        <blockquote className="automation-instruction">{automation.instruction}</blockquote>
        <dl className="facts">
          <div><dt>Bee</dt><dd><BeeChip bees={bees} id={automation.bee_id} /></dd></div>
          <div><dt>When</dt><dd>{triggerWords(automation.trigger)}</dd></div>
          {automation.next_run_at && automation.status === "active" &&
            <div><dt>Next run</dt><dd>{clockTime(automation.next_run_at, now)}</dd></div>}
          <div><dt>Tools</dt><dd>{automation.tools.length ? automation.tools.join(", ") : "None"}</dd></div>
          <div><dt>Revision</dt><dd>{automation.rev} · <Link to={pathFor("hive.automation.history", { id: String(automation.id) })}>History</Link></dd></div>
        </dl>
        {(automation.consecutive_failures ?? 0) > 0 && <StatusMessage tone="warn">
          It failed {automation.consecutive_failures} time{automation.consecutive_failures === 1 ? "" : "s"} in a row. Open the last run to see why.
        </StatusMessage>}
      </Card>
      <Card title="Last runs" actions={<Link to={pathFor("hive.automation.runs", { id: String(automation.id) })}>All runs</Link>}>
        {runs.length === 0 ? <p className="quiet">It hasn't run yet.</p>
          : <ol className="run-list" role="list">{runs.map(run => {
            const outcome = runOutcome(run.outcome);
            return <li key={run.id}>
              <Link to={pathFor("hive.automation.run", { id: String(automation.id), run: String(run.id) })} className="run-row">
                <Badge tone={outcome.tone || "muted"}>{outcome.label}</Badge>
                <span className="run-summary">{run.summary || run.error || "No summary"}</span>
                <time dateTime={run.started_at} className="quiet">{relativeTime(run.started_at, now)}</time>
              </Link>
            </li>;
          })}</ol>}
      </Card>
    </div>}
  </AutomationFrame>;
}
