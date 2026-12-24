// Calendar settings: what the calendar bee does for the person (a morning note about the day,
// a ping before each event) and how to ask it about the calendar in the chat.
import { useEffect, useState } from "react";
import type { CSSProperties } from "react";

import { type PageProps } from "../../lib/api";
import { type CalendarInfo, tintStyle } from "../../lib/calendar-view";
import { Link } from "../../lib/router";
import {
  Badge, Button, Card, EmptyState, Field, Page, SaveBar, SelectField, StatusMessage, Toggle,
  useSettingsForm,
} from "../../ui";
import { problemText } from "../mail-triage/item";

export type BeeSettings = {
  morning: { enabled: boolean; time: string; weekends: boolean; skip_empty: boolean; use_model: boolean };
  before: { enabled: boolean; minutes: number };
};

export type BeeState = {
  settings: BeeSettings;
  bee: { id: string; name: string; enabled: boolean };
  connected: boolean;
  channels: string[];
  lead_choices: number[];
};

export const DEFAULT_BEE_SETTINGS: BeeSettings = {
  morning: { enabled: false, time: "07:30", weekends: true, skip_empty: false, use_model: true },
  before: { enabled: false, minutes: 10 },
};

const CHANNEL_NAMES: Record<string, string> = {
  matrix: "Matrix", ha_notify: "phone", ntfy: "ntfy", gotify: "Gotify", desktop: "Desktop Bee",
  speaker_area: "speaker", console: "console",
};

export function leadLabel(minutes: number): string {
  if (minutes < 60) return `${minutes} minutes before`;
  const hours = minutes / 60;
  return Number.isInteger(hours) ? `${hours} hour${hours === 1 ? "" : "s"} before` : `${minutes} minutes before`;
}

export function leadOptions(choices: readonly number[], current: number) {
  const values = [...new Set([...choices, current])].sort((a, b) => a - b);
  return values.map(value => ({ value: String(value), label: leadLabel(value) }));
}

export function channelsLine(channels: readonly string[]): string {
  const names = [...new Set(channels.map(kind => CHANNEL_NAMES[kind] ?? kind))];
  if (!names.length) return "your chat";
  return `your chat and ${names.length === 1 ? names[0] : `${names.slice(0, -1).join(", ")} and ${names.at(-1)}`}`;
}

export type CalendarList = { default: string; calendars: CalendarInfo[] };

/** Toggle one calendar; the calendar for new events always stays shown. */
export function toggleShown(list: CalendarList, url: string): CalendarList {
  return { ...list, calendars: list.calendars.map(item => item.url === url && !item.default
    ? { ...item, shown: !item.shown } : item) };
}

/** Make one writable calendar the one new events go into (and show it). */
export function chooseDefault(list: CalendarList, url: string): CalendarList {
  const target = list.calendars.find(item => item.url === url);
  if (!target?.writable) return list;
  return { default: url, calendars: list.calendars.map(item => ({
    ...item, default: item.url === url, shown: item.url === url ? true : item.shown })) };
}

export const selectionBody = (list: CalendarList) => ({
  shown: list.calendars.filter(item => item.shown).map(item => item.url), default: list.default,
});

/** Whether a clock text such as 07:30 is valid. */
export const validClock = (value: string) => /^([01]\d|2[0-3]):[0-5]\d$/.test(value);

