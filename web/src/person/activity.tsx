// P05d: what a person's turns did, and the messages still waiting to reach them. Both lists
// are read-only: the Planner and the delivery queue are where either is changed.
// Callers key these by person, because a scope change is a different person.
import { useEffect, useState } from "react";
import { capitalised, date, outcome, readable, traceSource } from "../lib/format";
import { Link } from "../lib/router";
import { Card, DataTable, type Column } from "../ui";
import { appliesTo, personPath, type PersonPanelProps } from "./scope";

type Turn = {
  id: number;
  turn_id: number | null;
  created_at: string;
  source: string;
  outcome: string;
  trust: string | null;
  satellite: string | null;
};

type Job = {
  id: number;
  kind: string;
  message: string;
  status: string;
  due_at: string;
  notify_status: string | null;
};

const when = (value: string | null) => value ? date.format(new Date(value)) : "—";

const turnColumns: readonly Column<Turn>[] = [
  { key: "created_at", header: "When", render: row => when(row.created_at) },
  { key: "where", header: "Where",
    render: row => row.satellite ? row.satellite.replaceAll("_", " ") : traceSource(row.source) },
  { key: "trust", header: "Trust", render: row => row.trust ? capitalised(row.trust) : "—" },
  { key: "outcome", header: "How it went", render: row => outcome(row.outcome) },
];

/** The person's own turns, newest first. */
export function ActivityList({ scope, request, errors }: PersonPanelProps) {
  const path = personPath(scope, "/activity");
  const [rows, setRows] = useState<Turn[]>();
  useEffect(() => {
    let active = true;
    void request<Turn[]>(path)
      .then(loaded => { if (active) setRows(loaded); })
      .catch(error => { if (active) errors(error); });
    return () => { active = false; };
  }, [path]);
  return <Card title="Activity" appliesTo={appliesTo(scope)}
    description="Recent turns, newest first, and how each one went.">
    <DataTable columns={turnColumns} rows={rows ?? []} rowKey={row => row.id} loading={!rows}
      empty="No turn has been kept for this person yet." />
  </Card>;
}

/** The messages queued for the person. Read-only: the Planner and the delivery queue own them. */
export function JobsList({ scope, request, errors }: PersonPanelProps) {
  const path = personPath(scope, "/jobs");
  const own = scope.kind === "me";
  const [rows, setRows] = useState<Job[]>();
  useEffect(() => {
    let active = true;
    void request<Job[]>(path)
      .then(loaded => { if (active) setRows(loaded); })
      .catch(error => { if (active) errors(error); });
    return () => { active = false; };
  }, [path]);
  const inPlanner = (job: Job) => own && ["reminder", "timer"].includes(job.kind);
  const columns: readonly Column<Job>[] = [
    { key: "due_at", header: "Due", render: row => when(row.due_at) },
    { key: "message", header: "Message",
      render: row => inPlanner(row) ? <Link to="/planner/reminders">{row.message}</Link> : row.message },
    { key: "kind", header: "Kind", render: row => capitalised(readable(row.kind)) },
    { key: "status", header: "Status",
      render: row => row.notify_status ? capitalised(row.notify_status) : capitalised(row.status) },
  ];
  return <Card title="Reminders" appliesTo={appliesTo(scope)}
    description="Messages Biflok will deliver to you, and whether they went out.">
    <DataTable columns={columns} rows={rows ?? []} rowKey={row => row.id} loading={!rows}
      empty="Nothing is waiting to be delivered." />
    {own && <p className="helper">A reminder opens in the Planner, where it can be changed.</p>}
  </Card>;
}

/** Both lists, for "My assistant › Activity". */
export function ActivityPanels(props: PersonPanelProps) {
  return <>
    <ActivityList {...props} />
    <JobsList {...props} />
  </>;
}
