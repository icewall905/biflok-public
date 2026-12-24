// SW-D06 (SOL-19): the missions list — pure query/filter/cursor logic and every rendered
// state through D09's shared DataState. Synthetic fixtures only; no household data.
//
// Run from `web/`: `node --test tests/missions-list.test.mjs`. The page is TSX, so it loads
// through Vite's SSR loader in middleware mode, the same idiom as colony-data-state.test.mjs.
// Dependency discovery is skipped because every module is imported by path, and the dev
// server is closed in teardown.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { after, before, beforeEach, describe, it } from "node:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { createServer } from "vite";

const root = fileURLToPath(new URL("..", import.meta.url));

/** The pinned clock used for freshness assertions. */
const NOW = Date.parse("2025-02-03T12:00:00Z");
const ago = offset => new Date(NOW - offset).toISOString();

let server;
let missions;
let colony;
let poll;
let api;

before(async () => {
  server = await createServer({
    root,
    configFile: false,
    logLevel: "error",
    appType: "custom",
    server: { middlewareMode: true, ws: false },
    optimizeDeps: { noDiscovery: true, include: [] },
  });
  missions = await server.ssrLoadModule("/src/pages/missions/index.tsx");
  colony = await server.ssrLoadModule("/src/lib/colony.ts");
  poll = await server.ssrLoadModule("/src/lib/use-colony-poll.ts");
  api = await server.ssrLoadModule("/src/lib/api.ts");
});

after(async () => {
  await server.close();
});

beforeEach(() => {
  poll.resetColonyAccess();
});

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

const page = (overrides = {}) => ({
  collected_at: ago(1_000),
  items: [mission()],
  next_cursor: null,
  ...overrides,
});

/** A poll state shaped exactly like `useColonyPoll` publishes for the missions list. */
function pollState(overrides = {}) {
  const data = overrides.data === undefined ? page() : overrides.data;
  const hasData = data !== null && data !== undefined;
  return {
    data,
    collectedAt: hasData ? data.collected_at : null,
    receivedAt: hasData ? NOW - 1_000 : null,
    loading: false,
    stale: false,
    offline: false,
    error: null,
    stopped: false,
    interval: null,
    ...overrides,
  };
}

const noop = () => {};

function renderView({ poll: pollOverrides = {}, list = missions.initialMissionListState(),
  denied = false, actions = {} } = {}) {
  return renderToStaticMarkup(createElement(missions.MissionsView, {
    poll: pollState(pollOverrides),
    list,
    denied,
    now: NOW,
    onFilters: actions.onFilters ?? noop,
    onNext: actions.onNext ?? noop,
    onPrevious: actions.onPrevious ?? noop,
    onFirst: actions.onFirst ?? noop,
    onRefresh: actions.onRefresh ?? noop,
  }));
}

