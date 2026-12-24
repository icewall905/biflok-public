// Calendar page helpers: wall-clock date math, the month grid, the day layout of overlapping
// events, repeat and alarm choices, and the request bodies the page sends.
//
// Times: the server says every event in the person's own timezone (an ISO string with that
// zone's offset, or a plain date for an all-day event), and reads a time sent without an
// offset in the same zone. So the page works on the *wall clock* of those strings and never on
// the browser's timezone: a wall moment is milliseconds of a naive UTC date built from the
// string's own digits ("2027-01-05T19:00:00+01:00" -> Date.UTC(2027, 0, 5, 19, 0)).

export type CalendarView = "month" | "week" | "day" | "agenda";

export type CalendarEvent = {
  uid: string | null;
  href: string | null;
  summary: string | null;
  start: string | null;
  end: string | null;
  all_day: boolean;
  rrule: string | null;
  recurring: boolean;
  location: string | null;
  description: string | null;
  alarm_minutes?: number | null;
  etag?: string | null;
  editable?: boolean;
  /** The calendar (collection address) the event is in, when the person shows several. */
  calendar?: string | null;
  /** That calendar's colour, filled in by the page from the calendar list. */
  color?: string | null;
  calendar_name?: string | null;
};

/** One of the person's calendars, as GET /calendar/calendars lists it. */
export type CalendarInfo = {
  url: string;
  name: string;
  color: string | null;
  writable: boolean;
  shown?: boolean;
  default?: boolean;
};

export type CalendarStatus = { connected: boolean; timezone: string; message: string | null; household: boolean };
export type EventsPage = {
  timezone: string;
  source: "caldav" | "household";
  events: CalendarEvent[];
  calendars?: CalendarInfo[];
  default_calendar?: string;
};

/** Each event with its calendar's colour and name, when the page lists several calendars. */
export function withCalendars(page: EventsPage): CalendarEvent[] {
  const byUrl = new Map((page.calendars ?? []).map(item => [item.url, item]));
  return page.events.map(event => {
    const info = event.calendar ? byUrl.get(event.calendar) : undefined;
    return info ? { ...event, color: info.color, calendar_name: info.name } : event;
  });
}

/** An inline tint for an event whose calendar has a colour; the hashed tint class stays the fallback. */
export function tintStyle(event: Pick<CalendarEvent, "color">): Record<string, string> | undefined {
  return event.color && /^#[0-9a-f]{6}$/i.test(event.color) ? { "--tint": event.color } : undefined;
}

/** The calendars a new event may go into, default first. */
export function writableCalendars(calendars: readonly CalendarInfo[], defaultUrl?: string): CalendarInfo[] {
  const usable = calendars.filter(item => item.writable && item.shown !== false);
  return [...usable].sort((a, b) => Number(b.url === defaultUrl) - Number(a.url === defaultUrl));
}

/** What the editor holds: wall-clock strings, `YYYY-MM-DD` and `HH:MM`. */
export type EventForm = {
  title: string;
  allDay: boolean;
  startDate: string;
  startTime: string;
  endDate: string;
  endTime: string;
  location: string;
  description: string;
  repeat: string;
  alarm: string;
  /** The calendar a new event goes into; empty for the default one. */
  calendar?: string;
};

/** A model's event suggestion (quick add, a create proposal, find time). */
export type EventDraft = {
  title: string;
  start: string;
  end: string;
  all_day: boolean;
  location: string | null;
  description: string | null;
  repeat: string | null;
};

export type Proposal =
  | { action: "create"; draft: EventDraft; reason: string | null }
  | { action: "update"; event: CalendarEvent; changes: Partial<EventDraft>; reason: string | null }
  | { action: "delete"; event: CalendarEvent; reason: string | null };

export type Slot = { start: string; end: string; free_minutes: number };

