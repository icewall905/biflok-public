import { useEffect, useRef, useState, type ReactNode } from "react";

import type { Request } from "../../lib/api";
import {
  describeColonyFailure,
  getMissionTrace,
  isTerminalMissionStatus,
  type Assignment,
  type AssignmentRole,
  type AssignmentStatus,
  type Budget,
  type Dependency,
  type FindingSource,
  type MissionDetail,
  type MissionMode,
  type MissionStatus,
  type MissionSummary,
  type MissionTrace,
} from "../../lib/colony";
import { capitalised, date } from "../../lib/format";
import { useColonyAccess, useColonyPoll } from "../../lib/use-colony-poll";
import { Badge, Page } from "../../ui";
import { DataState, StatusNote, type ColonyDataStateInput } from "../colony/data-state";
import { MissionTraceView } from "./trace";

export const RESEARCH_OBSERVATION = "Research observation";

export const FINDING_SOURCE_LABELS: Record<FindingSource, string> = {
  public_search: "Public search",
  public_fetch: "Public fetch",
};

export function findingSourceLabel(source: FindingSource | string): string {
  if (typeof source === "string" && Object.prototype.hasOwnProperty.call(FINDING_SOURCE_LABELS, source)) {
    return FINDING_SOURCE_LABELS[source as FindingSource];
  }
  return "Unknown source";
}

export function missionGoal(mission: Pick<MissionSummary, "goal">): string {
  return mission.goal ?? RESEARCH_OBSERVATION;
}

function tallyByLabel(values: readonly string[]): string {
  const counts = new Map<string, number>();
  for (const value of values) counts.set(value, (counts.get(value) ?? 0) + 1);
  return [...counts]
    .sort(([leftLabel, leftCount], [rightLabel, rightCount]) =>
      rightCount - leftCount || (leftLabel < rightLabel ? -1 : leftLabel > rightLabel ? 1 : 0))
    .map(([label, count]) => `${count} ${label}`)
    .join(", ");
}

export function missionStatusSummary(
  detail: Pick<MissionDetail, "mission" | "assignments" | "proposals"> | null | undefined,
): string {
  if (!detail) return "";
  const parts = [`Mission ${statusLabel(detail.mission.status)}.`];
  if (detail.assignments.length === 0) parts.push("No assignments.");
  else parts.push(`Assignments: ${tallyByLabel(detail.assignments.map(item => statusLabel(item.status)))}.`);
  if (detail.proposals.length > 0) {
    parts.push(`Proposals: ${tallyByLabel(detail.proposals.map(item => statusLabel(item.status)))}.`);
  }
  return parts.join(" ");
}

export function statusLabel(status: string): string {
  return capitalised(String(status).replaceAll("_", " "));
}

export function modeLabel(mode: MissionMode | string): string {
  return capitalised(String(mode).replaceAll("_", " "));
}

export function roleLabel(role: AssignmentRole | string): string {
  return capitalised(String(role).replaceAll("_", " "));
}

export function dateTimeText(value: string | null | undefined): string {
  if (value === null || value === undefined || value === "") return "—";
  const parsed = Date.parse(value);
  return Number.isFinite(parsed) ? date.format(new Date(parsed)) : "Unknown";
}

export function budgetValue(value: number | null | undefined): string {
  return typeof value === "number" && Number.isFinite(value) ? String(value) : "Unknown";
}

export type BudgetRow = { key: string; label: string; spent: string; max: string; reserved: string };

export function budgetRows(budget: Budget | null | undefined): BudgetRow[] {
  return [
    {
      key: "model", label: "Model calls",
      spent: budgetValue(budget?.spent_model_calls),
      max: budgetValue(budget?.max_model_calls),
      reserved: budgetValue(budget?.reserved_model_calls),
    },
    {
      key: "tool", label: "Tool calls",
      spent: budgetValue(budget?.spent_tool_calls),
      max: budgetValue(budget?.max_tool_calls),
      reserved: budgetValue(budget?.reserved_tool_calls),
    },
    {
      key: "tokens", label: "Output tokens",
      spent: budgetValue(budget?.spent_output_tokens),
      max: budgetValue(budget?.max_output_tokens),
      reserved: budgetValue(budget?.reserved_output_tokens),
    },
  ];
}

