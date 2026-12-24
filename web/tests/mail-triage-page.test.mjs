// MT-25/MC-16: the Mail page's routes, nav entry, API paths and rendered Postmaster states.
//
// The router, the shell nav and the page load through Vite's SSR loader (the idiom of
// console-navigation.test.mjs) so rendered markup is checked, not just source; pure view logic is
// imported as code from lib/mail-triage-view.ts. Every payload is synthetic.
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
const NOW = Date.parse("2026-12-19T12:00:00Z");

let server;
let router;
let pages;
let overview;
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
  router = await server.ssrLoadModule("/src/lib/router.tsx");
  pages = await server.ssrLoadModule("/src/shell/pages.tsx");
  overview = await server.ssrLoadModule("/src/pages/mail-triage/overview.tsx");
  view = await server.ssrLoadModule("/src/lib/mail-triage-view.ts");
});

after(async () => {
  await server.close();
});

const profile = {
  id: 1, name: "Personal mail", status: "active", mailbox: "me@example.test / INBOX",
  last_poll_at: "2026-12-19T11:58:00Z", next_poll_at: "2026-12-19T12:03:00Z", last_error: null, dry_run: false,
};

const summary = (id, over = {}) => ({
  id, profile_id: 1, received_at: "2026-12-19T11:00:00Z", sent_at: null, from_name: "Shop", from_addr: "news@shop.test",
  subject: `Message ${id}`, state: "done", decision: "not_important", important: false, upgraded: false,
  confidence: 0.92, category: "marketing", action: "marked_read", decided_by: "model", model_name: "m1",
  corrected: false, user_verdict: null, ...over,
});

const payload = () => ({
  range: "24h",
  profiles: [profile],
  totals: {
    handled: 20, important: 3, not_important: 17, upgraded: 1, deferred: 1, skipped: 0, alert_failed: 1,
    corrections: 1, agreement_rate: 0.95, median_latency_ms: 2100,
  },
  by_category: [{ category: "marketing", important: 0, not_important: 12 }],
  timeline: [{ bucket: "2026-12-19", important: 3, not_important: 17 }],
  top_senders: [{ from_addr: "news@shop.test", count: 12, important: 0 }],
  attention: [summary(7, { decision: "deferred", action: "none", state: "deferred" })],
});

const noop = () => undefined;

