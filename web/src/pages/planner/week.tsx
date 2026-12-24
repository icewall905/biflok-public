// Week: the household's week on one page. It is off until an administrator turns it on and each adult joins.
import { useEffect, useState } from "react";

import type { PageProps, Request } from "../../lib/api";
import { problemOf } from "../../lib/automations";
import { dateOnly } from "../../lib/locale";
import {
  addDays, choiceLabel, clock, dinnerWords, dutyToForm, dutyWords, emptyDuty, eventWords, formToDuty, mondayOf,
  needsSomebody, questionWords, ruleWords, WEEKDAY_NAMES, WEEKDAYS,
  type Choice, type Duty, type DutyDay, type DutyForm, type Person, type Question, type WeekDay,
} from "../../lib/week-view";
import {
  Badge, Button, Card, Checkbox, ConfirmButton, EmptyState, NumberField, SelectField, StatusMessage, TextField, Toggle,
} from "../../ui";

type Settings = { enabled: boolean; writes: boolean; draft_weekday: number; draft_time: string; dinner_time: string };
type Mode = "busy" | "titles" | "off";
type Sharing = { enabled: boolean; messages: boolean; writes: boolean; parcels: boolean; calendars: Record<string, Mode> };
type Overview = {
  person: string; admin: boolean; settings: Settings; sharing: Sharing; adults: { key: string; name: string }[];
  duties: Duty[]; joined: boolean;
};
type Action = {
  id: string; kind: "calendar" | "reminder"; title: string; starts_at: string;
  status: "pending" | "done" | "failed" | "unknown" | "undone"; error: string | null;
};
type Week = {
  first: string; timezone: string; days: WeekDay[]; people: Person[]; problems: string[]; questions: Question[];
  actions: Action[];
};

const dayName = (day: string) => dateOnly(`${day}T12:00:00Z`, { weekday: "long", day: "numeric", month: "long", timeZone: "UTC" });
const ACTION_WORDS = { pending: "Being added", done: "Added", failed: "Not added", unknown: "Not confirmed", undone: "Undone" };

/** Run one change, show what went wrong next to it, and keep its button busy meanwhile. */
function useChange() {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  async function run(change: () => Promise<unknown>): Promise<boolean> {
    setBusy(true);
    setError("");
    try {
      await change();
      return true;
    } catch (failure) {
      setError(problemOf(failure));
      return false;
    } finally {
      setBusy(false);
    }
  }
  return { busy, error, run };
}

export function WeekPage({ request, errors }: PageProps) {
  const [overview, setOverview] = useState<Overview | null>(null);
  const [version, setVersion] = useState(0);
  const load = () => request<Overview>("/week").then(setOverview).catch(errors);
  useEffect(() => { void load(); }, [request]);
  const changed = async () => { await load(); setVersion(value => value + 1); };
  if (!overview) return <p className="helper">Loading the week…</p>;
  return <>
    {!overview.settings.enabled && <StatusMessage>
      Week Desk is switched off. {overview.admin ? "Turn it on below." : "An administrator can turn it on."}
    </StatusMessage>}
    {overview.joined && <WeekCards key={version} request={request} me={overview.person} />}
    <SharingCard overview={overview} request={request} onSaved={changed} />
    {(overview.joined || overview.admin) && <DutiesCard overview={overview} request={request} onChanged={changed} />}
    {overview.admin && <SettingsCard overview={overview} request={request} onSaved={changed} />}
  </>;
}

