// Agent teams (W2-43 UI; contract in upgrade-plan/wave-2/specs/E-teams.md). Teams only advise:
// their members' write tools are stripped, and only people can create or change teams.
import type { Request } from "./api";

export type Protocol = "debate" | "red_team" | "parallel_reconcile" | "review_board";
export type MemberRole = "side_a" | "side_b" | "judge" | "author" | "critic" | "reviewer" | "reconciler" | "member";
export type TeamMember = { bee_id: string; role: MemberRole; stance?: string | null; name?: string | null; avatar?: string | null };
export type Team = { id: string; name: string; description: string; protocol: Protocol; members: TeamMember[]; rounds: number;
  budget?: { model_calls?: number; seconds?: number }; rev: number; seeded?: boolean };
export type TeamRunStatus = "queued" | "running" | "done" | "partial" | "failed" | "cancelled";
export type TeamRun = { id: number; team_id: string; question: string; status: TeamRunStatus; round: number;
  answer?: string | null; dissent?: string | null; created_at: string; finished_at?: string | null; stats?: Record<string, number> };

export const PROTOCOLS: { id: Protocol; label: string; text: string; roles: MemberRole[] }[] = [
  { id: "debate", label: "Debate", text: "Two sides argue and rebut each other; a judge decides and says why.", roles: ["side_a", "side_b", "judge"] },
  { id: "red_team", label: "Red team", text: "An author drafts; critics attack it; the author revises each round.", roles: ["author", "critic"] },
  { id: "parallel_reconcile", label: "Independent answers", text: "Members answer without seeing each other; a reconciler merges and names disagreements.", roles: ["member", "reconciler"] },
  { id: "review_board", label: "Review board", text: "An author proposes; reviewers approve or raise concerns; the author revises.", roles: ["author", "reviewer"] },
];

export const ROLE_LABEL: Record<MemberRole, string> = {
  side_a: "Side A", side_b: "Side B", judge: "Judge", author: "Author", critic: "Critic", reviewer: "Reviewer",
  reconciler: "Reconciler", member: "Member",
};

/** The first problem with a team's members for its protocol, in words; empty when it's valid (mirrors G17). */
export function teamProblem(protocol: Protocol, members: readonly Pick<TeamMember, "bee_id" | "role">[]): string {
  const count = (role: MemberRole) => members.filter(member => member.role === role && member.bee_id).length;
  if (members.some(member => !member.bee_id)) return "Pick an agent for every member.";
  const keys = members.map(member => `${member.bee_id}/${member.role}`);
  if (new Set(keys).size !== keys.length) return "The same agent appears twice in the same role.";
  const allowed = PROTOCOLS.find(item => item.id === protocol)?.roles ?? [];
  const stray = members.find(member => !allowed.includes(member.role));
  if (stray) return `A ${ROLE_LABEL[stray.role]} doesn't take part in this kind of team.`;
  switch (protocol) {
    case "debate": return count("side_a") >= 1 && count("side_b") >= 1 && count("judge") === 1 ? "" : "A debate needs at least one Side A, one Side B and exactly one Judge.";
    case "red_team": return count("author") === 1 && count("critic") >= 1 ? "" : "A red team needs one Author and at least one Critic.";
    case "parallel_reconcile": return count("member") >= 2 && count("reconciler") === 1 ? "" : "Independent answers need at least two Members and one Reconciler.";
    case "review_board": return count("author") === 1 && count("reviewer") >= 2 ? "" : "A review board needs one Author and at least two Reviewers.";
  }
}

/** Starting members for a protocol: one slot per required role. */
export function startingMembers(protocol: Protocol): TeamMember[] {
  const roles: Record<Protocol, MemberRole[]> = {
    debate: ["side_a", "side_b", "judge"], red_team: ["author", "critic"],
    parallel_reconcile: ["member", "member", "reconciler"], review_board: ["author", "reviewer", "reviewer"],
  };
  return roles[protocol].map(role => ({ bee_id: "", role, stance: "" }));
}

export const listTeams = (request: Request) => request<{ teams: Team[] }>("/hive/teams");
export const getTeam = (request: Request, id: string) => request<Team>(`/hive/teams/${encodeURIComponent(id)}`);
export const createTeam = (request: Request, team: Partial<Team>) => request<{ id: string; rev: number }>("/hive/teams", team);
export const updateTeam = (request: Request, id: string, baseRev: number, patch: Partial<Team>) =>
  request<{ id: string; rev: number }>(`/hive/teams/${encodeURIComponent(id)}`, { base_rev: baseRev, patch }, "PUT");
export const deleteTeam = (request: Request, id: string) =>
  request<{ ok: boolean }>(`/hive/teams/${encodeURIComponent(id)}`, undefined, "DELETE");
export const startTeam = (request: Request, id: string, question: string) =>
  request<{ team_run_id: number; thread_id: number }>(`/hive/teams/${encodeURIComponent(id)}/start`, { question });
export const getTeamRun = (request: Request, id: number) => request<{ run: TeamRun; thread_id: number | null }>(`/hive/team-runs/${id}`);
export const cancelTeamRun = (request: Request, id: number) => request<{ status: TeamRunStatus }>(`/hive/team-runs/${id}/cancel`, {});
