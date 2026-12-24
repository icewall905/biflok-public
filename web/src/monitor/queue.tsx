// Monitoring › Delivery queue: everything scheduled to happen later, and whether it was delivered.
import { useEffect, useRef, useState, type FormEvent, type ReactNode } from "react";
import { APIError, api, query } from "../lib/api";
import { date } from "../lib/format";
import type { Job, JobKind, JobOwner } from "../lib/types";
import { Badge, Button, Card, ConfirmButton, DataTable, Field, Page, SelectField, StatusMessage, TextField,
  type Column } from "../ui";
import { emptyJob, jobKindLabel, jobKinds, jobPageSize, jobStates, localDateTime, Notified, notifyLabels } from "./jobs";

type QueueFilters = {
  owner: string;
  kind: string;
  status: string;
  search: string;
  notify: string;
  dueScope: string;
  dueFrom: string;
  dueUntil: string;
};

const emptyQueueFilters: QueueFilters = {
  owner: "", kind: "", status: "", search: "", notify: "", dueScope: "", dueFrom: "", dueUntil: "",
};

type Bulk = { selected: number[]; unavailable: number[] };
type Delay = { delivered: number; mean_seconds: number | null; p95_seconds: number | null };
type Summary = { pending: number; overdue: number; delivered: number; cancelled: number };

const selectionLimit = 50;

const seconds = (value: number | null | undefined) => value == null ? "—"
  : value >= 90 ? `${(value / 60).toFixed(1)} min` : `${value.toFixed(1)} s`;

function pending(job: Job) {
  return job.status === "queued" || job.status === "leased";
}

/** Notified, due status and the due range narrow the jobs already loaded. */
export function narrowJobs(jobs: readonly Job[], filters: QueueFilters, now: number): Job[] {
  const from = filters.dueFrom ? new Date(filters.dueFrom) : null;
  const until = filters.dueUntil ? new Date(filters.dueUntil) : null;
  return jobs.filter(job => {
    if (filters.notify && job.notify_status !== filters.notify) return false;
    if (filters.dueScope && !pending(job)) return false;
    if (filters.dueScope === "overdue" && Date.parse(job.due_at) >= now) return false;
    if (filters.dueScope === "upcoming" && Date.parse(job.due_at) < now) return false;
    if (from && Date.parse(job.due_at) < from.getTime()) return false;
    if (until && Date.parse(job.due_at) >= until.getTime()) return false;
    return true;
  });
}

function jobColumns(now: number, select: (row: Job) => ReactNode | null): Column<Job>[] {
  return [
    { key: "select", header: "Select", text: () => "", render: row => select(row) },
    { key: "kind", header: "Job", text: row => jobKindLabel(row.kind), render: row => jobKindLabel(row.kind) },
    { key: "status", header: "State", text: row => jobStates[row.status], render: row => <>
      {jobStates[row.status]}
      {pending(row) && Date.parse(row.due_at) < now && <Badge tone="warn">Overdue</Badge>}
    </> },
    { key: "message", header: "Message", text: row => row.message,
      render: row => <span title={row.message}>{row.message.length > 90
        ? `${row.message.slice(0, 90)}…` : row.message}</span> },
    { key: "due", header: "Due", text: row => row.due_at,
      render: row => <time dateTime={row.due_at}>{date.format(new Date(row.due_at))}</time> },
    { key: "notify", header: "Notified", text: row => row.notify_status ?? "—",
      render: row => <Notified job={row} /> },
    { key: "delivered", header: "Delivered", text: row => row.delivered_at ?? "—",
      render: row => row.delivered_at
        ? <time dateTime={row.delivered_at}>{date.format(new Date(row.delivered_at))}</time> : "—" },
  ];
}

