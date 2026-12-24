// Teams (W2-43 UI): agents that argue a question out before you decide. List with each team's
// members as a small honeycomb cluster, an editor that checks the protocol's roles as you go, "Ask
// the team", and the run page: progress by round, the answer with any dissent, and the transcript.
// Teams only advise; their write tools are stripped and only people edit them.
import { useHiveEvents } from "../../lib/hive-events";
import { useEffect, useState } from "react";

import type { PageProps } from "../../lib/api";
import { APIError } from "../../lib/api";
import { listBees, problemOf, type BeeSummary } from "../../lib/automations";
import { readThread, type BoardPost } from "../../lib/board";
import { Link, navigate, pathFor, useLeaveGuard } from "../../lib/router";
import {
  cancelTeamRun, createTeam, deleteTeam, getTeam, getTeamRun, listTeams, PROTOCOLS, ROLE_LABEL, startingMembers, startTeam,
  teamProblem, updateTeam, type MemberRole, type Protocol, type Team, type TeamMember, type TeamRun,
} from "../../lib/teams";
import { newBeeId } from "../../lib/bees";
import { BeePortrait, Badge, Button, Card, ConfirmButton, HexLoader, HexProgress, Page, StatusMessage } from "../../ui";
import { Post } from "./board";

function notReady(failure: unknown): boolean {
  return failure instanceof APIError && (failure.status === 404 || failure.status === 405);
}

function useAgents(request: PageProps["request"]) {
  const [bees, setBees] = useState<BeeSummary[]>([]);
  useEffect(() => { void listBees(request).then(result => setBees(result.bees ?? [])).catch(() => undefined); }, [request]);
  return bees;
}

/** Members as a tight cluster of portraits, the team's "hex cluster". */
export function MemberCluster({ members, size = 34 }: { members: readonly TeamMember[]; size?: number }) {
  return <span className="team-cluster" aria-hidden="true">
    {members.slice(0, 6).map((member, index) => <BeePortrait key={`${member.bee_id}-${member.role}-${index}`}
      bee={{ id: member.bee_id, avatar: member.avatar }} size={size} />)}
  </span>;
}

function protocolLabel(protocol: Protocol): string {
  return PROTOCOLS.find(item => item.id === protocol)?.label ?? protocol;
}

export function TeamsPage({ request, errors }: PageProps) {
  const [teams, setTeams] = useState<Team[] | null>(null);
  const [missing, setMissing] = useState(false);
  useEffect(() => {
    listTeams(request).then(result => setTeams(result.teams ?? []))
      .catch(failure => { if (notReady(failure)) setMissing(true); else errors(failure); setTeams([]); });
  }, [request]);
  return <Page title="Teams" blurb="Agents that argue a question out before you decide. Teams advise; they never change anything."
    actions={!missing && <Link className="action" to={pathFor("hive.teams.new", {})}>New team</Link>}>
    {missing && <StatusMessage tone="info">Teams arrive with the next update of this server.</StatusMessage>}
    {teams === null && <HexLoader label="Loading teams" />}
    {teams && teams.length === 0 && !missing && <p className="hive-quiet">No teams yet.</p>}
    {teams && teams.length > 0 && <ul className="team-grid" role="list">
      {teams.map(team => <li key={team.id}>
        <Link className="team-card" to={pathFor("hive.team", { id: team.id })}>
          <MemberCluster members={team.members} />
          <span className="team-card-name">{team.name}</span>
          <span className="team-card-meta">{protocolLabel(team.protocol)} · {team.members.length} members · {team.rounds} round{team.rounds === 1 ? "" : "s"}</span>
          {team.description && <span className="team-card-text">{team.description}</span>}
        </Link>
      </li>)}
    </ul>}
  </Page>;
}