export function authorizedTurnTraceId(traceId: number | null | undefined): number | null {
  return typeof traceId === "number" && Number.isInteger(traceId) && traceId > 0 ? traceId : null;
}

export function shortAssignmentId(id: string): string {
  const text = typeof id === "string" ? id : String(id ?? "");
  return text.length > 8 ? text.slice(0, 8) : text || "unknown";
}

export function assignmentLabel(assignment: Pick<Assignment, "id" | "role">): string {
  return `${roleLabel(assignment.role)} ${shortAssignmentId(assignment.id)}`;
}

export function unknownAssignmentLabel(id: string): string {
  return `Unknown assignment ${shortAssignmentId(id)}`;
}

export function assignmentLabelById(id: string, assignments: readonly Pick<Assignment, "id" | "role">[]): string {
  const found = assignments.find(assignment => assignment.id === id);
  return found ? assignmentLabel(found) : unknownAssignmentLabel(id);
}

export type DependencyGraphNode = {
  id: string;
  label: string;
  known: boolean;
  role: AssignmentRole | null;
  status: AssignmentStatus | null;
  incoming: string[];
  outgoing: string[];
  layer: number;
  x: number;
  y: number;
  width: number;
  height: number;
};

export type DependencyGraphEdge = {
  key: string;
  assignmentId: string;
  needsId: string;
  fromLabel: string;
  toLabel: string;
  x1: number;
  y1: number;
  x2: number;
  y2: number;
};

export type DependencyGraph = {
  nodes: DependencyGraphNode[];
  edges: DependencyGraphEdge[];
  width: number;
  height: number;
};

const GRAPH_MARGIN = 16;
const GRAPH_NODE_WIDTH = 210;
const GRAPH_NODE_HEIGHT = 48;
const GRAPH_GAP_X = 40;
const GRAPH_GAP_Y = 14;

