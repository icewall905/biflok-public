import { failed, stageKind, stageLabel, time } from "../lib/format";
import { Link, pathFor } from "../lib/router";
import type { Trace } from "../lib/types";
import { Badge, Card } from "../ui";
import { reasonLabel } from "../monitor/noise-gate";
import { Mark } from "../shell/brand";

/** The gate's verdict on a turn, from the diagnostics a retained turn keeps. */
function gateStep(trace: Trace): { reason: string; silent: boolean } | null {
  const diagnostics = trace.messages?.diagnostics ?? [];
  const verdict = diagnostics.find(item => item.stage === "route.conversation")
    ?? diagnostics.find(item => item.stage === "route.gate");
  const reason = trace.route_reason ?? (verdict?.reason as string | undefined)
    ?? (diagnostics.some(item => item.stage === "route.mute") ? "muted" : undefined);
  return reason ? { reason, silent: Boolean(trace.messages?.silent ?? trace.silent) } : null;
}

export function Waterfall({ trace, simulated }: { trace?: Trace; simulated?: string }) {
  const gate = trace ? gateStep(trace) : null;
  const total = Math.max(trace?.duration_ms ?? 0, 0.001);
  const spans = trace ? [...trace.spans].sort((a, b) => a.stage === "turn" ? -1 : b.stage === "turn" ? 1 : a.offset_ms - b.offset_ms) : [];
  return <Card className="waterfall" title="Waterfall"
    description={trace
      ? <><Link to={pathFor("monitor.turn", { turn: String(trace.id) })}>Turn #{trace.id}</Link> · Revision {trace.revision}</>
      : "The stages of the last test turn, in the order they ran."}
    actions={trace ? <>
      {simulated && <Badge tone="accent">Simulated: {simulated}</Badge>}
      <span className="elapsed">{time(trace.duration_ms)}</span>
    </> : undefined}>
    {trace ? <>
      {gate && <p className="helper"><strong>Noise gate:</strong> {gate.silent ? "kept quiet" : "let it through"} —{" "}
        {reasonLabel(gate.reason)} <code>{gate.reason}</code></p>}
      {trace.messages ? <dl className="trace-messages">
        <div><dt>Input</dt><dd>{trace.messages.input}</dd></div>
        <div><dt>Output</dt><dd>{trace.messages.output || (trace.messages.silent ? "Silent turn" : "No reply")}</dd></div>
        {trace.messages.progress.length > 0 && <div><dt>Progress messages</dt><dd>
          <details><summary>{trace.messages.progress.length} updates</summary>
            <ol>{trace.messages.progress.map((message, index) => <li key={index}>{message}</li>)}</ol>
          </details>
        </dd></div>}
      </dl> : <p className="trace-message-status">Messages are unavailable for this turn.</p>}
      <div className="waterfall-legend" aria-hidden="true">
        <span><i className="model" />Model</span><span><i className="route" />Routing</span>
        <span><i className="tool" />Tools</span><span><i />Other stages</span><span><i className="fault" />Failed</span>
      </div>
      <div className="axis" aria-hidden="true">
        <div><span>0</span><span>{time(total / 2)}</span><span>{time(total)}</span></div>
      </div>
      <div className="spans">
        {spans.map((span, index) => <details className="trace-span" key={`${span.stage}-${index}`}>
          <summary className="span">
          <div className="span-label">{stageLabel(span.stage)}
            {span.outcome !== "ok" && <span className={failed(span.outcome) ? "span-error" : "span-note"}> {span.outcome.replaceAll("_", " ")}</span>}
          </div>
          <div className="lane">
            <div className={`bar ${stageKind(span.stage)} ${failed(span.outcome) ? "fault" : ""}`}
              style={{ left: `${Math.min(99, 100 * span.offset_ms / total)}%`, width: `${Math.min(100, 100 * span.duration_ms / total)}%` }} />
          </div>
          <div className="span-time">{time(span.duration_ms)}</div>
          </summary>
          <p>Stage <code>{span.stage}</code> · Start +{span.offset_ms} ms · Duration {span.duration_ms} ms · {span.outcome}</p>
        </details>)}
      </div>
    </> : <div className="empty-trace"><Mark /><p>Run a test to see where its time went.</p></div>}
  </Card>;
}
