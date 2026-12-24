// Calendar: the person's own CalDAV calendar, managed by hand or with the assistant's help.
// Month, week, day and agenda views; create, edit, move, repeat and delete (one occurrence or a
// whole series). The assistant side runs on the deployment's own model and only ever suggests:
// quick add from words or a pasted mail, a briefing with conflicts and free time, a chat that
// proposes changes the person applies with a button, find a time, and preparing for an event.
// Keyboard: t today, j/k or ←/→ previous/next, m/w/d/a views, n new event, / quick add, Esc close.
// Data: GET /calendar/status; GET /calendar/events?start&end; POST/PUT /calendar/events;
// POST /calendar/events/delete; POST /calendar/assist/{quick-add,find-time,briefing,ask,prep}.
// Calendar text is partly written by others (invitations): every field renders as text.
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { CSSProperties, FormEvent, MouseEvent as ReactMouseEvent, ReactNode } from "react";

import { type PageProps } from "../../lib/api";
import { hashParam, Link, navigate } from "../../lib/router";
import {
  addDays, alarmLabel, alarmOptions, type BriefingAnswer, type CalendarEvent, type CalendarStatus,
  type CalendarView, changeBody, changesSomething, clockOf, conflicting, createBody, DAY, dayOf, durationLabel,
  type EventDraft, type EventForm, type EventsPage, eventKey, eventsOn, blankForm, formOf, layoutDay, localOf,
  longDate, MINUTE, monthGrid, nowIn, type Proposal, proposalBody, rangeFor, repeatLabel, repeatOptions,
  shortDate, type Slot, spanOf, startOfWeek, stepAnchor, timeLabel, tintOf, tintStyle, titleFor, untilLabel, wall,
  WEEKDAYS, withCalendars, writableCalendars, type CalendarInfo,
} from "../../lib/calendar-view";
import { Button, EmptyState, HexLoader, Page, StatusMessage } from "../../ui";
import { problemText } from "../mail-triage/item";

type Toast = { id: number; tone: "ok" | "error"; text: string };
type Editor = { mode: "new"; form: EventForm } | { mode: "edit"; event: CalendarEvent; form: EventForm };
type AssistTab = "briefing" | "ask" | "find";
type ProposalItem = Proposal & { state?: "applied" | "dismissed" | "busy" };
type ChatTurn = { role: "user" | "assistant"; text: string; proposals?: ProposalItem[] };

const VIEW_KEY = "biflok.calendar.view";
const PANEL_KEY = "biflok.calendar.assistant";
const HOUR_PX = 48;
const VIEWS: { id: CalendarView; label: string; key: string }[] = [
  { id: "day", label: "Day", key: "d" },
  { id: "week", label: "Week", key: "w" },
  { id: "month", label: "Month", key: "m" },
  { id: "agenda", label: "Agenda", key: "a" },
];
const ASK_SUGGESTIONS = [
  "What does my week look like?",
  "When am I free for a 1 hour workout tomorrow?",
  "Do I have any clashes this week?",
  "Move my next meeting 30 minutes later",
];

function stored<T extends string>(key: string, fallback: T, allowed: readonly T[]): T {
  try {
    const value = globalThis.localStorage?.getItem(key) as T | null;
    return value && allowed.includes(value) ? value : fallback;
  } catch { return fallback; }
}

function remember(key: string, value: string) {
  try { globalThis.localStorage?.setItem(key, value); } catch { /* private mode */ }
}

function typing(target: EventTarget | null): boolean {
  const element = target as HTMLElement | null;
  if (!element) return false;
  const tag = element.tagName;
  return tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || element.isContentEditable;
}

// --- Icons ----------------------------------------------------------------------------------------

function Icon({ d, className = "cal-icon" }: { d: string; className?: string }) {
  return <svg className={className} viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="1.6"
    strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d={d} /></svg>;
}
const ICONS = {
  prev: "M12.5 4.5 7 10l5.5 5.5",
  next: "M7.5 4.5 13 10l-5.5 5.5",
  plus: "M10 4v12M4 10h12",
  gear: "M10 12.6a2.6 2.6 0 1 0 0-5.2 2.6 2.6 0 0 0 0 5.2zM16.2 11.6l1.3 1-1.5 2.6-1.6-.5a6 6 0 0 1-1.7 1l-.3 1.7h-3l-.3-1.7a6 6 0 0 1-1.7-1l-1.6.5-1.5-2.6 1.3-1a6 6 0 0 1 0-2l-1.3-1 1.5-2.6 1.6.5a6 6 0 0 1 1.7-1l.3-1.7h3l.3 1.7a6 6 0 0 1 1.7 1l1.6-.5 1.5 2.6-1.3 1a6 6 0 0 1 0 2z",
  spark: "M10 2.5l1.6 4.4 4.4 1.6-4.4 1.6L10 14.5l-1.6-4.4L4 8.5l4.4-1.6zM15.5 13l.7 1.8 1.8.7-1.8.7-.7 1.8-.7-1.8-1.8-.7 1.8-.7z",
  close: "M5 5l10 10M15 5 5 15",
  place: "M10 17.5s5.5-5 5.5-9.5a5.5 5.5 0 0 0-11 0c0 4.5 5.5 9.5 5.5 9.5zM10 10a2 2 0 1 0 0-4 2 2 0 0 0 0 4z",
  repeat: "M4 8a5.5 5.5 0 0 1 10-2.5M16 4v3.5h-3.5M16 12a5.5 5.5 0 0 1-10 2.5M4 16v-3.5h3.5",
  bell: "M6 14V9a4 4 0 0 1 8 0v5l1.5 1.5h-11zM8.5 17.5h3",
  notes: "M5 4.5h10M5 8h10M5 11.5h7M5 15h5",
  clock: "M10 3.5a6.5 6.5 0 1 0 0 13 6.5 6.5 0 0 0 0-13zM10 6.5V10l2.5 1.5",
  edit: "M4 16h3l8.5-8.5-3-3L4 13zM11.5 5.5l3 3",
  copy: "M7 7h9v9H7zM4 13V4h9",
  trash: "M4.5 6h11M8 6V4.5h4V6M6 6l.7 10h6.6L14 6",
  chat: "M4 4.5h12v8.5H9l-4 3v-3H4z",
  brief: "M4 4h12v12H4zM7 8h6M7 11h6M7 14h3",
  search: "M9 4a5 5 0 1 0 0 10A5 5 0 0 0 9 4zm3.6 8.6L16.5 16.5",
  warn: "M10 3.5 17 16H3zM10 8.5v3.5M10 14.2v.1",
  check: "M4.5 10.5 8 14l7.5-8",
  panel: "M3.5 4h13v12h-13zM12.5 4v12",
};

// --- The page -------------------------------------------------------------------------------------

