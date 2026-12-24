// SW-D03: the colony block on the Overview page. The shared-access gate, the owned-work
// summary and the admin-only capacity summary, rendered as the console renders them.
//
// Run from `web/`: `node --test tests/overview-colony.test.mjs`. JSX modules load through
// Vite's SSR loader in middleware mode, the same idiom as `console-navigation.test.mjs`;
// dependency discovery is skipped because every module is imported by path, and the dev
// server is closed in teardown. Every payload below is synthetic — no household data.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { after, before, beforeEach, describe, it } from "node:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { createServer } from "vite";

const root = fileURLToPath(new URL("..", import.meta.url));

let server;
let colonyPage;
let homePage;
let poll;

before(async () => {
  server = await createServer({
    root,
    configFile: false,
    logLevel: "error",
    appType: "custom",
    server: { middlewareMode: true, ws: false },
    optimizeDeps: { noDiscovery: true, include: [] },
  });
  colonyPage = await server.ssrLoadModule("/src/pages/home/colony.tsx");
  homePage = await server.ssrLoadModule("/src/pages/home.tsx");
  poll = await server.ssrLoadModule("/src/lib/use-colony-poll.ts");
});

after(async () => {
  await server.close();
});

beforeEach(() => {
  poll.resetColonyAccess();
});

/** A request stand-in that records what a render or a poller sent. */
function recorder() {
  const calls = [];
  const request = (path, body, method) => {
    calls.push({ path, body, method });
    return Promise.resolve({});
  };
  return { calls, request };
}

const MISSION_ID = "8a1d0f4e-6a4b-4c3d-9e2f-0b7c6d5a4e31";

const mission = (overrides = {}) => ({
  id: MISSION_ID,
  mode: "read_only",
  status: "running",
  goal: "Summarise the release notes",
  persona_id: "3f2b1c0d-5e6f-4a7b-8c9d-1e2f3a4b5c6d",
  origin_channel: "web",
  created_at: "2025-02-03T09:10:11Z",
  updated_at: "2025-02-03T09:12:00Z",
  deadline_at: "2025-02-03T09:40:00Z",
  finished_at: null,
  ...overrides,
});

const pool = (overrides = {}) => ({
  pool: "pool-alpha",
  capacity: 4,
  used: 2,
  foreground: 1,
  background: 1,
  queued: 0,
  quarantined: 0,
  state: "busy",
  ...overrides,
});

const snapshot = (overrides = {}) => ({
  // Recent enough that the shared freshness note reads "Updated just now".
  collected_at: new Date().toISOString(),
  queued: 2,
  active: 1,
  recent_missions: [mission()],
  pools: [pool()],
  ...overrides,
});

const GRANTED = { colony: true, missions: true, capacity: true };
const INTERVAL = 15_000;

/**
 * Render one snapshot through the block's body with a chosen access grant and poll
 * state. Extra options override the published data-state fields (loading, offline, etc.).
 */
function renderBody({ data = snapshot(), access = GRANTED, ...state } = {}) {
  return renderToStaticMarkup(createElement(colonyPage.ColonyOverviewBody, {
    access: colonyPage.colonyOverviewAccess(access),
    state: {
      loading: false,
      stale: false,
      offline: false,
      error: null,
      stopped: false,
      interval: INTERVAL,
      receivedAt: Date.now(),
      ...state,
      data,
      collectedAt: state.collectedAt ?? (data ? data.collected_at : null),
    },
  }));
}

