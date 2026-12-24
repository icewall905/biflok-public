// Health › Overview (08 §8.3): today's numbers, Track guard findings, goals, routines, the
// profile/connection summary and the last five Hale messages. Reads /health/overview, /health/profile
// (protein floor) and /health/activity (recent chat turns); routine run-now posts to /routines/{name}/run.
import { useCallback, useEffect, useState } from "react";

import { APIError, type PageProps, type Request } from "../../lib/api";
import {
  errorMessage, findingEvidence, findingSeverity, findingText, formatDateTime, formatToday,
  goalProgress, nextDueView, routineStatusLabel, sortFindings, truncateText,
} from "../../lib/health-view";
import type {
  ActivityEntry, ActivityPage, ChatTurn, HealthConnectionMap, HealthOverview, HealthProfileView,
  RoutineRunResult, RoutineSummary,
} from "../../lib/health-types";
import { locale } from "../../lib/locale";
import { Link, pathFor } from "../../lib/router";
import { Badge, Button, Card, DataTable, EmptyState, StatusMessage, Toggle } from "../../ui";

export const CONNECTION_LABELS: Record<keyof HealthConnectionMap, string> = {
  healthhub: "HealthHub", lifehub_mcp: "Life Hub", home_assistant: "Home Assistant", pantry: "PantryNanny",
  recipes: "Recipes", calendar: "Calendar", weather: "Weather", matrix_room: "Matrix health room",
};

export function routineLabel(routine: string): string {
  const text = routine.replace(/[_-]+/g, " ").trim();
  return text ? text.charAt(0).toUpperCase() + text.slice(1) : routine;
}

export function healthProblemLine(error: unknown): string {
  const trace = error instanceof APIError && error.traceId ? ` (trace ${error.traceId})` : "";
  return `${errorMessage(error)}${trace}`;
}

/** `/health/activity` is newest first; keep the five newest chat turns. */
export function recentChatTurns(entries: readonly ActivityEntry[] | null | undefined, limit = 5): ChatTurn[] {
  if (!Array.isArray(entries)) return [];
  return entries.flatMap(entry => entry?.kind === "chat_turn" && entry.turn ? [entry.turn] : []).slice(0, limit);
}

/** Adds the admin's chosen `person` to any health API path (no query for a non-admin or empty scope). */
export const healthPath = (person: string | null | undefined, path: string): string => {
  const key = (person ?? "").trim(); return key ? `${path}${path.includes("?") ? "&" : "?"}person=${encodeURIComponent(key)}` : path; };
export const ACTIVITY_PAGE_CAP = 10;
export async function loadRecentChatTurns(request: Request, person?: string | null): Promise<ChatTurn[]> {
  const turns: ChatTurn[] = [], seen = new Set<number>(), cursors = new Set<string>(); let cursor: string | null = null;
  for (let page = 0; page < ACTIVITY_PAGE_CAP; page++) {
    const result: ActivityPage = await request<ActivityPage>(healthPath(person,
      `/health/activity${cursor ? `?cursor=${encodeURIComponent(cursor)}` : ""}`));
    for (const entry of Array.isArray(result?.entries) ? result.entries : []) {
      if (entry?.kind !== "chat_turn" || !entry.turn || seen.has(entry.turn.id)) continue;
      seen.add(entry.turn.id); turns.push(entry.turn); if (turns.length === 5) return turns; }
    const next: string = typeof result?.next_cursor === "string" ? result.next_cursor : "";
    if (!next || next === cursor || cursors.has(next)) break; cursors.add(next); cursor = next; }
  return turns; }
export type OverviewLoad = { overview?: HealthOverview; proteinFloor: number | null; messages: ChatTurn[]; messagesProblem: string; problem: string };
export async function loadOverviewTabData(request: Request, person?: string | null, errors?: (e: unknown) => void): Promise<OverviewLoad> {
  const [overview, profile, activity] = await Promise.allSettled([request<HealthOverview>(healthPath(person, "/health/overview")),
    request<HealthProfileView>(healthPath(person, "/health/profile")), loadRecentChatTurns(request, person)]);
  const report = (error: unknown) => { if (error instanceof APIError && error.status === 401) errors?.(error); };
  for (const result of [overview, profile, activity]) if (result.status === "rejected") report(result.reason);
  return { overview: overview.status === "fulfilled" ? overview.value : undefined,
    proteinFloor: profile.status === "fulfilled" ? profile.value.healthhub?.protein_floor_g ?? null : null,
    messages: activity.status === "fulfilled" ? activity.value : [], messagesProblem: activity.status === "rejected" ? healthProblemLine(activity.reason) : "",
    problem: overview.status === "rejected" ? healthProblemLine(overview.reason) : "" }; }
export function runRoutineNow(request: Request, routine: string, dryRun: boolean, person?: string | null): Promise<RoutineRunResult> {
  return request<RoutineRunResult>(healthPath(person, `/health/routines/${encodeURIComponent(routine)}/run`), { dry_run: dryRun }, "POST");
}

