import { useEffect, useState, type FormEvent } from "react";

import type { PageProps } from "../../lib/api";
import { date } from "../../lib/format";
import { Link } from "../../lib/router";
import type { Job } from "../../lib/types";
import {
  Button, Card, ConfirmButton, DataTable, Field, RepeatPicker, SelectField, StatusMessage, TextField, WhenField,
  customPreset, presetFor, repeatRule, type Column, type ParsedWhen, type RepeatValue,
} from "../../ui";

type Channel = "phone" | "speaker" | "matrix" | "console";
type Schedule = {
  id: number;
  calendar_managed?: boolean;
  title: string;
  message: string;
  rrule: string | null;
  repeats: string | null;
  next_run_at: string;
  channel: Channel | null;
  area_id: string | null;
  enabled: boolean;
  paused_until: string | null;
  echo: string;
};
type Plan = { routes: { source: string; label: string }[] };

const channels = [
  { value: "", label: "Person default" },
  { value: "phone", label: "Phone" },
  { value: "speaker", label: "Speaker" },
  { value: "matrix", label: "Matrix" },
  { value: "console", label: "Console" },
];
const channelName = (channel: Channel | null) =>
  channels.find(option => option.value === (channel ?? ""))?.label ?? channel;

type Draft = {
  message: string;
  phrase: string;
  when: string;
  repeat: RepeatValue;
  channel: string;
  area: string;
};
const blank: Draft = {
  message: "", phrase: "", when: "", repeat: { preset: "none", custom: "" }, channel: "", area: "",
};
const draftOf = (schedule: Schedule): Draft => ({
  message: schedule.message,
  phrase: "",
  when: new Date(schedule.next_run_at).toISOString(),
  repeat: { preset: presetFor(schedule.rrule), custom: schedule.rrule ?? "" },
  channel: schedule.channel ?? "",
  area: schedule.area_id ?? "",
});

const paused = (schedule: Schedule) =>
  schedule.paused_until !== null && new Date(schedule.paused_until) > new Date()
    ? new Date(schedule.paused_until) : null;
const state = (schedule: Schedule) => {
  const hold = paused(schedule);
  if (hold) return `Paused until ${date.format(hold)}`;
  if (schedule.enabled) return "On";
  return new Date(schedule.next_run_at) > new Date() ? "Off" : "Finished";
};

/** The way Biflok would reach you today, as the delivery code itself answers it. */
const deliveredVia = (plan?: Plan) =>
  plan?.routes.find(route => route.source === "default")?.label ?? "your channels, in priority order";

const columns: readonly Column<Schedule>[] = [
  { key: "message", header: "Reminder", render: row => <>
    <strong>{row.message}</strong>
    {row.title !== row.message && <small className="field-hint">{row.title}</small>}
  </> },
  { key: "next_run_at", header: "Next (your local time)",
    render: row => date.format(new Date(row.next_run_at)) },
  { key: "repeats", header: "Repeats", render: row => row.repeats || "Once" },
  { key: "channel", header: "Delivered via",
    render: row => (row.calendar_managed ? "Calendar alarm" : channelName(row.channel)) },
  { key: "state", header: "State",
    render: row => (row.calendar_managed ? "Managed by calendar" : state(row)) },
];


type Delivery = Pick<Job, "id" | "kind" | "message" | "status" | "due_at" | "delivered_at" |
  "notify_status" | "notified_at"> & {
  notify_kind: string | null;
  acknowledged_at: string | null;
  speaker_prompt_until: string | null;
  speaker_fallback_at: string | null;
  snoozed_due_at?: string;
  snoozed_status?: Job["status"];
};
type Snoozed = { due_at: string; status: Job["status"] };

const deliveryDestinations: Readonly<Record<string, string>> = {
  ha_notify: "phone", speaker_area: "speaker", matrix: "Matrix", ntfy: "ntfy", gotify: "Gotify",
  desktop: "Desktop Bee",
};

function notificationLabel(row: Delivery) {
  const destination = row.notify_kind ? deliveryDestinations[row.notify_kind] : undefined;
  if (row.acknowledged_at && (!row.notify_status || row.notify_status === "pending")) {
    return "Marked received";
  }
  switch (row.notify_status) {
    case "pending": return "Notification pending";
    case "sent":
      if (row.notify_kind === "console") return "Inbox only";
      return destination ? `Sent via ${destination}` : "Notification sent";
    case "failed": return destination ? `Notification failed via ${destination}` : "Notification failed";
    case "uncertain": return "Notification outcome unknown";
    case "skipped": return row.speaker_prompt_until ? "No personal notification sent" : "Inbox only";
    default: return "No notification recorded";
  }
}

