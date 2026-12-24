// Words and shapes for the Week page. No imports, so `node --test` loads it as code.

export type Person = { key: string; name: string; known: boolean };
export type WeekEvent = { people: string[]; title: string | null; all_day: boolean; start: string; end: string };
export type DutyState = "assigned" | "unconfirmed" | "conflict" | "proposed" | "uncovered" | "unknown" | "skipped";
export type DutyDay = {
  duty_id: number; title: string; day: string; start: string; end: string; state: DutyState;
  person: string | null; free: string[]; busy: string[]; unknown: string[]; decided: boolean;
};
export type Dinner = {
  state: "chosen" | "suggested" | "open"; name: string | null; source: string | null; suggested: string[];
  nobody_home: boolean;
};
export type WeekDay = {
  date: string; events: WeekEvent[]; duties: DutyDay[]; dinner: Dinner | null;
  parcels: { person: string; label: string }[];
};
export type Choice = "yes" | "no" | "skip" | "both" | "calendar" | "reminder";
export type Question = {
  id: number; kind: "take" | "cover" | "write"; duty_id: number; day: string; title: string; start: string;
  approvers: string[]; answers: Record<string, string>; choices: Choice[];
};
export type Duty = {
  id: number; title: string; rrule: string; starts_on: string; start_time: string; minutes: number;
  eligible: string[]; usual: string | null; enabled: boolean;
};
export type DutyForm = {
  title: string; days: string[]; every: string; starts_on: string; start_time: string; minutes: number | null;
  eligible: string[]; usual: string; enabled: boolean; rrule: string | null;
};

export const WEEKDAYS = ["MO", "TU", "WE", "TH", "FR", "SA", "SU"] as const;
export const WEEKDAY_NAMES = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"] as const;

/** The clock time as the household's own zone wrote it, wherever the browser is. */
export const clock = (iso: string) => iso.slice(11, 16);

export function addDays(day: string, count: number): string {
  const moment = new Date(`${day}T12:00:00Z`);
  moment.setUTCDate(moment.getUTCDate() + count);
  return moment.toISOString().slice(0, 10);
}

/** The Monday of the week a day is in. */
export const mondayOf = (day: string) => addDays(day, -((new Date(`${day}T12:00:00Z`).getUTCDay() + 6) % 7));

const who = (key: string | null, names: Record<string, string>, me: string) =>
  key === me ? "You" : names[key ?? ""] ?? key ?? "Nobody";

export const needsSomebody = (state: DutyState) => state === "conflict" || state === "proposed" || state === "uncovered";

export function dutyWords(duty: DutyDay, names: Record<string, string>, me: string): string {
  const person = who(duty.person, names, me);
  const are = person === "You" ? "are" : "is";
  switch (duty.state) {
    case "assigned": return person;
    case "unconfirmed": return `${person} (calendar not read)`;
    case "conflict": return `${person} ${are} busy then`;
    case "proposed": return `Nobody yet. ${person} ${are} free`;
    case "uncovered": return "Nobody is free";
    case "unknown": return "Can't tell who is free";
    case "skipped": return "Not this time";
  }
}

export function eventWords(event: WeekEvent, day: string, names: Record<string, string>, me: string): string {
  const people = event.people.map(key => who(key, names, me)).join(" and ");
  const starts = event.start.slice(0, 10) < day ? "00:00" : clock(event.start);
  const ends = event.end.slice(0, 10) > day ? "24:00" : clock(event.end);
  return `${event.all_day ? "All day" : `${starts}–${ends}`} ${people}: ${event.title ?? "busy"}`;
}

/** Hale only suggests: a suggestion is never worded as the plan. */
export function dinnerWords(dinner: Dinner): string {
  if (dinner.state === "chosen") return dinner.name ?? "Chosen";
  return dinner.state === "suggested" ? `Not decided. Hale suggests ${dinner.suggested.join(" or ")}` : "Not decided";
}

export function questionWords(question: Question): string {
  if (question.kind === "take") return "You are the one who is free. Can you take it?";
  if (question.kind === "cover") return "Who takes it?";
  return "This is yours. Put it in your calendar, and remind you 30 minutes before?";
}

export function choiceLabel(choice: Choice, kind: Question["kind"]): string {
  if (kind === "write") return { both: "Both", calendar: "Calendar only", reminder: "Reminder only", no: "Neither", yes: "Yes", skip: "Skip" }[choice];
  return { yes: "I'll take it", no: "I can't", skip: "Not needed this time", both: "", calendar: "", reminder: "" }[choice];
}

export function emptyDuty(today: string): DutyForm {
  return { title: "", days: ["MO", "TU", "WE", "TH", "FR"], every: "1", starts_on: today, start_time: "16:00",
    minutes: 45, eligible: [], usual: "", enabled: true, rrule: null };
}

/** The builder's fields. A rule the day buttons cannot show is kept as it is until the days are changed. */
export function dutyToForm(duty: Duty): DutyForm {
  const parts = Object.fromEntries(duty.rrule.split(";").map(part => part.split("=")));
  const days: string[] = parts.BYDAY ? parts.BYDAY.split(",") : [];
  const simple = parts.FREQ === "WEEKLY" && days.length > 0 && days.every(day => (WEEKDAYS as readonly string[]).includes(day))
    && Object.keys(parts).every(key => ["FREQ", "BYDAY", "INTERVAL"].includes(key));
  return { title: duty.title, days: simple ? days : [], every: simple ? parts.INTERVAL ?? "1" : "1", starts_on: duty.starts_on,
    start_time: duty.start_time, minutes: duty.minutes, eligible: duty.eligible, usual: duty.usual ?? "",
    enabled: duty.enabled, rrule: simple ? null : duty.rrule };
}

export function formToDuty(form: DutyForm): { duty?: Omit<Duty, "id">; error?: string } {
  if (!form.title.trim()) return { error: "Give the duty a name." };
  if (!form.days.length && !form.rrule) return { error: "Choose at least one day." };
  if (!/^\d{2}:\d{2}$/.test(form.start_time)) return { error: "Choose a time." };
  if (!form.minutes || form.minutes < 5 || form.minutes > 720) return { error: "It takes between 5 and 720 minutes." };
  if (!form.eligible.length) return { error: "Choose who can do it." };
  const days = WEEKDAYS.filter(day => form.days.includes(day)).join(",");
  const every = form.every === "1" ? "" : `INTERVAL=${form.every};`;
  // Every other week counts from the week it starts in, so the start is that week's Monday.
  return { duty: {
    title: form.title.trim(), rrule: days ? `FREQ=WEEKLY;${every}BYDAY=${days}` : form.rrule!,
    starts_on: form.starts_on, start_time: form.start_time, minutes: form.minutes, eligible: form.eligible,
    usual: form.eligible.includes(form.usual) ? form.usual : null, enabled: form.enabled,
  } };
}

export function ruleWords(rrule: string): string {
  const form = dutyToForm({ rrule, title: "", starts_on: "", start_time: "", minutes: 5, eligible: [], usual: null, enabled: true, id: 0 });
  if (form.rrule) return rrule;
  const days = WEEKDAYS.filter(day => form.days.includes(day));
  const text = days.join() === "MO,TU,WE,TH,FR" ? "Weekdays" : days.length === 7 ? "Every day"
    : days.map(day => WEEKDAY_NAMES[WEEKDAYS.indexOf(day)]).join(", ");
  return form.every === "1" ? text : `${text}, every ${form.every} weeks`;
}