export function TeamPage({ request, errors, id }: PageProps & { id: string }) {
  const [team, setTeam] = useState<Team | null>(null);
  const [missing, setMissing] = useState(false);
  const [question, setQuestion] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    getTeam(request, id).then(setTeam).catch(failure => { if (notReady(failure)) setMissing(true); else errors(failure); });
  }, [request, id]);

  async function ask() {
    setError("");
    if (question.trim().length < 5) { setError("Ask the team a full question."); return; }
    setBusy(true);
    try {
      const started = await startTeam(request, id, question.trim());
      navigate(pathFor("hive.team.run", { id: String(started.team_run_id) }));
    } catch (failure) {
      setError(problemOf(failure));
    } finally {
      setBusy(false);
    }
  }

  return <Page title={team?.name ?? "Team"} blurb={team?.description}
    actions={team && <><Link to={pathFor("hive.teams", {})}>← All teams</Link>
      <Link className="secondary" to={pathFor("hive.team.edit", { id })}>Edit</Link></>}>
    {missing && <StatusMessage tone="info">This team doesn&apos;t exist, or teams aren&apos;t on this server yet.</StatusMessage>}
    {!team && !missing && <HexLoader label="Loading the team" />}
    {team && <div className="builder-layout">
      <Card title="Ask the team">
        <form className="board-form" onSubmit={event => { event.preventDefault(); void ask(); }}>
          <label className="field"><span className="field-label">Question</span>
            <textarea rows={3} maxLength={2000} value={question} onChange={event => setQuestion(event.target.value)}
              placeholder="Should we replace the dishwasher now or wait until spring?" /></label>
          <p className="field-hint">{PROTOCOLS.find(item => item.id === team.protocol)?.text} You get their answer, with any disagreement spelled out.</p>
          <div aria-live="polite">{error && <StatusMessage tone="error">{error}</StatusMessage>}</div>
          <div className="button-line"><Button type="submit" variant="primary" busy={busy}>Ask</Button></div>
        </form>
      </Card>
      <Card title="Members">
        <ul className="team-members">
          {team.members.map((member, index) => <li key={`${member.bee_id}-${member.role}-${index}`}>
            <BeePortrait bee={{ id: member.bee_id, avatar: member.avatar }} size={36} />
            <span><strong>{member.name ?? member.bee_id}</strong> · {ROLE_LABEL[member.role]}
              {member.stance && <span className="field-hint">“{member.stance}”</span>}</span>
          </li>)}
        </ul>
      </Card>
    </div>}
  </Page>;
}

function blankTeam(): Team {
  return { id: "", name: "", description: "", protocol: "debate", members: startingMembers("debate"), rounds: 2,
    budget: { ...DEFAULT_BUDGET }, rev: 1 };
}

// Mirrors server/biflok/hive/teams.py: TEAM_DEFAULT_* and the per-member caps in hive/schema.py.
const DEFAULT_BUDGET = { model_calls: 16, seconds: 600 };
const MAX_CALLS_PER_MEMBER = 32;
const MAX_SECONDS_PER_MEMBER = 300;

function budgetOf(team: Team) {
  return { model_calls: team.budget?.model_calls ?? DEFAULT_BUDGET.model_calls,
    seconds: team.budget?.seconds ?? DEFAULT_BUDGET.seconds };
}

function budgetProblem(team: Team): string {
  const budget = budgetOf(team);
  const members = Math.max(1, team.members.length);
  if (!Number.isInteger(budget.model_calls) || budget.model_calls < 1) return "Model calls must be a whole number of at least 1.";
  if (!Number.isInteger(budget.seconds) || budget.seconds < 60) return "The time limit must be at least 1 minute.";
  if (budget.model_calls > MAX_CALLS_PER_MEMBER * members) return `With ${members} members a run can use at most ${MAX_CALLS_PER_MEMBER * members} model calls.`;
  if (budget.seconds > MAX_SECONDS_PER_MEMBER * members) return `With ${members} members a run can take at most ${MAX_SECONDS_PER_MEMBER * members / 60} minutes.`;
  return "";
}