export type DayLoad = {
  date: string;
  events: number;
  all_day: string[];
  busy_minutes: number;
  first_start: string | null;
  last_end: string | null;
  longest_free: { start: string; end: string; minutes: number } | null;
  outside_hours: { uid: string | null; summary: string | null; start: string | null }[];
};
export type EventLabel = { uid: string | null; summary: string | null; start: string | null; end: string | null };
export type Analysis = {
  conflicts: { a: EventLabel; b: EventLabel; minutes: number }[];
  back_to_back: { a: EventLabel; b: EventLabel; gap_minutes: number }[];
  days: DayLoad[];
  next: EventLabel | null;
};
export type BriefingAnswer = {
  start: string; days: number; summary: string | null; tips: string[]; model: boolean;
  analysis: Analysis; count: number;
};

export const MINUTE = 60_000;
export const DAY = 86_400_000;
export const WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
const MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August",
  "September", "October", "November", "December"];

const pad = (value: number) => String(value).padStart(2, "0");

/** The wall moment an ISO string names, in its own digits; NaN when it names none. */
export function wall(iso: string | null | undefined): number {
  const match = /^(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2}):(\d{2})(?::(\d{2}))?)?/.exec(iso ?? "");
  if (!match) return Number.NaN;
  const [, y, m, d, hh, mm, ss] = match;
  return Date.UTC(Number(y), Number(m) - 1, Number(d), Number(hh ?? 0), Number(mm ?? 0), Number(ss ?? 0));
}

export const dayOf = (moment: number) => new Date(moment).toISOString().slice(0, 10);
export const clockOf = (moment: number) => new Date(moment).toISOString().slice(11, 16);
export const localOf = (moment: number) => new Date(moment).toISOString().slice(0, 16);
export const minutesOf = (moment: number) => Math.floor((moment % DAY + DAY) % DAY / MINUTE);

export function addDays(day: string, count: number): string {
  return dayOf(wall(day) + count * DAY);
}

/** 0 = Monday … 6 = Sunday. */
export const weekdayOf = (day: string) => (new Date(wall(day)).getUTCDay() + 6) % 7;

export const startOfWeek = (day: string) => addDays(day, -weekdayOf(day));
export const startOfMonth = (day: string) => `${day.slice(0, 7)}-01`;

export function addMonths(day: string, count: number): string {
  const date = new Date(wall(day));
  const target = new Date(Date.UTC(date.getUTCFullYear(), date.getUTCMonth() + count, 1));
  const last = new Date(Date.UTC(target.getUTCFullYear(), target.getUTCMonth() + 1, 0)).getUTCDate();
  target.setUTCDate(Math.min(date.getUTCDate(), last));
  return dayOf(target.getTime());
}

/** The 42 days a month view shows, from the Monday on or before the first. */
export function monthGrid(day: string): string[] {
  const first = startOfWeek(startOfMonth(day));
  return Array.from({ length: 42 }, (_, index) => addDays(first, index));
}

/** The days a view loads: `start` inclusive, `end` exclusive. */
export function rangeFor(view: CalendarView, anchor: string): { start: string; end: string } {
  if (view === "day") return { start: anchor, end: addDays(anchor, 1) };
  if (view === "week") { const start = startOfWeek(anchor); return { start, end: addDays(start, 7) }; }
  if (view === "agenda") return { start: anchor, end: addDays(anchor, 30) };
  const grid = monthGrid(anchor);
  return { start: grid[0], end: addDays(grid[41], 1) };
}

/** Where the previous/next buttons go from the anchor in each view. */
export function stepAnchor(view: CalendarView, anchor: string, direction: 1 | -1): string {
  if (view === "month") return addMonths(anchor, direction);
  if (view === "week") return addDays(anchor, 7 * direction);
  if (view === "agenda") return addDays(anchor, 30 * direction);
  return addDays(anchor, direction);
}

export function monthName(day: string): string {
  return MONTHS[Number(day.slice(5, 7)) - 1] ?? "";
}

export function shortDate(day: string): string {
  return `${Number(day.slice(8, 10))} ${monthName(day).slice(0, 3)}`;
}

