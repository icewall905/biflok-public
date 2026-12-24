// SW-D15: Basic-account view isolation for the mounted Colony and Missions console.
//
// The server-side matrix in `server/tests/test_account_isolation.py` proves the API half;
// this file proves the UI half through the same Vite SSR idiom as the other console tests:
// foreign and missing mission links produce the same empty/error UI, a Basic session gets
// own data and no capacity pools, an unlinked admin gets pools and no Missions, lists never
// fabricate totals or foreign rows, detail/trace hide unauthorized data and links, and
// cancel is absent when the server says `can_cancel` is false. Every fixture is synthetic.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { after, before, beforeEach, describe, it } from "node:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { createServer } from "vite";

const root = fileURLToPath(new URL("..", import.meta.url));

const NOW = Date.parse("2026-02-04T12:00:00Z");
const AT0 = "2026-02-04T11:00:00Z";
const AT1 = "2026-02-04T11:01:00Z";
const AT2 = "2026-02-04T12:00:00Z";
const OWN_ID = "11111111-1111-4111-8111-111111111111";
const FOREIGN_ID = "99999999-9999-4999-8999-999999999999";
const MISSING_ID = "88888888-8888-4888-8888-888888888888";
const OWN_ASSIGN_A = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa";
const ORIGIN_TURN = "44444444-4444-4444-8444-444444444444";
const FOREIGN = "FOREIGN-OWNER-ONLY-SENTINEL";
const BASIC_ACCESS = { colony: true, missions: true, capacity: false };
const UNLINKED_ADMIN_ACCESS = { colony: true, missions: false, capacity: true };

let server;
let colonyPage;
let missionsPage;
let missionsDetail;
let traceView;
let missionControls;
let poll;
let api;
let shellPages;
let router;

before(async () => {
  server = await createServer({
    root,
    configFile: false,
    logLevel: "error",
    appType: "custom",
    server: { middlewareMode: true, ws: false },
    optimizeDeps: { noDiscovery: true, include: [] },
  });
  colonyPage = await server.ssrLoadModule("/src/pages/colony/index.tsx");
  missionsPage = await server.ssrLoadModule("/src/pages/missions/index.tsx");
  missionsDetail = await server.ssrLoadModule("/src/pages/missions/detail.tsx");
  traceView = await server.ssrLoadModule("/src/pages/missions/trace.tsx");
  missionControls = await server.ssrLoadModule("/src/pages/missions/controls.tsx");
  poll = await server.ssrLoadModule("/src/lib/use-colony-poll.ts");
  api = await server.ssrLoadModule("/src/lib/api.ts");
  shellPages = await server.ssrLoadModule("/src/shell/pages.tsx");
  router = await server.ssrLoadModule("/src/lib/router.tsx");
});

after(async () => {
  await server.close();
});

beforeEach(() => {
  poll.resetColonyAccess();
});

const tick = () => new Promise(resolve => setTimeout(resolve, 0));

const mission = (overrides = {}) => ({
  id: OWN_ID,
  mode: "read_only",
  status: "running",
  goal: "Own synthetic mission goal",
  persona_id: "33333333-3333-4333-8333-333333333333",
  origin_channel: "web",
  created_at: AT0,
  updated_at: AT1,
  deadline_at: AT2,
  finished_at: null,
  ...overrides,
});

const budget = () => ({
  max_model_calls: 8, max_tool_calls: 8, max_output_tokens: 512,
  spent_model_calls: 1, spent_tool_calls: 1, spent_output_tokens: 64,
  reserved_model_calls: 0, reserved_tool_calls: 0, reserved_output_tokens: 0,
});

const assignment = (overrides = {}) => ({
  id: OWN_ASSIGN_A,
  role: "scout",
  capability: "public_search",
  objective: "Own synthetic assignment objective",
  required: true,
  status: "succeeded",
  ready_at: AT0,
  updated_at: AT1,
  finished_at: AT1,
  ...overrides,
});