describe("filter and query logic", () => {
  it("keeps the exact MissionStatus vocabulary and human labels", () => {
    assert.deepEqual([...missions.MISSION_STATUSES],
      ["queued", "running", "awaiting_approval", "succeeded", "partial", "failed", "cancelled", "timed_out"]);
    assert.deepEqual(missions.MISSION_STATUS_OPTIONS.map(option => option.value),
      ["", ...missions.MISSION_STATUSES]);
    assert.equal(missions.MISSION_STATUS_OPTIONS[0].label, "All statuses");
    assert.equal(missions.missionStatusLabel("queued"), "Queued");
    assert.equal(missions.missionStatusLabel("awaiting_approval"), "Awaiting approval");
    assert.equal(missions.missionStatusLabel("timed_out"), "Timed out");
    assert.equal(missions.missionModeLabel("read_only"), "Read only");
    assert.equal(missions.missionModeLabel("shadow"), "Shadow");
    assert.equal(missions.missionGoal({ goal: null }), "Research observation");
    assert.equal(missions.missionGoal({ goal: "Gather sources" }), "Gather sources");
  });

  it("trims search and bounds it at 128 characters", () => {
    assert.equal(missions.SEARCH_MAX_LENGTH, 128);
    assert.equal(missions.searchInput("x".repeat(200)).length, 128);
    const initial = missions.initialMissionListState();
    assert.equal(missions.missionFilters({ ...initial, q: "  Solar wind  " }).q, "Solar wind");
    assert.equal(missions.missionFilters({ ...initial, q: "   " }).q, null);
    const long = missions.missionFilters({ ...initial, q: `  ${"a".repeat(200)}  ` });
    assert.equal(long.q.length, 128);
    assert.equal(long.q, "a".repeat(128));
    const changed = missions.changeMissionFilters(initial, { q: "q".repeat(200) });
    assert.equal(changed.q.length, 128);
  });

  it("passes the trimmed literal search through the query encoder", () => {
    const initial = missions.initialMissionListState();
    const filters = missions.missionFilters({ ...initial, q: "  cat & dog  " });
    assert.equal(colony.missionsQuery(filters), "?q=cat%20%26%20dog&limit=25");
  });

  it("accepts only known statuses and clamps the limit to 1–100", () => {
    assert.equal(missions.LIMIT_DEFAULT, 25);
    assert.equal(missions.initialMissionListState().limit, 25);
    const initial = missions.initialMissionListState();
    const running = missions.changeMissionFilters(initial, { status: "running" });
    assert.equal(running.status, "running");
    assert.equal(missions.missionFilters(running).status, "running");
    const bogus = missions.changeMissionFilters(running, { status: "not_a_status" });
    assert.equal(bogus.status, "");
    assert.equal(missions.missionFilters(bogus).status, null);

    assert.equal(missions.clampLimit(undefined), 25);
    assert.equal(missions.clampLimit(null), 25);
    assert.equal(missions.clampLimit(Number.NaN), 25);
    assert.equal(missions.clampLimit(0), 1);
    assert.equal(missions.clampLimit(-10), 1);
    assert.equal(missions.clampLimit(1), 1);
    assert.equal(missions.clampLimit(100), 100);
    assert.equal(missions.clampLimit(101), 100);
    assert.equal(missions.clampLimit("50"), 50);
    assert.equal(missions.changeMissionFilters(initial, { limit: 999 }).limit, 100);
    assert.equal(missions.missionFilters({ ...initial, limit: 0 }).limit, 1);
    for (const option of missions.LIMIT_OPTIONS) {
      assert.ok(option >= missions.LIMIT_MIN && option <= missions.LIMIT_MAX);
    }
    assert.ok(missions.LIMIT_OPTIONS.includes(25));
  });

  it("advances only with the server's next_cursor and resets it on any filter change", () => {
    const first = missions.initialMissionListState();
    assert.equal(first.cursor, null);
    assert.deepEqual(first.stack, [null]);

    const second = missions.advanceMissionPage(first, "opaque-cursor-2");
    assert.equal(second.cursor, "opaque-cursor-2");
    assert.deepEqual(second.stack, [null, "opaque-cursor-2"]);
    assert.equal(missions.missionFilters(second).cursor, "opaque-cursor-2");
    assert.equal(missions.advanceMissionPage(second, null), second, "null never fabricates a cursor");
    assert.equal(missions.advanceMissionPage(second, ""), second, "a blank cursor is not a page");

    const third = missions.advanceMissionPage(second, "opaque-cursor-3");
    assert.deepEqual(third.stack, [null, "opaque-cursor-2", "opaque-cursor-3"]);
    assert.equal(missions.previousMissionPage(third).cursor, "opaque-cursor-2");
    assert.deepEqual(missions.previousMissionPage(third).stack, [null, "opaque-cursor-2"]);
    assert.equal(missions.previousMissionPage(first), first);
    assert.equal(missions.firstMissionPage(third).cursor, null);
    assert.deepEqual(missions.firstMissionPage(third).stack, [null]);

    for (const patch of [{ q: "wind" }, { status: "failed" }, { limit: 50 }]) {
      const reset = missions.changeMissionFilters(third, patch);
      assert.equal(reset.cursor, null, JSON.stringify(patch));
      assert.deepEqual(reset.stack, [null]);
    }
    assert.equal(missions.changeMissionFilters(third, { q: third.q }), third,
      "an unchanged filter keeps the page");
  });

  it("summarises the returned items only and ignores snapshot time", () => {
    const one = missions.missionResultsSummary(page());
    assert.equal(one, "Showing 1 mission");
    assert.equal(missions.missionResultsSummary(page({ items: [mission(), mission({ id: "m2" })] })),
      "Showing 2 missions");
    assert.equal(missions.missionResultsSummary(page({ next_cursor: "opaque" })),
      "Showing 1 mission · more results available");
    assert.equal(missions.missionResultsSummary(page({ collected_at: "2025-01-01T00:00:00Z" })), one);
    assert.doesNotMatch(one, /Total|Page \d+|of \d+|%/i);
  });

  it("sends the opaque cursor through getMissions and drops it after a filter change", async () => {
    const calls = [];
    const request = path => {
      calls.push(path);
      return Promise.resolve(page());
    };
    const first = missions.initialMissionListState();
    const second = missions.advanceMissionPage(first, "cursor/A B");
    await colony.getMissions(request, missions.missionFilters(second));
    assert.deepEqual(calls, ["/colony/missions?limit=25&cursor=cursor%2FA%20B"]);

    const changed = missions.changeMissionFilters(second, { status: "failed" });
    await colony.getMissions(request, missions.missionFilters(changed));
    assert.equal(calls[1], "/colony/missions?status=failed&limit=25",
      "a filter change sends no stale cursor");
  });
});