export function buildDependencyGraph(
  assignments: readonly Assignment[],
  dependencies: readonly Dependency[],
): DependencyGraph {
  const drafts = new Map<string, Omit<DependencyGraphNode, "layer" | "x" | "y" | "width" | "height">>();
  const order: string[] = [];

  for (const assignment of assignments) {
    if (drafts.has(assignment.id)) continue;
    drafts.set(assignment.id, {
      id: assignment.id,
      label: assignmentLabel(assignment),
      known: true,
      role: assignment.role,
      status: assignment.status,
      incoming: [],
      outgoing: [],
    });
    order.push(assignment.id);
  }

  for (const dependency of dependencies) {
    for (const id of [dependency.assignment_id, dependency.needs_id]) {
      if (drafts.has(id)) continue;
      drafts.set(id, {
        id,
        label: unknownAssignmentLabel(id),
        known: false,
        role: null,
        status: null,
        incoming: [],
        outgoing: [],
      });
      order.push(id);
    }
  }

  const baseEdges = dependencies.map((dependency, index) => {
    const from = drafts.get(dependency.assignment_id)!;
    const to = drafts.get(dependency.needs_id)!;
    from.outgoing.push(dependency.needs_id);
    to.incoming.push(dependency.assignment_id);
    return {
      key: `${index}:${dependency.assignment_id}->${dependency.needs_id}`,
      assignmentId: dependency.assignment_id,
      needsId: dependency.needs_id,
      fromLabel: from.label,
      toLabel: to.label,
    };
  });

  const outgoing = new Map<string, string[]>();
  for (const edge of baseEdges) {
    const list = outgoing.get(edge.assignmentId);
    if (list) list.push(edge.needsId);
    else outgoing.set(edge.assignmentId, [edge.needsId]);
  }

  const layers = new Map<string, number>();
  const resolveLayer = (id: string, stack: Set<string>): number => {
    const known = layers.get(id);
    if (known !== undefined) return known;
    if (stack.has(id)) return 0;
    stack.add(id);
    let depth = 0;
    for (const needs of outgoing.get(id) ?? []) {
      if (needs === id) continue;
      depth = Math.max(depth, resolveLayer(needs, stack) + 1);
    }
    stack.delete(id);
    layers.set(id, depth);
    return depth;
  };
  for (const id of order) resolveLayer(id, new Set());

  const columns = new Map<number, string[]>();
  let maxLayer = 0;
  for (const id of order) {
    const layer = layers.get(id) ?? 0;
    maxLayer = Math.max(maxLayer, layer);
    const column = columns.get(layer);
    if (column) column.push(id);
    else columns.set(layer, [id]);
  }

  let maxRows = 1;
  for (const column of columns.values()) maxRows = Math.max(maxRows, column.length);

  const width = GRAPH_MARGIN * 2 + (maxLayer + 1) * GRAPH_NODE_WIDTH + maxLayer * GRAPH_GAP_X;
  const height = GRAPH_MARGIN * 2 + maxRows * GRAPH_NODE_HEIGHT + (maxRows - 1) * GRAPH_GAP_Y;

  const nodes: DependencyGraphNode[] = order.map(id => {
    const draft = drafts.get(id)!;
    const layer = layers.get(id) ?? 0;
    const row = (columns.get(layer) ?? []).indexOf(id);
    const x = GRAPH_MARGIN + layer * (GRAPH_NODE_WIDTH + GRAPH_GAP_X);
    const y = GRAPH_MARGIN + row * (GRAPH_NODE_HEIGHT + GRAPH_GAP_Y);
    return { ...draft, layer, x, y, width: GRAPH_NODE_WIDTH, height: GRAPH_NODE_HEIGHT };
  });

  const byId = new Map(nodes.map(node => [node.id, node]));
  const edges: DependencyGraphEdge[] = baseEdges.map(edge => {
    const from = byId.get(edge.assignmentId)!;
    const to = byId.get(edge.needsId)!;
    return {
      ...edge,
      x1: from.x + from.width / 2,
      y1: from.y + from.height / 2,
      x2: to.x + to.width / 2,
      y2: to.y + to.height / 2,
    };
  });

  return { nodes, edges, width, height };
}

export type DependencyTextRow = {
  key: string;
  assignmentId: string;
  needsId: string;
  fromLabel: string;
  toLabel: string;
  text: string;
};

export function dependencyTextRows(graph: DependencyGraph): DependencyTextRow[] {
  return graph.edges.map(edge => ({
    key: edge.key,
    assignmentId: edge.assignmentId,
    needsId: edge.needsId,
    fromLabel: edge.fromLabel,
    toLabel: edge.toLabel,
    text: `${edge.fromLabel} needs ${edge.toLabel}`,
  }));
}

export function dependencyGraphSummary(graph: DependencyGraph): string {
  if (graph.edges.length === 0) {
    if (graph.nodes.length === 0) return "Dependency graph: no assignments.";
    return `Dependency graph: ${graph.nodes.map(node => node.label).join(", ")}.`;
  }
  return `Dependency graph: ${graph.edges.map(edge => `${edge.fromLabel} needs ${edge.toLabel}`).join("; ")}.`;
}

function missionTone(status: MissionStatus): "muted" | "ok" | "warn" | "bad" | "info" {
  if (status === "succeeded") return "ok";
  if (status === "failed" || status === "timed_out") return "bad";
  if (status === "partial" || status === "awaiting_approval") return "warn";
  if (status === "running") return "info";
  return "muted";
}