const deliveryColumns: readonly Column<Delivery>[] = [
  { key: "message", header: "Reminder or timer", render: row => <>
    <strong>{row.message}</strong>
    {row.snoozed_due_at && <small className="field-hint">
      {row.snoozed_status === "cancelled" ? "Snooze cancelled" :
        `Snoozed for ${date.format(new Date(row.snoozed_due_at))}`}
    </small>}
  </> },
  { key: "due_at", header: "Due", render: row => date.format(new Date(row.due_at)) },
  { key: "delivered_at", header: "Inbox", render: row => {
    if (row.delivered_at) return date.format(new Date(row.delivered_at));
    if (row.status === "cancelled") return "Cancelled";
    return row.status === "leased" ? "Processing" : "Waiting";
  } },
  { key: "notify_status", header: "Notification", render: row => <>
    {notificationLabel(row)}
    {row.notified_at && <small className="field-hint">{date.format(new Date(row.notified_at))}</small>}
    {row.acknowledged_at ? (
      <small className="field-hint">Acknowledged {date.format(new Date(row.acknowledged_at))}</small>
    ) : row.speaker_prompt_until && (
      <small className="field-hint">{new Date(row.speaker_prompt_until).getTime() > Date.now()
        ? "Waiting for a speaker reply" : "No speaker confirmation"}</small>
    )}
    {row.speaker_fallback_at && <small className="field-hint">Speaker fallback attempted</small>}
  </> },
];

function DeliveryHistory({ request, errors }: PageProps) {
  const [rows, setRows] = useState<Delivery[]>();
  const [loading, setLoading] = useState(true);
  const [failed, setFailed] = useState(false);
  const [revision, setRevision] = useState(0);
  const [action, setAction] = useState<{ id: number; kind: "snooze" | "acknowledge" }>();
  const [notice, setNotice] = useState("");

  function snooze(row: Delivery) {
    setAction({ id: row.id, kind: "snooze" });
    setNotice("");
    void request<Snoozed>(`/me/jobs/${row.id}/snooze`, { minutes: 10 }).then(result => {
      setRows(current => current?.map(item => item.id === row.id ? {
        ...item, snoozed_due_at: result.due_at, snoozed_status: result.status,
      } : item));
      setNotice(result.status === "cancelled" ? "The previous snooze was cancelled." :
        `Reminder snoozed for ${date.format(new Date(result.due_at))}.`);
    }).catch(errors).finally(() => setAction(undefined));
  }

  function acknowledge(row: Delivery) {
    setAction({ id: row.id, kind: "acknowledge" });
    setNotice("");
    void request<{ acknowledged_at: string }>(`/me/jobs/${row.id}/acknowledge`, {}).then(result => {
      setRows(current => current?.map(item => item.id === row.id ? {
        ...item, acknowledged_at: result.acknowledged_at,
      } : item));
      setNotice("Marked as received.");
    }).catch(errors).finally(() => setAction(undefined));
  }

  useEffect(() => {
    let active = true;
    setLoading(true);
    setFailed(false);
    void request<Delivery[]>("/me/jobs?history=true").then(items => {
      if (active) setRows(items);
    }).catch(error => {
      if (!active) return;
      setFailed(true);
      errors(error);
    }).finally(() => {
      if (active) setLoading(false);
    });
    return () => { active = false; };
  }, [request, revision]);

  return <Card title="Delivery history" appliesTo="You"
    description="Recent reminders and timers. A sent notification records Biflok's handoff to the channel."
    actions={<Button busy={loading} onClick={() => setRevision(value => value + 1)}>Refresh</Button>}>
    {failed && <StatusMessage tone="warn">Delivery history could not be refreshed.</StatusMessage>}
    {notice && <StatusMessage tone="ok">{notice}</StatusMessage>}
    {(!failed || rows) && <DataTable columns={deliveryColumns} rows={rows ?? []} rowKey={row => row.id}
      actions={row => row.status !== "delivered" ? null : <>
        {!row.acknowledged_at && <Button variant="link"
          busy={action?.id === row.id && action.kind === "acknowledge"}
          disabled={loading || action !== undefined} onClick={() => acknowledge(row)}>Mark received</Button>}
        {row.kind === "reminder" && !row.snoozed_due_at && <Button variant="link"
          busy={action?.id === row.id && action.kind === "snooze"}
          disabled={loading || action !== undefined} onClick={() => snooze(row)}>Snooze 10 min</Button>}
      </>}
      loading={loading && !rows} empty="No reminders or timers have come due yet." />}
  </Card>;
}