export function longDate(day: string): string {
  const weekday = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"][weekdayOf(day)];
  return `${weekday} ${Number(day.slice(8, 10))} ${monthName(day)}`;
}

/** The toolbar heading for a view. */
export function titleFor(view: CalendarView, anchor: string): string {
  const year = anchor.slice(0, 4);
  if (view === "month") return `${monthName(anchor)} ${year}`;
  if (view === "day") return `${longDate(anchor)} ${year}`;
  const { start, end } = rangeFor(view, anchor);
  const last = addDays(end, -1);
  if (start.slice(0, 7) === last.slice(0, 7)) {
    return `${Number(start.slice(8, 10))}–${Number(last.slice(8, 10))} ${monthName(start)} ${year}`;
  }
  const endYear = last.slice(0, 4);
  return `${shortDate(start)}${start.slice(0, 4) !== endYear ? ` ${start.slice(0, 4)}` : ""} – ${shortDate(last)} ${endYear}`;
}

/** The wall clock now in the person's timezone (the browser's own when the zone is unknown). */
export function nowIn(zone: string | null | undefined, at: Date = new Date()): number {
  try {
    const parts = Object.fromEntries(new Intl.DateTimeFormat("en-CA", {
      timeZone: zone || undefined, year: "numeric", month: "2-digit", day: "2-digit",
      hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23",
    }).formatToParts(at).map(part => [part.type, part.value]));
    return Date.UTC(Number(parts.year), Number(parts.month) - 1, Number(parts.day),
      Number(parts.hour), Number(parts.minute), Number(parts.second));
  } catch {
    return at.getTime() - at.getTimezoneOffset() * MINUTE;
  }
}

/** An event's two wall moments; an end that is missing or not after the start is the start. */
export function spanOf(event: Pick<CalendarEvent, "start" | "end" | "all_day">): [number, number] {
  const start = wall(event.start);
  let end = wall(event.end);
  if (!Number.isFinite(end) || end <= start) end = event.all_day ? start + DAY : start;
  return [start, end];
}

/** A stable key for one occurrence. */
export const eventKey = (event: Pick<CalendarEvent, "uid" | "href" | "start">) =>
  `${event.uid ?? event.href ?? "?"}|${event.start ?? ""}`;

/** The link that opens the calendar on one day, with one event open when it is given. */
export function calendarLink(day: string, event?: Pick<CalendarEvent, "uid" | "href" | "start">): string {
  return `/me/calendar?${new URLSearchParams(event ? { date: day, event: eventKey(event) } : { date: day })}`;
}

/** The events that touch one day, all-day ones first, then by start. */
export function eventsOn(events: CalendarEvent[], day: string): CalendarEvent[] {
  const open = wall(day);
  const close = open + DAY;
  return events.filter(event => {
    const [start, end] = spanOf(event);
    if (!Number.isFinite(start)) return false;
    return start < close && (end > open || (end === start && start >= open));
  }).sort((a, b) => Number(b.all_day) - Number(a.all_day) || wall(a.start) - wall(b.start)
    || (a.summary ?? "").localeCompare(b.summary ?? ""));
}

export type Placed = { event: CalendarEvent; top: number; height: number; column: number; columns: number };

/**
 * The timed events of one day as the week and day views draw them: minutes from midnight and
 * side-by-side columns for the ones that overlap (each cluster of overlapping events shares
 * its width). Events shorter than `minimum` minutes are drawn `minimum` tall.
 */