describe("the shared access gate", () => {
  it("needs colony and never widens a narrower grant", () => {
    assert.deepEqual(colonyPage.colonyOverviewAccess(null),
      { show: false, missions: false, capacity: false });
    assert.deepEqual(colonyPage.colonyOverviewAccess({ colony: false, missions: true, capacity: true }),
      { show: false, missions: false, capacity: false });
    assert.deepEqual(colonyPage.colonyOverviewAccess({ colony: true, missions: true, capacity: false }),
      { show: true, missions: true, capacity: false });
    assert.deepEqual(colonyPage.colonyOverviewAccess({ colony: true, missions: false, capacity: true }),
      { show: true, missions: false, capacity: true });
    assert.deepEqual(colonyPage.colonyOverviewAccess({ colony: true, missions: false, capacity: false }),
      { show: false, missions: false, capacity: false });
  });

  it("renders nothing and issues no request when colony is false", () => {
    const { calls, request } = recorder();
    const markup = renderToStaticMarkup(createElement(colonyPage.ColonyOverview, {
      request, onAuth: () => {},
    }));
    // The poller is the only thing that calls `/colony/overview`, and the gate keeps it
    // from mounting; the request recorder pins that this render sent nothing at all.
    // (SSR runs no effects, so the granted case below is what proves the block renders
    // when access allows it, rather than being broken into permanent emptiness.)
    assert.equal(markup, "");
    assert.deepEqual(calls, []);
    // The scope it would poll is the one gated by the same boolean the block reads.
    assert.equal(poll.colonyCapability({ kind: "overview" }), "colony");
  });

  it("mounts the polled block once access grants colony", async () => {
    await poll.loadColonyAccess(async path => {
      assert.equal(path, "/colony/access");
      return { colony: true, missions: true, capacity: false };
    });
    const { request } = recorder();
    const markup = renderToStaticMarkup(createElement(colonyPage.ColonyOverview, {
      request, onAuth: () => {},
    }));
    assert.match(markup, /Loading colony data/);
    assert.match(markup, /Waiting for the first snapshot from the colony API\./);
    assert.doesNotMatch(markup, /Endpoint capacity/);
  });
});