function DependencyGraphFigure({ graph }: { graph: DependencyGraph }) {
  const summary = dependencyGraphSummary(graph);
  return <figure className="mission-graph-figure">
    <figcaption>Dependency graph</figcaption>
    <div className="mission-graph-scroll">
      <svg className="mission-graph" role="img" aria-label={summary} viewBox={`0 0 ${graph.width} ${graph.height}`}
        width={graph.width} height={graph.height} preserveAspectRatio="xMinYMin meet">
        <title>Dependency graph</title>
        <desc>{summary}</desc>
        <g className="mission-graph-edges" aria-hidden="true">
          {graph.edges.map(edge => <line key={edge.key} className="mission-graph-edge"
            data-edge={`${edge.assignmentId}->${edge.needsId}`}
            x1={edge.x1} y1={edge.y1} x2={edge.x2} y2={edge.y2} />)}
        </g>
        <g className="mission-graph-nodes">
          {graph.nodes.map(node => <g key={node.id} className="mission-graph-node" data-node={node.id}
            transform={`translate(${node.x} ${node.y})`}>
            <rect className={node.known ? "mission-graph-node-rect" : "mission-graph-node-rect mission-graph-node-unknown"}
              width={node.width} height={node.height} rx={6} />
            <text className="mission-graph-node-label" x={node.width / 2} y={node.height / 2}
              textAnchor="middle" dominantBaseline="middle">{node.label}</text>
          </g>)}
        </g>
      </svg>
    </div>
  </figure>;
}

export type MissionDetailBodyProps = {
  detail: MissionDetail;
  trace?: MissionTrace | null;
};

