// The board at the top of Overview: which mail and events it lists, and that its links open the
// message in Mail and the event on its day in Calendar. Every payload is synthetic.
import assert from "node:assert/strict";

globalThis.location ??= { hash: "", search: "", protocol: "http:" };
globalThis.window ??= { addEventListener() {}, removeEventListener() {} };
import { fileURLToPath } from "node:url";
import { after, before, describe, it } from "node:test";
import { createServer } from "vite";

const root = fileURLToPath(new URL("..", import.meta.url));
let server, board, mail, calendar;

before(async () => {
  server = await createServer({
    root, configFile: false, logLevel: "error", appType: "custom",
    server: { middlewareMode: true, ws: false }, optimizeDeps: { noDiscovery: true, include: [] },
  });
  board = await server.ssrLoadModule("/src/pages/home/widgets.tsx");
  mail = await server.ssrLoadModule("/src/lib/mail-triage-view.ts");
  calendar = await server.ssrLoadModule("/src/lib/calendar-view.ts");
});
after(async () => { await server.close(); });

const paramsOf = link => {
  const query = new URLSearchParams(link.slice(link.indexOf("?")));
  return name => query.get(name);
};
const item = (id, at, over = {}) => ({ id, profile_id: 1, uid: 100 + id, received_at: at, user_verdict: null, ...over });

describe("important mail", () => {
  it("merges both lists newest first and drops mail the person called unimportant", () => {
    const pages = [
      { items: [item(1, "2026-12-22T08:00:00Z"), item(2, "2026-12-22T10:00:00Z", { user_verdict: "not_important" })] },
      undefined, { items: [item(3, "2026-12-22T09:00:00Z")] },
    ];
    assert.deepEqual(board.latestImportant(pages).map(row => row.id), [3, 1]);
    assert.equal(board.latestImportant(pages, 1).length, 1);
  });

  it("links to the message in its mailbox, or to Postmaster's page without a place", () => {
    const profiles = [{ id: 1, account_id: 4, folder: "Work & home/Æ" }];
    const link = board.mailItemLink(item(1, ""), profiles);
    assert.deepEqual(mail.mailTarget(paramsOf(link)), { accountId: 4, folder: "Work & home/Æ", uid: 101 });
    assert.equal(board.mailItemLink(item(1, "", { uid: null }), profiles), "/mail/items/1");
    assert.equal(board.mailItemLink(item(1, ""), undefined), "/mail/items/1");
  });

  it("ignores a Mail link with a missing or bad part", () => {
    for (const link of ["/mail?account=4&uid=1", "/mail?account=x&folder=INBOX&uid=1", "/mail?account=4&folder=INBOX&uid=0"]) {
      assert.equal(mail.mailTarget(paramsOf(link)), null, link);
    }
  });
});

describe("calendar", () => {
  const event = (uid, start, end, all_day = false) => ({ uid, href: null, summary: uid, start, end, all_day });

  it("hides today's finished events but keeps ongoing, all-day and later days' ones", () => {
    const events = [
      event("over", "2026-12-22T08:00:00", "2026-12-22T09:00:00"), event("ongoing", "2026-12-22T11:00:00", "2026-12-22T13:00:00"),
      event("holiday", "2026-12-22", "2026-12-23", true), event("tomorrow", "2026-12-23T08:00:00", "2026-12-23T09:00:00"),
    ];
    const now = calendar.wall("2026-12-22T12:00:00");
    assert.deepEqual(board.remaining(events, "2026-12-22", now).map(row => row.uid), ["holiday", "ongoing"]);
    assert.deepEqual(board.remaining(events, "2026-12-23", now).map(row => row.uid), ["tomorrow"]);
  });

  it("lists the whole week by day, so one long event does not hide the other calendars", () => {
    const events = [
      event("trip", "2026-12-21", "2027-01-04", true), event("dentist", "2026-12-23T10:00:00", "2026-12-23T11:00:00"),
      event("dinner", "2026-12-27T18:00:00", "2026-12-27T20:00:00"),
    ];
    const days = Array.from({ length: 7 }, (_, index) => calendar.addDays("2026-12-22", index));
    const now = calendar.wall("2026-12-22T19:00:00");
    const listed = value => value.groups.map(group => [group.day, ...group.events.map(row => row.uid)]);
    assert.deepEqual(listed(board.weekAgenda(events, days, now)),
      [["2026-12-22", "trip"], ["2026-12-23", "dentist"], ["2026-12-27", "dinner"]]);
    assert.deepEqual(listed(board.weekAgenda(events, ["2026-12-27"], now)), [["2026-12-27", "trip", "dinner"]]);
    assert.equal(board.weekAgenda(events, days, now, 2).more, 1);
  });

  it("names the day and the exact occurrence in the link", () => {
    const row = event("a+b&c", "2026-12-23T08:00:00+01:00", null);
    const param = paramsOf(calendar.calendarLink("2026-12-23", row));
    assert.equal(param("date"), "2026-12-23");
    assert.equal(param("event"), calendar.eventKey(row));
  });
});