export function layoutDay(events: CalendarEvent[], day: string, minimum = 20): Placed[] {
  const open = wall(day);
  const close = open + DAY;
  const timed = events.filter(event => !event.all_day).map(event => {
    const [start, end] = spanOf(event);
    const top = Math.max(0, (start - open) / MINUTE);
    const bottom = Math.min(1440, (Math.max(end, start + minimum * MINUTE) - open) / MINUTE);
    return { event, top, bottom, start };
  }).filter(item => item.start < close && item.bottom > 0 && Number.isFinite(item.top))
    .sort((a, b) => a.top - b.top || b.bottom - a.bottom);
  const placed: Placed[] = [];
  let cluster: { item: (typeof timed)[number]; column: number }[] = [];
  let clusterEnd = -1;
  const flush = () => {
    const columns = Math.max(1, ...cluster.map(entry => entry.column + 1));
    for (const entry of cluster) {
      placed.push({ event: entry.item.event, top: entry.item.top, height: Math.max(minimum, entry.item.bottom - entry.item.top),
        column: entry.column, columns });
    }
    cluster = [];
  };
  for (const item of timed) {
    if (item.top >= clusterEnd && cluster.length) flush();
    const ends: number[] = [];
    for (const entry of cluster) ends[entry.column] = Math.max(ends[entry.column] ?? -1, entry.item.bottom);
    let column = ends.findIndex(end => end <= item.top);
    if (column === -1) column = ends.length;
    cluster.push({ item, column });
    clusterEnd = Math.max(clusterEnd, item.bottom);
  }
  if (cluster.length) flush();
  return placed;
}

/** The keys of timed events that overlap another one. */
export function conflicting(events: CalendarEvent[]): Set<string> {
  const timed = events.filter(event => !event.all_day).map(event => ({ event, span: spanOf(event) }))
    .filter(item => Number.isFinite(item.span[0])).sort((a, b) => a.span[0] - b.span[0]);
  const found = new Set<string>();
  for (let i = 0; i < timed.length; i++) {
    for (let j = i + 1; j < timed.length && timed[j].span[0] < timed[i].span[1]; j++) {
      if (timed[j].span[1] > timed[i].span[0] && timed[j].span[0] !== timed[j].span[1]) {
        found.add(eventKey(timed[i].event));
        found.add(eventKey(timed[j].event));
      }
    }
  }
  return found;
}

/** "09:00–10:30", "All day", or "All day · 3 days". */
export function timeLabel(event: CalendarEvent): string {
  const [start, end] = spanOf(event);
  if (!Number.isFinite(start)) return "";
  if (event.all_day) {
    const days = Math.round((end - start) / DAY);
    return days > 1 ? `All day · ${days} days` : "All day";
  }
  if (end === start) return clockOf(start);
  const sameDay = dayOf(start) === dayOf(end - 1);
  return sameDay ? `${clockOf(start)}–${clockOf(end)}` : `${clockOf(start)} – ${shortDate(dayOf(end))} ${clockOf(end)}`;
}

export function durationLabel(minutes: number): string {
  if (minutes < 60) return `${minutes} min`;
  const hours = Math.floor(minutes / 60);
  const rest = minutes % 60;
  return rest ? `${hours} h ${rest} min` : `${hours} h`;
}

// --- Repeat and alarm choices ---------------------------------------------------------------------

export const REPEAT_CHOICES: { value: string; label: string }[] = [
  { value: "", label: "Does not repeat" },
  { value: "FREQ=DAILY", label: "Every day" },
  { value: "FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR", label: "Every weekday" },
  { value: "FREQ=WEEKLY", label: "Every week" },
  { value: "FREQ=WEEKLY;INTERVAL=2", label: "Every other week" },
  { value: "FREQ=MONTHLY", label: "Every month" },
  { value: "FREQ=YEARLY", label: "Every year" },
];

export const ALARM_CHOICES: { value: string; label: string }[] = [
  { value: "", label: "No alert" },
  { value: "0", label: "At the start" },
  { value: "5", label: "5 minutes before" },
  { value: "10", label: "10 minutes before" },
  { value: "15", label: "15 minutes before" },
  { value: "30", label: "30 minutes before" },
  { value: "60", label: "1 hour before" },
  { value: "120", label: "2 hours before" },
  { value: "1440", label: "1 day before" },
];

const DAY_NAMES: Record<string, string> = { MO: "Monday", TU: "Tuesday", WE: "Wednesday", TH: "Thursday",
  FR: "Friday", SA: "Saturday", SU: "Sunday" };

