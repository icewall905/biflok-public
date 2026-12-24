// SOL-19 console data states (SW-D09): the shared loading, offline, stale, empty and
// capacity presentation D03–D08 render.
//
// Run from `web/`: `node --test tests/colony-data-state.test.mjs`. The module is
// TypeScript + JSX, so it loads through Vite's SSR loader in middleware mode, the same
// idiom as `colony-poll.test.mjs`, and every state is asserted on its rendered markup
// through `react-dom/server`. Dependency discovery is skipped because every module is
// imported by path, and the dev server is closed in teardown.
//
// The clock is pinned: `now` is a seam on the component, so age text and the snapshot
// label are computed here from the same formatter the module uses.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { after, before, describe, it } from "node:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { createServer } from "vite";

const root = fileURLToPath(new URL("..", import.meta.url));

/** The pinned clock: every state below is expressed relative to this instant. */
const NOW = Date.parse("2024-05-01T12:00:00Z");
/** A synthetic snapshot: no household data, nothing but a label. */
const SNAPSHOT = { label: "assignment one" };
/** The Overview interval, the one D03 polls at. */
const INTERVAL = 15_000;

let server;
let states;
let format;

before(async () => {
  server = await createServer({
    root,
    configFile: false,
    logLevel: "error",
    appType: "custom",
    server: { middlewareMode: true, ws: false },
    optimizeDeps: { noDiscovery: true, include: [] },
  });
  states = await server.ssrLoadModule("/src/pages/colony/data-state.tsx");
  format = await server.ssrLoadModule("/src/lib/format.ts");
});

after(async () => {
  await server.close();
});

/** One read of a scope, as `useColonyPoll` publishes it. */
function read(overrides = {}) {
  return {
    data: null,
    collectedAt: null,
    receivedAt: null,
    loading: false,
    stale: false,
    offline: false,
    error: null,
    stopped: false,
    interval: INTERVAL,
    ...overrides,
  };
}

/** An ISO timestamp `offset` ms before the pinned clock. */
const ago = offset => new Date(NOW - offset).toISOString();

/** The snapshot instant as the console formats it, so the expectation is not a fixed locale. */
const clock = ms => format.date.format(new Date(ms));

const escape = text => text.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");

/** Render `DataState` for one read, with a content slot that shows the snapshot's label. */
function render(state, props = {}) {
  return renderToStaticMarkup(createElement(states.DataState, {
    state,
    now: NOW,
    children: data => createElement("span", { className: "probe-row" }, data.label),
    ...props,
  }));
}

/** The live region's text, or null when the region is not rendered at all. */
function liveRegion(markup) {
  const match = /<p class="colony-freshness"[^>]*>([\s\S]*?)<\/p>/.exec(markup);
  return match ? match[1] : null;
}

describe("state resolution", () => {
  it("says the age in words and never invents a number", () => {
    assert.equal(states.freshnessText(0), "Updated just now");
    assert.equal(states.freshnessText(4_999), "Updated just now");
    assert.equal(states.freshnessText(12_000), "Updated 12 s ago");
    assert.equal(states.freshnessText(125_000), "Updated 2 min ago");
    assert.equal(states.freshnessText(null), "Update time unknown");
    assert.equal(states.freshnessText(Number.NaN), "Update time unknown");
  });

  it("takes the older of the server snapshot and the receive time", () => {
    const lagging = read({ data: SNAPSHOT, collectedAt: ago(30_000), receivedAt: NOW - 1_000 });
    assert.equal(states.snapshotTakenAt(lagging), NOW - 30_000);
    assert.equal(states.snapshotAgeMs(lagging, NOW), 30_000);
    const fresh = read({ data: SNAPSHOT, collectedAt: ago(1_000), receivedAt: NOW - 9_000 });
    assert.equal(states.snapshotTakenAt(fresh), NOW - 9_000, "the receive time can be older too");
    assert.equal(states.snapshotTakenAt(read()), null, "no time is known before the first result");
  });

  it("names each state and keeps the snapshot where SOL-19 says to", () => {
    assert.equal(states.colonyDataState(read({ loading: true }), NOW).name, "loading");
    assert.equal(states.colonyDataState(read({ offline: true }), NOW).name, "offline");
    assert.equal(states.colonyDataState(read({ loading: true, offline: true }), NOW).name, "offline",
      "an unreachable API is the more useful fact before the first result");
    assert.equal(states.colonyDataState(read({ error: new Error("503") }), NOW).name, "error");
    assert.equal(states.colonyDataState(read({ stopped: true }), NOW).name, "error",
      "a stopped scope with no snapshot is not still loading");
    assert.equal(states.colonyDataState(read({ data: SNAPSHOT }), NOW).name, "fresh");
    const aged = states.colonyDataState(read({ data: SNAPSHOT, receivedAt: NOW - 31_000 }), NOW);
    assert.equal(aged.name, "stale", "twice the interval is stale even when the poll succeeded");
    assert.equal(aged.staleReason, "age");
    const failed = states.colonyDataState(read({ data: SNAPSHOT, receivedAt: NOW - 1_000, error: new Error("503") }), NOW);
    assert.equal(failed.name, "stale", "a failure marks the last snapshot stale at once");
    assert.equal(failed.staleReason, "failure");
    const unreachable = states.colonyDataState(read({ data: SNAPSHOT, receivedAt: NOW - 1_000, offline: true }), NOW);
    assert.equal(unreachable.staleReason, "offline");
    assert.equal(unreachable.showsSnapshot, true);
  });
});

