// SOL-20's redacted colony trace, as an accessible nested mission → assignment → attempt
// list (SW-D12).
//
// The console route reads `GET /admin/api/colony/missions/{id}/trace` with the session's own
// owner key, so this view renders the payload its page already polled: it builds no request,
// holds no token and never touches an agent bearer token. C11 owns the endpoint and the
// projection; until it merges, the page lanes hand this component synthetic `MissionTrace`
// objects shaped exactly like SOL-20's table, and the only change afterwards is the real
// response.
//
// What the view keeps from SOL-20:
// * Nesting comes from `parent_id` alone — no synthesised level, no retired plan stitched in.
// * A finished span shows its persisted `duration_ms`, whole milliseconds as the server
//   clamped them. An unfinished span has no duration at all, so it shows the lifecycle state
//   it is in. Nothing here estimates time or paints a percentage.
// * A reason is rendered only for one of the six codes SOL-20 allows; any other value is
//   treated as absent, so an unexpected code cannot leak into the page.
// * The legacy Turn link is the console's existing link component and appears only when the
//   console response already authorized the numeric trace id (`MissionDetail.trace_id` or
//   `Slot.trace_id`). No trace URL is built here.
// * A poll keeps keyboard focus: every row is keyed by the server's stable span id, the rows
//   contain no controls, and the one link sits above the list.
import type { MissionTrace, TraceSpan } from "../../lib/colony";
import { capitalised } from "../../lib/format";
import { EmptyState } from "../../ui/status";
import { TurnLink } from "../memory/turn-link";

/** A span with the children the server hung beneath it, in the order it sent them. */
export type TraceNode = { span: TraceSpan; children: TraceNode[] };

/**
 * The nesting the server sent: a span appears under its own `parent_id` and nowhere else.
 * The root keeps `parent_id: null`; a shadow mission is that root with no children. A span
 * whose parent is missing from the payload is listed where it arrived rather than re-parented
 * under a neighbour it was never correlated with.
 */
export function traceTree(spans: readonly TraceSpan[]): TraceNode[] {
  const known = new Set(spans.map(span => span.id));
  const children = new Map<string, TraceSpan[]>();
  for (const span of spans) {
    if (span.parent_id === null || !known.has(span.parent_id)) continue;
    const siblings = children.get(span.parent_id);
    if (siblings) siblings.push(span);
    else children.set(span.parent_id, [span]);
  }
  const node = (span: TraceSpan): TraceNode => ({ span, children: (children.get(span.id) ?? []).map(node) });
  return spans.filter(span => span.parent_id === null || !known.has(span.parent_id)).map(node);
}

/** The stage a row starts with, which is also its level: Mission, Assignment, Attempt 2. */
export function stageText(span: Pick<TraceSpan, "stage" | "attempt_no">): string {
  switch (span.stage) {
    case "mission": return "Mission";
    case "assignment": return "Assignment";
    case "attempt": return span.attempt_no === null ? "Attempt" : `Attempt ${span.attempt_no}`;
    // The projection only emits the three stages; anything else is shown as it arrived.
    default: return capitalised(String(span.stage));
  }
}

/** A persisted status as text: `timed_out` reads "Timed out", `running` reads "Running". */
export const statusText = (status: string) => capitalised(status.replaceAll("_", " "));

/** The six reason codes SOL-20 allows, and the text each one reads as. */
const REASON_TEXT = new Map<string, string>([
  ["transient", "Transient failure"],
  ["invalid_result", "Invalid result"],
  ["policy_denied", "Policy denied"],
  ["budget_exhausted", "Budget exhausted"],
  ["lease_expired", "Lease expired"],
  ["cancelled", "Cancelled"],
]);

/** A known reason's text, or null for an absent or unknown code: an unknown one is no reason. */
export function reasonText(reason: string | null | undefined): string | null {
  if (typeof reason !== "string") return null;
  return REASON_TEXT.get(reason.trim()) ?? null;
}

export type SpanTiming = { kind: "duration" | "state"; text: string };

/**
 * The timing cell. A finished span carries its persisted `duration_ms`, which the server
 * already truncated to whole milliseconds and clamped at zero. An unfinished span carries the
 * lifecycle state instead of a duration, and an attempt that was granted but has not begun
 * work says so: SOL-20 keeps the grant time and the adapter call distinct.
 */
export function spanTiming(
  span: Pick<TraceSpan, "stage" | "status" | "work_started_at" | "duration_ms">,
): SpanTiming {
  if (typeof span.duration_ms === "number" && Number.isFinite(span.duration_ms)) {
    return { kind: "duration", text: `${Math.max(0, Math.trunc(span.duration_ms))} ms` };
  }
  const waiting = span.stage === "attempt" && span.work_started_at == null;
  const state = statusText(span.status);
  return { kind: "state", text: waiting ? `${state} · work not started` : state };
}