/** A rule in words: "Every week on Tuesday", "Every 2 months", or the rule itself. */
export function repeatLabel(rule: string | null | undefined): string | null {
  if (!rule) return null;
  const known = REPEAT_CHOICES.find(choice => choice.value && choice.value === rule.toUpperCase());
  if (known) return known.label;
  const parts = Object.fromEntries(rule.toUpperCase().split(";").map(part => part.split("=") as [string, string]));
  const unit = { DAILY: "day", WEEKLY: "week", MONTHLY: "month", YEARLY: "year" }[parts.FREQ ?? ""];
  if (!unit) return rule;
  const every = Number(parts.INTERVAL ?? 1);
  let words = every > 1 ? `Every ${every} ${unit}s` : `Every ${unit}`;
  if (parts.BYDAY) {
    const days = parts.BYDAY.split(",").map(code => DAY_NAMES[code.replace(/^[-+\d]+/, "")] ?? code);
    words += ` on ${days.join(", ")}`;
  }
  if (parts.COUNT) words += `, ${parts.COUNT} times`;
  if (parts.UNTIL) words += `, until ${parts.UNTIL.slice(0, 4)}-${parts.UNTIL.slice(4, 6)}-${parts.UNTIL.slice(6, 8)}`;
  return words;
}

/** The repeat options for a form: the presets, plus the event's own rule when it is not one. */
export function repeatOptions(current: string): { value: string; label: string }[] {
  if (!current || REPEAT_CHOICES.some(choice => choice.value === current)) return REPEAT_CHOICES;
  return [...REPEAT_CHOICES, { value: current, label: repeatLabel(current) ?? current }];
}

export function alarmOptions(current: string): { value: string; label: string }[] {
  if (current === "" || ALARM_CHOICES.some(choice => choice.value === current)) return ALARM_CHOICES;
  return [...ALARM_CHOICES, { value: current, label: `${durationLabel(Number(current))} before` }];
}

export function alarmLabel(minutes: number | null | undefined): string | null {
  if (minutes == null) return null;
  return ALARM_CHOICES.find(choice => choice.value === String(minutes))?.label
    ?? `${durationLabel(minutes)} before`;
}

// --- Forms and request bodies --------------------------------------------------------------------

/** A blank form starting at a wall moment, an hour long (or a whole day). */
export function blankForm(start: number, allDay = false, minutes = 60): EventForm {
  const end = allDay ? start : start + minutes * MINUTE;
  return {
    title: "", allDay, startDate: dayOf(start), startTime: clockOf(start), endDate: dayOf(end),
    endTime: clockOf(end), location: "", description: "", repeat: "", alarm: allDay ? "" : "10",
  };
}

/** The form for an event or a draft. An all-day end shows as the last day, not the day after. */
export function formOf(event: CalendarEvent | EventDraft): EventForm {
  const allDay = event.all_day;
  const [start, end] = spanOf(event);
  const last = allDay ? end - DAY : end;
  const title = "summary" in event ? event.summary ?? "" : event.title;
  const repeat = "rrule" in event ? event.rrule ?? "" : event.repeat ?? "";
  const alarm = "alarm_minutes" in event && event.alarm_minutes != null ? String(event.alarm_minutes) : "";
  return {
    title, allDay, startDate: dayOf(start), startTime: allDay ? "09:00" : clockOf(start),
    endDate: dayOf(Math.max(last, start)), endTime: allDay ? "10:00" : clockOf(end),
    location: event.location ?? "", description: event.description ?? "", repeat, alarm,
    calendar: "calendar" in event ? event.calendar ?? "" : "",
  };
}

/** The moments a form names, as the server reads them; null when the end is before the start. */
export function formSpan(form: EventForm): { start: string; end: string } | null {
  if (form.allDay) {
    if (!form.startDate) return null;
    const last = form.endDate && form.endDate >= form.startDate ? form.endDate : form.startDate;
    return { start: form.startDate, end: addDays(last, 1) };
  }
  const start = `${form.startDate}T${form.startTime || "09:00"}`;
  const end = `${form.endDate || form.startDate}T${form.endTime || form.startTime || "10:00"}`;
  if (!form.startDate || wall(end) <= wall(start)) return null;
  return { start, end };
}

