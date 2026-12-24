// The Calendar page: wall-clock helpers, the month grid, the day layout of overlapping events,
// the request bodies the editor sends, and the page's route, nav entry and first render. Every
// payload is synthetic and no request leaves the process.
import assert from "node:assert/strict";

globalThis.location ??= { hash: "", search: "", protocol: "http:" };
globalThis.window ??= { addEventListener() {}, removeEventListener() {} };
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { after, before, describe, it } from "node:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { createServer } from "vite";

const root = fileURLToPath(new URL("..", import.meta.url));
const read = (path) => readFileSync(`${root}/${path}`, "utf8");

let server;
let view;
let page;
let router;
let pages;
let settings;

before(async () => {
  server = await createServer({
    root, configFile: false, logLevel: "error", appType: "custom",
    server: { middlewareMode: true, ws: false }, optimizeDeps: { noDiscovery: true, include: [] },
  });
  view = await server.ssrLoadModule("/src/lib/calendar-view.ts");
  page = await server.ssrLoadModule("/src/pages/calendar/index.tsx");
  router = await server.ssrLoadModule("/src/lib/router.tsx");
  pages = await server.ssrLoadModule("/src/shell/pages.tsx");
  settings = await server.ssrLoadModule("/src/pages/calendar/settings.tsx");
});

after(async () => { await server.close(); });

const event = (summary, start, end, extra = {}) => ({
  uid: summary, href: `/cal/${summary}.ics`, summary, start, end, all_day: false, rrule: null, recurring: false,
  location: null, description: null, ...extra,
});

describe("wall clock", () => {
  it("reads an ISO string by its own digits, never the browser's zone", () => {
    assert.equal(view.localOf(view.wall("2027-01-05T19:00:00+01:00")), "2027-01-05T19:00");
    assert.equal(view.localOf(view.wall("2027-03-28T02:30:00-07:00")), "2027-03-28T02:30");
    assert.equal(view.dayOf(view.wall("2027-02-01")), "2027-02-01");
    assert.ok(Number.isNaN(view.wall("soon")));
  });

  it("steps days, weeks and months, clamping the day of a short month", () => {
    assert.equal(view.addDays("2026-12-31", 1), "2027-01-01");
    assert.equal(view.startOfWeek("2026-12-27"), "2026-12-21");
    assert.equal(view.addMonths("2027-01-31", 1), "2027-02-28");
    assert.equal(view.stepAnchor("week", "2026-12-22", -1), "2026-12-15");
  });

  it("builds a six-week month grid from the Monday before the first", () => {
    const grid = view.monthGrid("2027-02-14");
    assert.equal(grid.length, 42);
    assert.equal(grid[0], "2027-02-01");
    assert.deepEqual(view.rangeFor("month", "2027-02-14"), { start: "2027-02-01", end: "2027-03-15" });
    assert.deepEqual(view.rangeFor("week", "2026-12-24"), { start: "2026-12-21", end: "2026-12-28" });
  });

  it("names the span a view shows", () => {
    assert.equal(view.titleFor("month", "2026-12-22"), "December 2026");
    assert.equal(view.titleFor("week", "2026-12-22"), "21–27 December 2026");
    assert.equal(view.titleFor("week", "2026-12-31"), "28 Dec 2026 – 3 Jan 2027");
  });

  it("reads now in the person's zone", () => {
    const at = new Date("2027-06-01T10:00:00Z");
    assert.equal(view.localOf(view.nowIn("Europe/Copenhagen", at)), "2027-06-01T12:00");
    assert.equal(view.localOf(view.nowIn("America/New_York", at)), "2027-06-01T06:00");
  });
});

describe("layout", () => {
  it("puts overlapping events side by side and keeps the rest full width", () => {
    const events = [
      event("A", "2027-01-05T09:00:00+01:00", "2027-01-05T10:00:00+01:00"),
      event("B", "2027-01-05T09:30:00+01:00", "2027-01-05T10:30:00+01:00"),
      event("C", "2027-01-05T13:00:00+01:00", "2027-01-05T14:00:00+01:00"),
    ];
    const placed = view.layoutDay(events, "2027-01-05");
    const by = Object.fromEntries(placed.map(item => [item.event.summary, item]));
    assert.deepEqual([by.A.column, by.A.columns, by.B.column, by.B.columns], [0, 2, 1, 2]);
    assert.deepEqual([by.C.column, by.C.columns, by.C.top, by.C.height], [0, 1, 780, 60]);
    assert.deepEqual([...view.conflicting(events)].sort(), ["A|2027-01-05T09:00:00+01:00", "B|2027-01-05T09:30:00+01:00"]);
  });

  it("lists an all-day event on each of its days and a late event only on its own", () => {
    const events = [
      event("Trip", "2027-01-05", "2027-01-08", { all_day: true }),
      event("Late", "2027-01-05T23:00:00+01:00", "2027-01-05T23:30:00+01:00"),
    ];
    assert.deepEqual(view.eventsOn(events, "2027-01-07").map(item => item.summary), ["Trip"]);
    assert.deepEqual(view.eventsOn(events, "2027-01-05").map(item => item.summary), ["Trip", "Late"]);
    assert.equal(view.eventsOn(events, "2027-01-08").length, 0);
    assert.equal(view.timeLabel(events[0]), "All day · 3 days");
  });
});