export function CalendarSettingsPage({ request, errors }: PageProps) {
  const [info, setInfo] = useState<Omit<BeeState, "settings"> | null>(null);
  const [testNote, setTestNote] = useState<{ tone: "ok" | "error"; text: string } | null>(null);
  const [testing, setTesting] = useState<string | null>(null);
  const form = useSettingsForm<BeeSettings>({
    initial: DEFAULT_BEE_SETTINGS,
    errors,
    load: async () => {
      const state = await request<BeeState>("/calendar/bee");
      setInfo(state);
      return state.settings;
    },
    save: async draft => {
      const state = await request<BeeState>("/calendar/bee", draft, "PUT");
      setInfo(state);
      return state.settings;
    },
  });
  const { draft } = form;
  const setMorning = (patch: Partial<BeeSettings["morning"]>) =>
    form.set(current => ({ ...current, morning: { ...current.morning, ...patch } }));
  const setBefore = (patch: Partial<BeeSettings["before"]>) =>
    form.set(current => ({ ...current, before: { ...current.before, ...patch } }));
  const name = info?.bee.name ?? "Planner";
  const timeError = draft.morning.enabled && !validClock(draft.morning.time) ? "Use a time such as 07:30." : "";

  const [calendars, setCalendars] = useState<CalendarList | null>(null);
  const [savedCalendars, setSavedCalendars] = useState("");
  const [calendarNote, setCalendarNote] = useState<{ tone: "ok" | "error"; text: string } | null>(null);
  const [calendarBusy, setCalendarBusy] = useState(false);

  async function loadCalendars(fresh = false) {
    setCalendarBusy(true);
    try {
      const list = await request<CalendarList>(`/calendar/calendars${fresh ? "?fresh=true" : ""}`);
      setCalendars(list);
      setSavedCalendars(JSON.stringify(selectionBody(list)));
      setCalendarNote(null);
    } catch (error) {
      setCalendarNote({ tone: "error", text: problemText(error) });
    } finally {
      setCalendarBusy(false);
    }
  }

  async function saveCalendars() {
    if (!calendars) return;
    setCalendarBusy(true);
    try {
      const list = await request<CalendarList>("/calendar/calendars", selectionBody(calendars), "PUT");
      setCalendars(list);
      setSavedCalendars(JSON.stringify(selectionBody(list)));
      setCalendarNote({ tone: "ok", text: "Saved. The calendar, the chat and the calendar bee now use these calendars." });
    } catch (error) {
      setCalendarNote({ tone: "error", text: problemText(error) });
    } finally {
      setCalendarBusy(false);
    }
  }

  useEffect(() => { void loadCalendars(); }, []); // eslint-disable-line react-hooks/exhaustive-deps
  const calendarsDirty = calendars !== null && JSON.stringify(selectionBody(calendars)) !== savedCalendars;

  async function sendTest(kind: "morning" | "event") {
    setTesting(kind);
    setTestNote(null);
    try {
      const answer = await request<{ message: string }>("/calendar/bee/test", { kind });
      setTestNote({ tone: "ok", text: `Sent. It reads: ${answer.message}` });
    } catch (error) {
      setTestNote({ tone: "error", text: problemText(error) });
    } finally {
      setTesting(null);
    }
  }

  return <Page title="Calendar settings" className="cal-settings"
    blurb={`What ${name}, your calendar bee, does for you in the chat.`}
    actions={<Link to="/me/calendar" className="secondary">Back to calendar</Link>}>
    {info && !info.connected && <EmptyState title="Connect a calendar first">
      The calendar bee reads your own calendar. Add a CalDAV calendar under{" "}
      <Link to="/me/accounts">Connected accounts</Link>, then come back here.
    </EmptyState>}
    <Card title="Calendars" description="Every calendar on your account. Tick the ones to show on the calendar page, in the chat and in the bee's notes, and choose where new events go.">
      {!calendars && !calendarNote && <p className="field-hint">Asking your calendar server for its calendars…</p>}
      {calendars && <ul className="cal-settings-calendars">
        {calendars.calendars.map(item => <li key={item.url} style={tintStyle(item) as CSSProperties | undefined}>
          <span className="cal-dot" aria-hidden="true" />
          <label className="check">
            <input type="checkbox" checked={!!item.shown} disabled={item.default || calendarBusy}
              onChange={() => setCalendars(toggleShown(calendars, item.url))} />
            <span>{item.name}{!item.writable && <Badge>read-only</Badge>}</span>
          </label>
          {item.writable && <label className="cal-default">
            <input type="radio" name="cal-default" checked={!!item.default} disabled={calendarBusy}
              onChange={() => setCalendars(chooseDefault(calendars, item.url))} />
            New events go here</label>}
        </li>)}
      </ul>}
      {calendarNote && <StatusMessage tone={calendarNote.tone}>{calendarNote.text}</StatusMessage>}
      <div className="button-line">
        <Button variant="primary" busy={calendarBusy} disabled={!calendarsDirty}
          onClick={() => void saveCalendars()}>Save calendars</Button>
        <Button variant="secondary" disabled={calendarBusy} onClick={() => void loadCalendars(true)}>
          Look again</Button>
      </div>
    </Card>
    <Card title="Morning note" actions={draft.morning.enabled ? <Badge tone="ok">On</Badge> : <Badge>Off</Badge>}
      description={`${name} writes to you each morning with the day's events, clashes, back-to-back meetings and your longest free stretch.`}>
      <Toggle label="Send me a morning note" checked={draft.morning.enabled}
        onChange={enabled => setMorning({ enabled })} />
      <div className="cal-settings-grid">
        <Field label="At" hint="Your own time zone." error={timeError}>
          <input type="time" value={draft.morning.time} disabled={!draft.morning.enabled}
            onChange={event => setMorning({ time: event.target.value })} />
        </Field>
      </div>
      <Toggle label="Also on Saturdays and Sundays" checked={draft.morning.weekends}
        disabled={!draft.morning.enabled} onChange={weekends => setMorning({ weekends })} />
      <Toggle label="Skip days with nothing planned" checked={draft.morning.skip_empty}
        disabled={!draft.morning.enabled} onChange={skip_empty => setMorning({ skip_empty })} />
      <Toggle label="Let the local model add a short summary and tips" checked={draft.morning.use_model}
        disabled={!draft.morning.enabled} onChange={use_model => setMorning({ use_model })}
        hint="The list of events is always there; the model only adds to it, and the note goes out plain if it does not answer." />
      <div className="button-line">
        <Button variant="secondary" busy={testing === "morning"} disabled={!info?.connected || testing !== null}
          onClick={() => void sendTest("morning")}>Send today's note now</Button>
      </div>
    </Card>
    <Card title="Before each event" actions={draft.before.enabled ? <Badge tone="ok">On</Badge> : <Badge>Off</Badge>}
      description={`${name} pings you shortly before a timed event starts, with where it is and its notes. All-day events are left out.`}>
      <Toggle label="Ping me before events start" checked={draft.before.enabled}
        onChange={enabled => setBefore({ enabled })} />
      <div className="cal-settings-grid">
        <SelectField label="When" value={String(draft.before.minutes)} disabled={!draft.before.enabled}
          options={leadOptions(info?.lead_choices ?? [5, 10, 15, 30, 60, 120], draft.before.minutes)}
          onChange={value => setBefore({ minutes: Number(value) })} />
      </div>
      <div className="button-line">
        <Button variant="secondary" busy={testing === "event"} disabled={!info?.connected || testing !== null}
          onClick={() => void sendTest("event")}>Send a sample ping</Button>
      </div>
    </Card>
    <Card title="Ask about your calendar"
      description="Reply to a note, or ask anything in the chat: what is next, when you are free, what a meeting is about, or to move, add or cancel an event.">
      <ul className="cal-settings-examples">
        <li>“What's on tomorrow afternoon?”</li>
        <li>“When is the dentist, and where?”</li>
        <li>“Move my 1:1 with Anna to 14:00.”</li>
        <li>“Am I free on Friday at noon?”</li>
      </ul>
      <p className="field-hint">Notes arrive in {channelsLine(info?.channels ?? [])}, outside your quiet hours.
        {" "}Changes in the chat are made only when you ask for them, and deleting an event asks first.</p>
      <div className="button-line">
        <Link to="/chat" className="secondary">Open the chat</Link>
      </div>
    </Card>
    {testNote && <StatusMessage tone={testNote.tone}>{testNote.text}</StatusMessage>}
    <SaveBar saving={form.saving} dirty={form.dirty} onSave={() => void (!timeError && form.save())}
      onDiscard={form.discard} status={form.status} error={form.error} />
  </Page>;
}