const detailFixture = (overrides = {}) => ({
  collected_at: AT1,
  mission: mission({ owner_key: "other-owner-hidden", foreign_marker: FOREIGN }),
  result_summary: null,
  budget: budget(),
  assignments: [assignment()],
  dependencies: [],
  findings: [{
    id: "finding-own", assignment_id: OWN_ASSIGN_A, summary: "Own synthetic finding",
    source: "public_search", created_at: AT1,
  }],
  proposals: [],
  can_cancel: false,
  can_retry: false,
  trace_id: null,
  ...overrides,
});

const traceFixture = () => ({
  mission_id: OWN_ID,
  collected_at: AT1,
  origin: { turn_id: ORIGIN_TURN, trace_id: 77 },
  spans: [{
    id: `mission:${OWN_ID}`,
    parent_id: null,
    stage: "mission",
    assignment_id: null,
    attempt_no: null,
    role: null,
    status: "running",
    reason: null,
    started_at: AT0,
    work_started_at: null,
    finished_at: null,
    duration_ms: null,
  }],
});

const pageFixture = (overrides = {}) => ({
  collected_at: AT1,
  items: [mission()],
  next_cursor: null,
  ...overrides,
});

const pollState = (data = null, overrides = {}) => {
  const hasData = data !== null;
  return {
    data,
    collectedAt: hasData ? data.collected_at : null,
    receivedAt: hasData ? NOW - 1000 : null,
    loading: false,
    stale: false,
    offline: false,
    error: null,
    stopped: false,
    interval: null,
    ...overrides,
  };
};

const slot = (overrides = {}) => ({
  mission_id: OWN_ID,
  assignment_id: OWN_ASSIGN_A,
  role: "scout",
  capability: "public_search",
  started_at: AT1,
  pool: null,
  trace_id: null,
  ...overrides,
});

const pool = (overrides = {}) => ({
  pool: "fixture_pool",
  capacity: 4,
  used: 1,
  foreground: 1,
  background: 0,
  queued: 0,
  quarantined: 0,
  state: "busy",
  ...overrides,
});

const slotsFixture = (overrides = {}) => ({
  collected_at: AT1,
  pools: null,
  assignments: [slot()],
  ...overrides,
});

const noop = () => {};