export function MissionDetailBody({ detail, trace = null }: MissionDetailBodyProps) {
  const mission = detail.mission;
  const graph = buildDependencyGraph(detail.assignments, detail.dependencies);
  const dependencyRows = dependencyTextRows(graph);
  const assignmentById = new Map(detail.assignments.map(assignment => [assignment.id, assignment]));
  const labelFor = (assignmentId: string) => {
    const assignment = assignmentById.get(assignmentId);
    return assignment ? assignmentLabel(assignment) : unknownAssignmentLabel(assignmentId);
  };

  return <div className="mission-detail-body">
    <section className="mission-summary" aria-labelledby="mission-summary-heading">
      <h2 id="mission-summary-heading" className="mission-goal">{missionGoal(mission)}</h2>
      <dl className="mission-meta">
        <div>
          <dt>Status</dt>
          <dd><Badge tone={missionTone(mission.status)}>{statusLabel(mission.status)}</Badge></dd>
        </div>
        <div><dt>Mode</dt><dd>{modeLabel(mission.mode)}</dd></div>
        <div><dt>Origin</dt><dd>{statusLabel(mission.origin_channel)}</dd></div>
        <div><dt>Created</dt><dd>{dateTimeText(mission.created_at)}</dd></div>
        <div><dt>Updated</dt><dd>{dateTimeText(mission.updated_at)}</dd></div>
        <div><dt>Deadline</dt><dd>{dateTimeText(mission.deadline_at)}</dd></div>
        {mission.finished_at !== null && <div><dt>Finished</dt><dd>{dateTimeText(mission.finished_at)}</dd></div>}
      </dl>
    </section>

    {detail.result_summary !== null && detail.result_summary !== undefined &&
      <section className="mission-result" aria-labelledby="mission-result-heading">
        <h2 id="mission-result-heading">Result summary</h2>
        <p>{detail.result_summary}</p>
      </section>}

    <section className="mission-budget-section" aria-labelledby="mission-budget-heading">
      <h2 id="mission-budget-heading">Budget</h2>
      <dl className="mission-budget">
        {budgetRows(detail.budget).map(row => <div key={row.key} className="mission-budget-row" data-budget={row.key}>
          <dt>{row.label}</dt>
          <dd>
            <span>Spent <strong>{row.spent}</strong> of <strong>{row.max}</strong></span>
            <span>Reserved <strong>{row.reserved}</strong></span>
          </dd>
        </div>)}
      </dl>
    </section>

    <section className="mission-assignments" aria-labelledby="mission-assignments-heading">
      <h2 id="mission-assignments-heading">Assignments</h2>
      {detail.assignments.length === 0
        ? <p className="helper">No assignments.</p>
        : <ol className="mission-assignment-list">
          {detail.assignments.map(assignment => <li key={assignment.id} className="mission-assignment"
            data-assignment-id={assignment.id}>
            <h3>{assignmentLabel(assignment)}</h3>
            <dl className="mission-assignment-fields">
              <div><dt>ID</dt><dd>{assignment.id}</dd></div>
              <div><dt>Role</dt><dd>{roleLabel(assignment.role)}</dd></div>
              <div><dt>Capability</dt><dd>{assignment.capability}</dd></div>
              <div><dt>Objective</dt><dd>{assignment.objective}</dd></div>
              <div><dt>Required</dt><dd>{assignment.required ? "Yes" : "No"}</dd></div>
              <div><dt>Status</dt><dd>{statusLabel(assignment.status)}</dd></div>
              <div><dt>Ready</dt><dd>{dateTimeText(assignment.ready_at)}</dd></div>
              <div><dt>Updated</dt><dd>{dateTimeText(assignment.updated_at)}</dd></div>
              <div><dt>Finished</dt><dd>{dateTimeText(assignment.finished_at)}</dd></div>
            </dl>
          </li>)}
        </ol>}
    </section>

    <section className="mission-dependencies" aria-labelledby="mission-dependencies-heading">
      <h2 id="mission-dependencies-heading">Dependencies</h2>
      {graph.nodes.length === 0
        ? <p className="helper">No assignments or dependencies.</p>
        : <div className="mission-dependency-layout">
          <DependencyGraphFigure graph={graph} />
          <div className="mission-dependency-list-block">
            <h3>Dependency list</h3>
            {dependencyRows.length === 0
              ? <p className="helper">No dependencies.</p>
              : <ul className="mission-dependency-list" aria-label="Dependency list">
                {dependencyRows.map(row => <li key={row.key} className="mission-dependency-row"
                  data-dependency={`${row.assignmentId}->${row.needsId}`}>{row.text}</li>)}
              </ul>}
          </div>
        </div>}
    </section>

    <section className="mission-findings" aria-labelledby="mission-findings-heading">
      <h2 id="mission-findings-heading">Findings</h2>
      {detail.findings.length === 0
        ? <p className="helper">No findings.</p>
        : <ul className="mission-finding-list">
          {detail.findings.map(finding => <li key={finding.id} className="mission-finding"
            data-finding-id={finding.id}>
            <p className="mission-finding-summary">{finding.summary}</p>
            <p className="mission-finding-meta helper">
              <span className="mission-finding-source">Source: {findingSourceLabel(finding.source)}</span>
              {" · "}
              <span className="mission-finding-assignment">Assignment: {labelFor(finding.assignment_id)}</span>
              {" · "}
              <span className="mission-finding-date">Found {dateTimeText(finding.created_at)}</span>
            </p>
          </li>)}
        </ul>}
    </section>

    <section className="mission-proposals" aria-labelledby="mission-proposals-heading">
      <h2 id="mission-proposals-heading">Proposals</h2>
      {detail.proposals.length === 0
        ? <p className="helper">No proposals.</p>
        : <ul className="mission-proposal-list">
          {detail.proposals.map(proposal => <li key={proposal.id} className="mission-proposal"
            data-proposal-status={proposal.status}>
            <span className="mission-proposal-assignment">{labelFor(proposal.assignment_id)}</span>
            {" · "}
            <span className="mission-proposal-status">{statusLabel(proposal.status)}</span>
          </li>)}
        </ul>}
    </section>

    <section className="mission-trace-section" aria-labelledby="mission-trace-heading">
      <h2 id="mission-trace-heading">Trace</h2>
      <MissionTraceView trace={trace} turnTraceId={authorizedTurnTraceId(detail.trace_id)}
        className="mission-detail-trace" />
    </section>
  </div>;
}

export type MissionTraceLoaderOptions = {
  request: Request;
  missionId: string;
  onTrace: (trace: MissionTrace | null) => void;
  onError?: (error: unknown) => void;
  onStop?: () => void;
};

export type MissionTraceLoader = {
  load: (options?: { terminal?: boolean }) => void;
  dispose: () => void;
};