function WeekCards({ request, me }: { request: Request; me: string }) {
  const [first, setFirst] = useState<string | null>(null);
  const [week, setWeek] = useState<Week | null>(null);
  const [turn, setTurn] = useState(0);
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  useEffect(() => {
    let active = true;
    setLoading(true);
    setError("");
    request<Week>(`/week/days${first ? `?first=${first}` : ""}`)
      .then(value => { if (active) setWeek(value); })
      .catch(failure => { if (active) { setWeek(null); setError(problemOf(failure)); } })
      .finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [request, first, turn]);
  const again = (said = "") => { setMessage(said); setTurn(value => value + 1); };
  const names = Object.fromEntries((week?.people ?? []).map(person => [person.key, person.name]));
  return <>
    {message && <StatusMessage tone="ok">{message}</StatusMessage>}
    {error && <StatusMessage tone="error">{error}</StatusMessage>}
    {week && week.questions.length > 0 && <QuestionsCard questions={week.questions} request={request} onAnswered={again} />}
    <Card title="The week" actions={<div className="house-actions">
      <Button disabled={!week || loading} onClick={() => week && setFirst(addDays(mondayOf(week.first), week.first === mondayOf(week.first) ? -7 : 0))}>Earlier</Button>
      <Button disabled={loading} onClick={() => { setFirst(null); again(); }}>From today</Button>
      <Button disabled={!week || loading} onClick={() => week && setFirst(addDays(mondayOf(week.first), 7))}>Next week</Button>
    </div>}>
      {week?.problems.map(problem => <StatusMessage key={problem} tone="warn">{problem}</StatusMessage>)}
      {!week && loading && <p className="helper">Reading the calendars…</p>}
      {week && <div className="week-days" aria-busy={loading}>
        {week.days.map(day => <DayBlock key={day.date} day={day} names={names} me={me} request={request} onChanged={again} />)}
      </div>}
    </Card>
    <DraftCard request={request} />
    {week && week.actions.length > 0 && <ActionsCard actions={week.actions} request={request} onChanged={again} />}
  </>;
}

function DayBlock({ day, names, me, request, onChanged }: {
  day: WeekDay; names: Record<string, string>; me: string; request: Request; onChanged: (said?: string) => void;
}) {
  return <section className="week-day">
    <h3>{dayName(day.date)}</h3>
    <ul className="house-list">
      {day.duties.map(duty => <DutyRow key={duty.duty_id} duty={duty} names={names} me={me} request={request} onChanged={onChanged} />)}
      {day.events.map((event, index) => <li key={index}>{eventWords(event, day.date, names, me)}</li>)}
      {day.dinner && <li><strong>Dinner</strong> {dinnerWords(day.dinner)}
        {day.dinner.nobody_home && <> <Badge tone="warn">Nobody home</Badge></>}</li>}
      {day.parcels.map((parcel, index) => <li key={`p${index}`}><strong>Parcel</strong> {parcel.label}</li>)}
    </ul>
  </section>;
}

function DutyRow({ duty, names, me, request, onChanged }: {
  duty: DutyDay; names: Record<string, string>; me: string; request: Request; onChanged: (said?: string) => void;
}) {
  const { busy, error, run } = useChange();
  const can = [...duty.free, ...duty.busy, ...duty.unknown].includes(me) && new Date(duty.start) > new Date();
  const mine = duty.person === me && (duty.state === "assigned" || duty.state === "unconfirmed" || duty.state === "conflict");
  const change = (action: "take" | "release") => run(async () => {
    const said = await request<{ message: string }>(`/week/duties/${duty.duty_id}/days/${duty.day}`, { action }, "PUT");
    onChanged(said.message);
  });
  const back = can && duty.decided && (mine || duty.state === "skipped");
  return <li>
    <div className="house-row">
      <strong>{clock(duty.start)} {duty.title}</strong>
      <span>{dutyWords(duty, names, me)}</span>
      {needsSomebody(duty.state) && <Badge tone="warn">Open</Badge>}
      {can && (!mine || duty.state === "conflict" || back) && <div className="house-actions">
        {back && <Button busy={busy} onClick={() => void change("release")}>
          {duty.state === "skipped" ? "Needed after all" : "Give it back"}</Button>}
        {(!mine || duty.state === "conflict") && <Button busy={busy} onClick={() => void change("take")}>
          {duty.busy.includes(me) ? "Take it anyway" : "I'll take it"}</Button>}</div>}
    </div>
    {error && <StatusMessage tone="error">{error}</StatusMessage>}
  </li>;
}

function QuestionsCard({ questions, request, onAnswered }: {
  questions: Question[]; request: Request; onAnswered: (said?: string) => void;
}) {
  return <Card title="Waiting for you" appliesTo="You">
    <ul className="house-list">{questions.map(question =>
      <QuestionRow key={question.id} question={question} request={request} onAnswered={onAnswered} />)}</ul>
  </Card>;
}

function QuestionRow({ question, request, onAnswered }: {
  question: Question; request: Request; onAnswered: (said?: string) => void;
}) {
  const { busy, error, run } = useChange();
  const answer = (choice: Choice) => run(async () => {
    const said = await request<{ message: string }>(`/week/questions/${question.id}/answer`, { choice }, "POST");
    onAnswered(said.message);
  });
  return <li>
    <div className="house-row">
      <span><strong>{question.title}</strong> {dayName(question.day)} at {clock(question.start)}. {questionWords(question)}</span>
      <div className="house-actions">{question.choices.map((choice, index) =>
        <Button key={choice} variant={index === 0 ? "primary" : "secondary"} disabled={busy}
          onClick={() => void answer(choice)}>{choiceLabel(choice, question.kind)}</Button>)}</div>
    </div>
    {error && <StatusMessage tone="error">{error}</StatusMessage>}
  </li>;
}

function DraftCard({ request }: { request: Request }) {
  const { busy, error, run } = useChange();
  const [draft, setDraft] = useState<{ message: string | null } | null>(null);
  return <Card title="Next weekly message" appliesTo="You" description="See how it would read now. Nothing is sent."
    actions={<Button busy={busy} onClick={() => void run(async () => setDraft(await request("/week/draft", {}, "POST")))}>Show it</Button>}>
    {error && <StatusMessage tone="error">{error}</StatusMessage>}
    {draft && (draft.message ? <p className="week-draft">{draft.message}</p>
      : <p className="helper">Nothing is planned next week, so no message would be sent.</p>)}
  </Card>;
}

function ActionsCard({ actions, request, onChanged }: {
  actions: Action[]; request: Request; onChanged: (said?: string) => void;
}) {
  return <Card title="Added for you" appliesTo="You">
    <ul className="house-list">{actions.map(action =>
      <ActionRow key={action.id} action={action} request={request} onChanged={onChanged} />)}</ul>
  </Card>;
}

function ActionRow({ action, request, onChanged }: { action: Action; request: Request; onChanged: (said?: string) => void }) {
  const { busy, error, run } = useChange();
  const undo = () => run(async () => {
    const said = await request<{ message: string }>(`/week/actions/${action.id}/undo`, {}, "POST");
    onChanged(said.message);
  });
  return <li>
    <div className="house-row">
      <strong>{action.title}</strong>
      <span>{action.kind === "calendar" ? "Calendar event" : "Reminder"}, {dateOnly(action.starts_at)}</span>
      <Badge tone={action.status === "done" ? "ok" : action.status === "failed" || action.status === "unknown" ? "warn" : "muted"}>
        {ACTION_WORDS[action.status]}</Badge>
      {action.status === "done" && <div className="house-actions"><Button busy={busy} onClick={() => void undo()}>Undo</Button></div>}
    </div>
    {action.error && action.status !== "done" && <p className="helper">{action.error}</p>}
    {error && <StatusMessage tone="error">{error}</StatusMessage>}
  </li>;
}

function SharingCard({ overview, request, onSaved }: { overview: Overview; request: Request; onSaved: () => Promise<void> }) {
  const [form, setForm] = useState<Sharing>(overview.sharing);
  const [calendars, setCalendars] = useState<{ url: string; name: string }[] | null>(null);
  const [problem, setProblem] = useState("");
  const { busy, error, run } = useChange();
  useEffect(() => {
    let active = true;
    request<{ calendars: { url: string; name: string }[] }>("/week/calendars")
      .then(value => { if (active) setCalendars(value.calendars); })
      .catch(failure => { if (active) setProblem(problemOf(failure)); });
    return () => { active = false; };
  }, [request]);
  const save = () => run(async () => { await request("/week/sharing", form, "PUT"); await onSaved(); });
  return <Card title="What you share" appliesTo="You"
    description="The other adults see when you are busy. They see a title only from a calendar you set to show titles, and never one marked private.">
    <div className="house-settings">
      <Toggle label="Join the household's week" checked={form.enabled} onChange={enabled => setForm({ ...form, enabled })} />
      <Toggle label="Send me messages" checked={form.messages} disabled={!form.enabled}
        onChange={messages => setForm({ ...form, messages })} hint="The weekly message, questions and changes." />
      <Toggle label="Offer to add my duties" checked={form.writes} disabled={!form.enabled}
        onChange={writes => setForm({ ...form, writes })}
        hint={`Asks before every calendar event or reminder.${overview.settings.writes ? "" : " Also needs the household switch."}`} />
      <Toggle label="Show my parcels to the others" checked={form.parcels} disabled={!form.enabled}
        onChange={parcels => setForm({ ...form, parcels })} />
    </div>
    {problem && <StatusMessage tone="warn">{problem}</StatusMessage>}
    {calendars && calendars.length > 0 && <div className="house-settings">{calendars.map(calendar =>
      <SelectField key={calendar.url} label={calendar.name} value={form.calendars[calendar.url] ?? "busy"} disabled={!form.enabled}
        options={[{ value: "busy", label: "Only when I'm busy" }, { value: "titles", label: "Show titles" },
          { value: "off", label: "Leave out" }]}
        onChange={mode => setForm({ ...form, calendars: { ...form.calendars, [calendar.url]: mode as Mode } })} />)}</div>}
    <Button variant="primary" busy={busy} onClick={() => void save()}>Save</Button>
    {error && <StatusMessage tone="error">{error}</StatusMessage>}
  </Card>;
}

function DutiesCard({ overview, request, onChanged }: { overview: Overview; request: Request; onChanged: () => Promise<void> }) {
  const [editing, setEditing] = useState<number | "new" | null>(null);
  const names = Object.fromEntries(overview.adults.map(adult => [adult.key, adult.name]));
  const done = async () => { setEditing(null); await onChanged(); };
  return <Card title="Duties" appliesTo="Whole household" description="What somebody has to do at a set time, such as a pickup."
    actions={overview.admin && editing === null && <Button onClick={() => setEditing("new")}>Add a duty</Button>}>
    {editing === "new" && <DutyEditor overview={overview} request={request} onDone={done} onCancel={() => setEditing(null)} />}
    {!overview.duties.length && editing === null && <EmptyState title="No duties yet">
      {overview.admin ? "Add the first one, for example a weekday pickup." : "An administrator can add them."}</EmptyState>}
    <ul className="house-list">{overview.duties.map(duty => <li key={duty.id}>
      {editing === duty.id
        ? <DutyEditor duty={duty} overview={overview} request={request} onDone={done} onCancel={() => setEditing(null)} />
        : <div className="house-row">
          <strong>{duty.title}</strong>
          <span>{ruleWords(duty.rrule)} at {duty.start_time}, {duty.minutes} min</span>
          <span>{duty.usual ? `Usually ${names[duty.usual] ?? duty.usual}` : "Nobody in particular"}</span>
          {!duty.enabled && <Badge>Off</Badge>}
          {overview.admin && editing === null && <div className="house-actions">
            <Button onClick={() => setEditing(duty.id)}>Change</Button></div>}
        </div>}
    </li>)}</ul>
  </Card>;
}

function DutyEditor({ duty, overview, request, onDone, onCancel }: {
  duty?: Duty; overview: Overview; request: Request; onDone: () => Promise<void>; onCancel: () => void;
}) {
  const [form, setForm] = useState<DutyForm>(() => duty ? dutyToForm(duty) : emptyDuty(mondayOf(new Date().toISOString().slice(0, 10))));
  const [wrong, setWrong] = useState("");
  const { busy, error, run } = useChange();
  const set = (patch: Partial<DutyForm>) => setForm(current => ({ ...current, ...patch }));
  const toggled = (list: string[], item: string, on: boolean) => on ? [...list, item] : list.filter(value => value !== item);
  async function save() {
    const made = formToDuty(form);
    setWrong(made.error ?? "");
    if (!made.duty) return;
    if (await run(() => request(duty ? `/week/duties/${duty.id}` : "/week/duties", made.duty, duty ? "PUT" : "POST"))) await onDone();
  }
  const remove = () => run(() => request(`/week/duties/${duty!.id}`, undefined, "DELETE")).then(ok => { if (ok) return onDone(); });
  return <div className="week-duty">
    <div className="house-settings">
      <TextField label="What" value={form.title} maxLength={80} placeholder="Pickup" onChange={title => set({ title })} />
      <TextField label="Starts at" value={form.start_time} placeholder="16:00" maxLength={5} onChange={start_time => set({ start_time })} />
      <NumberField label="Takes (minutes)" value={form.minutes} min={5} max={720} onChange={minutes => set({ minutes })} />
      <SelectField label="Repeats" value={form.every} onChange={every => set({ every })}
        options={[{ value: "1", label: "Every week" }, { value: "2", label: "Every other week" }, { value: "3", label: "Every third week" },
          { value: "4", label: "Every fourth week" }]} />
      {form.every !== "1" && <label className="field"><span className="field-label">First week</span>
        <input type="date" value={form.starts_on} onChange={event => event.target.value && set({ starts_on: mondayOf(event.target.value) })} /></label>}
    </div>
    {form.rrule && !form.days.length && <p className="helper">Repeats as {form.rrule}. Choosing days replaces that.</p>}
    <fieldset className="week-choice"><legend>Days</legend>{WEEKDAYS.map((day, index) =>
      <Checkbox key={day} label={WEEKDAY_NAMES[index]} checked={form.days.includes(day)}
        onChange={on => set({ days: toggled(form.days, day, on) })} />)}</fieldset>
    <fieldset className="week-choice"><legend>Who can do it</legend>{overview.adults.map(adult =>
      <Checkbox key={adult.key} label={adult.name} checked={form.eligible.includes(adult.key)}
        onChange={on => set({ eligible: toggled(form.eligible, adult.key, on) })} />)}</fieldset>
    <div className="house-settings">
      <SelectField label="Usually" value={form.eligible.includes(form.usual) ? form.usual : ""} onChange={usual => set({ usual })}
        options={[{ value: "", label: "Nobody in particular" },
          ...overview.adults.filter(adult => form.eligible.includes(adult.key)).map(adult => ({ value: adult.key, label: adult.name }))]} />
      <Toggle label="In use" checked={form.enabled} onChange={enabled => set({ enabled })} />
    </div>
    {(wrong || error) && <StatusMessage tone="error">{wrong || error}</StatusMessage>}
    <div className="house-row">
      <Button variant="primary" busy={busy} onClick={() => void save()}>Save duty</Button>
      <Button onClick={onCancel}>Cancel</Button>
      {duty && <div className="house-actions"><ConfirmButton onConfirm={() => void remove()}>Delete</ConfirmButton></div>}
    </div>
  </div>;
}

function SettingsCard({ overview, request, onSaved }: { overview: Overview; request: Request; onSaved: () => Promise<void> }) {
  const { enabled, writes, draft_weekday, draft_time, dinner_time } = overview.settings;
  const [form, setForm] = useState<Settings>({ enabled, writes, draft_weekday, draft_time, dinner_time });
  const { busy, error, run } = useChange();
  const save = () => run(async () => { await request("/week/settings", form, "PUT"); await onSaved(); });
  return <Card title="Week Desk" appliesTo="Whole household">
    <div className="house-settings">
      <Toggle label="Use Week Desk" checked={form.enabled} onChange={value => setForm({ ...form, enabled: value })}
        hint="Off: nothing is read, asked or sent." />
      <Toggle label="Allow calendar events and reminders" checked={form.writes} disabled={!form.enabled}
        onChange={value => setForm({ ...form, writes: value })} hint="Each adult also has to turn it on, and is asked every time." />
      <SelectField label="Weekly message on" value={String(form.draft_weekday)}
        options={WEEKDAY_NAMES.map((label, value) => ({ value: String(value), label }))}
        onChange={value => setForm({ ...form, draft_weekday: Number(value) })} />
      <TextField label="At" value={form.draft_time} maxLength={5} onChange={value => setForm({ ...form, draft_time: value })} />
      <TextField label="Somebody cooks at" value={form.dinner_time} maxLength={5}
        onChange={value => setForm({ ...form, dinner_time: value })} hint="To notice a chosen dinner with nobody home." />
    </div>
    <Button variant="primary" busy={busy} onClick={() => void save()}>Save</Button>
    {error && <StatusMessage tone="error">{error}</StatusMessage>}
  </Card>;
}