describe("rendered states", () => {
  it("shows a loading state before the first result, with no figure and no claim", () => {
    const markup = render(read({ loading: true }));
    assert.match(markup, /aria-busy="true"/);
    assert.match(markup, /<strong>Loading colony data<\/strong>/);
    assert.match(markup, /Waiting for the first snapshot from the colony API\./);
    assert.doesNotMatch(markup, /Updated|Showing data from|Offline|Stale/);
    assert.doesNotMatch(markup, /\d/, "no number is shown before there is one");
    assert.equal(liveRegion(markup), "", "the region is reserved and says nothing yet");
  });

  it("shows a fresh snapshot with its age in words", () => {
    const markup = render(read({ data: SNAPSHOT, collectedAt: ago(1_000), receivedAt: NOW - 1_000 }));
    assert.match(markup, /Updated just now/);
    assert.doesNotMatch(markup, /Stale|aria-busy/);
    assert.match(markup, /class="probe-row">assignment one</);
    assert.equal(liveRegion(markup), "<span class=\"colony-freshness-text\">Updated just now</span>");
  });

  it("marks a snapshot older than twice the interval stale and keeps it on screen", () => {
    const taken = NOW - 31_000;
    const markup = render(read({ data: SNAPSHOT, collectedAt: ago(31_000), receivedAt: taken }));
    assert.match(markup, /Snapshot out of date\./);
    assert.match(markup, new RegExp(`Showing data from ${escape(clock(taken))}`));
    assert.match(markup, /class="badge warn"[^>]*>Stale</);
    assert.match(markup, /class="probe-row">assignment one</, "the last successful snapshot is still shown");
    assert.doesNotMatch(markup, /Loading colony data|Could not load/);
  });

  it("keeps the last snapshot under a stale label when a refresh fails", () => {
    const taken = NOW - 2_000;
    const markup = render(read({
      data: SNAPSHOT, collectedAt: ago(2_000), receivedAt: taken, stale: true, error: new Error("HTTP 503 from http://internal"),
    }));
    assert.match(markup, /Could not refresh\./);
    assert.match(markup, new RegExp(`Showing data from ${escape(clock(taken))}`));
    assert.match(markup, /class="probe-row">assignment one</);
    assert.doesNotMatch(markup, /HTTP 503|internal/, "an internal failure message is never rendered");
  });

  it("says Offline when the API is unreachable and no snapshot is stored", () => {
    const markup = render(read({ offline: true, error: new Error("Failed to fetch") }));
    assert.match(markup, /<strong>Offline<\/strong>/);
    assert.match(markup, /could not be reached and no snapshot is stored/);
    assert.doesNotMatch(markup, /Loading colony data|Updated|Stale/);
    assert.doesNotMatch(markup, /\d/, "no figure is invented for a missing snapshot");
    assert.equal(liveRegion(markup), "<span class=\"colony-freshness-text\">Connection lost</span>");
  });

  it("reports connection loss above a snapshot it is still showing", () => {
    const taken = NOW - 3_000;
    const markup = render(read({ data: SNAPSHOT, receivedAt: taken, offline: true, stale: true }));
    assert.match(markup, /Connection lost\./);
    assert.match(markup, new RegExp(`Showing data from ${escape(clock(taken))}`));
    assert.match(markup, /class="probe-row">assignment one</);
    assert.doesNotMatch(markup, /<strong>Offline<\/strong>/, "a stored snapshot is not replaced by the offline block");
  });

  it("treats an online empty array as an empty result, not an error", () => {
    const state = read({ data: { items: [] }, collectedAt: ago(1_000), receivedAt: NOW - 1_000 });
    const markup = render(state, {
      emptyWhen: data => data.items.length === 0,
      empty: createElement("p", { className: "probe-empty" }, "No missions match these filters"),
    });
    assert.match(markup, /class="probe-empty">No missions match these filters</);
    assert.match(markup, /Updated just now/);
    assert.doesNotMatch(markup, /probe-row|role="alert"|Could not load|Offline|Stale/);
    const fallback = render(state, { emptyWhen: data => data.items.length === 0 });
    assert.match(fallback, /<strong>No results<\/strong>/, "an empty result still says something");
    assert.doesNotMatch(fallback, /probe-row/);
  });

  it("says Capacity unavailable rather than idle workers", () => {
    const unavailable = renderToStaticMarkup(createElement(states.CapacityState, { pools: null }));
    assert.match(unavailable, /<strong>Capacity unavailable<\/strong>/);
    assert.match(unavailable, /console admin view/);
    assert.doesNotMatch(unavailable, /Idle|idle workers|Degraded/);

    const none = renderToStaticMarkup(createElement(states.CapacityState, { pools: [] }));
    assert.match(none, /<strong>Capacity unavailable<\/strong>/);
    assert.match(none, /not the same as idle workers/);
    assert.doesNotMatch(none, /\bIdle\b/);
    assert.doesNotMatch(none, /\d/, "an empty pool list reports no capacity figure");

    const reported = renderToStaticMarkup(createElement(states.CapacityState, {
      pools: [{ pool: "pool-a", capacity: 2, used: 0, foreground: 0, background: 0, queued: 0, quarantined: 0, state: "idle" }],
      children: createElement("table", { className: "probe-pools" }),
    }));
    assert.match(reported, /class="probe-pools"/, "the page's own pool table renders when capacity was reported");
    assert.doesNotMatch(reported, /Capacity unavailable/);

    const pending = renderToStaticMarkup(createElement(states.CapacityState, { pools: undefined }));
    assert.equal(pending, "", "before a snapshot the block claims nothing");
  });

  it("keeps an unknown snapshot time unknown instead of guessing", () => {
    const markup = render(read({ data: SNAPSHOT }));
    assert.match(markup, /Update time unknown/);
    assert.doesNotMatch(markup, /just now|s ago|min ago/);
    assert.doesNotMatch(markup, /\d/, "no invented figure for a missing timestamp");
    const stale = render(read({ data: SNAPSHOT, stale: true, error: new Error("503") }));
    assert.match(stale, /Could not refresh\. The snapshot time is unknown/);
  });
});