export function QueuePage({ username, errors }: { username: string; errors: (error: unknown) => void }) {
  const [draft, setDraft] = useState(emptyQueueFilters);
  const [applied, setApplied] = useState(emptyQueueFilters);
  const [rows, setRows] = useState<Job[]>();
  const [owners, setOwners] = useState<JobOwner[]>([]);
  const [summary, setSummary] = useState<Summary>();
  const [delay, setDelay] = useState<Delay>();
  const [more, setMore] = useState(false);
  const [now, setNow] = useState(Date.now);
  const [selected, setSelected] = useState<number[]>([]);
  const [preview, setPreview] = useState<Bulk>();
  const [job, setJob] = useState(emptyJob);
  const [shortcut, setShortcut] = useState<string>();
  const [editing, setEditing] = useState<number>();
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState("");
  const [notice, setNotice] = useState("");
  const retry = useRef<{ payload: string; key: string }>(null);

  const mine = applied.owner === "" || applied.owner === username;

  function report(error: unknown) {
    if (error instanceof APIError && error.status === 401) errors(error);
    else setProblem((error as Error).message);
  }

  async function readPage(filters: QueueFilters, before?: number) {
    const params: Record<string, string | number> = { limit: jobPageSize + 1 };
    if (filters.owner) params.owner = filters.owner;
    if (filters.kind) params.kind = filters.kind;
    if (filters.status) params.status = filters.status;
    const search = filters.search.trim();
    if (search) params.search = search;
    if (before !== undefined) params.before = before;
    const page = await api<Job[]>("/jobs" + query(params));
    setMore(page.length > jobPageSize);
    setRows(current => [...(before === undefined ? [] : current ?? []), ...page.slice(0, jobPageSize)]);
  }

  async function refresh(filters = applied) {
    setBusy(true);
    setProblem("");
    try {
      setSelected([]);
      setPreview(undefined);
      setMore(false);
      setRows(undefined);
      setSummary(undefined);
      setDelay(undefined);
      const owner = query({ owner: filters.owner || username });
      const [, counts, inventory, latency] = await Promise.all([
        readPage(filters),
        api<Summary>("/jobs/summary" + owner),
        api<{ owners: JobOwner[] }>("/jobs/owners"),
        api<Delay>("/workbench/jobs/delivery" + owner),
      ]);
      setSummary(counts);
      setOwners(inventory.owners.filter(owner => owner.owner !== username));
      setDelay(latency);
      setNow(Date.now());
    } finally { setBusy(false); }
  }

  useEffect(() => { void refresh(applied).catch(report); }, [applied]);
  useEffect(() => {
    const clock = window.setInterval(() => setNow(Date.now()), 30_000);
    return () => window.clearInterval(clock);
  }, []);

  async function loadOlder() {
    const last = rows?.at(-1);
    if (!last || !more || busy) return;
    setBusy(true);
    setProblem("");
    try { await readPage(applied, last.id); } catch (error) { report(error); } finally { setBusy(false); }
  }

  async function change(path: string, payload: object, message: string, done?: () => void) {
    setBusy(true);
    setProblem("");
    setNotice("");
    try {
      await api<Job>(path, payload);
      done?.();
      setNotice(message);
      await refresh();
    } catch (error) { report(error); } finally { setBusy(false); }
  }

  async function cancelMany(confirm: boolean) {
    setBusy(true);
    setProblem("");
    setNotice("");
    try {
      const result = await api<Bulk>(`/workbench/jobs/cancel${query({ preview: String(!confirm) })}`,
        { ids: confirm ? preview?.selected ?? [] : selected });
      if (!confirm) setPreview(result);
      else {
        setNotice(`Canceled ${result.selected.length} jobs. Unavailable: ${result.unavailable.length}.`);
        setPreview(undefined);
        setSelected([]);
        await refresh();
      }
    } catch (error) { report(error); } finally { setBusy(false); }
  }

  function clearDraft() {
    setEditing(undefined);
    setJob(emptyJob);
    setShortcut(undefined);
    retry.current = null;
  }

  function schedule(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy || !mine) return;
    const due = new Date(shortcut ?? job.due_at);
    if (!Number.isFinite(due.getTime())) {
      setProblem("Enter a valid due date and time.");
      return;
    }
    const due_at = due.toISOString();
    if (editing !== undefined) {
      void change(`/jobs/${editing}/reschedule`, { due_at }, "Job rescheduled.", clearDraft);
      return;
    }
    const payload = { kind: job.kind, message: job.message.trim(), due_at };
    const fingerprint = JSON.stringify(payload);
    if (retry.current?.payload !== fingerprint) retry.current = { payload: fingerprint, key: crypto.randomUUID() };
    void change("/jobs", { ...payload, idempotency_key: retry.current.key }, "Job scheduled.", clearDraft);
  }

  const selectable = (row: Job) => mine && pending(row);
  const columns = jobColumns(now, row => selectable(row) ? <input type="checkbox"
    checked={selected.includes(row.id)} aria-label={`Select job ${row.id}`}
    disabled={busy || (!selected.includes(row.id) && selected.length >= selectionLimit)}
    onChange={event => {
      setPreview(undefined);
      setSelected(event.target.checked ? [...selected, row.id] : selected.filter(id => id !== row.id));
    }} /> : null);
  const csvColumns = columns.filter(column => column.key !== "select");
  const shown = narrowJobs(rows ?? [], applied, now);
  const narrowed = Boolean(applied.notify || applied.dueScope || applied.dueFrom || applied.dueUntil);

  return <Page title="Delivery queue" actions={
    <Button variant="secondary" busy={busy} onClick={() => void refresh()}>Refresh</Button>
  }>
    {problem && <StatusMessage tone="error">{problem}</StatusMessage>}
    {notice && <StatusMessage tone="ok">{notice}</StatusMessage>}
    <Card title={editing === undefined ? "Schedule a delivery" : `Reschedule job #${editing}`}
      description="A delivery that comes due lands in the Biflok inbox and goes to the person's channels.">
      {!mine ? <p className="helper">Select My jobs to schedule, reschedule or cancel.</p>
        : <form onSubmit={schedule}>
          <div className="workbench-filters">
            <SelectField label="Kind" value={job.kind} disabled={busy || editing !== undefined}
              options={Object.entries(jobKinds).map(([value, label]) => ({ value, label }))}
              onChange={kind => setJob({ ...job, kind: kind as JobKind })} />
            <TextField label="Message" value={job.message} maxLength={1000} required
              disabled={busy || editing !== undefined}
              onChange={message => setJob({ ...job, message })} />
            <Field label="Due time">
              <input type="datetime-local" value={job.due_at} required disabled={busy}
                onChange={event => { setShortcut(undefined); setJob({ ...job, due_at: event.target.value }); }} />
            </Field>
          </div>
          <div className="button-line" aria-label="Due time shortcuts">
            {[5, 15, 30, 60].map(minutes => <Button key={minutes} variant="secondary" disabled={busy}
              onClick={() => {
                const due = new Date(Date.now() + minutes * 60_000).toISOString();
                setShortcut(due);
                setJob({ ...job, due_at: localDateTime(due) });
              }}>In {minutes} min</Button>)}
          </div>
          <div className="button-line">
            <Button variant="primary" type="submit" busy={busy} disabled={!job.due_at || !job.message.trim()}>
              {editing === undefined ? "Schedule" : "Save due time"}
            </Button>
            {editing !== undefined && <Button variant="secondary" disabled={busy} onClick={clearDraft}>
              Discard edit</Button>}
          </div>
        </form>}
    </Card>

    <Card title="Delivery queue" description="Newest first, with what was delivered to whose phone or speaker."
      actions={rows ? <Badge>{shown.length} shown</Badge> : undefined}>
      <form className="workbench-filters" onSubmit={(event: FormEvent) => { event.preventDefault(); setApplied({ ...draft }); }}>
        <SelectField label="Person" value={draft.owner}
          options={[{ value: "", label: "My jobs" },
            ...owners.map(owner => ({ value: owner.owner, label: `${owner.owner} · ${owner.jobs}` }))]}
          onChange={owner => setDraft({ ...draft, owner })} />
        <SelectField label="Kind" value={draft.kind}
          options={[{ value: "", label: "All kinds" }, ...Object.entries(jobKinds).map(([value, label]) => ({ value, label }))]}
          onChange={kind => setDraft({ ...draft, kind })} />
        <SelectField label="State" value={draft.status}
          options={[{ value: "", label: "All states" }, ...Object.entries(jobStates).map(([value, label]) => ({ value, label }))]}
          onChange={status => setDraft({ ...draft, status })} />
        <TextField label="Search messages" value={draft.search} maxLength={120}
          onChange={search => setDraft({ ...draft, search })} />
        <SelectField label="Notified" value={draft.notify}
          options={[{ value: "", label: "Any" }, ...Object.entries(notifyLabels).map(([value, label]) => ({ value, label }))]}
          onChange={notify => setDraft({ ...draft, notify })} />
        <SelectField label="Due status" value={draft.dueScope} options={[{ value: "", label: "All" },
          { value: "overdue", label: "Overdue" }, { value: "upcoming", label: "Upcoming" }]}
          onChange={dueScope => setDraft({ ...draft, dueScope })} />
        <Field label="Due from">
          <input type="datetime-local" value={draft.dueFrom}
            onChange={event => setDraft({ ...draft, dueFrom: event.target.value })} />
        </Field>
        <Field label="Due before">
          <input type="datetime-local" value={draft.dueUntil}
            onChange={event => setDraft({ ...draft, dueUntil: event.target.value })} />
        </Field>
        <div className="button-line">
          <Button variant="primary" type="submit" busy={busy} disabled={busy}>Apply filters</Button>
          <Button variant="secondary" disabled={busy}
            onClick={() => { setDraft(emptyQueueFilters); setApplied(emptyQueueFilters); }}>Clear filters</Button>
        </div>
      </form>
      <p className="helper">Owner, kind, state and the message search run on the server; notified, due status and
        the due range narrow the jobs already loaded.</p>
      {summary && <dl className="job-overview" aria-label="Delivery queue totals">
        <div><dt>Pending</dt><dd>{summary.pending}</dd></div>
        <div><dt>Overdue</dt><dd>{summary.overdue}</dd></div>
        <div><dt>Delivered</dt><dd>{summary.delivered}</dd></div>
        <div><dt>Canceled</dt><dd>{summary.cancelled}</dd></div>
      </dl>}
      {mine && <div className="button-line">
        <Button variant="secondary" busy={busy} disabled={!selected.length || busy}
          onClick={() => void cancelMany(false)}>Review cancellation ({selected.length})</Button>
        {selected.length > 0 && <Button variant="link" disabled={busy} onClick={() => setSelected([])}>
          Clear selection</Button>}
      </div>}
      {!mine && <p className="helper">Another person's jobs can be canceled one at a time, not in bulk.</p>}
      {preview && <section className="workbench-detail">
        <p>{preview.selected.length} jobs can be canceled. {preview.unavailable.length} unavailable.</p>
        <div className="button-line">
          <Button variant="danger" busy={busy} disabled={!preview.selected.length || busy}
            onClick={() => void cancelMany(true)}>Cancel {preview.selected.length} jobs</Button>
          <Button variant="secondary" disabled={busy} onClick={() => setPreview(undefined)}>Keep jobs</Button>
        </div>
      </section>}
      <DataTable columns={columns} rows={shown} rowKey={row => row.id} loading={busy && !rows}
        csv={{ name: "biflok-jobs", columns: csvColumns }}
        empty={problem ? "The jobs could not be loaded."
          : narrowed && rows?.length ? "No loaded job matches these filters."
            : applied.search || applied.kind || applied.status ? "No job matches these filters." : "No jobs yet."}
        actions={row => <>
          {pending(row) && mine && row.kind !== "mail_alert" && <Button variant="secondary" disabled={busy} onClick={() => {
            setEditing(row.id);
            setShortcut(undefined);
            setJob({ kind: row.kind as JobKind, message: row.message, due_at: localDateTime(row.due_at) });
          }}>Reschedule</Button>}
          {pending(row) && mine && <ConfirmButton confirmLabel="Cancel it" busy={busy}
            onConfirm={() => void change(`/jobs/${row.id}/cancel`, {}, "Job canceled.",
              editing === row.id ? clearDraft : undefined)}>Cancel</ConfirmButton>}
        </>} />
      {rows && more && <div className="button-line">
        <Button variant="secondary" busy={busy} disabled={busy} onClick={() => void loadOlder()}>Load older jobs</Button>
      </div>}
      {rows && rows.length > 0 && <p className="helper">Download CSV writes the rows shown above.</p>}
    </Card>

    <Card title="Delivery delay" description="How long after its due time a job reached the inbox."
      actions={delay && <Badge tone={delay.mean_seconds != null && delay.mean_seconds > 60 ? "warn" : "muted"}>
        {delay.delivered} delivered</Badge>}>
      {delay ? <dl className="workbench-stats">
        <div><dt>Delivered jobs</dt><dd>{delay.delivered}</dd></div>
        <div><dt>Mean delay</dt><dd>{seconds(delay.mean_seconds)}</dd></div>
        <div><dt>p95 delay</dt><dd>{seconds(delay.p95_seconds)}</dd></div>
      </dl> : <p className="helper" role="status">Reading delivery times…</p>}
      <p className="helper">{applied.owner
        ? `Times for ${applied.owner}'s delivered jobs.`
        : "Times for your delivered jobs."}</p>
    </Card>
  </Page>;
}
