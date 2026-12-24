// MT-26: the Mail page's Activity tab and the item detail. The pages load through Vite's SSR
// loader so their exports are the real modules; every payload is synthetic and no request leaves
// the process (the page takes the console's `request`). Filter/query and label helpers are also
// exercised as code from lib/mail-triage-view.ts.
import assert from "node:assert/strict";

// Minimal browser globals before the modules load: the router and `Tabs` read `location`.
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
let activity;
let item;
let view;

before(async () => {
  server = await createServer({
    root,
    configFile: false,
    logLevel: "error",
    appType: "custom",
    server: { middlewareMode: true, ws: false },
    optimizeDeps: { noDiscovery: true, include: [] },
  });
  activity = await server.ssrLoadModule("/src/pages/mail-triage/activity.tsx");
  item = await server.ssrLoadModule("/src/pages/mail-triage/item.tsx");
  view = await server.ssrLoadModule("/src/lib/mail-triage-view.ts");
});

after(async () => {
  await server.close();
});

const summary = (id, over = {}) => ({
  id, profile_id: 1, received_at: "2026-12-19T11:00:00Z", sent_at: "2026-12-19T10:59:00Z",
  from_name: "Shop", from_addr: "news@shop.test", subject: `Message ${id}`, state: "done",
  decision: "not_important", important: false, upgraded: false, confidence: 0.92, category: "marketing",
  action: "marked_read", decided_by: "model", model_name: "m1", corrected: false, user_verdict: null, ...over,
});

const detail = (over = {}) => ({
  ...summary(7, { decision: "important", important: true, action: "notified", decided_by: "rule:2" }),
  headers: {}, message_id: "<abc@shop.test>", reply_to: "reply@shop.test", to_addr: "me@example.test",
  has_attachments: true, body_source: "text_plain", body_excerpt: "Hello there.", link_hosts: ["shop.test"],
  images: { sent: [{ n: 1, host: "img.shop.test", alt: "banner" }], skipped: { tracker: 2 } },
  notification: "Important: Message 7",
  notify_detail: { channel: "matrix", outcome: "delivered", attempts: 1, notified_at: "2026-12-19T11:01:30Z", error: null },
  suspicious: false, reason: "A rule matched the sender.", skip_reason: null,
  decisions: [{ id: 11, item_id: 7, at: "2026-12-19T11:01:00Z", kind: "initial", applied: true,
    important: false, confidence: 0.9, category: "marketing", reason: "Newsletter", notification: "",
    suspicious: false, upgraded: false, decided_by: "model", model_name: "m1" }],
  events: [{ id: 1, item_id: 7, profile_id: 1, at: "2026-12-19T11:02:00Z", kind: "alert_sent",
    detail: { channel: "matrix" } }],
  ...over,
});

const noop = () => undefined;

describe("activity filters live in the URL through the MT-24 helpers", () => {
  it("builds the Activity path with filtersToQuery and reads it back with queryToFilters", () => {
    const filters = { decision: "upgraded", category: "work", q: "bank", corrected: false, limit: 25 };
    const path = activity.activityPath(filters);
    assert.ok(path.startsWith("/mail/activity?"), path);
    const query = path.slice(path.indexOf("?"));
    assert.match(query, /decision=upgraded/);
    assert.match(query, /category=work/);
    const round = view.queryToFilters(query);
    assert.equal(round.decision, "upgraded");
    assert.equal(round.category, "work");
    assert.equal(round.q, "bank");
    assert.equal(round.corrected, false);
  });

  it("drops a stale cursor when the filters change", () => {
    const path = activity.activityPath({ decision: "important", cursor: "abc123" });
    assert.doesNotMatch(path, /cursor=/);
    assert.match(path, /decision=important/);
  });
});