export function startMissionTraceLoader(options: MissionTraceLoaderOptions): MissionTraceLoader {
  const { request, missionId, onTrace } = options;
  let disposed = false;
  let stopped = false;
  let terminal = false;
  let generation = 0;
  let controller: AbortController | null = null;

  const stop = () => {
    stopped = true;
    controller = null;
    options.onStop?.();
  };

  return {
    load(loadOptions = {}) {
      if (disposed || stopped) return;
      if (loadOptions.terminal) terminal = true;
      controller?.abort();
      const current = ++generation;
      const active = new AbortController();
      controller = active;
      getMissionTrace(request, missionId, active.signal).then(
        result => {
          if (disposed || stopped || current !== generation || active.signal.aborted) return;
          controller = null;
          onTrace(result);
          if (terminal) stop();
        },
        caught => {
          if (disposed || stopped || current !== generation || active.signal.aborted) return;
          controller = null;
          const failure = describeColonyFailure(caught);
          if (failure === "missing" || failure === "unauthorized") {
            onTrace(null);
            stop();
            return;
          }
          options.onError?.(caught);
        },
      );
    },
    dispose() {
      disposed = true;
      generation += 1;
      controller?.abort();
      controller = null;
    },
  };
}

export type MissionDetailState = ColonyDataStateInput & { data?: MissionDetail | null };

export type MissionDetailViewProps = {
  state: MissionDetailState;
  trace?: MissionTrace | null;
  renderControls?: (detail: MissionDetail, refresh: () => void) => ReactNode;
  refresh?: () => void;
  now?: number;
};

const noop = () => {};

export function MissionDetailView({ state, trace = null, renderControls, refresh, now }: MissionDetailViewProps) {
  const detail = state.data ?? null;
  const controls = detail && renderControls ? renderControls(detail, refresh ?? noop) : undefined;
  return <Page className="mission-detail" title="Mission detail"
    blurb="Goal, assignments, dependencies, findings and trace." actions={controls}>
    <StatusNote text={missionStatusSummary(detail)} />
    <DataState state={state} now={now}>
      {data => <MissionDetailBody detail={data} trace={trace} />}
    </DataState>
  </Page>;
}

export type MissionDetailPageProps = {
  request: Request;
  errors: (error: unknown) => void;
  id: string;
  renderControls?: (detail: MissionDetail, refresh: () => void) => ReactNode;
};

function pageVisible(): boolean {
  return typeof document === "undefined" || document.visibilityState !== "hidden";
}

export function MissionDetailPage({ request, errors, id, renderControls }: MissionDetailPageProps) {
  const poll = useColonyPoll({ kind: "mission", id }, { request, onError: errors });
  const access = useColonyAccess(request);
  const missionsGranted = access.access?.missions === true;
  const errorSink = useRef(errors);
  errorSink.current = errors;
  const [trace, setTrace] = useState<MissionTrace | null>(null);
  const [visible, setVisible] = useState<boolean>(() => pageVisible());
  const scope = useRef(id);
  const traceStopped = useRef(false);

  useEffect(() => {
    if (typeof document === "undefined") return;
    const onChange = () => setVisible(document.visibilityState !== "hidden");
    document.addEventListener("visibilitychange", onChange);
    return () => document.removeEventListener("visibilitychange", onChange);
  }, []);

  const terminal = poll.data ? isTerminalMissionStatus(poll.data.mission.status) : false;

  useEffect(() => {
    if (scope.current !== id) {
      scope.current = id;
      traceStopped.current = false;
      setTrace(null);
    }
    if (!missionsGranted) {
      traceStopped.current = false;
      setTrace(null);
      return;
    }
    if (!visible || traceStopped.current) return;
    const loader = startMissionTraceLoader({
      request,
      missionId: id,
      onTrace: setTrace,
      onError: caught => errorSink.current(caught),
      onStop: () => { traceStopped.current = true; },
    });
    loader.load({ terminal });
    return () => loader.dispose();
  }, [id, missionsGranted, poll.receivedAt, request, terminal, visible]);

  return <MissionDetailView state={poll} trace={trace} renderControls={renderControls} refresh={poll.refresh} />;
}