describe("foreign and nonexistent mission links render the same UI", () => {
  async function poll404(missionId) {
    const paths = [];
    let final = null;
    const engine = poll.startColonyPoll({
      source: { kind: "mission", id: missionId },
      request: path => {
        paths.push(path);
        return Promise.reject(new api.APIError(404, "Colony resource not found"));
      },
      interval: 5000,
      initial: {
        data: null, collectedAt: null, receivedAt: null, loading: true,
        error: null, offline: false, stopped: false,
      },
      onState: state => { final = state; },
      now: () => NOW,
      hidden: () => false,
      listen: () => () => {},
    });
    await tick();
    engine.stop();
    return { final, paths };
  }

  it("drives the foreign and missing routes to identical empty detail markup", async () => {
    const foreign = await poll404(FOREIGN_ID);
    const missing = await poll404(MISSING_ID);
    assert.deepEqual(foreign.paths, [`/colony/missions/${FOREIGN_ID}`]);
    assert.deepEqual(missing.paths, [`/colony/missions/${MISSING_ID}`]);
    assert.equal(foreign.final.stopped, true);
    assert.equal(missing.final.stopped, true);
    assert.equal(foreign.final.error.status, 404);
    assert.equal(missing.final.error.status, 404);

    const render = result => renderToStaticMarkup(createElement(missionsDetail.MissionDetailView, {
      state: { ...result.final, stale: false, interval: 5000 },
      now: NOW,
    }));
    const foreignMarkup = render(foreign);
    const missingMarkup = render(missing);
    assert.equal(foreignMarkup, missingMarkup);
    assert.match(foreignMarkup, /Could not load colony data/);
    assert.doesNotMatch(foreignMarkup, new RegExp(FOREIGN_ID));
    assert.doesNotMatch(foreignMarkup, new RegExp(MISSING_ID));
    assert.doesNotMatch(foreignMarkup, /403|Forbidden|access denied/i);
    assert.doesNotMatch(foreignMarkup, new RegExp(FOREIGN));
    assert.doesNotMatch(foreignMarkup, /mission-detail-body|Mission detail body/i);
  });

  it("loads a foreign and missing trace as the same empty state with no error or foreign data", async () => {
    async function load404(missionId) {
      const paths = [];
      const traces = [];
      const errors = [];
      let stops = 0;
      const loader = missionsDetail.startMissionTraceLoader({
        request: path => {
          paths.push(path);
          return Promise.reject(new api.APIError(404, "Colony resource not found"));
        },
        missionId,
        onTrace: value => traces.push(value),
        onError: error => errors.push(error),
        onStop: () => { stops += 1; },
      });
      loader.load();
      await tick();
      loader.dispose();
      return { paths, traces, errors, stops };
    }
    const foreign = await load404(FOREIGN_ID);
    const missing = await load404(MISSING_ID);
    assert.deepEqual(foreign.paths, [`/colony/missions/${FOREIGN_ID}/trace`]);
    assert.deepEqual(missing.paths, [`/colony/missions/${MISSING_ID}/trace`]);
    assert.deepEqual(foreign.traces, [null]);
    assert.deepEqual(missing.traces, [null]);
    assert.deepEqual(foreign.errors, []);
    assert.deepEqual(missing.errors, []);
    assert.equal(foreign.stops, 1);
    assert.equal(missing.stops, 1);

    const render = () => renderToStaticMarkup(createElement(traceView.MissionTraceView, { trace: null }));
    const markup = render();
    assert.match(markup, /No trace yet/);
    assert.doesNotMatch(markup, new RegExp(FOREIGN_ID));
    assert.doesNotMatch(markup, new RegExp(FOREIGN));
    assert.doesNotMatch(markup, /role="alert"/);
  });
});