describe("owned work", () => {
  it("shows a Basic account its counts and missions, never pools", () => {
    const markup = renderBody({ access: { colony: true, missions: true, capacity: false } });
    assert.match(markup, /Queued<\/dt>\s*<dd>2<\/dd>/);
    assert.match(markup, /Active<\/dt>\s*<dd>1<\/dd>/);
    assert.match(markup, /Summarise the release notes/);
    assert.match(markup, new RegExp(`href="#/missions/${MISSION_ID}"`));
    assert.match(markup, /Running/);
    assert.doesNotMatch(markup, /Endpoint capacity/);
    assert.doesNotMatch(markup, /pool-alpha/);
  });

  it("gives an unlinked admin pools with null counts and no missions", () => {
    const markup = renderBody({ access: { colony: true, missions: false, capacity: true } });
    assert.match(markup, /Endpoint capacity/);
    assert.match(markup, /pool-alpha/);
    assert.match(markup, /<dd>—<\/dd>/);
    assert.match(markup, /no mission access/);
    // The snapshot carries 2 queued and 1 active; without the grant neither is printed.
    assert.doesNotMatch(markup, /<dd>2<\/dd>/);
    assert.doesNotMatch(markup, /Summarise the release notes/);
    assert.doesNotMatch(markup, /Five most recent missions/);
    assert.doesNotMatch(markup, /href="#\/missions/);
  });

  it("links only the serialized owned missions the API returned, with encoded ids", () => {
    const ids = ["own-mission-1", "own mission/2", "own-mission-3"];
    const many = ids.map((id, index) => mission({ id, goal: `Owned goal ${index}` }));
    const markup = renderBody({ data: snapshot({ recent_missions: many }) });
    const links = [...markup.matchAll(/href="#\/missions\/([^"]+)"/g)].map(([, id]) => decodeURIComponent(id));
    assert.deepEqual(links, ids);
    assert.match(markup, /href="#\/missions\/own%20mission%2F2"/);
    assert.match(markup, />Owned goal 1<\/a>/);
  });

  it("says owned counts are unavailable when the snapshot has null counts", () => {
    const markup = renderBody({
      data: snapshot({ queued: null, active: null }),
      access: { colony: true, missions: true, capacity: false },
    });
    assert.match(markup, /Owned counts are unavailable for this account\./);
    assert.equal(markup.match(/<dd>—<\/dd>/g)?.length, 2);
    assert.doesNotMatch(markup, /<dd>0<\/dd>/);
  });

  it("lists at most the five most recent missions", () => {
    const many = Array.from({ length: 7 }, (_, index) =>
      mission({ id: `mission-${index}`, goal: `Synthetic mission ${index}` }));
    const markup = renderBody({ data: snapshot({ recent_missions: many }) });
    assert.match(markup, /Synthetic mission 4/);
    assert.doesNotMatch(markup, /Synthetic mission 5/);
  });

  it("renders an empty owned missions list as an empty result, not an error", () => {
    const markup = renderBody({ data: snapshot({ recent_missions: [] }) });
    assert.match(markup, /<strong>No owned missions yet\.<\/strong>/);
    assert.match(markup, /Updated just now/);
    assert.match(markup, /Queued<\/dt>\s*<dd>2<\/dd>/);
    assert.doesNotMatch(markup, /Could not load colony data|Offline|Stale/);
  });

  it("renders a goal-less shadow mission as a research observation with its detail link", () => {
    const markup = renderBody({
      data: snapshot({ recent_missions: [mission({ goal: null, status: "awaiting_approval" })] }),
    });
    assert.match(markup, /Research observation/);
    assert.match(markup, new RegExp(`href="#/missions/${MISSION_ID}">Research observation</a>`));
    assert.match(markup, /Awaiting approval/);
    assert.doesNotMatch(markup, /mission detail pages are not available yet/);
  });
});

describe("capacity", () => {
  it("says 'Capacity unavailable' for an empty pool set, never idle", () => {
    for (const pools of [[], null]) {
      const markup = renderBody({ data: snapshot({ pools }) });
      assert.match(markup, /<strong>Capacity unavailable<\/strong>/);
      assert.doesNotMatch(markup, />Idle</);
      assert.doesNotMatch(markup, /pool-alpha/);
    }
    assert.match(renderBody({ data: snapshot({ pools: [] }) }), /not the same as idle workers/);
    assert.match(renderBody({ data: snapshot({ pools: null }) }), /console admin view/);
  });

  it("labels each pool state with the shared wording, retired for offline", () => {
    const markup = renderBody({
      data: snapshot({
        pools: [
          pool({ pool: "pool-a", state: "idle", used: 0, queued: 0, foreground: 0, background: 0 }),
          pool({ pool: "pool-b", state: "busy" }),
          pool({ pool: "pool-c", state: "degraded", quarantined: 1 }),
          pool({ pool: "pool-d", state: "offline", capacity: 0, used: 0 }),
        ],
      }),
    });
    assert.match(markup, />Idle</);
    assert.match(markup, />Busy</);
    assert.match(markup, />Degraded</);
    assert.match(markup, />Retired</);
    assert.doesNotMatch(markup, />Offline</);
    assert.match(markup, /pool-a/);
    assert.match(markup, /pool-d/);
  });

  it("prints aggregate counts only, with no percentages", () => {
    const markup = renderBody();
    assert.match(markup, />In use</);
    assert.match(markup, />Capacity</);
    assert.match(markup, />Queued</);
    assert.match(markup, />Quarantined</);
    assert.doesNotMatch(markup, /%/);
  });
});

describe("shared data state", () => {
  it("keeps a fresh snapshot with the shared freshness sentence", () => {
    const markup = renderBody();
    assert.match(markup, /Updated just now/);
    assert.match(markup, /role="status" aria-live="polite" aria-atomic="true"/);
    assert.match(markup, /Your colony work/);
    assert.match(markup, /Endpoint capacity/);
    assert.doesNotMatch(markup, /Stale|Loading colony data|Could not load colony data/);
  });

  it("marks a snapshot stale and keeps showing it from its snapshot time", () => {
    const markup = renderBody({
      stale: true,
      error: new Error("HTTP 503 from http://internal"),
    });
    assert.match(markup, /Could not refresh\./);
    assert.match(markup, /Showing data from /);
    assert.match(markup, /Stale/);
    assert.match(markup, /Your colony work/);
    assert.match(markup, /Endpoint capacity/);
    assert.doesNotMatch(markup, /HTTP 503|internal/);
  });

  it("marks a snapshot older than twice the interval stale", () => {
    const markup = renderBody({
      data: snapshot({ collected_at: "2025-02-03T09:12:30Z" }),
    });
    assert.match(markup, /Snapshot out of date\./);
    assert.match(markup, /Showing data from /);
    assert.match(markup, /Stale/);
    assert.match(markup, /Your colony work/);
  });

  it("uses the shared loading, offline and error states before the first snapshot", () => {
    const loading = renderBody({ data: null, loading: true });
    assert.match(loading, /<strong>Loading colony data<\/strong>/);
    assert.match(loading, /Waiting for the first snapshot from the colony API\./);
    assert.doesNotMatch(loading, /Your colony work|Endpoint capacity/);

    const offline = renderBody({ data: null, offline: true, error: new Error("Failed to fetch") });
    assert.match(offline, /<strong>Offline<\/strong>/);
    assert.match(offline, /could not be reached and no snapshot is stored/);
    assert.match(offline, /Connection lost/);
    assert.doesNotMatch(offline, /Loading colony data|Could not load colony data/);

    const failed = renderBody({ data: null, error: new Error("HTTP 503 from http://internal") });
    assert.match(failed, /<strong>Could not load colony data<\/strong>/);
    assert.match(failed, /last read returned no snapshot/);
    assert.doesNotMatch(failed, /HTTP 503|internal/);
  });
});

describe("status summary and accessible tables", () => {
  it("summarises owned work and pools without timestamps", () => {
    const access = colonyPage.colonyOverviewAccess(GRANTED);
    const base = colonyPage.overviewSummary(snapshot(), access);
    assert.equal(base, "Queued: 2. Active: 1. Recent missions: 1 Running. Pools: 1 Busy.");
    const later = snapshot({
      collected_at: "2025-01-01T00:00:00Z",
      recent_missions: [mission({ updated_at: "2025-01-01T00:05:00Z" })],
    });
    assert.equal(colonyPage.overviewSummary(later, access), base);
    assert.equal(colonyPage.overviewSummary(snapshot({ queued: 3 }), access),
      "Queued: 3. Active: 1. Recent missions: 1 Running. Pools: 1 Busy.");
    assert.equal(colonyPage.overviewSummary(snapshot({ recent_missions: [mission({ status: "failed" })] }), access),
      "Queued: 2. Active: 1. Recent missions: 1 Failed. Pools: 1 Busy.");
    assert.equal(colonyPage.overviewSummary(snapshot({ pools: [pool({ state: "degraded" })] }), access),
      "Queued: 2. Active: 1. Recent missions: 1 Running. Pools: 1 Degraded.");
    assert.equal(colonyPage.overviewSummary(snapshot({ pools: [] }), access),
      "Queued: 2. Active: 1. Recent missions: 1 Running. Capacity unavailable.");
    assert.equal(colonyPage.overviewSummary(snapshot({ queued: null, active: null }), access),
      "Owned counts unavailable. Recent missions: 1 Running. Pools: 1 Busy.");
    const admin = colonyPage.colonyOverviewAccess({ colony: true, missions: false, capacity: true });
    assert.equal(colonyPage.overviewSummary(snapshot({ queued: null, active: null }), admin), "Pools: 1 Busy.");
    const basic = colonyPage.colonyOverviewAccess({ colony: true, missions: true, capacity: false });
    assert.equal(colonyPage.overviewSummary(snapshot(), basic),
      "Queued: 2. Active: 1. Recent missions: 1 Running.");
    assert.equal(colonyPage.overviewSummary(null, access), "");
  });

  it("renders a mounted polite status note beside the freshness line", () => {
    const fresh = renderBody();
    assert.match(fresh, /<p class="visually-hidden colony-status-note" role="status" aria-live="polite" aria-atomic="true">Queued: 2\. Active: 1\. Recent missions: 1 Running\. Pools: 1 Busy\.<\/p>/);
    assert.equal(fresh.match(/aria-live=/g)?.length ?? 0, 2);
    assert.doesNotMatch(fresh, /role="alert"|aria-live="assertive"/);
    const loading = renderBody({ data: null, loading: true });
    assert.match(loading, /<p class="visually-hidden colony-status-note" role="status" aria-live="polite" aria-atomic="true"><\/p>/);
  });

  it("names both colony tables and keeps links keyboard reachable", () => {
    const markup = renderBody();
    assert.match(markup, /<caption class="visually-hidden">Five most recent missions you own<\/caption>/);
    assert.match(markup, /<caption class="visually-hidden">Operational pool capacity<\/caption>/);
    assert.equal(markup.match(/<table\b/g)?.length ?? 0, 2);
    assert.equal(markup.match(/<caption\b/g)?.length ?? 0, 2);
    assert.doesNotMatch(markup, /<th\b(?![^>]*scope="col")/);
    assert.match(markup, new RegExp(`<a href="#/missions/${MISSION_ID}">Summarise the release notes</a>`));
    const source = readFileSync(new URL("../src/pages/home/colony.tsx", import.meta.url), "utf8");
    assert.doesNotMatch(source, /\.focus\(|autoFocus|tabIndex/);
  });
});

describe("the Overview page", () => {
  it("keeps every original card and adds the colony block", () => {
    const { request } = recorder();
    const markup = renderToStaticMarkup(createElement(homePage.HomePage, {
      request, errors: () => {}, admin: true,
    }));
    for (const title of ["Your day", "Your setup", "Services", "Right now", "Today", "Household", "Last 7 days"]) {
      assert.match(markup, new RegExp(title), `${title} survives`);
    }
    // Access has not been granted, so the block adds nothing to the grid.
    assert.doesNotMatch(markup, /Your colony work/);
  });
});