export type RoutineRunNotice = { routine: string; status: string; preview?: string };

export type OverviewViewProps = {
  data?: HealthOverview | null;
  loading?: boolean;
  problem?: string;
  onRefresh?: () => void;
  messages?: readonly ChatTurn[];
  messagesProblem?: string;
  proteinFloor?: number | null;
  dryRun?: boolean;
  onDryRun?: (value: boolean) => void;
  onRun?: (routine: string) => void;
  running?: string | null;
  runNotice?: RoutineRunNotice | null;
  runProblem?: string;
};

function severityTone(level: number | null): "bad" | "warn" | "info" {
  return level === 3 ? "bad" : level === 2 ? "warn" : "info";
}

export function OverviewView({
  data, loading = false, problem = "", onRefresh, messages = [], messagesProblem = "",
  proteinFloor = null, dryRun = false, onDryRun, onRun, running = null, runNotice = null, runProblem = "",
}: OverviewViewProps) {
  const loc = locale();
  const format = { locale: loc.region, timeZone: loc.timezone };
  if (loading && !data) {
    return <Card title="Today"><p className="helper" role="status">Loading health overview…</p></Card>;
  }
  if (problem && !data) {
    return <Card title="Today"><StatusMessage tone="error">
      Could not load your health overview: {problem} {onRefresh && <Button onClick={onRefresh}>Try again</Button>}
    </StatusMessage></Card>;
  }
  if (!data) {
    return <Card title="Today"><EmptyState title="No health data yet">
      Connect HealthHub under Connected accounts to load today's numbers.
    </EmptyState></Card>;
  }
  const today = formatToday(data.today, { locale: loc.region, proteinFloor });
  const findings = sortFindings(data.track_guard);
  const goals = data.goals ?? [];
  const routines: RoutineSummary[] = data.routines ?? [];
  const connected = data.connection?.healthhub === true;
  return <>
    <Card title="Today" description="Today's numbers from HealthHub; a blank number is not measured, not zero."
      actions={<Button onClick={onRefresh} busy={loading} disabled={!onRefresh}>Refresh</Button>}>
      {problem && <StatusMessage tone="error">{problem}</StatusMessage>}
      {loading && <p className="helper" role="status">Refreshing…</p>}
      {!connected && <StatusMessage tone="warn">HealthHub is not connected.
        {" "}<Link to={pathFor("me.accounts")}>Connect it under Connected accounts</Link> to fill these numbers.
      </StatusMessage>}
      <DataTable columns={[
        { key: "label", header: "Measure" },
        { key: "value", header: "Today", render: row => row.measured ? row.value : <Badge>{row.value}</Badge> },
        { key: "target", header: "Target", render: row => row.target ?? "—" },
      ]} rows={today} rowKey={row => row.key} />
    </Card>

    <Card title="Track guard" description="Checks on your logs and trends. Open a finding to see its evidence.">
      {findings.length === 0
        ? <p className="helper">No Track guard findings right now.</p>
        : <ul>
          {findings.map(finding => {
            const severity = findingSeverity(finding);
            const evidence = findingEvidence(finding, format);
            return <li key={finding.id}>
              <details>
                <summary><Badge tone={severityTone(severity.level)}>{severity.label || "Finding"}</Badge>{" "}
                  {findingText(finding)}</summary>
                {evidence.length
                  ? <DataTable columns={[
                    { key: "label", header: "Evidence" }, { key: "value", header: "Value" },
                  ]} rows={evidence} rowKey={row => row.key} />
                  : <p className="helper">No evidence recorded.</p>}
              </details>
            </li>;
          })}
        </ul>}
    </Card>

    <Card title="Goals" description="Progress towards each goal.">
      {goals.length === 0
        ? <p className="helper">No goals yet.</p>
        : <ul>
          {goals.map(goal => {
            const progress = goalProgress(goal, { locale: loc.region });
            return <li key={goal.id}>
              <strong>{goal.title}</strong> <Badge>{progress.statusLabel}</Badge>{" "}
              <span>{progress.percentText}</span>{" "}
              <span className="quiet">{progress.currentText} · target {goal.target_value ?? "—"} ({goal.metric})</span>
              <progress value={progress.percent ?? 0} max={100} aria-label={`${goal.title} progress`}>
                {progress.percentText}
              </progress>
            </li>;
          })}
        </ul>}
    </Card>

    <Card title="Routines" description="Last status and next due for Hale's routines."
      actions={<Toggle label="Dry run" checked={dryRun} onChange={value => onDryRun?.(value)}
        hint="Preview without logging or sending." />}>
      {runProblem && <StatusMessage tone="error">{runProblem}</StatusMessage>}
      {runNotice && <StatusMessage tone={runNotice.status === "ok" ? "ok" : "warn"}>
        Ran {routineLabel(runNotice.routine)}: {routineStatusLabel(runNotice.status) || runNotice.status}
      </StatusMessage>}
      {runNotice?.preview && <div className="reply"><p>{runNotice.preview}</p></div>}
      {routines.length === 0
        ? <p className="helper">No routines yet.</p>
        : <DataTable columns={[
          { key: "routine", header: "Routine", render: row => <>{routineLabel(row.routine)}
            {!row.enabled && <> <Badge>Off</Badge></>}</> },
          { key: "last_status", header: "Last status", render: row => routineStatusLabel(row.last_status) || "—" },
          { key: "next_due", header: "Next due", render: row =>
            nextDueView({ next_due: row.next_due, enabled: row.enabled }, format).label },
          { key: "actions", header: "", align: "end", render: row =>
            <Button busy={running === row.routine} disabled={Boolean(running) && running !== row.routine}
              aria-label={`Run ${routineLabel(row.routine)} now`} onClick={() => onRun?.(row.routine)}>
              Run now
            </Button> },
        ]} rows={routines} rowKey={row => row.routine} />}
    </Card>

    <Card title="Profile & connections" description="Who Hale is coaching and which services are connected."
      actions={<span className="button-line">
        <Link to="/health/profile">Profile &amp; targets</Link>
        {" "}<Link to={pathFor("me.accounts")}>Connected accounts</Link>
      </span>}>
      <p className="helper">
        Person <strong>{data.profile.person_key}</strong> · coaching {data.profile.enabled ? "on" : "off"}
        {" "}· tone {data.profile.coach_tone} · replies {data.profile.reply_length}
      </p>
      <ul className="button-line">
        {(Object.entries(CONNECTION_LABELS) as Array<[keyof HealthConnectionMap, string]>).map(([key, label]) =>
          <li key={key}>{label} <Badge tone={data.connection?.[key] ? "ok" : "muted"}>
            {data.connection?.[key] ? "Connected" : "Not connected"}</Badge></li>)}
      </ul>
    </Card>

    <Card title="Recent Hale messages" description="The last five chat turns.">
      {messagesProblem && <p className="helper">Recent messages unavailable: {messagesProblem}</p>}
      {messages.length === 0
        ? <p className="helper">No Hale messages yet. Use the chat panel to ask Hale about your day.</p>
        : <ul>
          {messages.map(turn => <li key={turn.id}>
            <time dateTime={turn.sent_at ?? undefined}>
              {turn.sent_at ? formatDateTime(turn.sent_at, format) : "—"}
            </time>
            {turn.user_text && <p><strong>You:</strong> {truncateText(turn.user_text, 160)}</p>}
            {turn.reply_text && <p><strong>Hale:</strong> {truncateText(turn.reply_text, 200)}</p>}
          </li>)}
        </ul>}
    </Card>
  </>;
}