describe("access capability and role-scoped views", () => {
  it("renders a Basic Colony view with own assignment and no pools or capacity figures", () => {
    const model = shellPages.buildNav({ admin: false, access: BASIC_ACCESS });
    assert.ok(model.branches.some(branch => branch.label === "Colony"));
    assert.ok(model.branches.some(branch => branch.label === "Missions"));
    const offered = new Set(shellPages.paletteEntries(undefined, { admin: false, access: BASIC_ACCESS })
      .map(entry => entry.id.split(":")[0]));
    assert.ok(offered.has("colony") && offered.has("missions"));

    const markup = renderToStaticMarkup(createElement(colonyPage.ColonySlotsSnapshot, {
      data: slotsFixture({ pools: null, assignments: [slot({ pool: null })] }),
    }));
    assert.match(markup, /Capacity unavailable/);
    assert.match(markup, /public_search/);
    assert.match(markup, new RegExp(OWN_ASSIGN_A));
    assert.doesNotMatch(markup, /<th scope="col">Pool<\/th>|<dt>Pool<\/dt>/);
    assert.doesNotMatch(markup, /fixture_pool|No runtime capacity has been reported/);
    assert.doesNotMatch(markup, new RegExp(FOREIGN_ID));
    assert.equal(poll.colonyCapability({ kind: "slots" }), "colony");
  });

  it("re-reads access after a resource 404 without dropping the resolved grant", async () => {
    await poll.loadColonyAccess(async () => BASIC_ACCESS);
    assert.equal(poll.colonyAccessState().status, "ready");
    let resolveRefresh;
    const refreshing = poll.refreshColonyAccess(() => new Promise(resolve => {
      resolveRefresh = resolve;
    }));
    const during = poll.colonyAccessState();
    assert.equal(during.status, "ready");
    assert.deepEqual(during.access, BASIC_ACCESS);
    resolveRefresh({ colony: true, missions: false, capacity: true });
    await refreshing;
    assert.equal(poll.colonyAccessState().status, "ready");
    assert.deepEqual(poll.colonyAccessState().access, {
      colony: true, missions: false, capacity: true,
    });
  });

  it("lets an unlinked admin see pools and blocks the Missions view without a fetch", async () => {
    const options = { admin: true, access: UNLINKED_ADMIN_ACCESS };
    const model = shellPages.buildNav(options);
    assert.ok(model.branches.some(branch => branch.label === "Colony"));
    assert.ok(!model.branches.some(branch => branch.label === "Missions"));
    const offered = new Set(shellPages.paletteEntries(undefined, options)
      .map(entry => entry.id.split(":")[0]));
    assert.ok(offered.has("colony") && !offered.has("missions"));
    assert.equal(shellPages.maySee(router.route("colony"), options), true);
    assert.equal(shellPages.maySee(router.route("missions"), options), false);
    assert.equal(shellPages.maySee(router.route("missions.detail"), options), false);

    const poolMarkup = renderToStaticMarkup(createElement(colonyPage.ColonySlotsSnapshot, {
      data: slotsFixture({ pools: [pool()], assignments: [] }),
    }));
    assert.match(poolMarkup, /fixture_pool/);
    assert.match(poolMarkup, /Operational capacity/);
    assert.match(poolMarkup, /No running assignments/);
    assert.doesNotMatch(poolMarkup, /Capacity unavailable/);

    await poll.loadColonyAccess(async () => UNLINKED_ADMIN_ACCESS);
    const calls = [];
    const request = path => { calls.push(path); return Promise.resolve({}); };
    const markup = renderToStaticMarkup(createElement(missionsPage.MissionsPage, {
      request, errors: noop,
    }));
    assert.match(markup, /Missions unavailable/);
    assert.match(markup, /This account does not have mission access/);
    assert.doesNotMatch(markup, /Refresh|Filter missions|No missions match/);
    assert.doesNotMatch(markup, /class="missions-filters"|name="q"|Own synthetic mission goal/);
    assert.deepEqual(calls, []);
  });
});