export function RemindersPage({ request, errors }: PageProps) {
  const [schedules, setSchedules] = useState<Schedule[]>();
  const [plan, setPlan] = useState<Plan>();
  const [draft, setDraft] = useState<Draft>(blank);
  const [editing, setEditing] = useState<number>();
  const [saving, setSaving] = useState(false);
  const [busy, setBusy] = useState("");
  const [notice, setNotice] = useState("");
  const [problem, setProblem] = useState("");

  const refresh = () => request<Schedule[]>("/me/schedules").then(setSchedules);
  useEffect(() => {
    void request<Plan>("/me/channels/plan").then(setPlan).catch(errors);
    void refresh().catch(errors);
  }, [request]);

  const update = (changes: Partial<Draft>) => setDraft(current => ({ ...current, ...changes }));
  const locked = saving || !!busy;
  const reset = () => { setEditing(undefined); setDraft(blank); setNotice(""); setProblem(""); };

  function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const message = draft.message.trim();
    const when = draft.when || draft.phrase.trim();
    const repeat = repeatRule(draft.repeat);
    if (!message) {
      setProblem("Say what the reminder should tell you.");
      return;
    }
    if (!when) {
      setProblem("Say when this reminder should fire, or pick a date and time.");
      return;
    }
    if (draft.repeat.preset === customPreset && !repeat) {
      setProblem("Describe how often this repeats, or choose Does not repeat.");
      return;
    }
    const body = { message, when, repeat, channel: draft.channel, area_id: draft.area.trim() || null };
    setSaving(true);
    setProblem("");
    setNotice("");
    const sent = editing === undefined
      ? request<Schedule>("/me/schedules", body)
      : request<Schedule>(`/me/schedules/${editing}`, body, "PATCH");
    void sent.then(result => {
      reset();
      setNotice(result.echo);
      return refresh();
    }).catch(errors).finally(() => setSaving(false));
  }

  function act(id: number, action: "pause" | "resume" | "run-now") {
    setBusy(`${action}-${id}`);
    setNotice("");
    setProblem("");
    void request<{ echo: string }>(`/me/schedules/${id}/${action}`, {})
      .then(result => { setNotice(result.echo); return refresh(); })
      .catch(errors)
      .finally(() => setBusy(""));
  }

  function remove(id: number) {
    setBusy(`delete-${id}`);
    setNotice("");
    setProblem("");
    void request(`/me/schedules/${id}`, {}, "DELETE").then(() => {
      if (editing === id) reset();
      setNotice("Reminder deleted.");
      return refresh();
    }).catch(errors).finally(() => setBusy(""));
  }

  const actions = (schedule: Schedule) => <>
    <Button variant="link" disabled={locked} onClick={() => {
      setEditing(schedule.id);
      setDraft(draftOf(schedule));
      setNotice("");
      setProblem("");
    }}>Edit</Button>
    {!schedule.calendar_managed && <>
      {paused(schedule) || !schedule.enabled
        ? <Button variant="link" disabled={locked} busy={busy === `resume-${schedule.id}`}
          onClick={() => act(schedule.id, "resume")}>Resume</Button>
        : <Button variant="link" disabled={locked} busy={busy === `pause-${schedule.id}`}
          onClick={() => act(schedule.id, "pause")}>Pause</Button>}
      <Button variant="link" disabled={locked} busy={busy === `run-now-${schedule.id}`}
        onClick={() => act(schedule.id, "run-now")}>Send now</Button>
      <ConfirmButton variant="link" onConfirm={() => remove(schedule.id)} busy={busy === `delete-${schedule.id}`}
        confirmLabel="Delete reminder">Delete</ConfirmButton>
    </>}
  </>;

  return <>
    <Card title="Your reminders" appliesTo="You"
      description="Everything Biflok will tell you, and when."
      actions={editing !== undefined && <Button onClick={reset}>New reminder</Button>}>
      <p className="helper">Delivered via {deliveredVia(plan)}. <Link to="/me/notifications">Change →</Link></p>
      {notice && <StatusMessage tone="ok">{notice}</StatusMessage>}
      <DataTable columns={columns} rows={schedules ?? []} rowKey={row => row.id}
        actions={actions} loading={!schedules} empty="No reminders yet. Create one below, or ask Biflok by voice." />
    </Card>

    <Card title={editing !== undefined ? "Edit reminder" : "New reminder"} appliesTo="You"
      description="A message Biflok sends you once, or on a repeat.">
      <form onSubmit={save}>
        {problem && <StatusMessage tone="warn">{problem}</StatusMessage>}
        <Field label="Reminder" hint="What it should say when it reaches you.">
          <textarea rows={2} required maxLength={1000} value={draft.message} disabled={saving}
            placeholder="Take the bins out"
            onChange={event => update({ message: event.target.value })} />
        </Field>
        <WhenField value={draft} disabled={saving}
          onChange={patch => setDraft(current => ({
            ...current,
            phrase: patch.phrase ?? current.phrase,
            when: patch.when ?? current.when,
            repeat: {
              preset: patch.preset ?? current.repeat.preset,
              custom: patch.custom ?? current.repeat.custom,
            },
          }))}
          parse={text => request<ParsedWhen>(`/me/parse-when?text=${encodeURIComponent(text)}`)} />
        <RepeatPicker value={draft.repeat} disabled={saving}
          onChange={repeat => update({ repeat })} />
        <SelectField label="Delivered via" value={draft.channel} disabled={saving} options={channels}
          hint="Person default follows the order in Notifications."
          onChange={channel => update({ channel })} />
        <TextField label="Area" value={draft.area} maxLength={80} disabled={saving} placeholder="office"
          hint="Optional. The room whose speaker should say it."
          onChange={area => update({ area })} />
        <div className="button-line">
          <Button variant="primary" type="submit" busy={saving}>
            {editing !== undefined ? "Save reminder" : "Create reminder"}
          </Button>
          {editing !== undefined && <Button disabled={saving} onClick={reset}>Cancel</Button>}
        </div>
      </form>
    </Card>
    <DeliveryHistory request={request} errors={errors} />
  </>;
}