export function HealthOverviewTab({ request, errors, person }: PageProps & { person?: string }) {
  const [data, setData] = useState<HealthOverview | null>(null);
  const [messages, setMessages] = useState<ChatTurn[]>([]);
  const [messagesProblem, setMessagesProblem] = useState("");
  const [proteinFloor, setProteinFloor] = useState<number | null>(null);
  const [problem, setProblem] = useState("");
  const [loading, setLoading] = useState(true);
  const [dryRun, setDryRun] = useState(false);
  const [running, setRunning] = useState<string | null>(null);
  const [runNotice, setRunNotice] = useState<RoutineRunNotice | null>(null);
  const [runProblem, setRunProblem] = useState("");

  const load = useCallback(async () => {
    setLoading(true); setProblem(""); setMessagesProblem(""); setMessages([]);
    const result = await loadOverviewTabData(request, person, errors);
    if (result.overview) setData(result.overview); setProteinFloor(result.proteinFloor);
    setMessages(result.messages); setMessagesProblem(result.messagesProblem);
    if (result.problem) setProblem(result.problem); setLoading(false);
  }, [request, errors, person]);

  useEffect(() => { void load(); }, [load]);

  async function run(routine: string) {
    if (running) return;
    setRunning(routine);
    setRunProblem("");
    setRunNotice(null);
    try {
      const result = await runRoutineNow(request, routine, dryRun, person);
      setRunNotice({ routine, status: result.status, preview: result.preview_md });
      if (!dryRun) await load();
    } catch (error) {
      if (error instanceof APIError && error.status === 401) errors(error);
      setRunProblem(healthProblemLine(error));
    } finally {
      setRunning(null);
    }
  }

  return <OverviewView data={data} loading={loading} problem={problem} onRefresh={() => void load()}
    messages={messages} messagesProblem={messagesProblem} proteinFloor={proteinFloor} dryRun={dryRun}
    onDryRun={value => setDryRun(value)} onRun={routine => void run(routine)} running={running}
    runNotice={runNotice} runProblem={runProblem} />;
}