describe("mission list, detail and trace presentation", () => {
  it("renders only the server-returned owner page and never invents totals or foreign rows", () => {
    const page = pageFixture({ next_cursor: "opaque-next-cursor" });
    const markup = renderToStaticMarkup(createElement(missionsPage.MissionsView, {
      poll: pollState(page),
      list: missionsPage.initialMissionListState(),
      onFilters: noop,
      onNext: noop,
      onPrevious: noop,
      onFirst: noop,
      onRefresh: noop,
      now: NOW,
    }));
    assert.match(markup, /Showing 1 mission · more results available/);
    assert.doesNotMatch(markup, /of \d+|total|Showing 2|Showing 25/);
    assert.match(markup, new RegExp(`href="#/missions/${OWN_ID}"`));
    assert.doesNotMatch(markup, new RegExp(FOREIGN_ID));
    assert.doesNotMatch(markup, new RegExp(FOREIGN));
    assert.match(markup, />Next page</);
    assert.doesNotMatch(markup, />Previous page<|>First page</);

    const lastPage = renderToStaticMarkup(createElement(missionsPage.MissionsView, {
      poll: pollState(pageFixture({ items: [mission({ id: OWN_ID }), mission({ id: OWN_ID })], next_cursor: null })),
      list: missionsPage.initialMissionListState(),
      onFilters: noop,
      onNext: noop,
      onPrevious: noop,
      onFirst: noop,
      onRefresh: noop,
      now: NOW,
    }));
    assert.match(lastPage, /Showing 2 missions/);
    assert.doesNotMatch(lastPage, /more results available|>Next page</);

    const empty = renderToStaticMarkup(createElement(missionsPage.MissionsView, {
      poll: pollState(pageFixture({ items: [], next_cursor: null })),
      list: missionsPage.initialMissionListState(),
      onFilters: noop,
      onNext: noop,
      onPrevious: noop,
      onFirst: noop,
      onRefresh: noop,
      now: NOW,
    }));
    assert.match(empty, /No missions match these filters/);
    assert.doesNotMatch(empty, /Showing|Next page|Own synthetic mission goal/);
    assert.doesNotMatch(empty, new RegExp(FOREIGN));
  });

  it("renders only provided own detail fields and hides an unauthorized legacy turn link", () => {
    const detail = detailFixture();
    const markup = renderToStaticMarkup(createElement(missionsDetail.MissionDetailBody, {
      detail,
      trace: traceFixture(),
    }));
    assert.match(markup, /Own synthetic mission goal/);
    assert.match(markup, /Own synthetic assignment objective/);
    assert.match(markup, /Own synthetic finding/);
    assert.match(markup, /Own synthetic assignment/);
    assert.doesNotMatch(markup, new RegExp(FOREIGN));
    assert.doesNotMatch(markup, /other-owner-hidden/);
    assert.doesNotMatch(markup, new RegExp(FOREIGN_ID));
    assert.doesNotMatch(markup, new RegExp(ORIGIN_TURN));
    assert.doesNotMatch(markup, /<a\b|href=|monitor\/turns/);
    assert.doesNotMatch(markup, /%|success rate/i);
  });

  it("hides the legacy Turn link whenever the response did not authorize a trace id", () => {
    const withoutTurn = renderToStaticMarkup(createElement(traceView.MissionTraceView, {
      trace: traceFixture(),
      turnTraceId: null,
    }));
    assert.match(withoutTurn, new RegExp(`data-span="mission:${OWN_ID}"`));
    assert.doesNotMatch(withoutTurn, /<a\b|monitor\/turns/);
    assert.doesNotMatch(withoutTurn, new RegExp(ORIGIN_TURN));
    const withTurn = renderToStaticMarkup(createElement(traceView.MissionTraceView, {
      trace: traceFixture(),
      turnTraceId: 77,
    }));
    assert.match(withTurn, /href="#\/monitor\/turns\/77"/);
  });

  it("omits cancel controls and the confirmation dialog when can_cancel is false", () => {
    const render = canCancel => {
      const data = detailFixture({ can_cancel: canCancel });
      return renderToStaticMarkup(createElement(missionsDetail.MissionDetailView, {
        state: pollState(data, { interval: 5000 }),
        now: NOW,
        renderControls: (value, refresh) => createElement(missionControls.MissionControls, {
          request: () => Promise.resolve({}), errors: noop, detail: value, onRefresh: refresh,
        }),
      }));
    };
    const refused = render(false);
    assert.doesNotMatch(refused, /Cancel mission|Confirm cancellation|Cancel this mission\?/);
    assert.doesNotMatch(refused, /role="dialog"|<button\b/);
    assert.match(refused, /Own synthetic mission goal/);
    const allowed = render(true);
    assert.match(allowed, /Cancel mission/);
    assert.doesNotMatch(allowed, /role="dialog"|Confirm cancellation/);
  });

  it("keeps the main shell's capability gate ahead of the colony page switch", () => {
    const source = readFileSync(new URL("../src/main.tsx", import.meta.url), "utf8");
    assert.match(source, /if \(access\.access\?\.\[capability\] !== true\) return <AccessUnavailable current=\{current\} \/>/);
    assert.ok(source.indexOf("if (capability)") < source.indexOf('case "colony"'));
    assert.ok(source.indexOf('case "colony"') < source.indexOf('case "missions"'));
    assert.match(source, /case "missions\.detail": return <MissionDetailPage/);
  });
});