export function CalendarPage({ request, errors }: PageProps) {
  const [status, setStatus] = useState<CalendarStatus | null>(null);
  const [statusError, setStatusError] = useState<string | null>(null);
  const [view, setView] = useState<CalendarView>(() => stored(VIEW_KEY, "week", ["month", "week", "day", "agenda"]));
  const [page, setPage] = useState<EventsPage | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [reload, setReload] = useState(0);
  const [selected, setSelected] = useState<CalendarEvent | null>(null);
  // A link such as Overview's may name a day and an event on it; each is honoured once.
  const [linkedDay] = useState(() => {
    const day = hashParam("date") ?? "";
    return /^\d{4}-\d{2}-\d{2}$/.test(day) && Number.isFinite(wall(day)) ? day : null;
  });
  const [anchor, setAnchor] = useState<string>(() => linkedDay ?? dayOf(nowIn(null)));
  const linkedEvent = useRef(linkedDay ? hashParam("event") : null);
  const [editor, setEditor] = useState<Editor | null>(null);
  const [drafts, setDrafts] = useState<EventDraft[] | null>(null);
  const [panel, setPanel] = useState<boolean>(() => stored(PANEL_KEY, "open", ["open", "closed"]) === "open");
  const [tab, setTab] = useState<AssistTab>("briefing");
  const [quick, setQuick] = useState("");
  const [quickBusy, setQuickBusy] = useState(false);
  const [toasts, setToasts] = useState<Toast[]>([]);
  const [clock, setClock] = useState(() => Date.now());
  const toastId = useRef(0);
  const quickRef = useRef<HTMLInputElement>(null);

  const zone = status?.timezone ?? page?.timezone ?? null;
  const now = useMemo(() => nowIn(zone, new Date(clock)), [zone, clock]);
  const today = dayOf(now);
  const editable = page?.source !== "household" && status?.connected !== false;

  const say = useCallback((tone: Toast["tone"], text: string) => {
    const id = ++toastId.current;
    setToasts(current => [...current.slice(-2), { id, tone, text }]);
    setTimeout(() => setToasts(current => current.filter(toast => toast.id !== id)), tone === "error" ? 6000 : 3200);
  }, []);

  useEffect(() => {
    const timer = setInterval(() => setClock(Date.now()), 60_000);
    return () => clearInterval(timer);
  }, []);

  useEffect(() => {
    let active = true;
    void request<CalendarStatus>("/calendar/status").then(value => {
      if (!active) return;
      setStatus(value);
      setAnchor(linkedDay ?? dayOf(nowIn(value.timezone)));
    }).catch(error => {
      if (!active) return;
      setStatusError(problemText(error));
      errors(error);
    });
    return () => { active = false; };
  }, [request, errors, linkedDay]);

  const range = useMemo(() => rangeFor(view, anchor), [view, anchor]);

  useEffect(() => {
    if (!status) return;
    if (!status.connected && !status.household) { setLoading(false); return; }
    let active = true;
    setLoading(true);
    setLoadError(null);
    void request<EventsPage>(`/calendar/events?start=${range.start}&end=${range.end}`).then(value => {
      if (!active) return;
      setPage(value);
      setLoading(false);
    }).catch(error => {
      if (!active) return;
      setLoadError(problemText(error));
      setLoading(false);
    });
    return () => { active = false; };
  }, [request, status, range.start, range.end, reload]);

  const events = useMemo(() => page ? withCalendars(page) : [], [page]);
  const choices = useMemo(() => writableCalendars(page?.calendars ?? [], page?.default_calendar),
    [page]);
  const clashes = useMemo(() => conflicting(events), [events]);
  useEffect(() => {
    if (!page || !linkedDay) return;
    const wanted = linkedEvent.current;
    linkedEvent.current = null;
    const event = wanted ? events.find(entry => eventKey(entry) === wanted) : undefined;
    if (event) setSelected(event);
    if (hashParam("date")) navigate("/me/calendar", { replace: true });
  }, [page, events, linkedDay]);
  const refresh = useCallback(() => setReload(value => value + 1), []);

  function chooseView(next: CalendarView) {
    setView(next);
    remember(VIEW_KEY, next);
  }

  function togglePanel() {
    setPanel(open => { remember(PANEL_KEY, open ? "closed" : "open"); return !open; });
  }

  const newAt = useCallback((start: number, allDay = false) => {
    if (!editable) return;
    setSelected(null);
    setEditor({ mode: "new", form: blankForm(start, allDay) });
  }, [editable]);

  const newEvent = useCallback(() => {
    const base = anchor === today ? now : wall(anchor) + 9 * 60 * MINUTE;
    const start = Math.ceil(base / (30 * MINUTE)) * 30 * MINUTE;
    newAt(start);
  }, [anchor, today, now, newAt]);

  // Keyboard shortcuts, never while typing or while a dialog is open.
  useEffect(() => {
    function onKey(event: KeyboardEvent) {
      if (event.key === "Escape") {
        if (editor) setEditor(null); else if (drafts) setDrafts(null); else if (selected) setSelected(null);
        return;
      }
      if (typing(event.target) || event.metaKey || event.ctrlKey || event.altKey || editor || drafts) return;
      const key = event.key.toLowerCase();
      if (key === "t") setAnchor(today);
      else if (key === "j" || event.key === "ArrowRight") setAnchor(current => stepAnchor(view, current, 1));
      else if (key === "k" || event.key === "ArrowLeft") setAnchor(current => stepAnchor(view, current, -1));
      else if (key === "n" || key === "c") { if (editable) { event.preventDefault(); newEvent(); } }
      else if (key === "/") { event.preventDefault(); quickRef.current?.focus(); }
      else {
        const match = VIEWS.find(item => item.key === key);
        if (match) chooseView(match.id);
      }
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [editor, drafts, selected, today, view, editable, newEvent]);

  async function quickAdd(event?: FormEvent) {
    event?.preventDefault();
    const text = quick.trim();
    if (!text || quickBusy) return;
    setQuickBusy(true);
    try {
      const answer = await request<{ drafts: EventDraft[] }>("/calendar/assist/quick-add", { text });
      if (answer.drafts.length === 1) {
        setEditor({ mode: "new", form: formOf(answer.drafts[0]) });
      } else {
        setDrafts(answer.drafts);
      }
      setQuick("");
    } catch (error) {
      say("error", problemText(error));
    } finally {
      setQuickBusy(false);
    }
  }

  const save = useCallback(async (current: Editor): Promise<boolean> => {
    try {
      if (current.mode === "new") {
        const usable = choices.some(item => item.url === current.form.calendar);
        const body = createBody(usable ? current.form : { ...current.form, calendar: "" });
        if (!body) { say("error", "Give the event a title and an end after its start."); return false; }
        await request("/calendar/events", body);
        say("ok", `Added “${current.form.title.trim()}”`);
        const day = current.form.startDate;
        if (day < range.start || day >= range.end) setAnchor(day);
      } else {
        const body = changeBody(current.event, current.form);
        if (!body) { say("error", "Give the event a title and an end after its start."); return false; }
        if (!changesSomething(body)) return true;
        await request("/calendar/events", body, "PUT");
        say("ok", "Saved");
      }
      refresh();
      return true;
    } catch (error) {
      say("error", problemText(error));
      return false;
    }
  }, [request, say, refresh, range.start, range.end, choices]);

  const remove = useCallback(async (event: CalendarEvent, scope: "series" | "occurrence") => {
    try {
      await request("/calendar/events/delete", {
        href: event.href, uid: event.uid, scope,
        ...(scope === "occurrence" ? { occurrence_start: event.start } : {}),
      });
      say("ok", scope === "occurrence" ? "Skipped this occurrence" : `Deleted “${event.summary ?? "event"}”`);
      setSelected(null);
      refresh();
    } catch (error) {
      say("error", problemText(error));
    }
  }, [request, say, refresh]);

  const applyChange = useCallback(async (event: CalendarEvent, body: Record<string, unknown>) => {
    await request("/calendar/events", body, "PUT");
    refresh();
    say("ok", `Updated “${event.summary ?? "event"}”`);
  }, [request, refresh, say]);

  if (statusError) {
    return <CalendarFrame><StatusMessage tone="error">{statusError}</StatusMessage></CalendarFrame>;
  }
  if (!status) {
    return <CalendarFrame><div className="cal-state"><HexLoader /></div></CalendarFrame>;
  }
  if (!status.connected && !status.household) {
    return <CalendarFrame>
      <div className="cal-state">
        <EmptyState title="Connect your calendar" actions={<a className="action" href="#/me/accounts">Open accounts</a>}>
          {status.message ?? "Connect a CalDAV calendar (Nextcloud, iCloud, Fastmail…) in your accounts to manage it here."}
        </EmptyState>
      </div>
    </CalendarFrame>;
  }

  return <CalendarFrame>
    <div className={`cal-app${panel ? " has-panel" : ""}`}>
      <section className="cal-main" aria-label="Calendar">
        <header className="cal-toolbar">
          <div className="cal-nav">
            <Button className="cal-today" onClick={() => setAnchor(today)} title="Today (t)">Today</Button>
            <button type="button" className="cal-icon-btn" onClick={() => setAnchor(stepAnchor(view, anchor, -1))}
              aria-label="Previous" title="Previous (k)"><Icon d={ICONS.prev} /></button>
            <button type="button" className="cal-icon-btn" onClick={() => setAnchor(stepAnchor(view, anchor, 1))}
              aria-label="Next" title="Next (j)"><Icon d={ICONS.next} /></button>
            <h2 className="cal-title">{titleFor(view, anchor)}</h2>
            {loading && <span className="cal-loading" aria-live="polite">Loading…</span>}
          </div>
          <div className="cal-views" role="tablist" aria-label="Calendar view">
            {VIEWS.map(item => <button key={item.id} type="button" role="tab" aria-selected={view === item.id}
              className={view === item.id ? "is-active" : ""} onClick={() => chooseView(item.id)}
              title={`${item.label} (${item.key})`}>{item.label}</button>)}
          </div>
          <div className="cal-actions">
            {editable && <form className="cal-quick" onSubmit={quickAdd}>
              <Icon d={ICONS.spark} className="cal-icon cal-quick-icon" />
              <input ref={quickRef} type="text" value={quick} onChange={event => setQuick(event.target.value)}
                placeholder="Lunch with Anna Friday 12:30 at Mash…" aria-label="Quick add with words" maxLength={6000}
                disabled={quickBusy} />
              {quickBusy && <span className="cal-quick-busy" aria-label="Reading">…</span>}
            </form>}
            {editable && <Button variant="primary" className="cal-new" onClick={newEvent} title="New event (n)">
              <Icon d={ICONS.plus} /> New
            </Button>}
            <button type="button" className={`cal-icon-btn${panel ? " is-on" : ""}`} onClick={togglePanel}
              aria-pressed={panel} aria-label="Assistant panel" title="Assistant"><Icon d={ICONS.spark} /></button>
            <Link to="/me/calendar/settings" className="cal-icon-btn" aria-label="Calendar settings"
              title="Calendar settings: morning note and event pings"><Icon d={ICONS.gear} /></Link>
          </div>
        </header>
        {(page?.calendars?.length ?? 0) > 1 && <div className="cal-legend" aria-label="Calendars shown">
          {page!.calendars!.map(item => <span key={item.url} className="cal-legend-item"
            style={tintStyle(item) as CSSProperties | undefined}><span className="cal-dot" aria-hidden="true" />
            {item.name}</span>)}
          <Link to="/me/calendar/settings" className="cal-legend-link">Choose calendars</Link>
        </div>}
        {page?.source === "household" && <StatusMessage tone="info" className="cal-banner">
          You are seeing the household calendar, read-only. Connect your own calendar in your accounts to edit here.
        </StatusMessage>}
        {loadError && <StatusMessage tone="error" className="cal-banner">{loadError}
          {" "}<Button variant="link" onClick={refresh}>Try again</Button></StatusMessage>}
        <div className={`cal-body cal-body-${view}`}>
          {view === "month" && <MonthView anchor={anchor} today={today} events={events} clashes={clashes}
            onDay={day => { setAnchor(day); chooseView("day"); }} onNew={day => newAt(wall(day) + 9 * 60 * MINUTE)}
            onOpen={setSelected} />}
          {(view === "week" || view === "day") && <TimeGrid
            days={view === "day" ? [anchor] : Array.from({ length: 7 }, (_, index) => addDays(startOfWeek(anchor), index))}
            today={today} now={now} events={events} clashes={clashes} onOpen={setSelected}
            onNew={newAt} onDay={day => { setAnchor(day); chooseView("day"); }} editable={editable} />}
          {view === "agenda" && <AgendaView start={range.start} end={range.end} today={today} now={now}
            events={events} clashes={clashes} onOpen={setSelected} />}
        </div>
      </section>
      {panel && <AssistantPanel request={request} tab={tab} onTab={setTab} today={today} anchor={anchor}
        events={events} editable={editable} onOpenDraft={draft => setEditor({ mode: "new", form: formOf(draft) })}
        onApplyChange={applyChange} onDelete={event => remove(event, "series")} onRefresh={refresh}
        say={say} onShowDay={day => { setAnchor(day); chooseView("day"); }}
        onCreate={async draft => {
          const body = createBody(formOf(draft));
          if (!body) throw new Error("That suggestion has no usable time.");
          await request("/calendar/events", body);
          refresh();
          say("ok", `Added “${draft.title}”`);
        }} />}
    </div>
    {selected && <EventDetails event={selected} editable={editable && selected.editable !== false}
      clash={clashes.has(eventKey(selected))} request={request} say={say} now={now}
      onClose={() => setSelected(null)}
      onEdit={() => { setEditor({ mode: "edit", event: selected, form: formOf(selected) }); setSelected(null); }}
      onDuplicate={() => { setEditor({ mode: "new", form: { ...formOf(selected), repeat: "" } }); setSelected(null); }}
      onDelete={scope => remove(selected, scope)}
      onSaveNotes={async notes => {
        const body = changeBody(selected, { ...formOf(selected), description: notes });
        if (body && changesSomething(body)) await applyChange(selected, body);
        setSelected(null);
      }} />}
    {editor && <EventEditor editor={editor} calendars={choices} onChange={setEditor} onClose={() => setEditor(null)}
      onSave={async () => { if (await save(editor)) setEditor(null); }} />}
    {drafts && <DraftsDialog drafts={drafts} onClose={() => setDrafts(null)}
      onEdit={draft => { setDrafts(null); setEditor({ mode: "new", form: formOf(draft) }); }}
      onAddAll={async () => {
        let added = 0;
        for (const draft of drafts) {
          const body = createBody(formOf(draft));
          if (!body) continue;
          try { await request("/calendar/events", body); added += 1; } catch (error) { say("error", problemText(error)); }
        }
        setDrafts(null);
        refresh();
        if (added) say("ok", `Added ${added} event${added === 1 ? "" : "s"}`);
      }} />}
    <div className="cal-toasts" aria-live="polite">
      {toasts.map(toast => <div key={toast.id} className={`cal-toast is-${toast.tone}`} role="status">{toast.text}</div>)}
    </div>
  </CalendarFrame>;
}

export function CalendarFrame({ children }: { children: ReactNode }) {
  return <Page title="Calendar" className="cal-page"
    blurb="Your calendar: plan by hand, or let the assistant read, brief and suggest.">
    {children}
  </Page>;
}

// --- Views ----------------------------------------------------------------------------------------

function EventChip({ event, clash, onOpen, compact = false }: {
  event: CalendarEvent; clash: boolean; onOpen: (event: CalendarEvent) => void; compact?: boolean;
}) {
  const [start] = spanOf(event);
  return <button type="button" className={`cal-chip tint-${tintOf(event)}${event.all_day ? " is-all-day" : ""}${clash ? " is-clash" : ""}`}
    style={tintStyle(event) as CSSProperties | undefined}
    onClick={click => { click.stopPropagation(); onOpen(event); }}
    title={`${event.summary ?? "(no title)"} · ${timeLabel(event)}${event.location ? ` · ${event.location}` : ""}`}>
    {!event.all_day && !compact && <span className="cal-chip-time">{clockOf(start)}</span>}
    <span className="cal-chip-title">{event.summary || "(no title)"}</span>
    {event.recurring && <Icon d={ICONS.repeat} className="cal-icon cal-chip-mark" />}
  </button>;
}

function MonthView({ anchor, today, events, clashes, onDay, onNew, onOpen }: {
  anchor: string; today: string; events: CalendarEvent[]; clashes: Set<string>;
  onDay: (day: string) => void; onNew: (day: string) => void; onOpen: (event: CalendarEvent) => void;
}) {
  const grid = monthGrid(anchor);
  const month = anchor.slice(0, 7);
  return <div className="cal-month">
    <div className="cal-month-head">{WEEKDAYS.map(day => <span key={day}>{day}</span>)}</div>
    <div className="cal-month-grid">
      {grid.map(day => {
        const list = eventsOn(events, day);
        const shown = list.slice(0, 3);
        return <div key={day} className={`cal-cell${day.slice(0, 7) !== month ? " is-other" : ""}${day === today ? " is-today" : ""}`}
          onDoubleClick={() => onNew(day)}>
          <button type="button" className="cal-cell-day" onClick={() => onDay(day)} aria-label={longDate(day)}>
            {Number(day.slice(8, 10))}
          </button>
          <div className="cal-cell-events">
            {shown.map(event => <EventChip key={eventKey(event)} event={event} clash={clashes.has(eventKey(event))} onOpen={onOpen} />)}
            {list.length > shown.length && <button type="button" className="cal-more" onClick={() => onDay(day)}>
              +{list.length - shown.length} more</button>}
          </div>
        </div>;
      })}
    </div>
  </div>;
}

function TimeGrid({ days, today, now, events, clashes, onOpen, onNew, onDay, editable }: {
  days: string[]; today: string; now: number; events: CalendarEvent[]; clashes: Set<string>;
  onOpen: (event: CalendarEvent) => void; onNew: (start: number, allDay?: boolean) => void;
  onDay: (day: string) => void; editable: boolean;
}) {
  const scroller = useRef<HTMLDivElement>(null);
  const hours = Array.from({ length: 24 }, (_, hour) => hour);
  useEffect(() => {
    // Open on the working day: an hour before the first event, or 07:00.
    const firsts = days.flatMap(day => layoutDay(events, day).map(item => item.top));
    const top = Math.max(0, Math.min(7 * 60, ...(firsts.length ? [Math.min(...firsts) - 60] : [7 * 60])));
    if (scroller.current) scroller.current.scrollTop = (top / 60) * HOUR_PX;
    // Only when the days change, not on every reload.
  }, [days.join(",")]); // eslint-disable-line react-hooks/exhaustive-deps

  const allDay = days.map(day => eventsOn(events, day).filter(event => event.all_day));
  const nowMinutes = (now - wall(today)) / MINUTE;

  function clickAt(day: string, event: ReactMouseEvent<HTMLDivElement>) {
    if (!editable) return;
    const box = event.currentTarget.getBoundingClientRect();
    const minutes = Math.max(0, Math.min(1410, Math.floor(((event.clientY - box.top) / HOUR_PX) * 60 / 30) * 30));
    onNew(wall(day) + minutes * MINUTE);
  }

  return <div className={`cal-grid${days.length === 1 ? " is-day" : ""}`} style={{ "--cal-days": days.length } as CSSProperties}>
    <div className="cal-grid-head">
      <span className="cal-gutter" />
      {days.map(day => <button key={day} type="button" className={`cal-col-head${day === today ? " is-today" : ""}`}
        onClick={() => onDay(day)}>
        <small>{WEEKDAYS[(new Date(wall(day)).getUTCDay() + 6) % 7]}</small>
        <strong>{Number(day.slice(8, 10))}</strong>
      </button>)}
    </div>
    <div className="cal-allday">
      <span className="cal-gutter">all-day</span>
      {days.map((day, index) => <div key={day} className="cal-allday-col"
        onDoubleClick={() => editable && onNew(wall(day), true)}>
        {allDay[index].map(event => <EventChip key={eventKey(event)} event={event} clash={false} onOpen={onOpen} compact />)}
      </div>)}
    </div>
    <div className="cal-grid-scroll" ref={scroller}>
      <div className="cal-grid-body" style={{ height: 24 * HOUR_PX }}>
        <div className="cal-hours">
          {hours.map(hour => <span key={hour} style={{ top: hour * HOUR_PX }}>{hour ? `${String(hour).padStart(2, "0")}:00` : ""}</span>)}
        </div>
        {days.map(day => <div key={day} className={`cal-day-col${day === today ? " is-today" : ""}`}
          onClick={event => clickAt(day, event)} role="presentation">
          {hours.map(hour => <span key={hour} className="cal-hour-line" style={{ top: hour * HOUR_PX }} />)}
          {layoutDay(events, day).map(item => {
            const event = item.event;
            const width = 100 / item.columns;
            const short = item.height < 40;
            return <button key={eventKey(event)} type="button"
              className={`cal-block tint-${tintOf(event)}${clashes.has(eventKey(event)) ? " is-clash" : ""}${short ? " is-short" : ""}`}
              style={{ ...(tintStyle(event) as CSSProperties | undefined), top: (item.top / 60) * HOUR_PX, height: Math.max(18, (item.height / 60) * HOUR_PX - 2),
                left: `calc(${item.column * width}% + 2px)`, width: `calc(${width}% - 4px)` }}
              onClick={click => { click.stopPropagation(); onOpen(event); }}
              title={`${event.summary ?? "(no title)"} · ${timeLabel(event)}`}>
              <strong>{event.summary || "(no title)"}</strong>
              <span>{timeLabel(event)}{event.location && !short ? ` · ${event.location}` : ""}</span>
            </button>;
          })}
          {day === today && nowMinutes >= 0 && nowMinutes < 1440 &&
            <span className="cal-now" style={{ top: (nowMinutes / 60) * HOUR_PX }} aria-hidden="true" />}
        </div>)}
      </div>
    </div>
  </div>;
}

function AgendaView({ start, end, today, now, events, clashes, onOpen }: {
  start: string; end: string; today: string; now: number; events: CalendarEvent[]; clashes: Set<string>;
  onOpen: (event: CalendarEvent) => void;
}) {
  const days: string[] = [];
  for (let day = start; day < end; day = addDays(day, 1)) days.push(day);
  const filled = days.map(day => ({ day, list: eventsOn(events, day) })).filter(item => item.list.length);
  if (!filled.length) {
    return <div className="cal-state"><EmptyState title="Nothing planned">No events in the next 30 days.</EmptyState></div>;
  }
  return <ol className="cal-agenda">
    {filled.map(({ day, list }) => <li key={day} className={day === today ? "is-today" : ""}>
      <div className="cal-agenda-day"><strong>{Number(day.slice(8, 10))}</strong>
        <span>{longDate(day).split(" ")[0]}<small>{shortDate(day)}</small></span></div>
      <ul>
        {list.map(event => <li key={eventKey(event)}>
          <button type="button" className={`cal-agenda-row tint-${tintOf(event)}${clashes.has(eventKey(event)) ? " is-clash" : ""}`}
            style={tintStyle(event) as CSSProperties | undefined}
            onClick={() => onOpen(event)}>
            <span className="cal-agenda-time">{timeLabel(event)}</span>
            <span className="cal-agenda-text">
              <strong>{event.summary || "(no title)"}</strong>
              {(event.location || event.recurring) && <small>
                {event.location}{event.location && event.recurring ? " · " : ""}{event.recurring ? repeatLabel(event.rrule) ?? "Repeats" : ""}
              </small>}
            </span>
            {day === today && <span className="cal-until">{untilLabel(now, event)}</span>}
            {clashes.has(eventKey(event)) && <span className="cal-clash-tag">Clash</span>}
          </button>
        </li>)}
      </ul>
    </li>)}
  </ol>;
}

// --- Dialogs ----------------------------------------------------------------------------------------

function Dialog({ title, onClose, children, wide = false, label }: {
  title: ReactNode; onClose: () => void; children: ReactNode; wide?: boolean; label: string;
}) {
  return <div className="cal-dialog-backdrop" onMouseDown={event => { if (event.target === event.currentTarget) onClose(); }}>
    <div className={`cal-dialog${wide ? " is-wide" : ""}`} role="dialog" aria-modal="true" aria-label={label}>
      <header className="cal-dialog-head">
        <h3>{title}</h3>
        <button type="button" className="cal-icon-btn" onClick={onClose} aria-label="Close"><Icon d={ICONS.close} /></button>
      </header>
      {children}
    </div>
  </div>;
}

function EventDetails({ event, editable, clash, request, say, now, onClose, onEdit, onDuplicate, onDelete, onSaveNotes }: {
  event: CalendarEvent; editable: boolean; clash: boolean; request: PageProps["request"];
  say: (tone: Toast["tone"], text: string) => void; now: number;
  onClose: () => void; onEdit: () => void; onDuplicate: () => void;
  onDelete: (scope: "series" | "occurrence") => void; onSaveNotes: (notes: string) => Promise<void>;
}) {
  const [asking, setAsking] = useState(false);
  const [prep, setPrep] = useState<{ checklist: string[]; notes: string | null; leave_by: string | null } | null>(null);
  const [prepBusy, setPrepBusy] = useState(false);
  const [saving, setSaving] = useState(false);
  const [start] = spanOf(event);
  const until = untilLabel(now, event);

  async function prepare() {
    setPrepBusy(true);
    try {
      setPrep(await request("/calendar/assist/prep", { href: event.href, uid: event.uid, start: event.start }));
    } catch (error) {
      say("error", problemText(error));
    } finally {
      setPrepBusy(false);
    }
  }

  const notesToSave = prep ? [event.description, prep.leave_by, prep.notes,
    prep.checklist.length ? prep.checklist.map(item => `☐ ${item}`).join("\n") : null]
    .filter(Boolean).join("\n\n").slice(0, 2000) : "";

  return <Dialog title={event.summary || "(no title)"} onClose={onClose} label="Event">
    <div className={`cal-details tint-${tintOf(event)}`} style={tintStyle(event) as CSSProperties | undefined}>
      <p className="cal-detail-line"><Icon d={ICONS.clock} />
        <span>{longDate(dayOf(start))} · {timeLabel(event)}{until && <em className="cal-until"> {until}</em>}</span></p>
      {event.calendar_name && <p className="cal-detail-line"><span className="cal-dot" aria-hidden="true" />
        <span>{event.calendar_name}</span></p>}
      {clash && <p className="cal-detail-line is-warn"><Icon d={ICONS.warn} /><span>Overlaps another event</span></p>}
      {event.recurring && <p className="cal-detail-line"><Icon d={ICONS.repeat} /><span>{repeatLabel(event.rrule) ?? "Repeats"}</span></p>}
      {event.location && <p className="cal-detail-line"><Icon d={ICONS.place} />
        <a href={`https://www.openstreetmap.org/search?query=${encodeURIComponent(event.location)}`} target="_blank"
          rel="noreferrer noopener">{event.location}</a></p>}
      {event.alarm_minutes != null && <p className="cal-detail-line"><Icon d={ICONS.bell} /><span>{alarmLabel(event.alarm_minutes)}</span></p>}
      {event.description && <p className="cal-detail-line cal-detail-notes"><Icon d={ICONS.notes} /><span>{event.description}</span></p>}

      {editable && <section className="cal-prep" aria-label="Prepare">
        {!prep && <Button onClick={prepare} busy={prepBusy} className="cal-ai-btn">
          <Icon d={ICONS.spark} /> {prepBusy ? "Thinking…" : "Help me prepare"}</Button>}
        {prep && <div className="cal-prep-result">
          {prep.leave_by && <p className="cal-prep-leave"><Icon d={ICONS.clock} /> {prep.leave_by}</p>}
          {prep.checklist.length > 0 && <ul>{prep.checklist.map(item => <li key={item}>{item}</li>)}</ul>}
          {prep.notes && <p className="helper">{prep.notes}</p>}
          <div className="button-line">
            <Button busy={saving} onClick={async () => { setSaving(true); await onSaveNotes(notesToSave); setSaving(false); }}>
              Save to the event's notes</Button>
            <Button variant="link" onClick={() => setPrep(null)}>Dismiss</Button>
          </div>
        </div>}
      </section>}

      {editable && <footer className="cal-dialog-actions">
        <Button variant="primary" onClick={onEdit}><Icon d={ICONS.edit} /> Edit</Button>
        <Button onClick={onDuplicate}><Icon d={ICONS.copy} /> Duplicate</Button>
        {!asking && <Button variant="danger" onClick={() => setAsking(true)}><Icon d={ICONS.trash} /> Delete</Button>}
        {asking && <span className="confirm-line" role="group">
          {event.recurring && <Button variant="danger" onClick={() => onDelete("occurrence")}>Only this one</Button>}
          <Button variant="danger" onClick={() => onDelete("series")}>{event.recurring ? "Every occurrence" : "Delete it"}</Button>
          <Button variant="link" onClick={() => setAsking(false)}>Cancel</Button>
        </span>}
      </footer>}
    </div>
  </Dialog>;
}

function EventEditor({ editor, calendars, onChange, onClose, onSave }: {
  editor: Editor; calendars: CalendarInfo[]; onChange: (editor: Editor) => void; onClose: () => void;
  onSave: () => Promise<void>;
}) {
  const [busy, setBusy] = useState(false);
  const form = editor.form;
  const set = (patch: Partial<EventForm>) => onChange({ ...editor, form: { ...form, ...patch } } as Editor);
  const recurring = editor.mode === "edit" && editor.event.recurring;
  const titleRef = useRef<HTMLInputElement>(null);
  useEffect(() => { titleRef.current?.focus(); }, []);

  function setStart(patch: Partial<EventForm>) {
    // Moving the start keeps the length, as calendars do.
    const before = wall(`${form.startDate}T${form.startTime}`);
    const after = wall(`${patch.startDate ?? form.startDate}T${patch.startTime ?? form.startTime}`);
    const end = wall(`${form.endDate}T${form.endTime}`);
    if (Number.isFinite(before) && Number.isFinite(after) && Number.isFinite(end)) {
      const moved = end + (after - before);
      set({ ...patch, endDate: dayOf(moved), endTime: form.allDay ? form.endTime : clockOf(moved) });
    } else {
      set(patch);
    }
  }

  async function submit(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    await onSave();
    setBusy(false);
  }

  const length = form.allDay ? null
    : Math.round((wall(`${form.endDate}T${form.endTime}`) - wall(`${form.startDate}T${form.startTime}`)) / MINUTE);

  return <Dialog title={editor.mode === "new" ? "New event" : "Edit event"} onClose={onClose} label="Event editor" wide>
    <form className="cal-editor" onSubmit={submit}>
      <input ref={titleRef} className="cal-editor-title" value={form.title} onChange={event => set({ title: event.target.value })}
        placeholder="Title" aria-label="Title" maxLength={200} required />
      <label className="cal-switch"><input type="checkbox" checked={form.allDay}
        onChange={event => set({ allDay: event.target.checked })} /> All day</label>
      <div className="cal-editor-when">
        <label className="field"><span className="field-label">Starts</span>
          <span className="cal-editor-pair">
            <input type="date" value={form.startDate} onChange={event => setStart({ startDate: event.target.value })} required />
            {!form.allDay && <input type="time" value={form.startTime} step={300}
              onChange={event => setStart({ startTime: event.target.value })} required />}
          </span></label>
        <label className="field"><span className="field-label">Ends</span>
          <span className="cal-editor-pair">
            <input type="date" value={form.endDate} min={form.startDate} onChange={event => set({ endDate: event.target.value })} />
            {!form.allDay && <input type="time" value={form.endTime} step={300}
              onChange={event => set({ endTime: event.target.value })} />}
          </span>
          {length != null && <span className="field-hint">{length > 0 ? durationLabel(length) : "Ends before it starts"}</span>}
        </label>
      </div>
      <div className="cal-editor-row">
        <label className="field"><span className="field-label">Repeat</span>
          <select value={form.repeat} onChange={event => set({ repeat: event.target.value })}>
            {repeatOptions(form.repeat).map(option => <option key={option.value} value={option.value}>{option.label}</option>)}
          </select></label>
        <label className="field"><span className="field-label">Alert</span>
          <select value={form.alarm} onChange={event => set({ alarm: event.target.value })}>
            {alarmOptions(form.alarm).map(option => <option key={option.value} value={option.value}>{option.label}</option>)}
          </select></label>
      </div>
      {editor.mode === "new" && calendars.length > 1 && <label className="field">
        <span className="field-label">Calendar</span>
        <select value={calendars.some(item => item.url === form.calendar) ? form.calendar : calendars[0].url} onChange={event => set({ calendar: event.target.value })}>
          {calendars.map(item => <option key={item.url} value={item.url}>{item.name}</option>)}
        </select></label>}
      <label className="field"><span className="field-label">Place</span>
        <input value={form.location} onChange={event => set({ location: event.target.value })} maxLength={200}
          placeholder="Address or room" /></label>
      <label className="field"><span className="field-label">Notes</span>
        <textarea value={form.description} onChange={event => set({ description: event.target.value })} rows={4}
          maxLength={2000} /></label>
      {recurring && <p className="helper">This is a repeating event: a new time moves every occurrence by the same amount.</p>}
      <footer className="cal-dialog-actions">
        <Button type="submit" variant="primary" busy={busy}>{editor.mode === "new" ? "Add event" : "Save"}</Button>
        <Button variant="link" onClick={onClose}>Cancel</Button>
      </footer>
    </form>
  </Dialog>;
}

function draftWhen(draft: EventDraft): string {
  const [start] = spanOf(draft);
  return `${longDate(dayOf(start))} · ${timeLabel({ ...draft, uid: null, href: null, summary: draft.title,
    rrule: draft.repeat, recurring: !!draft.repeat })}`;
}

function DraftsDialog({ drafts, onClose, onEdit, onAddAll }: {
  drafts: EventDraft[]; onClose: () => void; onEdit: (draft: EventDraft) => void; onAddAll: () => Promise<void>;
}) {
  const [busy, setBusy] = useState(false);
  return <Dialog title={`Found ${drafts.length} events`} onClose={onClose} label="Suggested events">
    <ul className="cal-drafts">
      {drafts.map((draft, index) => <li key={`${draft.title}-${index}`}>
        <div><strong>{draft.title}</strong><small>{draftWhen(draft)}{draft.location ? ` · ${draft.location}` : ""}</small></div>
        <Button onClick={() => onEdit(draft)}>Review</Button>
      </li>)}
    </ul>
    <footer className="cal-dialog-actions">
      <Button variant="primary" busy={busy} onClick={async () => { setBusy(true); await onAddAll(); setBusy(false); }}>
        Add all</Button>
      <Button variant="link" onClick={onClose}>Cancel</Button>
    </footer>
  </Dialog>;
}

// --- The assistant panel ----------------------------------------------------------------------------

function AssistantPanel({ request, tab, onTab, today, anchor, events, editable, onOpenDraft, onApplyChange, onDelete,
  onCreate, onRefresh, say, onShowDay }: {
  request: PageProps["request"]; tab: AssistTab; onTab: (tab: AssistTab) => void; today: string; anchor: string;
  events: CalendarEvent[]; editable: boolean; onOpenDraft: (draft: EventDraft) => void;
  onApplyChange: (event: CalendarEvent, body: Record<string, unknown>) => Promise<void>;
  onDelete: (event: CalendarEvent) => Promise<void>; onCreate: (draft: EventDraft) => Promise<void>;
  onRefresh: () => void; say: (tone: Toast["tone"], text: string) => void; onShowDay: (day: string) => void;
}) {
  const tabs: { id: AssistTab; label: string; icon: string }[] = [
    { id: "briefing", label: "Briefing", icon: ICONS.brief },
    { id: "ask", label: "Ask", icon: ICONS.chat },
    { id: "find", label: "Find time", icon: ICONS.search },
  ];
  return <aside className="cal-panel" aria-label="Calendar assistant">
    <div className="cal-panel-tabs" role="tablist">
      {tabs.map(item => <button key={item.id} type="button" role="tab" aria-selected={tab === item.id}
        className={tab === item.id ? "is-active" : ""} onClick={() => onTab(item.id)}>
        <Icon d={item.icon} /> {item.label}</button>)}
    </div>
    <div className="cal-panel-body">
      {tab === "briefing" && <BriefingTab request={request} today={today} anchor={anchor} say={say} onShowDay={onShowDay}
        reloadKey={events.length} />}
      {tab === "ask" && <AskTab request={request} editable={editable} onOpenDraft={onOpenDraft} onApplyChange={onApplyChange}
        onDelete={onDelete} onCreate={onCreate} say={say} />}
      {tab === "find" && <FindTimeTab request={request} today={today} editable={editable} onOpenDraft={onOpenDraft}
        say={say} onRefresh={onRefresh} />}
    </div>
  </aside>;
}

function BriefingTab({ request, today, anchor, say, onShowDay, reloadKey }: {
  request: PageProps["request"]; today: string; anchor: string; say: (tone: Toast["tone"], text: string) => void;
  onShowDay: (day: string) => void; reloadKey: number;
}) {
  const [span, setSpan] = useState<"today" | "tomorrow" | "week" | "shown">("today");
  const [answer, setAnswer] = useState<BriefingAnswer | null>(null);
  const [busy, setBusy] = useState(false);
  const spans = { today: [today, 1], tomorrow: [addDays(today, 1), 1], week: [today, 7], shown: [anchor, 1] } as const;

  const load = useCallback(async () => {
    const [start, days] = spans[span];
    setBusy(true);
    try {
      setAnswer(await request<BriefingAnswer>("/calendar/assist/briefing", { start, days }));
    } catch (error) {
      say("error", problemText(error));
    } finally {
      setBusy(false);
    }
  }, [request, span, today, anchor, say]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => { void load(); }, [load, reloadKey]);

  const analysis = answer?.analysis;
  const maxBusy = Math.max(60, ...(analysis?.days ?? []).map(day => day.busy_minutes));
  return <div className="cal-brief">
    <div className="cal-segment" role="group" aria-label="Briefing span">
      {(["today", "tomorrow", "week"] as const).map(item => <button key={item} type="button"
        className={span === item ? "is-active" : ""} onClick={() => setSpan(item)}>
        {item === "today" ? "Today" : item === "tomorrow" ? "Tomorrow" : "Next 7 days"}</button>)}
    </div>
    {busy && !answer && <div className="cal-skeleton"><span /><span /><span /></div>}
    {answer && <>
      <div className={`cal-brief-summary${busy ? " is-busy" : ""}`}>
        <Icon d={ICONS.spark} className="cal-icon cal-brief-spark" />
        {answer.summary ? <p>{answer.summary}</p>
          : <p className="helper">{answer.count ? `${answer.count} event${answer.count === 1 ? "" : "s"}.` : "Nothing planned."}
            {!answer.model && " The assistant's model is not answering, so this is the plain summary."}</p>}
      </div>
      {answer.tips.length > 0 && <ul className="cal-tips">{answer.tips.map(tip => <li key={tip}>{tip}</li>)}</ul>}
      {analysis && analysis.conflicts.length > 0 && <section className="cal-brief-block is-warn">
        <h4><Icon d={ICONS.warn} /> Clashes</h4>
        <ul>{analysis.conflicts.map(item => <li key={`${item.a.uid}${item.a.start}${item.b.uid}`}>
          <strong>{item.a.summary}</strong> and <strong>{item.b.summary}</strong> overlap {durationLabel(item.minutes)}
          <small>{clockOf(wall(item.b.start))} · {shortDate(dayOf(wall(item.b.start)))}</small></li>)}</ul>
      </section>}
      {analysis && analysis.back_to_back.length > 0 && <section className="cal-brief-block">
        <h4><Icon d={ICONS.clock} /> Back to back</h4>
        <ul>{analysis.back_to_back.map(item => <li key={`${item.a.uid}${item.a.start}`}>
          <strong>{item.a.summary}</strong> → <strong>{item.b.summary}</strong>
          <small>{item.gap_minutes ? `${item.gap_minutes} min between` : "no break"}</small></li>)}</ul>
      </section>}
      {analysis && <section className="cal-brief-block">
        <h4>Load</h4>
        <ul className="cal-load">{analysis.days.map(day => <li key={day.date}>
          <button type="button" onClick={() => onShowDay(day.date)}>
            <span className="cal-load-day">{answer.days > 1 ? shortDate(day.date) : longDate(day.date)}</span>
            <span className="cal-load-bar"><span style={{ width: `${Math.min(100, (day.busy_minutes / maxBusy) * 100)}%` }} /></span>
            <span className="cal-load-text">{day.events ? `${day.events} · ${durationLabel(day.busy_minutes)}` : "free"}</span>
          </button>
          {day.longest_free && day.longest_free.minutes >= 45 && <small className="cal-free">
            Longest free stretch {clockOf(wall(day.longest_free.start))}–{clockOf(wall(day.longest_free.end))}
            {" "}({durationLabel(day.longest_free.minutes)})</small>}
          {day.all_day.length > 0 && <small className="cal-free">{day.all_day.join(" · ")}</small>}
        </li>)}</ul>
      </section>}
      <Button variant="link" onClick={load} busy={busy}>Refresh</Button>
    </>}
  </div>;
}

function ProposalCard({ proposal, editable, onApply, onDismiss, onReview }: {
  proposal: ProposalItem; editable: boolean;
  onApply: () => void; onDismiss: () => void; onReview?: () => void;
}) {
  let title: ReactNode;
  let detail: ReactNode = null;
  if (proposal.action === "create") {
    title = <>Add <strong>{proposal.draft.title}</strong></>;
    detail = draftWhen(proposal.draft);
  } else if (proposal.action === "delete") {
    title = <>Delete <strong>{proposal.event.summary}</strong></>;
    detail = `${longDate(dayOf(wall(proposal.event.start)))} · ${timeLabel(proposal.event)}`;
  } else {
    title = <>Change <strong>{proposal.event.summary}</strong></>;
    const parts: string[] = [];
    if (proposal.changes.title) parts.push(`rename to “${proposal.changes.title}”`);
    if (proposal.changes.start) {
      parts.push(`move to ${longDate(dayOf(wall(proposal.changes.start)))} ${proposal.changes.all_day ? "all day"
        : clockOf(wall(proposal.changes.start))}`);
    }
    if (proposal.changes.location) parts.push(`place: ${proposal.changes.location}`);
    if (proposal.changes.description) parts.push("update notes");
    detail = parts.join(", ");
  }
  return <div className={`cal-proposal is-${proposal.action}${proposal.state ? ` is-${proposal.state}` : ""}`}>
    <p className="cal-proposal-title">{title}</p>
    {detail && <p className="cal-proposal-detail">{detail}</p>}
    {proposal.reason && <p className="cal-proposal-reason">{proposal.reason}</p>}
    {proposal.state === "applied" && <p className="cal-proposal-done"><Icon d={ICONS.check} /> Done</p>}
    {proposal.state === "dismissed" && <p className="cal-proposal-done">Dismissed</p>}
    {editable && !proposal.state && <div className="button-line">
      <Button variant={proposal.action === "delete" ? "danger" : "primary"} onClick={onApply}>
        {proposal.action === "create" ? "Add" : proposal.action === "delete" ? "Delete" : "Apply"}</Button>
      {onReview && <Button onClick={onReview}>Review</Button>}
      <Button variant="link" onClick={onDismiss}>Dismiss</Button>
    </div>}
    {proposal.state === "busy" && <p className="helper">Working…</p>}
  </div>;
}

function AskTab({ request, editable, onOpenDraft, onApplyChange, onDelete, onCreate, say }: {
  request: PageProps["request"]; editable: boolean; onOpenDraft: (draft: EventDraft) => void;
  onApplyChange: (event: CalendarEvent, body: Record<string, unknown>) => Promise<void>;
  onDelete: (event: CalendarEvent) => Promise<void>; onCreate: (draft: EventDraft) => Promise<void>;
  say: (tone: Toast["tone"], text: string) => void;
}) {
  const [turns, setTurns] = useState<ChatTurn[]>([]);
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);
  const end = useRef<HTMLDivElement>(null);

  useEffect(() => { end.current?.scrollIntoView?.({ block: "end" }); }, [turns, busy]);

  async function send(text: string) {
    const question = text.trim();
    if (!question || busy) return;
    const history = turns.slice(-10).map(turn => ({ role: turn.role, text: turn.text }));
    setTurns(current => [...current, { role: "user", text: question }]);
    setMessage("");
    setBusy(true);
    try {
      const answer = await request<{ reply: string; proposals: Proposal[] }>("/calendar/assist/ask",
        { message: question, history });
      setTurns(current => [...current, { role: "assistant", text: answer.reply, proposals: answer.proposals }]);
    } catch (error) {
      setTurns(current => [...current, { role: "assistant", text: problemText(error) }]);
    } finally {
      setBusy(false);
    }
  }

  function mark(turnIndex: number, proposalIndex: number, state: "applied" | "dismissed" | "busy" | undefined) {
    setTurns(current => current.map((turn, index) => index !== turnIndex ? turn : {
      ...turn, proposals: turn.proposals?.map((item, inner) => inner === proposalIndex ? { ...item, state } : item),
    }));
  }

  async function apply(turnIndex: number, proposalIndex: number, proposal: Proposal) {
    mark(turnIndex, proposalIndex, "busy");
    try {
      if (proposal.action === "create") await onCreate(proposal.draft);
      else if (proposal.action === "delete") await onDelete(proposal.event);
      else {
        const body = proposalBody(proposal.event, proposal.changes);
        if (!body) throw new Error("That change is already in the calendar.");
        await onApplyChange(proposal.event, body);
      }
      mark(turnIndex, proposalIndex, "applied");
    } catch (error) {
      mark(turnIndex, proposalIndex, undefined);
      say("error", problemText(error));
    }
  }

  return <div className="cal-ask">
    <div className="cal-ask-log" aria-live="polite">
      {!turns.length && <div className="cal-ask-intro">
        <p className="helper">Ask about your calendar, or tell me what to change. I suggest; you apply.</p>
        <div className="cal-chips">{ASK_SUGGESTIONS.map(item => <button key={item} type="button" onClick={() => send(item)}>{item}</button>)}</div>
      </div>}
      {turns.map((turn, turnIndex) => <div key={turnIndex} className={`cal-msg is-${turn.role}`}>
        <p>{turn.text}</p>
        {turn.proposals?.map((proposal, proposalIndex) => <ProposalCard key={proposalIndex} proposal={proposal}
          editable={editable} onApply={() => apply(turnIndex, proposalIndex, proposal)}
          onDismiss={() => mark(turnIndex, proposalIndex, "dismissed")}
          onReview={proposal.action === "create" ? () => onOpenDraft(proposal.draft) : undefined} />)}
      </div>)}
      {busy && <div className="cal-msg is-assistant is-typing"><span /><span /><span /></div>}
      <div ref={end} />
    </div>
    <form className="cal-ask-form" onSubmit={event => { event.preventDefault(); void send(message); }}>
      <textarea value={message} onChange={event => setMessage(event.target.value)} rows={2} maxLength={2000}
        placeholder="Ask or tell the calendar…" aria-label="Message the calendar assistant"
        onKeyDown={event => { if (event.key === "Enter" && !event.shiftKey) { event.preventDefault(); void send(message); } }} />
      <Button type="submit" variant="primary" busy={busy} disabled={!message.trim()}>Send</Button>
    </form>
  </div>;
}

function FindTimeTab({ request, today, editable, onOpenDraft, say }: {
  request: PageProps["request"]; today: string; editable: boolean; onOpenDraft: (draft: EventDraft) => void;
  say: (tone: Toast["tone"], text: string) => void; onRefresh: () => void;
}) {
  const [text, setText] = useState("");
  const [duration, setDuration] = useState(60);
  const [start, setStart] = useState(today);
  const [days, setDays] = useState(7);
  const [dayStart, setDayStart] = useState("08:00");
  const [dayEnd, setDayEnd] = useState("18:00");
  const [weekdays, setWeekdays] = useState(true);
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<{ slots: Slot[]; title: string | null } | null>(null);

  async function search(event?: FormEvent, words = false) {
    event?.preventDefault();
    setBusy(true);
    try {
      const body: Record<string, unknown> = { duration_minutes: duration, start, days, day_start: dayStart,
        day_end: dayEnd, weekdays_only: weekdays };
      if (words && text.trim()) body.text = text.trim();
      const answer = await request<{ slots: Slot[]; title: string | null; settings: Record<string, unknown> }>(
        "/calendar/assist/find-time", body);
      const settings = answer.settings;
      if (typeof settings.duration_minutes === "number") setDuration(settings.duration_minutes);
      if (typeof settings.days === "number") setDays(settings.days);
      if (typeof settings.day_start === "string") setDayStart(settings.day_start);
      if (typeof settings.day_end === "string") setDayEnd(settings.day_end);
      if (typeof settings.weekdays_only === "boolean") setWeekdays(settings.weekdays_only);
      if (typeof settings.start === "string") setStart(settings.start);
      setResult({ slots: answer.slots, title: answer.title });
    } catch (error) {
      say("error", problemText(error));
    } finally {
      setBusy(false);
    }
  }

  return <div className="cal-find">
    <form className="cal-find-words" onSubmit={event => search(event, true)}>
      <Icon d={ICONS.spark} className="cal-icon cal-quick-icon" />
      <input value={text} onChange={event => setText(event.target.value)} maxLength={300}
        placeholder="90 minutes with Anna next week, afternoons" aria-label="Describe the time you need" />
      <Button type="submit" busy={busy} disabled={!text.trim()}>Find</Button>
    </form>
    <form className="cal-find-form" onSubmit={event => search(event)}>
      <label className="field"><span className="field-label">Length</span>
        <select value={duration} onChange={event => setDuration(Number(event.target.value))}>
          {[15, 30, 45, 60, 90, 120, 180, 240].map(value => <option key={value} value={value}>{durationLabel(value)}</option>)}
          {![15, 30, 45, 60, 90, 120, 180, 240].includes(duration) && <option value={duration}>{durationLabel(duration)}</option>}
        </select></label>
      <label className="field"><span className="field-label">From</span>
        <input type="date" value={start} min={today} onChange={event => setStart(event.target.value)} /></label>
      <label className="field"><span className="field-label">Within</span>
        <select value={days} onChange={event => setDays(Number(event.target.value))}>
          {[1, 2, 3, 5, 7, 14, 21, 31].map(value => <option key={value} value={value}>{value === 1 ? "1 day" : `${value} days`}</option>)}
          {![1, 2, 3, 5, 7, 14, 21, 31].includes(days) && <option value={days}>{days} days</option>}
        </select></label>
      <label className="field"><span className="field-label">Between</span>
        <span className="cal-editor-pair"><input type="time" value={dayStart} onChange={event => setDayStart(event.target.value)} />
          <input type="time" value={dayEnd} onChange={event => setDayEnd(event.target.value)} /></span></label>
      <label className="cal-switch"><input type="checkbox" checked={weekdays} onChange={event => setWeekdays(event.target.checked)} />
        Weekdays only</label>
      <Button type="submit" busy={busy}>Search</Button>
    </form>
    {result && (result.slots.length ? <ul className="cal-slots">
      {result.slots.map(slot => {
        const begin = wall(slot.start);
        return <li key={slot.start}>
          <button type="button" disabled={!editable} onClick={() => onOpenDraft({
            title: result.title ?? "", start: localOf(begin), end: localOf(wall(slot.end)), all_day: false,
            location: null, description: null, repeat: null,
          })}>
            <strong>{longDate(dayOf(begin))}</strong>
            <span>{clockOf(begin)}–{clockOf(wall(slot.end))}</span>
            <small>{durationLabel(slot.free_minutes)} free</small>
          </button>
        </li>;
      })}
    </ul> : <p className="helper">No free time fits. Try a longer span, other hours or a shorter length.</p>)}
  </div>;
}