describe("pool states", () => {
  it("keeps degraded, busy, idle and retired apart", () => {
    assert.deepEqual({ ...states.POOL_STATE_LABELS },
      { idle: "Idle", busy: "Busy", degraded: "Degraded", offline: "Retired" });
    assert.notEqual(states.POOL_STATE_LABELS.idle, states.POOL_STATE_LABELS.degraded);
  });

  it("renders each pool state as text, with degraded carrying the warning tone", () => {
    const idle = renderToStaticMarkup(createElement(states.PoolStateBadge, { state: "idle" }));
    assert.match(idle, /class="badge muted"[^>]*>Idle</);
    const degraded = renderToStaticMarkup(createElement(states.PoolStateBadge, { state: "degraded" }));
    assert.match(degraded, /class="badge warn"[^>]*>Degraded</);
    assert.match(degraded, /title="Quarantined or over-limit capacity"/);
    const retired = renderToStaticMarkup(createElement(states.PoolStateBadge, { state: "offline" }));
    assert.match(retired, />Retired</, "retired capacity is not confused with an unreachable API");
  });
});

describe("status note and pool summary", () => {
  it("renders a mounted polite status note that is empty until it has text", () => {
    const empty = renderToStaticMarkup(createElement(states.StatusNote, { text: "" }));
    assert.equal(empty, '<p class="visually-hidden colony-status-note" role="status" aria-live="polite" aria-atomic="true"></p>');
    const filled = renderToStaticMarkup(createElement(states.StatusNote, { text: "Mission Running." }));
    assert.match(filled, /role="status" aria-live="polite" aria-atomic="true">Mission Running\.<\/p>/);
    assert.doesNotMatch(filled, /alert|tabindex|autofocus/i);
  });

  it("summarises pool states deterministically and never invents capacity", () => {
    const pool = (state, name) => ({
      pool: name, capacity: 1, used: 0, foreground: 0, background: 0, queued: 0, quarantined: 0, state,
    });
    assert.equal(states.poolStateSummary(null), "Capacity unavailable.");
    assert.equal(states.poolStateSummary([]), "Capacity unavailable.");
    const pools = [pool("busy", "a"), pool("idle", "b"), pool("busy", "c"), pool("offline", "d")];
    assert.equal(states.poolStateSummary(pools), "Pools: 1 Idle, 2 Busy, 1 Retired.");
    assert.equal(states.poolStateSummary([...pools].reverse()), states.poolStateSummary(pools));
    assert.doesNotMatch(states.poolStateSummary(pools), /%/);
  });
});