export function TeamEditPage({ request, errors, id }: PageProps & { id?: string }) {
  const bees = useAgents(request);
  const [team, setTeam] = useState<Team | null>(id ? null : blankTeam());
  const [saved, setSaved] = useState<Team | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    if (!id) return;
    getTeam(request, id).then(loaded => { setTeam(loaded); setSaved(loaded); }).catch(errors);
  }, [request, id]);
  const dirty = !!team && JSON.stringify(team) !== JSON.stringify(saved ?? blankTeam());
  useLeaveGuard(dirty && !busy);
  if (!team) return <Page title="Edit team"><HexLoader label="Loading the team" /></Page>;
  const set = (patch: Partial<Team>) => setTeam({ ...team, ...patch });
  const setMember = (index: number, patch: Partial<TeamMember>) =>
    set({ members: team.members.map((member, at) => at === index ? { ...member, ...patch } : member) });
  const problem = teamProblem(team.protocol, team.members);
  const budget = budgetOf(team);
  const budgetIssue = budgetProblem(team);
  const memberCount = Math.max(1, team.members.length);
  const roles = PROTOCOLS.find(item => item.id === team.protocol)?.roles ?? [];

  async function save() {
    if (!team) return;
    setError("");
    if (!team.name.trim()) { setError("Give the team a name."); return; }
    if (problem) { setError(problem); return; }
    if (budgetIssue) { setError(budgetIssue); return; }
    const body = { name: team.name.trim(), description: team.description.trim(), protocol: team.protocol, rounds: team.rounds,
      budget: budgetOf(team),
      members: team.members.map(({ bee_id, role, stance }) => ({ bee_id, role, stance: stance?.trim() || null })) };
    setBusy(true);
    try {
      const result = id && saved
        ? await updateTeam(request, id, saved.rev, body)
        : await createTeam(request, { ...body, id: newBeeId(team.name, []) });
      navigate(pathFor("hive.team", { id: result.id }));
    } catch (failure) {
      setError(problemOf(failure));
    } finally {
      setBusy(false);
    }
  }

  return <Page title={id ? `Edit ${saved?.name ?? "team"}` : "New team"}
    actions={<Link to={id ? pathFor("hive.team", { id }) : pathFor("hive.teams", {})}>Cancel</Link>}>
    <form className="automation-edit" onSubmit={event => { event.preventDefault(); void save(); }}>
      <label className="field"><span className="field-label">Name</span>
        <input value={team.name} maxLength={80} required onChange={event => set({ name: event.target.value })} /></label>
      <label className="field"><span className="field-label">Rounds</span>
        <select value={team.rounds} onChange={event => set({ rounds: Number(event.target.value) })}>
          {[1, 2, 3, 4].map(rounds => <option key={rounds} value={rounds}>{rounds}</option>)}
        </select></label>
      <label className="field"><span className="field-label">Model calls per run</span>
        <input type="number" inputMode="numeric" min={1} max={MAX_CALLS_PER_MEMBER * memberCount} step={1}
          value={Number.isFinite(budget.model_calls) ? budget.model_calls : ""}
          onChange={event => set({ budget: { ...budget, model_calls: event.target.valueAsNumber } })} /></label>
      <label className="field"><span className="field-label">Time limit (minutes)</span>
        <input type="number" inputMode="numeric" min={1} max={MAX_SECONDS_PER_MEMBER * memberCount / 60} step={1}
          value={Number.isFinite(budget.seconds) ? Math.round(budget.seconds / 60) : ""}
          onChange={event => set({ budget: { ...budget, seconds: event.target.valueAsNumber * 60 } })} /></label>
      <p className={budgetIssue ? "field-hint team-problem wide" : "field-hint wide"} aria-live="polite">
        {budgetIssue || "The whole team shares these. Every model call by any member counts, so a member that searches the web uses several. Raise them if runs stop early."}</p>
      <label className="field wide"><span className="field-label">What it's for</span>
        <input value={team.description} maxLength={300} onChange={event => set({ description: event.target.value })} /></label>
      <fieldset className="research-depth team-protocols wide">
        <legend>How they work together</legend>
        {PROTOCOLS.map(item => <label key={item.id} className={team.protocol === item.id ? "chosen" : undefined}>
          <input type="radio" name="team-protocol" checked={team.protocol === item.id}
            onChange={() => set({ protocol: item.id, members: startingMembers(item.id) })} />
          <strong>{item.label}</strong><span>{item.text}</span>
        </label>)}
      </fieldset>
      <fieldset className="team-member-editor wide">
        <legend>Members</legend>
        {team.members.map((member, index) => <div key={index} className="team-member-row">
          <BeePortrait bee={{ id: member.bee_id || "new-bee", avatar: bees.find(bee => bee.id === member.bee_id)?.avatar }} size={34} />
          <label className="field"><span className="field-label">Agent</span>
            <select value={member.bee_id} onChange={event => setMember(index, { bee_id: event.target.value })}>
              <option value="">Choose…</option>
              {bees.filter(bee => bee.enabled).map(bee => <option key={bee.id} value={bee.id}>{bee.name}</option>)}
            </select></label>
          <label className="field"><span className="field-label">Role</span>
            <select value={member.role} onChange={event => setMember(index, { role: event.target.value as MemberRole })}>
              {roles.map(role => <option key={role} value={role}>{ROLE_LABEL[role]}</option>)}
            </select></label>
          <label className="field team-stance"><span className="field-label">Stance</span>
            <input value={member.stance ?? ""} maxLength={200} placeholder="Look for what's missing or overstated"
              onChange={event => setMember(index, { stance: event.target.value })} /></label>
          <Button variant="link" aria-label={`Remove member ${index + 1}`} disabled={team.members.length <= 2}
            onClick={() => set({ members: team.members.filter((_, at) => at !== index) })}>Remove</Button>
        </div>)}
        <div className="button-line">
          <Button disabled={team.members.length >= 8}
            onClick={() => set({ members: [...team.members, { bee_id: "", role: roles[roles.length > 1 ? 1 : 0], stance: "" }] })}>Add member</Button>
          <span className={problem ? "field-hint team-problem" : "field-hint"} aria-live="polite">{problem || "Ready."}</span>
        </div>
      </fieldset>
      <div aria-live="polite">{error && <StatusMessage tone="error">{error}</StatusMessage>}</div>
      <div className="button-line">
        <Button type="submit" variant="primary" busy={busy}>{id ? "Save" : "Create team"}</Button>
        {id && saved && !saved.seeded && <ConfirmButton confirmLabel="Delete this team?"
          onConfirm={() => void deleteTeam(request, id).then(() => navigate(pathFor("hive.teams", {}))).catch(failure => setError(problemOf(failure)))}>Delete team</ConfirmButton>}
      </div>
    </form>
  </Page>;
}