/** The body of POST /calendar/events for a form. */
export function createBody(form: EventForm): Record<string, unknown> | null {
  const span = formSpan(form);
  if (!span || !form.title.trim()) return null;
  return {
    title: form.title.trim(), start: span.start, end: span.end, all_day: form.allDay,
    location: form.location.trim() || null, description: form.description.trim() || null,
    repeat: form.repeat || null, alarm_minutes: form.alarm === "" ? null : Number(form.alarm),
    ...(form.calendar ? { calendar: form.calendar } : {}),
  };
}

/** The body of PUT /calendar/events: only what changed from the event, plus who it is. */
export function changeBody(event: CalendarEvent, form: EventForm): Record<string, unknown> | null {
  const before = formOf(event);
  const span = formSpan(form);
  if (!span || !form.title.trim() || !event.href) return null;
  const body: Record<string, unknown> = { href: event.href, uid: event.uid };
  if (form.title.trim() !== before.title) body.title = form.title.trim();
  const beforeSpan = formSpan(before);
  if (form.allDay !== before.allDay || span.start !== beforeSpan?.start || span.end !== beforeSpan?.end) {
    body.start = span.start;
    body.end = span.end;
    if (form.allDay !== before.allDay) body.all_day = form.allDay;
    if (event.recurring && event.start) body.occurrence_start = event.start;
  }
  if (form.location.trim() !== before.location) body.location = form.location.trim();
  if (form.description.trim() !== before.description) body.description = form.description.trim();
  if (form.repeat !== before.repeat) body.repeat = form.repeat;
  if (form.alarm !== before.alarm) body.alarm_minutes = form.alarm === "" ? null : Number(form.alarm);
  return body;
}

/** True when a change body changes something beyond naming the event. */
export const changesSomething = (body: Record<string, unknown>) =>
  Object.keys(body).some(key => key !== "href" && key !== "uid");

/** A proposal's change applied to the event it names, as a PUT body. */
/** A new start with no end keeps the event's length. */
function movedEnd(event: CalendarEvent, start: string | null | undefined): string | null {
  const moved = wall(start);
  if (!start || !Number.isFinite(moved)) return event.end;
  const [from, to] = spanOf(event);
  const end = moved + (to - from);
  return start.length === 10 ? dayOf(end) : localOf(end);
}

export function proposalBody(event: CalendarEvent, changes: Partial<EventDraft>): Record<string, unknown> | null {
  const draft: CalendarEvent = {
    ...event,
    summary: changes.title ?? event.summary,
    start: changes.start ?? event.start,
    end: changes.end ?? movedEnd(event, changes.start),
    all_day: changes.all_day ?? event.all_day,
    location: changes.location ?? event.location,
    description: changes.description ?? event.description,
  };
  const body = changeBody(event, formOf(draft));
  return body && changesSomething(body) ? body : null;
}

/** A gentle line for the time until the next event: "in 25 min", "in 3 h", "now". */
export function untilLabel(now: number, event: CalendarEvent): string | null {
  const [start, end] = spanOf(event);
  if (!Number.isFinite(start)) return null;
  if (start <= now && now < end) return "now";
  const minutes = Math.round((start - now) / MINUTE);
  if (minutes < 0) return null;
  if (minutes < 60) return `in ${minutes} min`;
  if (minutes < 60 * 24) return `in ${Math.round(minutes / 60)} h`;
  return `in ${Math.round(minutes / 1440)} days`;
}

/** A colour index for an event, stable per title, for the six calendar tints. */
export function tintOf(event: Pick<CalendarEvent, "summary" | "uid">): number {
  const text = (event.summary ?? event.uid ?? "").toLowerCase();
  let hash = 0;
  for (let index = 0; index < text.length; index++) hash = (hash * 31 + text.charCodeAt(index)) >>> 0;
  return hash % 6;
}

export { pad };