describe("accessibility", () => {
  it("reserves one polite live region and never an alert", () => {
    const samples = [
      read({ loading: true }),
      read({ data: SNAPSHOT, collectedAt: ago(1_000), receivedAt: NOW - 1_000 }),
      read({ data: SNAPSHOT, receivedAt: NOW - 31_000 }),
      read({ data: SNAPSHOT, receivedAt: NOW - 2_000, stale: true, error: new Error("503") }),
      read({ offline: true, error: new Error("Failed to fetch") }),
      read({ data: { items: [] }, receivedAt: NOW - 1_000 }),
    ];
    for (const state of samples) {
      const markup = render(state);
      assert.equal(markup.match(/aria-live=/g)?.length ?? 0, 1, "exactly one live region");
      assert.match(markup, /role="status" aria-live="polite" aria-atomic="true"/);
      assert.doesNotMatch(markup, /role="alert"/, "no assertive override of the polite region");
    }
  });

  it("carries the stale meaning in words, not in colour alone", () => {
    const markup = render(read({ data: SNAPSHOT, receivedAt: NOW - 31_000 }));
    const region = liveRegion(markup);
    assert.ok(region, "the freshness line is present");
    assert.match(region, /Snapshot out of date/);
    assert.match(region, /Showing data from/);
    assert.match(markup, /aria-hidden="true"[\s\S]*?class="badge warn"/,
      "the badge repeats the sentence for the eye only, so the region announces it once");
  });

  it("never moves focus and keeps the content element across a background refresh", () => {
    const source = readFileSync(new URL("../src/pages/colony/data-state.tsx", import.meta.url), "utf8");
    assert.doesNotMatch(source, /\.focus\(/, "nothing steals focus");
    assert.doesNotMatch(source, /autoFocus|tabIndex/, "nothing opts into a focus ring of its own");

    const fresh = render(read({ data: SNAPSHOT, receivedAt: NOW - 1_000 }));
    const stale = render(read({ data: SNAPSHOT, receivedAt: NOW - 31_000 }));
    const content = markup => /<div class="colony-data-content">[\s\S]*?<\/div>/.exec(markup)?.[0];
    assert.equal(content(fresh), content(stale), "the content subtree is identical, so nothing remounts");
    assert.ok(fresh.indexOf("colony-freshness") < fresh.indexOf("colony-data-content"),
      "the live region comes before the content, never in place of it");
    assert.doesNotMatch(fresh + stale, /autofocus|tabindex/, "no focus is requested in the markup");
  });
});