const RUNNING = ["queued", "running"];

export function TeamRunPage({ request, errors, id }: PageProps & { id: string }) {
  const runId = Number(id);
  const [run, setRun] = useState<TeamRun | null>(null);
  const [team, setTeam] = useState<Team | null>(null);
  const [posts, setPosts] = useState<BoardPost[]>([]);
  const [threadId, setThreadId] = useState<number | null>(null);
  const [missing, setMissing] = useState(false);
  const [error, setError] = useState("");

  async function load() {
    try {
      const result = await getTeamRun(request, runId);
      setRun(result.run);
      if (!team) getTeam(request, result.run.team_id).then(setTeam).catch(() => undefined);
      setThreadId(result.thread_id);
      if (result.thread_id) setPosts((await readThread(request, result.thread_id)).posts ?? []);
    } catch (failure) {
      if (notReady(failure)) setMissing(true); else errors(failure);
    }
  }
  useEffect(() => { void load(); }, [request, runId]);
  const live = run ? RUNNING.includes(run.status) : false;
  useEffect(() => {
    if (!live) return;
    const timer = window.setInterval(() => void load(), 4000);
    return () => window.clearInterval(timer);
  }, [live]);
  useHiveEvents(["team.round", "board.posted"], event => {
    if (event.kind === "reset" || Number(event.data.team_run_id) === runId || Number(event.data.thread_id) === threadId) void load();
  }, live);

  const roleOf = (post: BoardPost) => {
    const member = team?.members.find(item => item.bee_id === post.author.ref);
    return member ? ROLE_LABEL[member.role] : null;
  };
  const statusWords = run ? ({ queued: "Waiting to start", running: `Round ${run.round || 1} of ${team?.rounds ?? "?"}`,
    done: "Done", partial: "Stopped early: it ran out of time or budget", failed: "Failed", cancelled: "Cancelled" })[run.status] : "";

  return <Page title={run?.question ?? "Team run"} blurb={team ? `${team.name} · ${protocolLabel(team.protocol)}` : undefined}
    actions={run && <Link to={pathFor("hive.team", { id: run.team_id })}>← {team?.name ?? "Team"}</Link>}>
    {missing && <StatusMessage tone="info">This run doesn&apos;t exist, or teams aren&apos;t on this server yet.</StatusMessage>}
    {!run && !missing && <HexLoader label="Loading the run" />}
    {run && <>
      <div className="research-status">
        <HexProgress value={run.status === "done" || run.status === "partial" ? (team?.rounds ?? 1) + 1 : run.round}
          max={(team?.rounds ?? 2) + 1} label={statusWords} />
        <span role="status">{statusWords}</span>
        <Badge tone={run.status === "done" ? "ok" : run.status === "failed" ? "bad" : run.status === "partial" ? "warn" : "muted"}>{run.status}</Badge>
        {live && <span className="research-actions">
          <Button onClick={() => void cancelTeamRun(request, runId).then(load).catch(failure => setError(problemOf(failure)))}>Stop</Button></span>}
      </div>
      <div aria-live="polite">{error && <StatusMessage tone="error">{error}</StatusMessage>}</div>
      {run.answer && <Card title="The team's answer" className="research-summary team-answer">
        <p className="board-body">{run.answer}</p>
        {run.dissent && <div className="team-dissent"><h3>Dissent</h3><p className="board-body">{run.dissent}</p></div>}
      </Card>}
      <section className="research-list" aria-labelledby="team-transcript">
        <h2 id="team-transcript">How they got there</h2>
        {posts.length === 0 && <p className="hive-quiet">{live ? "The first posts appear here in a moment." : "No transcript."}</p>}
        <ol className="board-posts" aria-live="polite">
          {posts.map(post => <Post key={post.id} post={post} posts={posts} roleLabel={roleOf(post)} />)}
        </ol>
      </section>
    </>}
  </Page>;
}
