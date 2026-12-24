import { useEffect, useState } from "react";

import type { PageProps } from "../lib/api";
import { date } from "../lib/format";
import { Link } from "../lib/router";
import { Button, Card, DataTable, Page, StatusMessage, type Column } from "../ui";
import { dateFormat } from "../lib/locale";

type Props = PageProps;

type Range = "today" | "week" | "month";
type AgendaEvent = {
  uid: string;
  summary: string | null;
  start: string | null;
  all_day?: boolean;
  location?: string | null;
};
type Agenda = { events?: AgendaEvent[]; message?: string };
type Reminder = { id: number; enabled: boolean; message: string; next_run_at: string };
type Watch = { id: number; status: string; title: string; last_result: string | null };
type Package = { id: number; label: string | null; carrier: string; number: string; status: string; eta: string | null };
type Suggestion = { id: number };

const ranges: readonly { id: Range; label: string }[] = [
  { id: "today", label: "Today" },
  { id: "week", label: "Week" },
  { id: "month", label: "Month" },
];

const day = dateFormat({ dateStyle: "medium" });
/** An all-day event says its start as a plain date, so read that at noon to keep its day. */
const momentOf = (value: string) =>
  /^\d{4}-\d{2}-\d{2}$/.test(value) ? new Date(`${value}T12:00:00`) : new Date(value);
const eventWhen = (event: AgendaEvent) => {
  if (!event.start) return "No time";
  const at = momentOf(event.start);
  return event.all_day ? day.format(at) : date.format(at);
};

const eventColumns: readonly Column<AgendaEvent>[] = [
  { key: "summary", header: "Event", render: row => <strong>{row.summary || "Untitled event"}</strong> },
  { key: "start", header: "When", render: eventWhen },
  { key: "location", header: "Where", render: row => row.location || "—" },
];

const reminderColumns: readonly Column<Reminder>[] = [
  { key: "message", header: "Reminder", render: row => <strong>{row.message}</strong> },
  { key: "next_run_at", header: "Next", render: row => date.format(new Date(row.next_run_at)) },
];

const watchColumns: readonly Column<Watch>[] = [
  { key: "title", header: "Watch", render: row => <strong>{row.title}</strong> },
  { key: "last_result", header: "Last result", render: row => row.last_result || "Waiting for its first run." },
];

const packageColumns: readonly Column<Package>[] = [
  { key: "label", header: "Package", render: row => <strong>{row.label || `${row.carrier} ${row.number}`}</strong> },
  { key: "eta", header: "Expected", render: row => (row.eta ? date.format(new Date(row.eta)) : row.status) },
];

export function TodayPage({ request, errors }: Props) {
  const [range, setRange] = useState<Range>("today");
  const [agenda, setAgenda] = useState<Agenda>();
  const [reminders, setReminders] = useState<Reminder[]>();
  const [watches, setWatches] = useState<Watch[]>();
  const [packages, setPackages] = useState<Package[]>();
  const [suggestions, setSuggestions] = useState<Suggestion[]>();

  useEffect(() => {
    let active = true;
    const load = <T,>(path: string, receive: (value: T) => void) =>
      void request<T>(path).then(value => { if (active) receive(value); })
        .catch(error => { if (active) errors(error); });
    load<Suggestion[]>("/me/memories?status=pending", setSuggestions);
    load<Reminder[]>("/me/schedules", rows => setReminders(rows.filter(row => row.enabled)
      .sort((a, b) => Date.parse(a.next_run_at) - Date.parse(b.next_run_at)).slice(0, 5)));
    load<Watch[]>("/me/watches", rows => setWatches(rows.filter(row => row.status === "active").slice(0, 5)));
    load<Package[]>("/me/packages", rows => setPackages(rows.filter(row =>
      !["delivered", "archived"].includes(row.status)).slice(0, 5)));
    return () => { active = false; };
  }, [request, errors]);

  useEffect(() => {
    let active = true;
    setAgenda(undefined);
    void request<Agenda>(`/me/calendar?range=${range}`).then(result => { if (active) setAgenda(result); })
      .catch(error => { if (active) errors(error); });
    return () => { active = false; };
  }, [range, request, errors]);

  const waiting = suggestions?.length ?? 0;
  return <Page title="Today">
    {waiting > 0 && <Card title="Suggestions" appliesTo="You"
      description="Memories Biflok learned that are waiting for your approval."
      actions={<Link to="/me/knowledge">See all →</Link>}>
      <p>{waiting === 1 ? "One suggestion to review." : `${waiting} suggestions to review.`}</p>
    </Card>}

    <Card title="Agenda" appliesTo="You" description="What is on your calendar."
      actions={ranges.map(option => <Button key={option.id} onClick={() => setRange(option.id)}
        variant={range === option.id ? "primary" : "secondary"}
        aria-pressed={range === option.id}>{option.label}</Button>)}>
      {agenda?.message
        ? <StatusMessage tone="warn">{agenda.message} <Link to="/me/accounts">Connect an account →</Link></StatusMessage>
        : <DataTable columns={eventColumns} rows={agenda?.events ?? []} rowKey={row => `${row.uid}-${row.start}`}
          loading={!agenda} empty="Nothing in this period." />}
    </Card>

    <Card title="Reminders" appliesTo="You" description="The next messages Biflok will send you."
      actions={<Link to="/planner/reminders">See all →</Link>}>
      <DataTable columns={reminderColumns} rows={reminders ?? []} rowKey={row => row.id}
        loading={!reminders} empty="No reminders coming up." />
    </Card>

    <Card title="Watches" appliesTo="You" description="Repeating checks that report what changed."
      actions={<Link to="/planner/watches">See all →</Link>}>
      <DataTable columns={watchColumns} rows={watches ?? []} rowKey={row => row.id}
        loading={!watches} empty="No active watches." />
    </Card>

    <Card title="Packages" appliesTo="You" description="The packages on their way to you."
      actions={<Link to="/planner/packages">See all →</Link>}>
      <DataTable columns={packageColumns} rows={packages ?? []} rowKey={row => row.id}
        loading={!packages} empty="No packages on their way." />
    </Card>
  </Page>;
}