describe("rendered states", () => {
  it("shows loading before the first snapshot, with labelled filters", () => {
    const markup = renderView({ poll: { data: null, loading: true } });
    assert.match(markup, /Loading colony data/);
    assert.match(markup, /aria-busy="true"/);
    assert.doesNotMatch(markup, /<table|No missions match|Could not load|Offline|Stale/);
    assert.match(markup, /<span class="field-label">Search<\/span>/);
    assert.match(markup, /<span class="field-label">Status<\/span>/);
    assert.match(markup, /<span class="field-label">Limit<\/span>/);
  });

  it("shows a denied state instead of an error or an empty result", async () => {
    const markup = renderView({ denied: true, poll: { data: null, loading: false, stopped: true } });
    assert.match(markup, /<strong>Missions unavailable<\/strong>/);
    assert.match(markup, /does not have mission access/);
    assert.doesNotMatch(markup, /<table|No missions match|Loading colony data|Could not load|Filter missions/);

    await poll.loadColonyAccess(async path => {
      assert.equal(path, "/colony/access");
      return { colony: true, missions: false, capacity: false };
    });
    const calls = [];
    const request = path => {
      calls.push(path);
      return Promise.resolve({});
    };
    const pageMarkup = renderToStaticMarkup(createElement(missions.MissionsPage, {
      request, errors: () => {},
    }));
    assert.match(pageMarkup, /<strong>Missions unavailable<\/strong>/);
    assert.deepEqual(calls, []);
  });

  it("renders loading through the real page when missions access is granted", async () => {
    await poll.loadColonyAccess(async () => ({ colony: true, missions: true, capacity: false }));
    const calls = [];
    const request = path => {
      calls.push(path);
      return Promise.resolve({});
    };
    const markup = renderToStaticMarkup(createElement(missions.MissionsPage, {
      request, errors: () => {},
    }));
    assert.match(markup, /Loading colony data/);
    assert.match(markup, /aria-label="Filter missions"/);
    assert.deepEqual(calls, [], "SSR rendering itself issues no request");
  });

  it("says Offline when the API is unreachable and no snapshot is stored", () => {
    const markup = renderView({ poll: { data: null, offline: true, error: new TypeError("Failed to fetch") } });
    assert.match(markup, /<strong>Offline<\/strong>/);
    assert.match(markup, /could not be reached and no snapshot is stored/);
    assert.doesNotMatch(markup, /<table|Loading colony data|No missions match|Stale/);
  });

  it("shows a malformed 422 as an error, not an empty result", () => {
    const error = new api.APIError(422, "Invalid colony cursor");
    const markup = renderView({ poll: { data: null, loading: false, stopped: true, error } });
    assert.match(markup, /<strong>Could not load colony data<\/strong>/);
    assert.match(markup, /returned no snapshot/);
    assert.doesNotMatch(markup, /<table|No missions match|Offline|Loading colony data/);
    assert.doesNotMatch(markup, /Invalid colony cursor/, "internal detail is not rendered");
  });

  it("stops a malformed 422 without retrying", async t => {
    let calls = 0;
    const errors = [];
    const states = [];
    const engine = poll.startColonyPoll({
      source: { kind: "missions" },
      request: () => {
        calls += 1;
        return Promise.reject(new api.APIError(422, "Invalid colony cursor"));
      },
      interval: null,
      initial: {
        data: null, collectedAt: null, receivedAt: null, loading: true, error: null, offline: false, stopped: false,
      },
      onState: state => states.push(state),
      onError: error => errors.push(error),
    });
    t.after(() => engine.stop());
    await new Promise(resolve => { setTimeout(resolve, 40); });
    assert.equal(calls, 1);
    assert.equal(errors.length, 1);
    assert.equal(errors[0].status, 422);
    const latest = states.at(-1);
    assert.equal(latest.stopped, true);
    assert.equal(latest.error.status, 422);
    assert.equal(latest.data, null);
  });

  it("keeps the last snapshot stale on failure and never ages it stale with interval null", () => {
    const old = renderView({
      poll: { data: page(), collectedAt: ago(600_000), receivedAt: NOW - 600_000, stale: false },
    });
    assert.match(old, /Updated 10 min ago/);
    assert.doesNotMatch(old, /Stale|Could not refresh|Snapshot out of date/);
    assert.match(old, /<table/);

    const failed = renderView({
      poll: { data: page(), collectedAt: ago(1_000), receivedAt: NOW - 1_000, stale: true, error: new Error("503") },
    });
    assert.match(failed, /Could not refresh\./);
    assert.match(failed, /class="badge warn"[^>]*>Stale</);
    assert.match(failed, /<table/);
    assert.match(failed, /Summarise the release notes/);
    assert.doesNotMatch(failed, /Could not load colony data|<strong>Offline<\/strong>/);
  });

  it("shows an online empty page as an empty result, not an error", () => {
    const markup = renderView({ poll: { data: page({ items: [] }) } });
    assert.match(markup, /<strong>No missions match these filters<\/strong>/);
    assert.match(markup, /Updated just now/);
    assert.doesNotMatch(markup, /<table|Could not load|Offline|Loading colony data|Stale|Showing/);
  });

  it("announces an empty result or denied state politely without duplicating an alert", () => {
    const empty = renderView({ poll: { data: page({ items: [] }) } });
    assert.match(empty, /<p class="visually-hidden colony-status-note" role="status" aria-live="polite" aria-atomic="true">No missions match these filters\.<\/p>/);
    assert.match(empty, /<strong>No missions match these filters<\/strong>/);
    assert.equal(empty.match(/aria-live=/g)?.length ?? 0, 2);
    assert.doesNotMatch(empty, /role="alert"|aria-live="assertive"|Showing/);

    const denied = renderView({ denied: true, poll: { data: null, loading: false, stopped: true } });
    assert.match(denied, /<div role="status" aria-live="polite" aria-atomic="true"><div class="empty-state">/);
    assert.match(denied, /Missions unavailable/);
    assert.equal(denied.match(/aria-live=/g)?.length ?? 0, 1);
    assert.doesNotMatch(denied, /role="alert"|<table|Filter missions/);
  });
});