describe("activity column text", () => {
  it("names every decision badge, with dry run on top", () => {
    assert.equal(activity.decisionBadgeText({ decision: "important", action: "notified" }), "Important");
    assert.equal(activity.decisionBadgeText({ decision: "upgraded", action: "notified" }), "Uncertain → important");
    assert.equal(activity.decisionBadgeText({ decision: "not_important", action: "marked_read" }), "Not important");
    assert.equal(activity.decisionBadgeText({ decision: "deferred", action: "none" }), "Deferred");
    assert.equal(activity.decisionBadgeText({ decision: "skipped", action: "none" }), "Skipped");
    assert.equal(activity.decisionBadgeText({ decision: "pending", action: "none" }), "Processing");
    assert.equal(activity.decisionBadgeText({ decision: "not_important", action: "dry_run" }), "Dry run");
  });

  it("names every action and who decided", () => {
    assert.equal(activity.actionText("notified"), "Notified ✓");
    assert.equal(activity.actionText("notified_failed"), "Notified ✗");
    assert.equal(activity.actionText("marked_read"), "Marked read");
    assert.equal(activity.actionText("none"), "Left unread");
    assert.equal(activity.actionText(null), "—");
    assert.equal(activity.decidedByText({ decided_by: "rule:2", model_name: null }), "Rule 2");
    assert.equal(activity.decidedByText({ decided_by: "trusted_sender", model_name: null }), "Trusted sender");
    assert.equal(activity.decidedByText({ decided_by: "model", model_name: "m1" }), "m1");
  });

  it("sends the newest received_at as an ISO instant for the 15 s poll", () => {
    assert.equal(activity.sinceCursor([summary(9)]), "2026-12-19T11:00:00Z");
    assert.doesNotMatch(activity.sinceCursor([summary(9)]), /\|/);
    assert.equal(activity.sinceCursor([]), null);
    assert.equal(activity.POLL_MS, 15_000);
  });

  it("turns a date input into start/end-of-day instants and back", () => {
    assert.equal(activity.dayStart("2026-12-01"), "2026-12-01T00:00:00.000Z");
    assert.equal(activity.dayEnd("2026-12-18"), "2026-12-18T23:59:59.999Z");
    assert.equal(activity.dayStart(""), undefined);
    assert.equal(activity.dayStart("not a date"), undefined);
    assert.equal(activity.dayInput("2026-12-01T00:00:00.000Z"), "2026-12-01");
    assert.equal(activity.dayInput(undefined), "");
    // The ISO instants round-trip through the URL helpers as instants, not bare days.
    const query = view.filtersToQuery({ since: activity.dayStart("2026-12-01"), until: activity.dayEnd("2026-12-02") });
    const back = view.queryToFilters(query);
    assert.equal(back.since, "2026-12-01T00:00:00.000Z");
    assert.equal(back.until, "2026-12-02T23:59:59.999Z");
    assert.equal(activity.dayInput(back.since), "2026-12-01");
  });

  it("sends since as the bare instant and dedupes on the id", () => {
    const source = read("src/pages/mail-triage/activity.tsx");
    assert.match(source, /since: cursor/);
    assert.match(source, /known\.has\(row\.id\)/);
    assert.match(source, /setPollError\(null\);/);
  });

  it("renders the table with a link per row, a decision badge and the load-more control", () => {
    const source = read("src/pages/mail-triage/activity.tsx");
    assert.match(source, /`\/mail-triage\/items\$\{filtersToQuery\(/);
    assert.match(source, /to=\{`\/mail\/items\/\$\{row\.id\}`\}/);
    assert.match(source, /<Button busy=\{more\} onClick=\{\(\) => void loadMore\(\)\}>Load more<\/Button>/);
    assert.match(source, /document\.visibilityState !== "visible"/);
    assert.match(source, /since: cursor/);
    assert.match(source, /<DecisionPill decision=\{row\.decision\}>/);
    assert.match(source, /<ConfidenceMeter value=\{row\.confidence\} \/>/);
    assert.doesNotMatch(source, /TODO\(design\)/);
  });
});

describe("item detail helpers", () => {
  it("offers Retry now only for deferred / retry_wait and Mark unread only for marked_read", () => {
    assert.equal(item.canRetry({ state: "deferred", decision: "deferred" }), true);
    assert.equal(item.canRetry({ state: "retry_wait", decision: "pending" }), true);
    assert.equal(item.canRetry({ state: "done", decision: "important" }), false);
    assert.equal(item.canMarkUnread({ action: "marked_read", important: false }), true);
    assert.equal(item.canMarkUnread({ action: "marked_read", important: null }), true);
    assert.equal(item.canMarkUnread({ action: "marked_read", important: true }), false);
    assert.equal(item.canMarkUnread({ action: "notified", important: false }), false);
  });

  it("diffs a re-run against the applied decision", () => {
    const row = detail();
    const rerun = { ...row.decisions[0], id: 12, kind: "rerun", applied: false, important: true,
      category: "work", reason: "From the boss" };
    assert.equal(item.appliedDecision(row.decisions).id, 11);
    const diff = view.diffDecisions(item.appliedDecision(row.decisions), rerun);
    assert.deepEqual(diff.map(field => field.field), ["important", "category", "reason"]);
    const lines = diff.map(item.diffText);
    assert.ok(lines.some(line => line.startsWith("important: Not important → Important")), lines);
  });

  it("maps 403 and reads the alert's per-channel results and images", () => {
    assert.equal(item.problemText({ status: 403, message: "nope" }), "You can only see your own mailboxes");
    assert.equal(item.problemText({ status: 500, message: "boom" }), "boom");
    assert.deepEqual(item.channelResults({
      channel: "matrix", outcome: "delivered", attempts: 1, notified_at: "2026-12-19T11:01:30Z", error: null,
    }), [["channel", "matrix"], ["outcome", "delivered"], ["attempts", "1"],
      ["notified_at", "2026-12-19T11:01:30Z"], ["error", "null"]]);
    const images = item.imageLines({ sent: [{ n: 1, host: "h", alt: "a" }], skipped: { tracker: 2 } });
    assert.equal(images.sent.length, 1);
    assert.deepEqual(images.skipped, [["tracker", 2]]);
  });

  it("renders every section, with the excerpt collapsed and the alert channels listed", () => {
    const html = renderToStaticMarkup(createElement(item.ItemView, { row: detail(), request: noop, onReload: noop }));
    for (const section of ["Message", "Why", "Alert sent", "Body excerpt", "Images considered",
      "Decision history", "Timeline", "Actions"]) {
      assert.match(html, new RegExp(`>${section}<`), section);
    }
    assert.match(html, /A rule matched the sender\./);
    assert.match(html, /Important: Message 7/);
    assert.match(html, /<dt>channel<\/dt><dd>matrix<\/dd>/);
    assert.match(html, /<dt>outcome<\/dt><dd>delivered<\/dd>/);
    // The excerpt exists but starts collapsed; the text appears only after "Show excerpt".
    assert.match(html, /<button aria-expanded="false"[^>]*>Show excerpt<\/button>/);
    assert.doesNotMatch(html, /Hello there\./);
    assert.match(html, /img\.shop\.test/);
    assert.match(html, /<dt>tracker<\/dt><dd>2<\/dd>/);
    assert.match(html, /Copy message-id/);
    assert.match(html, /aria-label="Correct the decision"/);
    assert.match(html, /aria-label="Re-run the classification"/);
  });

  it("tells a retention-cleared excerpt from one never recorded, with the real N", () => {
    const cleared = renderToStaticMarkup(createElement(item.ItemView, {
      row: detail({ body_excerpt: null, state: "done" }), request: noop, onReload: noop, excerptDays: 45,
    }));
    assert.match(cleared, /Excerpt cleared after 45 days\./);
    assert.doesNotMatch(cleared, /Show excerpt/);
    const missing = renderToStaticMarkup(createElement(item.ItemView, {
      row: detail({ body_excerpt: null, state: "new" }), request: noop, onReload: noop,
    }));
    assert.match(missing, /No excerpt is recorded yet\./);
    assert.doesNotMatch(missing, /cleared after/);
    assert.equal(item.excerptState({ body_excerpt: "hi", state: "done" }), "present");
    assert.equal(item.excerptState({ body_excerpt: "", state: "deferred" }), "cleared");
    assert.equal(item.excerptState({ body_excerpt: null, state: "processing" }), "none");
  });

  it("shows Also mark unread in the Correct dialog only when the item may be marked unread", () => {
    const source = read("src/pages/mail-triage/item.tsx");
    assert.match(source, /\{markUnreadAllowed && <Checkbox label="Also mark the message unread"/);
    assert.match(source, /markUnreadAllowed=\{canMarkUnread\(row\)\}/);
  });

  it("hides Retry now and Mark unread when the item may not use them", () => {
    const html = renderToStaticMarkup(createElement(item.ItemView, {
      row: detail({ action: "notified", state: "done", decision: "important" }), request: noop, onReload: noop,
    }));
    assert.doesNotMatch(html, /aria-label="Retry now"/);
    assert.doesNotMatch(html, /aria-label="Mark the message unread"/);
    const deferred = renderToStaticMarkup(createElement(item.ItemView, {
      row: detail({ action: "marked_read", important: false, state: "retry_wait", decision: "pending" }),
      request: noop, onReload: noop,
    }));
    assert.match(deferred, /aria-label="Retry now"/);
    assert.match(deferred, /aria-label="Mark the message unread"/);
  });
});

describe("item actions call the contract's endpoints", () => {
  it("uses exactly the 05 §5.1 paths for correct, rerun, apply, retry and mark-unread, in a button", () => {
    const source = read("src/pages/mail-triage/item.tsx");
    assert.match(source, /`\/mail-triage\/items\/\$\{row\.id\}\/correct`/);
    assert.match(source, /`\/mail-triage\/items\/\$\{row\.id\}\/rerun`/);
    assert.match(source, /`\/mail-triage\/items\/\$\{row\.id\}\/decisions\/\$\{decision\.id\}\/apply`/);
    assert.match(source, /`\/mail-triage\/items\/\$\{row\.id\}\/retry`/);
    assert.match(source, /`\/mail-triage\/items\/\$\{row\.id\}\/mark-unread`/);
    assert.match(source, /`\/mail-triage\/items\/\$\{encodeURIComponent\(id\)\}`/);
    // Correct is the one action with a body (05 §5.1: verdict, optional note, optional mark_unread).
    assert.match(source, /verdict, note: note \|\| undefined, mark_unread: markUnread \|\| undefined/);
  });
});

describe("main.tsx wires the mail pages", () => {
  it("both pages render the console Page heading", () => {
    for (const path of ["src/pages/mail-triage/activity.tsx", "src/pages/mail-triage/item.tsx"]) {
      const source = read(path);
      assert.match(source, /<Page title="Mail"/, path);
      assert.match(source, /<MailTriageFrame active="activity"/, path);
    }
  });

  it("keeps the 07 §7.6 wording for a refused request on both pages", () => {
    const source = read("src/pages/mail-triage/activity.tsx");
    assert.match(source, /message: problemText\(error\)/);
    assert.match(source, /setPollError\(problemText\(error\)\)/);
  });

  it("mounts the pages, settings included", () => {
    const main = read("src/main.tsx");
    assert.match(main, /case "mailtriage\.activity": return <MailTriageActivityPage/);
    assert.match(main, /case "mailtriage\.item": return <MailTriageItemPage/);
    assert.match(main, /case "mailtriage\.settings\.index": return <MailTriageSettingsIndexPage/);
    assert.match(main, /case "mailtriage\.settings": return <MailTriageSettingsPage/);
    assert.doesNotMatch(main, /case "mailtriage\.activity":\n\s+case "mailtriage\.item"/);
  });
});