describe("mail routes", () => {
  it("depth-links mailbox, postmaster, activity, sent, item and settings under /mail", () => {
    for (const [id, path] of [
      ["mailtriage.mailbox", "/mail"],
      ["mailtriage.overview", "/mail/postmaster"],
      ["mailtriage.activity", "/mail/activity"],
      ["mailtriage.sent", "/mail/sent"],
      ["mailtriage.item", "/mail/items/:id"],
      ["mailtriage.settings.index", "/mail/settings"],
      ["mailtriage.settings", "/mail/settings/:profileId"],
    ]) {
      assert.equal(router.route(id).path, path);
      assert.equal(router.route(id).section, "Mail");
      assert.equal(router.route(id).admin, true);
    }
    assert.equal(router.matchRoute("/mail")?.route.id, "mailtriage.mailbox");
    assert.equal(router.matchRoute("/mail/postmaster")?.route.id, "mailtriage.overview");
    assert.equal(router.matchRoute("/mail/activity")?.route.id, "mailtriage.activity");
    assert.equal(router.matchRoute("/mail/sent")?.route.id, "mailtriage.sent");
    assert.deepEqual(router.matchRoute("/mail/items/12")?.params, { id: "12" });
    assert.deepEqual(router.matchRoute("/mail/settings/3")?.params, { profileId: "3" });
  });

  it("redirects every old /mail-triage path to the same path under /mail (MC-16)", () => {
    for (const [from, to] of [
      ["/mail-triage", "/mail"],
      ["/mail-triage/", "/mail"],
      ["/mail-triage/activity", "/mail/activity"],
      ["/mail-triage/items/12", "/mail/items/12"],
      ["/mail-triage/settings", "/mail/settings"],
      ["/mail-triage/settings/3", "/mail/settings/3"],
    ]) {
      assert.deepEqual(router.resolvePath(from), { path: to, redirect: true });
      assert.deepEqual(router.resolvePath(to), { path: to, redirect: false });
    }
    // A lookalike prefix is not an alias; a query does not stop the rewrite.
    assert.deepEqual(router.resolvePath("/mail-triagex"), { path: "/mail-triagex", redirect: false });
    assert.deepEqual(router.resolvePath("/mail-triage?range=7d"), { path: "/mail", redirect: true });
  });

  it("sits in the sidebar under Chat as Mail and is findable in the palette", () => {
    const primary = pages.buildNav().primary.map(leaf => leaf.id);
    assert.deepEqual(primary, ["mailtriage.mailbox", "calendar", "health.overview"]);
    assert.ok(pages.inPalette(router.route("mailtriage.mailbox")));
    assert.equal(pages.sidebarLabel(router.route("mailtriage.mailbox")), "Mail");
    assert.equal(router.route("mailtriage.mailbox").label, "Mail");
    assert.equal(router.route("mailtriage.mailbox").title, "Mail");
    // The Postmaster overview is a tab inside the Mail page now, like Activity and Settings.
    assert.equal(pages.inPalette(router.route("mailtriage.overview")), false);
  });

  it("mounts every route in the page switch and reads the contract's paths", () => {
    const main = read("src/main.tsx");
    assert.match(main, /case "mailtriage\.mailbox": return <MailboxPage/);
    assert.match(main, /case "mailtriage\.overview": return <MailTriageOverviewPage/);
    assert.match(main, /case "mailtriage\.activity": return <MailTriageActivityPage/);
    assert.match(main, /case "mailtriage\.sent": return <SentPage request=\{api\} errors=\{errors\} \/>/);
    assert.doesNotMatch(main, /SentPlaceholder/);
    assert.match(main, /case "mailtriage\.item": return <MailTriageItemPage/);
    assert.match(main, /case "mailtriage\.settings\.index": return <MailTriageSettingsIndexPage/);
    assert.match(main, /case "mailtriage\.settings": return <MailTriageSettingsPage/);
    const page = read("src/pages/mail-triage/overview.tsx");
    assert.match(page, /`\/mail-triage\/overview\?profile=all&range=\$\{range\}`/);
    assert.match(page, /"\/mail-triage\/profiles"/);
    assert.match(page, /`\/mail-triage\/profiles\/\$\{profile\.id\}\/\$\{verb\}`/);
    assert.match(page, /`\/mail-triage\/profiles\/\$\{profile\.id\}\/poll`/);
    for (const section of ["Mailboxes", "Counters", "Needs attention", "By category", "Timeline", "Top senders"]) {
      assert.match(page, new RegExp(`title="${section}|title=\\{.{0,40}${section}`), `section ${section}`);
    }
    for (const chart of ["<TimelineChart", "<CategoryChart", "<SenderList", "<SplitBar", "<Ring"]) {
      assert.ok(page.includes(chart), `chart ${chart}`);
    }
    assert.doesNotMatch(page, /TODO\(design\)/);
  });

  it("leaves no Mail triage text in the web sources outside comments (MC-16)", () => {
    // A string literal or JSX text starts right after a quote, backtick or >; a comment never does.
    for (const file of [
      "src/lib/router.tsx", "src/shell/pages.tsx", "src/main.tsx",
      "src/pages/mail-triage/overview.tsx", "src/pages/mail-triage/activity.tsx",
      "src/pages/mail-triage/item.tsx", "src/pages/mail-triage/settings.tsx",
      "src/pages/mail-triage/charts.tsx", "src/pages/mail-triage/rules-edit.ts",
      "src/lib/mail-triage-view.ts", "src/lib/mail-triage-types.ts",
    ]) {
      assert.doesNotMatch(read(file), /["'`>]Mail triage/, file);
    }
  });

  it("keeps Mail out of a sidebar branch: it is the unfolded primary entry", () => {
    for (const id of ["mailtriage.mailbox", "mailtriage.overview", "mailtriage.activity", "mailtriage.sent",
      "mailtriage.item", "mailtriage.settings.index", "mailtriage.settings"]) {
      assert.equal(pages.navBranchFor(router.route(id)), undefined, id);
    }
  });
});

describe("range and attention helpers", () => {
  const m = () => overview;

  it("reads the range from the URL and writes it back only when not the default", () => {
    assert.equal(m().parseRange(null), "24h");
    assert.equal(m().parseRange(undefined), "24h");
    assert.equal(m().parseRange("7d"), "7d");
    assert.equal(m().parseRange("30d"), "30d");
    assert.equal(m().parseRange("1y"), "24h");
    assert.equal(view.decisionLabel("upgraded"), "Uncertain → important");
    assert.equal(m().rangePath("24h"), "/mail/postmaster");
    assert.equal(m().rangePath("7d"), "/mail/postmaster?range=7d");
  });

  it("only says why a message needs attention when one of the four reasons applies", () => {
    const at = (ms) => new Date(NOW - ms).toISOString();
    assert.equal(m().attentionReason(summary(1, { decision: "deferred" }), NOW), "Deferred");
    assert.equal(m().attentionReason(summary(2, { action: "notified_failed" }), NOW), "Alert not delivered");
    assert.equal(m().attentionReason(summary(3, { state: "retry_wait", received_at: at(11 * 60_000) }), NOW),
      "Retrying for over 10 minutes");
    assert.equal(m().attentionReason(summary(4, { state: "retry_wait", received_at: at(5 * 60_000) }), NOW), "");
    assert.equal(m().attentionReason(summary(5, { decision: "upgraded" }), NOW), "Uncertain, upgraded");
    assert.equal(m().attentionReason(summary(6, { decision: "upgraded", received_at: at(25 * 3_600_000) }), NOW), "");
    assert.equal(m().attentionReason(summary(7, { decision: "not_important" }), NOW), "");
  });
});

describe("overview renders", () => {
  const renderLoaded = (props = {}) => renderToStaticMarkup(createElement(overview.LoadedOverview, {
    data: payload(), profileEnabled: () => true, ...props,
  }));
  const renderView = (props) => renderToStaticMarkup(createElement(overview.MailTriageOverviewView, {
    onRetry: noop, ...props,
  }));
  const loaded = (range = "24h") => ({ kind: "loaded", data: payload(), range });

  it("uses the UI kit's Tabs with the five Mail tabs and marks the active tab from the route", () => {
    const page = read("src/pages/mail-triage/overview.tsx");
    assert.match(page, /<Tabs tabs=\{tabs\} active=\{active\} label="Mail sections" \/>/);
    const html = renderView({ phase: loaded() });
    assert.match(html, /aria-label="Mail sections"/);
    assert.match(html, /<a class="tab" href="#\/mail">Mailbox</);
    assert.match(html, /<a class="tab" aria-current="page" href="#\/mail\/postmaster">Postmaster</);
    assert.match(html, /<a class="tab" href="#\/mail\/activity">Activity</);
    assert.match(html, /<a class="tab" href="#\/mail\/sent">Sent</);
    assert.match(html, /<a class="tab" href="#\/mail\/settings">Settings</);
    assert.doesNotMatch(html, /aria-current="page" href="#\/mail\/activity"/);
  });

  it("shows a loading status before anything has loaded", () => {
    const html = renderView({ phase: null });
    assert.match(html, /role="status"/);
    assert.match(html, /Loading the overview/);
    assert.match(html, /aria-label="Range"/);
    assert.match(html, /aria-current="page"[^>]*>Last 24 hours</);
  });

  it("keeps the error and its retry visible when a range fails", () => {
    const html = renderView({ phase: { kind: "error", message: "server said no" } });
    assert.match(html, /role="alert"/);
    assert.match(html, /Could not load the overview: server said no/);
    assert.match(html, />Try again</);
    assert.doesNotMatch(html, /By category/);
  });

  it("drops data loaded for another range instead of relabelling it", () => {
    const html = renderView({ phase: loaded("7d"), range: "24h" });
    assert.match(html, /Loading Last 24 hours/);
    assert.doesNotMatch(html, /By category/);
    const fresh = renderView({ phase: loaded("24h"), range: "24h" });
    assert.match(fresh, /By category/);
  });

  it("renders the status strip, counters, attention links and the TODO(design) tables", () => {
    const html = renderLoaded();
    assert.match(html, /Personal mail/);
    assert.match(html, /me@example\.test \/ INBOX/);
    assert.match(html, /aria-label="Check Personal mail now"/);
    assert.match(html, /aria-label="Pause Personal mail"/);
    assert.match(html, />Check now</);
    assert.match(html, /Last poll/);
    assert.match(html, /ago<\/time>/);
    assert.match(html, /Median latency/);
    assert.match(html, /2\.1 s/);
    assert.match(html, /Agreement rate/);
    assert.match(html, /95%/);
    assert.match(html, /Needs attention/);
    assert.match(html, /href="#\/mail\/items\/7"/);
    assert.match(html, /By category/);
    assert.match(html, /Timeline \(hourly\)/);
    assert.match(html, /Top senders/);
  });

  it("shows the result of Pause/Resume or Check now in the live region", () => {
    const ok = renderLoaded({ notice: { tone: "ok", text: "Personal mail paused." } });
    assert.match(ok, /aria-live="polite"/);
    assert.match(ok, /status-message ok[^>]*>Personal mail paused\./);
    const warned = renderLoaded({ notice: { tone: "warn", text: "Could not pause Personal mail: nope" } });
    assert.match(warned, /status-message warn[^>]*>Could not pause Personal mail: nope/);
  });

  it("takes the Pause/Resume label from the enabled flag and disables it without that list", () => {
    assert.equal(overview.pauseLabel(false), "Resume");
    assert.equal(overview.pauseLabel(true), "Pause");
    assert.equal(overview.pauseVerb(false), "resume");
    assert.equal(overview.pauseVerb(true), "pause");
    assert.equal(overview.pauseVerb(undefined), null);
    // A paused profile whose last_error makes its computed status "error" still resumes, not pauses.
    const errored = { ...payload(), profiles: [{ ...profile, status: "error", last_error: "login failed" }] };
    const html = renderLoaded({ data: errored, profileEnabled: () => false });
    assert.match(html, /aria-label="Resume Personal mail"/);
    assert.doesNotMatch(html, /aria-label="Pause Personal mail"/);
    // The list failed: the button explains why it waits and does nothing.
    const waiting = renderLoaded({ profileEnabled: undefined });
    assert.match(waiting, /unavailable while the mailbox list is missing/);
    assert.match(waiting, /<button[^>]*disabled/);
    const missing = renderLoaded({ profileEnabled: () => undefined });
    assert.match(missing, /unavailable while the mailbox list is missing/);
    // A failed profile list says so and offers a retry.
    const failed = renderLoaded({ profileEnabled: undefined, profilesProblem: "profiles down" });
    assert.match(failed, /Could not load the mailbox list[^]*profiles down[^]*Try again/);
  });

  it("renders each placeholder deep link on its own tab", () => {
    const pending = (id, params = {}) => renderToStaticMarkup(createElement(overview.MailTriagePendingPage, {
      current: { path: "", area: "mail", page: "triage", tab: "", params, route: router.route(id) },
    }));
    const activity = pending("mailtriage.activity");
    assert.match(activity, /<a class="tab" aria-current="page" href="#\/mail\/activity">Activity</);
    assert.match(activity, /not built yet/);
    const item = pending("mailtriage.item", { id: "12" });
    assert.match(item, /Message 12/);
    assert.match(item, /<a class="tab" aria-current="page" href="#\/mail\/activity">Activity</);
    const settings = pending("mailtriage.settings.index");
    assert.match(settings, /Mail settings/);
    assert.match(settings, /<a class="tab" aria-current="page" href="#\/mail\/settings">Settings</);
  });
});