/** A stage's spans, tallied by persisted status, as one sentence; empty when there are none. */
function tally(spans: readonly TraceSpan[], stage: TraceSpan["stage"]): string {
  const counts = new Map<string, number>();
  for (const span of spans) {
    if (span.stage !== stage) continue;
    const text = statusText(span.status);
    counts.set(text, (counts.get(text) ?? 0) + 1);
  }
  if (counts.size === 0) return stage === "assignment" ? "No assignments." : "";
  const ordered = [...counts].sort((left, right) => right[1] - left[1]
    || (left[0] < right[0] ? -1 : left[0] > right[0] ? 1 : 0));
  return `${capitalised(`${stage}s`)}: ${ordered.map(([text, count]) => `${count} ${text}`).join(", ")}.`;
}

/**
 * One line for the polite live region: the mission's status and how many assignments and
 * attempts sit in each status. It is a tally of persisted values, so a status change alters
 * the text and a quiet poll does not.
 */
export function traceSummary(trace: MissionTrace): string {
  const root = trace.spans.find(span => span.stage === "mission");
  const pieces: string[] = [];
  if (root) pieces.push(`Mission ${statusText(root.status)}.`);
  const assignments = tally(trace.spans, "assignment");
  if (assignments) pieces.push(assignments);
  const attempts = tally(trace.spans, "attempt");
  if (attempts) pieces.push(attempts);
  return pieces.join(" ") || "Trace updated.";
}

function TraceSpanRow({ node }: { node: TraceNode }) {
  const { span, children } = node;
  const timing = spanTiming(span);
  const reason = reasonText(span.reason);
  // The frontier: an unfinished span whose children have all finished. That is the step the
  // mission has currently reached, and the only one `aria-current` marks.
  const current = span.finished_at == null && !children.some(child => child.span.finished_at == null);
  return <li className="mission-trace-span" data-span={span.id} data-stage={span.stage}
    aria-current={current ? "step" : undefined}>
    <p className="mission-trace-row">
      <span className="mission-trace-stage">{stageText(span)}</span>
      {span.role && <span className="mission-trace-role">{capitalised(span.role)}</span>}
      <span className="mission-trace-status">{statusText(span.status)}</span>
      <span className="mission-trace-timing">
        {timing.kind === "duration" ? "Duration" : "State"} {timing.text}
      </span>
    </p>
    {reason !== null && <p className="mission-trace-reason helper">Reason: {reason}</p>}
    {children.length > 0 && <ul className="mission-trace-spans">
      {children.map(child => <TraceSpanRow key={child.span.id} node={child} />)}
    </ul>}
  </li>;
}

export type MissionTraceViewProps = {
  /** The parsed console trace; null before the mission has one, and while access is withheld. */
  trace: MissionTrace | null;
  /**
   * The numeric link the console response authorized (`MissionDetail.trace_id` or
   * `Slot.trace_id`, verbatim). SOL-20 links it for an admin who owns the mission only, so
   * anything else — null, absent, zero — keeps the legacy Turn link hidden.
   */
  turnTraceId?: number | null;
  /**
   * True only when the mounting page renders no polite live region of its own; a second one
   * would announce every change twice. Defaults to false.
   */
  announceStatus?: boolean;
  className?: string;
};

/**
 * Mission → assignment → attempt spans as a nested list. It is a block, not a page: the
 * mounting page supplies the heading, the polling and the error sink, and this view only ever
 * renders what the redacted trace contains.
 */
export function MissionTraceView({ trace, turnTraceId, announceStatus = false, className }: MissionTraceViewProps) {
  const turn = typeof turnTraceId === "number" && Number.isInteger(turnTraceId) && turnTraceId > 0
    ? turnTraceId : null;
  const nodes = trace && trace.spans.length > 0 ? traceTree(trace.spans) : [];
  const summary = announceStatus && trace && nodes.length > 0 ? traceSummary(trace) : "";
  const classes = className ? `mission-trace ${className}` : "mission-trace";
  return <div className={classes}>
    {turn !== null && <p className="mission-trace-turn helper"><TurnLink turn={turn} /></p>}
    {announceStatus && <p className="mission-trace-live helper" role="status" aria-live="polite" aria-atomic="true">{summary}</p>}
    {nodes.length === 0
      ? <EmptyState title="No trace yet">
        A mission's trace appears here once the mission has started.
      </EmptyState>
      : <ul className="mission-trace-spans" aria-label="Colony trace">
        {nodes.map(node => <TraceSpanRow key={node.span.id} node={node} />)}
      </ul>}
  </div>;
}