describe("forms", () => {
  it("shows an all-day end as the last day and sends the day after", () => {
    const form = view.formOf(event("Trip", "2027-01-05", "2027-01-08", { all_day: true }));
    assert.equal(form.endDate, "2027-01-07");
    assert.deepEqual(view.formSpan(form), { start: "2027-01-05", end: "2027-01-08" });
  });

  it("creates with the person's wall time and refuses an end before the start", () => {
    const form = { ...view.blankForm(view.wall("2027-01-05T09:00")), title: " Dentist ", alarm: "15" };
    assert.deepEqual(view.createBody(form), {
      title: "Dentist", start: "2027-01-05T09:00", end: "2027-01-05T10:00", all_day: false, location: null,
      description: null, repeat: null, alarm_minutes: 15,
    });
    assert.equal(view.createBody({ ...form, endTime: "08:00" }), null);
    assert.equal(view.createBody({ ...form, title: "  " }), null);
  });

  it("sends only what changed, and names the occurrence a repeating event moved from", () => {
    const stored = event("Choir", "2027-01-12T19:00:00+01:00", "2027-01-12T21:00:00+01:00",
      { recurring: true, rrule: "FREQ=WEEKLY", alarm_minutes: 10, location: "Hall" });
    const form = view.formOf(stored);
    assert.deepEqual(view.changeBody(stored, form), { href: "/cal/Choir.ics", uid: "Choir" });
    assert.equal(view.changesSomething(view.changeBody(stored, form)), false);
    const moved = view.changeBody(stored, { ...form, startTime: "20:00", endTime: "22:00", alarm: "" });
    assert.deepEqual(moved, {
      href: "/cal/Choir.ics", uid: "Choir", start: "2027-01-12T20:00", end: "2027-01-12T22:00",
      occurrence_start: "2027-01-12T19:00:00+01:00", alarm_minutes: null,
    });
    assert.deepEqual(view.changeBody(stored, { ...form, location: "" }), { href: "/cal/Choir.ics", uid: "Choir", location: "" });
  });

  it("turns a proposal's changes into a PUT body, or nothing when nothing changes", () => {
    const stored = event("Dentist", "2027-01-05T09:00:00+01:00", "2027-01-05T10:00:00+01:00");
    const body = view.proposalBody(stored, { start: "2027-01-05T14:00:00+01:00", end: "2027-01-05T15:00:00+01:00" });
    assert.equal(body.start, "2027-01-05T14:00");
    assert.equal(body.end, "2027-01-05T15:00");
    assert.equal(view.proposalBody(stored, { title: "Dentist" }), null);
    const moved = view.proposalBody(stored, { start: "2027-01-06T08:30:00+01:00" });
    assert.equal(moved.start, "2027-01-06T08:30");
    assert.equal(moved.end, "2027-01-06T09:30");
  });

  it("says repetitions and alerts in words", () => {
    assert.equal(view.repeatLabel("FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR"), "Every weekday");
    assert.equal(view.repeatLabel("FREQ=MONTHLY;INTERVAL=3"), "Every 3 months");
    assert.equal(view.repeatLabel("FREQ=WEEKLY;BYDAY=TU;COUNT=5"), "Every week on Tuesday, 5 times");
    assert.equal(view.repeatOptions("FREQ=YEARLY;BYMONTH=3").at(-1).label, "Every year");
    assert.equal(view.alarmLabel(90), "1 h 30 min before");
    assert.equal(view.alarmLabel(null), null);
  });
});

