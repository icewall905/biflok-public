// Memory › Review: the suggestions waiting for approval, and what was learned lately.
import { useEffect, useState } from "react";
import type { PageProps } from "../../lib/api";
import { Link } from "../../lib/router";
import { Badge, Button, Card, EmptyState, Page, StatusMessage, Tabs } from "../../ui";
import { TurnLink } from "./turn-link";
import { dateTime } from "../../lib/locale";

export type InboxMemory = {
  id: number;
  person: string;
  scope: "person" | "household";
  display_name: string | null;
  content: string;
  status: "active" | "pending" | "rejected" | "forgotten";
  source: string;
  source_turn_id: string | null;
  sensitivity: string;
  updated_at: string;
  turn: number | null;
};

export const memoryTabs = [
  { id: "memory", label: "Review", to: "/memory" },
  { id: "memory.household", label: "Household", to: "/memory/household" },
  { id: "memory.audit", label: "Audit", to: "/memory/audit" },
] as const;

const who = (row: InboxMemory) => row.scope === "household" ? "Household" : row.display_name ?? row.person;

export function MemoryReviewPage({ request, errors }: PageProps) {
  const [rows, setRows] = useState<InboxMemory[]>();
  const [problem, setProblem] = useState("");
  const refresh = () => request<InboxMemory[]>("/people/memory-inbox").then(setRows);
  useEffect(() => { void refresh().catch(errors); }, [request]);
  const pending = rows?.filter(row => row.status === "pending") ?? [];
  const learned = rows?.filter(row => row.source === "learned" && row.status === "active" && row.scope === "person") ?? [];

  function decide(row: InboxMemory, action: "approve" | "reject") {
    setProblem("");
    const key = row.scope === "household" ? "household" : row.person;
    void request(`/people/${key}/memories/${action}`, { memory_id: row.id, updated_at: row.updated_at })
      .then(refresh)
      .catch(error => {
        if ((error as { status?: number }).status === 409) setProblem("That memory changed. The list is reloading.");
        else errors(error);
        void refresh().catch(errors);
      });
  }

  return <Page title="Memory" actions={
    <Link className="secondary" to="/settings/memory">Memory settings</Link>
  }>
    <Tabs tabs={memoryTabs} active="memory" />
    {problem && <StatusMessage tone="error">{problem}</StatusMessage>}
    <Card title="Suggestions" appliesTo="Whole household"
      description="A memory waiting for approval. Approving lets replies use it; rejecting keeps it out without deleting anything.">
      {rows === undefined
        ? <StatusMessage tone="info">Loading memories…</StatusMessage>
        : pending.length
          ? <ul className="memory-list">{pending.map(row => <li key={row.id} className="memory-card">
            <p className="memory-meta">
              <Badge tone="info">{who(row)}</Badge>
              {row.sensitivity === "private" && <Badge tone="warn">Private</Badge>}
              <TurnLink turn={row.turn} />
            </p>
            <p className="memory-content">{row.content}</p>
            <div className="button-line">
              <Button variant="primary" onClick={() => decide(row, "approve")}>Approve</Button>
              <Button onClick={() => decide(row, "reject")}>Reject</Button>
            </div>
          </li>)}</ul>
          : <EmptyState title="No suggestions to review">
            Biflok adds a suggestion here when it learns something worth keeping. Nothing waits on you now.
          </EmptyState>}
    </Card>
    <Card title="Recently learned" appliesTo="Whole household"
      description="What Biflok worked out by itself in the last week. Anything wrong can be corrected in the person's Memories or in Audit.">
      {learned.length
        ? <ul className="memory-list">{learned.map(row => <li key={row.id} className="memory-card">
          <p className="memory-meta">
            <Badge tone="info">{who(row)}</Badge>
            <time dateTime={row.updated_at}>{dateTime(row.updated_at)}</time>
            <TurnLink turn={row.turn} />
          </p>
          <p className="memory-content">{row.content}</p>
          {row.scope === "person" && <div className="button-line">
            <Link className="secondary" to={`/people/${row.person}/memories`}>Open {who(row)}</Link>
          </div>}
        </li>)}</ul>
        : <p className="helper">{rows ? "Nothing new was learned this week." : "Loading recent memories…"}</p>}
    </Card>
  </Page>;
}