describe("rows and paging presentation", () => {
  it("renders rows newest first as returned, with the research fallback and encoded detail links", () => {
    const older = mission({
      id: "mission/old one", goal: "Older goal", status: "succeeded", mode: "shadow",
      created_at: "2025-02-03T08:00:00Z", updated_at: "2025-02-03T08:05:00Z",
      finished_at: "2025-02-03T08:04:00Z",
    });
    const newer = mission({ id: "mission/new&two", goal: null, status: "awaiting_approval" });
    const markup = renderView({ poll: { data: page({ items: [newer, older] }) } });
    assert.ok(markup.indexOf("Research observation") < markup.indexOf("Older goal"),
      "the server's order is preserved");
    assert.match(markup, /<a href="#\/missions\/mission%2Fnew%26two">Research observation<\/a>/);
    assert.match(markup, /<a href="#\/missions\/mission%2Fold%20one">Older goal<\/a>/);
    assert.match(markup, />Awaiting approval</);
    assert.match(markup, />Succeeded</);
    assert.match(markup, />Read only</);
    assert.match(markup, />Shadow</);
    assert.match(markup, /datetime="2025-02-03T08:04:00Z"/i);
    assert.match(markup, /Not finished/);
    assert.match(markup, /Showing 2 missions/);
  });

  it("offers next only from a server cursor and returns through the visited stack", () => {
    const first = missions.initialMissionListState();
    const withNext = renderView({ poll: { data: page({ next_cursor: "opaque:next" }) }, list: first });
    assert.match(withNext, />Next page</);
    assert.doesNotMatch(withNext, /Previous page|First page/);
    assert.match(withNext, /more results available/);

    const deeperList = missions.advanceMissionPage(first, "opaque:previous");
    const deeper = renderView({ poll: { data: page({ next_cursor: "opaque:next" }) }, list: deeperList });
    assert.match(deeper, />First page</);
    assert.match(deeper, />Previous page</);
    assert.match(deeper, />Next page</);
    assert.match(deeper, /aria-label="Mission pages"/);

    const last = renderView({ poll: { data: page({ next_cursor: null }) }, list: deeperList });
    assert.doesNotMatch(last, />Next page</);
    assert.match(last, />First page</);
    assert.match(last, />Previous page</);
    assert.doesNotMatch(last, /more results available/);

    assert.doesNotMatch(withNext + deeper + last, /Page \d+ of|Total|of \d+ missions|opaque:/);
  });

  it("shows a count from returned items only, never an invented total", () => {
    const one = renderView({ poll: { data: page({ items: [mission()] }) } });
    assert.match(one, /Showing 1 mission/);
    const two = renderView({
      poll: { data: page({ items: [mission(), mission({ id: "m2", goal: "Second" })] }) },
    });
    assert.match(two, /Showing 2 missions/);
    assert.doesNotMatch(one + two, /Total|Page \d+|of \d+/i);
  });

  it("never renders a result summary, success rate or percentage", () => {
    const item = mission({ goal: "Find sources", result_summary: "SECRET RESULT", success_rate: 0.99 });
    const markup = renderView({ poll: { data: page({ items: [item] }) } });
    assert.doesNotMatch(markup, /SECRET RESULT|result_summary|success_rate|result summary|success|%/i);
  });

  it("exposes labelled filters, table semantics, one polite live region and no focus motion", () => {
    const markup = renderView();
    assert.match(markup, /<table class="missions-table">/);
    assert.match(markup, /<caption class="visually-hidden">Missions you own, newest first<\/caption>/);
    for (const header of ["Mission", "Status", "Mode", "Created", "Updated", "Finished"]) {
      assert.match(markup, new RegExp(`<th scope="col">${header}</th>`));
    }
    const search = /<label class="field"><span class="field-label">Search<\/span>([\s\S]*?)<\/label>/.exec(markup);
    assert.ok(search, "the search input has a visible label");
    assert.match(search[1], /<input[^>]*name="q"/);
    assert.match(search[1], /maxLength="128"/i);
    assert.match(markup, /<label class="field"><span class="field-label">Status<\/span><select[^>]*name="status"/);
    assert.match(markup, /<label class="field"><span class="field-label">Limit<\/span><select[^>]*name="limit"/);
    for (const status of missions.MISSION_STATUSES) {
      assert.match(markup,
        new RegExp(`<option[^>]*value="${status}"[^>]*>${missions.MISSION_STATUS_LABELS[status]}<\\/option>`));
    }
    for (const limit of missions.LIMIT_OPTIONS) {
      assert.match(markup, new RegExp(`<option[^>]*value="${limit}"[^>]*>${limit}<\\/option>`));
    }
    assert.match(markup, /<p class="colony-freshness" role="status" aria-live="polite" aria-atomic="true">/);
    assert.match(markup, /<p class="visually-hidden colony-status-note" role="status" aria-live="polite" aria-atomic="true">Showing 1 mission<\/p>/);
    assert.match(markup, /<p class="missions-count">Showing 1 mission<\/p>/);
    assert.equal(markup.match(/aria-live=/g)?.length ?? 0, 2);
    assert.doesNotMatch(markup, /role="alert"|aria-live="assertive"/);
    assert.doesNotMatch(markup, /autofocus|tabindex/i);
    assert.doesNotMatch(markup, /aria-current=/);
  });

  it("mounts the results status note empty before the first snapshot and keeps it stable across refresh", () => {
    const loading = renderView({ poll: { data: null, loading: true } });
    assert.match(loading, /<p class="visually-hidden colony-status-note" role="status" aria-live="polite" aria-atomic="true"><\/p>/);
    assert.doesNotMatch(loading, /Showing 1 mission|No missions match/);
    const fresh = renderView();
    const same = renderView({ poll: { collected_at: "2025-01-01T00:00:00Z" } });
    const region = markup => /<p class="visually-hidden colony-status-note"[^>]*>([\s\S]*?)<\/p>/.exec(markup)?.[1];
    assert.equal(region(same), region(fresh));
    assert.match(region(fresh), /^Showing 1 mission$/);
  });

  it("keeps the filter form outside the data-state content so typing keeps focus", () => {
    const source = readFileSync(new URL("../src/pages/missions/index.tsx", import.meta.url), "utf8");
    assert.ok(source.indexOf("className=\"missions-filters\"") < source.indexOf("<DataState<MissionsPage>"));
    assert.match(source, /<nav className="missions-pagination" aria-label="Mission pages">/);
  });

  it("keys rows by mission id and never steals focus", () => {
    const source = readFileSync(new URL("../src/pages/missions/index.tsx", import.meta.url), "utf8");
    assert.match(source, /<tr key=\{mission\.id\}>/);
    assert.doesNotMatch(source, /\.focus\(/);
    assert.doesNotMatch(source, /autoFocus|tabIndex/);
    assert.doesNotMatch(source, /result_summary|success_rate/);
  });
});