describe("page", () => {
  it("is a routed, admin-only primary page next to Mail", () => {
    const spec = router.route("calendar");
    assert.equal(spec.path, "/me/calendar");
    assert.equal(spec.admin, true);
    assert.equal(router.matchRoute("/me/calendar")?.route.id, "calendar");
    // The old /calendar fragment still lands on Today, as SOL-18 keeps it.
    assert.deepEqual(router.resolvePath("/calendar"), { path: "/today", redirect: true });
    const primary = pages.buildNav({ admin: true }).primary.map(leaf => leaf.id);
    assert.equal(primary.indexOf("calendar"), primary.indexOf("mailtriage.mailbox") + 1);
    assert.equal(pages.navBranchFor(spec), undefined);
    assert.ok(read("src/main.tsx").includes('case "calendar": return <CalendarPage request={api} errors={errors} />;'));
  });

  it("renders a loader while the status is read", () => {
    const html = renderToStaticMarkup(createElement(page.CalendarPage, {
      request: () => new Promise(() => {}), errors: () => {},
    }));
    assert.match(html, /<h1>Calendar<\/h1>/);
    assert.match(html, /cal-state/);
  });

  it("keeps every model suggestion behind a button the person presses", () => {
    const source = read("src/pages/calendar/index.tsx");
    assert.ok(source.includes('"/calendar/assist/ask"'));
    // A proposal only writes from apply(), which only the card's own button calls.
    assert.match(source, /onApply=\{\(\) => apply\(turnIndex, proposalIndex, proposal\)\}/);
    assert.ok(!/dangerouslySetInnerHTML/.test(source));
  });
});

describe("settings", () => {
  it("says lead times and channels in words", () => {
    assert.equal(settings.leadLabel(10), "10 minutes before");
    assert.equal(settings.leadLabel(60), "1 hour before");
    assert.equal(settings.leadLabel(120), "2 hours before");
    assert.deepEqual(settings.leadOptions([5, 10, 60], 45).map(option => option.value), ["5", "10", "45", "60"]);
    assert.equal(settings.channelsLine([]), "your chat");
    assert.equal(settings.channelsLine(["matrix", "ha_notify", "ntfy"]), "your chat and Matrix, phone and ntfy");
    assert.ok(settings.validClock("07:30"));
    assert.ok(!settings.validClock("7:30"));
  });

  it("is a Me page under /me/calendar/settings, linked from the calendar toolbar", () => {
    assert.equal(router.matchRoute("/me/calendar/settings")?.route.id, "calendar.settings");
    assert.match(read("src/pages/calendar/index.tsx"), /to="\/me\/calendar\/settings"/);
    assert.equal(pages.navBranchFor(router.matchRoute("/me/calendar/settings")?.route), undefined);
  });

  it("renders the morning note, event ping and chat cards", () => {
    const html = renderToStaticMarkup(createElement(settings.CalendarSettingsPage, {
      request: () => new Promise(() => {}), errors: () => {},
    }));
    assert.match(html, /Morning note/);
    assert.match(html, /Before each event/);
    assert.match(html, /Ask about your calendar/);
  });
});

describe("several calendars", () => {
  const WORK = "https://cloud.example/dav/calendars/me/work/";
  const HOME = "https://cloud.example/dav/calendars/me/personal/";
  const FAMILY = "https://cloud.example/dav/calendars/me/family/";
  const calendars = [
    { url: FAMILY, name: "Family", color: "#3d9970", writable: false, shown: true, default: false },
    { url: HOME, name: "Personal", color: "#0082c9", writable: true, shown: true, default: true },
    { url: WORK, name: "Work", color: null, writable: true, shown: false, default: false },
  ];

  it("colours each event by its calendar and keeps the hashed tint otherwise", () => {
    const events = view.withCalendars({ timezone: "UTC", source: "caldav", calendars, events: [
      { uid: "a", summary: "Dinner", calendar: FAMILY }, { uid: "b", summary: "Solo" }] });
    assert.equal(events[0].color, "#3d9970");
    assert.equal(events[0].calendar_name, "Family");
    assert.deepEqual(view.tintStyle(events[0]), { "--tint": "#3d9970" });
    assert.equal(view.tintStyle(events[1]), undefined);
    assert.equal(view.tintStyle({ color: "red; background: url(x)" }), undefined);
  });

  it("offers only shown, writable calendars for a new event, default first", () => {
    assert.deepEqual(view.writableCalendars(calendars, HOME).map(item => item.name), ["Personal"]);
    const form = { ...view.blankForm(Date.UTC(2027, 0, 5, 9)), title: "Review", calendar: WORK };
    assert.equal(view.createBody(form).calendar, WORK);
    assert.equal("calendar" in view.createBody({ ...form, calendar: "" }), false);
  });

  it("keeps the calendar for new events shown and refuses a read-only default", () => {
    const list = { default: HOME, calendars };
    assert.equal(settings.toggleShown(list, HOME).calendars[1].shown, true);
    assert.equal(settings.toggleShown(list, WORK).calendars[2].shown, true);
    assert.equal(settings.chooseDefault(list, FAMILY), list);
    const moved = settings.chooseDefault(list, WORK);
    assert.equal(moved.default, WORK);
    assert.deepEqual(settings.selectionBody(moved), { shown: [FAMILY, HOME, WORK], default: WORK });
  });
});
