import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { after, before, describe, it } from "node:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { createServer } from "vite";

const root = fileURLToPath(new URL("..", import.meta.url));

let server;
let detail;
let api;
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
  detail = await server.ssrLoadModule("/src/pages/missions/detail.tsx");
  api = await server.ssrLoadModule("/src/lib/api.ts");
  format = await server.ssrLoadModule("/src/lib/format.ts");
});

after(async () => {
  await server.close();
});

const MISSION_ID = "11111111-1111-4111-8111-111111111111";
const ASSIGN_A = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa";
const ASSIGN_B = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb";
const ASSIGN_C = "cccccccc-cccc-4ccc-8ccc-cccccccccccc";
const ASSIGN_D = "dddddddd-dddd-4ddd-8ddd-dddddddddddd";
const UNKNOWN = "ffffffff-ffff-4fff-8fff-ffffffffffff";
const PERSONA = "33333333-3333-4333-8333-333333333333";
const TURN = "44444444-4444-4444-8444-444444444444";

const at = minute => `2026-01-02T03:${String(minute).padStart(2, "0")}:00Z`;
const tick = () => new Promise(resolve => setTimeout(resolve, 0));

const mission = (overrides = {}) => ({
  id: MISSION_ID,
  mode: "read_only",
  status: "running",
  goal: "Summarise the synthetic release notes",
  persona_id: PERSONA,
  origin_channel: "web",
  created_at: at(0),
  updated_at: at(5),
  deadline_at: at(30),
  finished_at: null,
  ...overrides,
});

const budget = (overrides = {}) => ({
  max_model_calls: 12,
  max_tool_calls: 8,
  max_output_tokens: 4096,
  spent_model_calls: 3,
  spent_tool_calls: 2,
  spent_output_tokens: 512,
  reserved_model_calls: 1,
  reserved_tool_calls: 0,
  reserved_output_tokens: 128,
  ...overrides,
});

const assignment = (id, role, overrides = {}) => ({
  id,
  role,
  capability: "web.read",
  objective: `Synthetic objective for ${role}`,
  required: true,
  status: "ready",
  ready_at: at(1),
  updated_at: at(2),
  finished_at: null,
  ...overrides,
});

const detailFixture = (overrides = {}) => ({
  collected_at: at(10),
  mission: mission(),
  result_summary: null,
  budget: budget(),
  assignments: [
    assignment(ASSIGN_A, "scout", { status: "succeeded", finished_at: at(4) }),
    assignment(ASSIGN_B, "worker", { capability: "fetch.read", required: false, status: "running" }),
  ],
  dependencies: [{ assignment_id: ASSIGN_B, needs_id: ASSIGN_A }],
  findings: [],
  proposals: [],
  can_cancel: true,
  can_retry: true,
  trace_id: null,
  ...overrides,
});

const span = overrides => ({
  id: "",
  parent_id: null,
  stage: "mission",
  assignment_id: null,
  attempt_no: null,
  role: null,
  status: "running",
  reason: null,
  started_at: at(0),
  work_started_at: null,
  finished_at: null,
  duration_ms: null,
  ...overrides,
});

const rootSpan = overrides => span({ id: `mission:${MISSION_ID}`, ...overrides });
const assignmentSpan = overrides => span({
  id: `assignment:${ASSIGN_A}`,
  parent_id: `mission:${MISSION_ID}`,
  stage: "assignment",
  assignment_id: ASSIGN_A,
  role: "scout",
  started_at: at(1),
  ...overrides,
});
const attemptSpan = (no, overrides) => span({
  id: `attempt:${ASSIGN_A}:${no}`,
  parent_id: `assignment:${ASSIGN_A}`,
  stage: "attempt",
  assignment_id: ASSIGN_A,
  attempt_no: no,
  role: "scout",
  started_at: at(no),
  ...overrides,
});

const traceFixture = (spans = [
  rootSpan({ status: "running" }),
  assignmentSpan({ status: "running" }),
  attemptSpan(1, { status: "running", work_started_at: at(2) }),
], overrides = {}) => ({
  mission_id: MISSION_ID,
  collected_at: at(12),
  origin: null,
  spans,
  ...overrides,
});

const read = (overrides = {}) => ({
  data: null,
  collectedAt: null,
  receivedAt: null,
  loading: false,
  stale: false,
  offline: false,
  error: null,
  stopped: false,
  interval: 5000,
  ...overrides,
});

const renderView = (state, props = {}) => renderToStaticMarkup(createElement(detail.MissionDetailView, {
  state,
  ...props,
}));
const renderBody = (fixture, props = {}) => renderToStaticMarkup(createElement(detail.MissionDetailBody, {
  detail: fixture,
  ...props,
}));
const renderState = fixture => renderView(read({
  data: fixture,
  collectedAt: fixture.collected_at,
  receivedAt: Date.parse(fixture.collected_at),
}), { now: Date.parse(fixture.collected_at) + 1000 });

const escape = text => text.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");

describe("pure helpers", () => {
  it("maps the goal fallback, labels, timestamps and budget values", () => {
    assert.equal(detail.missionGoal({ goal: null }), "Research observation");
    assert.equal(detail.missionGoal({ goal: "Read the notes" }), "Read the notes");
    assert.equal(detail.statusLabel("awaiting_approval"), "Awaiting approval");
    assert.equal(detail.modeLabel("read_only"), "Read only");
    assert.equal(detail.roleLabel("archivist"), "Archivist");
    assert.equal(detail.dateTimeText(at(5)), format.date.format(new Date(at(5))));
    assert.equal(detail.dateTimeText(null), "—");
    assert.equal(detail.dateTimeText("not-a-date"), "Unknown");
    assert.equal(detail.budgetValue(0), "0");
    assert.equal(detail.budgetValue(12), "12");
    for (const unknown of [undefined, null, Number.NaN, Number.POSITIVE_INFINITY]) {
      assert.equal(detail.budgetValue(unknown), "Unknown");
    }
    assert.deepEqual(detail.budgetRows(budget()).map(row => [row.key, row.spent, row.max, row.reserved]), [
      ["model", "3", "12", "1"],
      ["tool", "2", "8", "0"],
      ["tokens", "512", "4096", "128"],
    ]);
  });

  it("maps finding sources and hides unknown source codes", () => {
    assert.equal(detail.findingSourceLabel("public_search"), "Public search");
    assert.equal(detail.findingSourceLabel("public_fetch"), "Public fetch");
    for (const unknown of ["internal_memory", "constructor", "__proto__", "", null]) {
      assert.equal(detail.findingSourceLabel(unknown), "Unknown source");
    }
  });

  it("authorizes only a positive integer turn trace id", () => {
    for (const invalid of [undefined, null, 0, -1, 1.5, Number.NaN, Number.POSITIVE_INFINITY, "12", true]) {
      assert.equal(detail.authorizedTurnTraceId(invalid), null, `${String(invalid)} is not an authorized id`);
    }
    assert.equal(detail.authorizedTurnTraceId(42), 42);
  });

  it("summarises mission status and tallied child statuses without timestamps", () => {
    assert.equal(detail.missionStatusSummary(null), "");
    assert.equal(detail.missionStatusSummary(detailFixture()), "Mission Running. Assignments: 1 Running, 1 Succeeded.");
    assert.equal(detail.missionStatusSummary(detailFixture({ assignments: [] })), "Mission Running. No assignments.");
    assert.equal(detail.missionStatusSummary(detailFixture({
      proposals: [
        { id: "p1", assignment_id: ASSIGN_A, status: "awaiting_approval" },
        { id: "p2", assignment_id: ASSIGN_B, status: "proposed" },
      ],
    })), "Mission Running. Assignments: 1 Running, 1 Succeeded. Proposals: 1 Awaiting approval, 1 Proposed.");

    const base = detail.missionStatusSummary(detailFixture());
    const quiet = detailFixture({
      collected_at: "2026-01-02T04:00:00Z",
      mission: mission({ updated_at: at(9), goal: "Another goal" }),
      assignments: [
        assignment(ASSIGN_A, "scout", { status: "succeeded", finished_at: at(4), updated_at: at(6) }),
        assignment(ASSIGN_B, "worker", { capability: "fetch.read", required: false, status: "running", updated_at: at(7) }),
      ],
    });
    assert.equal(detail.missionStatusSummary(quiet), base);
    assert.equal(detail.missionStatusSummary(detailFixture({
      mission: mission({ status: "failed" }),
      assignments: [
        assignment(ASSIGN_A, "scout", { status: "failed" }),
        assignment(ASSIGN_B, "worker", { status: "cancelled" }),
      ],
    })), "Mission Failed. Assignments: 1 Cancelled, 1 Failed.");
    assert.doesNotMatch(detail.missionStatusSummary(detailFixture()), /%/);
  });

  it("keeps the server assignment order and maps unknown ids safely", () => {
    const assignments = [assignment(ASSIGN_B, "worker"), assignment(ASSIGN_A, "scout")];
    assert.equal(detail.assignmentLabel(assignments[0]), "Worker bbbbbbbb");
    assert.equal(detail.assignmentLabelById(ASSIGN_A, assignments), "Scout aaaaaaaa");
    assert.equal(detail.assignmentLabelById(UNKNOWN, assignments), "Unknown assignment ffffffff");
  });
});

describe("dependency graph and text helpers", () => {
  const assignments = [
    assignment(ASSIGN_A, "scout"),
    assignment(ASSIGN_B, "worker"),
    assignment(ASSIGN_C, "archivist"),
    assignment(ASSIGN_D, "sentinel"),
  ];
  const dependencies = [
    { assignment_id: ASSIGN_B, needs_id: ASSIGN_A },
    { assignment_id: ASSIGN_C, needs_id: ASSIGN_A },
    { assignment_id: ASSIGN_C, needs_id: ASSIGN_B },
    { assignment_id: ASSIGN_D, needs_id: ASSIGN_B },
    { assignment_id: ASSIGN_D, needs_id: ASSIGN_C },
    { assignment_id: ASSIGN_A, needs_id: UNKNOWN },
  ];

  it("builds nodes for known and unknown ids and keeps the server edge order", () => {
    const graph = detail.buildDependencyGraph(assignments, dependencies);
    assert.equal(graph.nodes.length, 5);
    assert.equal(graph.edges.length, 6);
    assert.deepEqual(graph.nodes.map(node => node.id), [
      ASSIGN_A, ASSIGN_B, ASSIGN_C, ASSIGN_D, UNKNOWN,
    ]);
    assert.equal(graph.nodes.find(node => node.id === ASSIGN_A).known, true);
    const missing = graph.nodes.find(node => node.id === UNKNOWN);
    assert.equal(missing.known, false);
    assert.equal(missing.label, "Unknown assignment ffffffff");
    assert.equal(missing.role, null);
    assert.deepEqual(graph.edges.map(edge => `${edge.assignmentId}->${edge.needsId}`),
      dependencies.map(dep => `${dep.assignment_id}->${dep.needs_id}`));
    assert.equal(graph.nodes.find(node => node.id === ASSIGN_C).outgoing.length, 2, "fan-in needs are kept");
    assert.equal(graph.nodes.find(node => node.id === ASSIGN_B).incoming.length, 2, "fan-out dependents are kept");
    for (const node of graph.nodes) {
      assert.ok(Number.isFinite(node.x) && Number.isFinite(node.y) && Number.isFinite(node.layer));
      assert.ok(node.x >= 0 && node.y >= 0);
      assert.ok(node.layer >= 0);
    }
    assert.equal(graph.nodes.find(node => node.id === UNKNOWN).layer, 0);
    assert.equal(graph.nodes.find(node => node.id === ASSIGN_A).layer, 1);
    assert.equal(graph.nodes.find(node => node.id === ASSIGN_B).layer, 2);
  });

  it("keeps the text list and graph edges in exact agreement", () => {
    const graph = detail.buildDependencyGraph(assignments, dependencies);
    const rows = detail.dependencyTextRows(graph);
    assert.equal(rows.length, graph.edges.length);
    assert.deepEqual(rows.map(row => row.key), graph.edges.map(edge => edge.key));
    assert.deepEqual(rows.map(row => [row.assignmentId, row.needsId]),
      graph.edges.map(edge => [edge.assignmentId, edge.needsId]));
    assert.equal(rows[0].text, "Worker bbbbbbbb needs Scout aaaaaaaa");
    assert.equal(rows[5].text, "Scout aaaaaaaa needs Unknown assignment ffffffff");
    assert.match(detail.dependencyGraphSummary(graph), /Dependency graph: Worker bbbbbbbb needs Scout aaaaaaaa/);

    const markup = renderBody(detailFixture({
      assignments,
      dependencies,
      trace_id: null,
    }));
    const decode = value => value.replaceAll("&gt;", ">");
    const graphEdges = [...markup.matchAll(/data-edge="([^"]+)"/g)].map(([, id]) => decode(id));
    const listRows = [...markup.matchAll(/data-dependency="([^"]+)"/g)].map(([, id]) => decode(id));
    assert.deepEqual(graphEdges, dependencies.map(dep => `${dep.assignment_id}->${dep.needs_id}`));
    assert.deepEqual(listRows, graphEdges);
    assert.match(markup, /<svg[^>]*role="img"[^>]*aria-label="Dependency graph:/);
    assert.match(markup, /aria-label="Dependency list"/);
    assert.doesNotMatch(markup, /<svg[^>]*(?:tabindex|focusable="true")/i);
    assert.match(markup, /Unknown assignment ffffffff/);
    assert.equal((markup.match(/data-node=/g) ?? []).length, 5);
    assert.equal((markup.match(/class="mission-dependency-row"/g) ?? []).length, 6);
  });

  it("handles cycles and self edges without crashing or looping", () => {
    const graph = detail.buildDependencyGraph([assignment(ASSIGN_A, "scout"), assignment(ASSIGN_B, "worker")], [
      { assignment_id: ASSIGN_A, needs_id: ASSIGN_B },
      { assignment_id: ASSIGN_B, needs_id: ASSIGN_A },
      { assignment_id: ASSIGN_A, needs_id: ASSIGN_A },
    ]);
    assert.equal(graph.edges.length, 3);
    for (const node of graph.nodes) {
      assert.ok(Number.isFinite(node.x) && Number.isFinite(node.y) && Number.isFinite(node.layer));
    }
    assert.doesNotThrow(() => renderBody(detailFixture({
      assignments: [assignment(ASSIGN_A, "scout"), assignment(ASSIGN_B, "worker")],
      dependencies: [
        { assignment_id: ASSIGN_A, needs_id: ASSIGN_B },
        { assignment_id: ASSIGN_B, needs_id: ASSIGN_A },
        { assignment_id: ASSIGN_A, needs_id: ASSIGN_A },
      ],
    })));
  });
});

describe("rendered states", () => {
  it("shows loading, offline and error through the shared DataState", () => {
    const loading = renderView(read({ loading: true }));
    assert.match(loading, /aria-busy="true"/);
    assert.match(loading, /Loading colony data/);
    assert.doesNotMatch(loading, /<button|<a /);

    const offline = renderView(read({ offline: true, error: new Error("Failed to fetch") }));
    assert.match(offline, /<strong>Offline<\/strong>/);
    assert.doesNotMatch(offline, /Loading colony data|Mission detail body/);

    const error = renderView(read({ error: new Error("HTTP 503"), stopped: true }));
    assert.match(error, /Could not load colony data/);
    assert.doesNotMatch(error, /HTTP 503/);
  });

  it("renders the same empty unavailable state for missing and foreign 404s", () => {
    const missing = renderView(read({
      error: new api.APIError(404, "Colony resource not found"),
      stopped: true,
    }));
    const foreign = renderView(read({
      error: new api.APIError(404, "Colony resource not found"),
      stopped: true,
    }));
    assert.equal(missing, foreign);
    assert.match(missing, /Could not load colony data/);
    assert.match(missing, /no figures are shown/);
    assert.doesNotMatch(missing, /403|Forbidden|access denied|not found/i);
    assert.doesNotMatch(missing, /<a |<button|mission-detail-body/);

    const forbiddenLike = renderView(read({
      error: new api.APIError(403, "Forbidden"),
      stopped: true,
    }));
    assert.equal(forbiddenLike, missing, "a 403 never gets a distinguishable UI");
  });

  it("falls back to Research observation only when the goal is null", () => {
    const shadow = renderState(detailFixture({ mission: mission({ goal: null, mode: "shadow" }) }));
    assert.match(shadow, />Research observation</);
    assert.match(shadow, />Shadow</);
    const explicit = renderState(detailFixture());
    assert.match(explicit, /Summarise the synthetic release notes/);
    assert.doesNotMatch(explicit, /Research observation/);
  });

  it("omits the result summary when it is null and renders it when present", () => {
    const absent = renderState(detailFixture({
      mission: mission({ status: "succeeded", finished_at: at(9) }),
      result_summary: null,
    }));
    assert.doesNotMatch(absent, /Result summary|class="mission-result"/);
    assert.doesNotMatch(absent, /%/);

    const present = renderState(detailFixture({
      mission: mission({ status: "succeeded", finished_at: at(9) }),
      result_summary: "Synthetic result summary",
    }));
    assert.match(present, /Result summary/);
    assert.match(present, /Synthetic result summary/);
    assert.doesNotMatch(present, /%/);
  });

  it("renders assignments in server order with every field and exact budget values", () => {
    const fixture = detailFixture({
      assignments: [
        assignment(ASSIGN_B, "worker", {
          capability: "fetch.read", objective: "Second in fixture", required: false,
          status: "running", ready_at: at(2), updated_at: at(3), finished_at: null,
        }),
        assignment(ASSIGN_A, "scout", {
          capability: "search.read", objective: "First in fixture", required: true,
          status: "succeeded", ready_at: at(1), updated_at: at(4), finished_at: at(5),
        }),
      ],
      dependencies: [],
      trace_id: null,
    });
    const markup = renderBody(fixture);
    assert.ok(markup.indexOf(`data-assignment-id="${ASSIGN_B}"`) < markup.indexOf(`data-assignment-id="${ASSIGN_A}"`),
      "server order is preserved");
    assert.match(markup, new RegExp(escape(ASSIGN_A)));
    assert.match(markup, /Scout|Scout aaaaaaaa/);
    assert.match(markup, /Worker/);
    assert.match(markup, /search\.read/);
    assert.match(markup, /First in fixture/);
    assert.match(markup, /<dt>Required<\/dt><dd>Yes<\/dd>/);
    assert.match(markup, /<dt>Required<\/dt><dd>No<\/dd>/);
    assert.match(markup, />Succeeded</);
    assert.match(markup, />Running</);
    assert.match(markup, new RegExp(escape(format.date.format(new Date(at(1))))));
    assert.match(markup, /<dt>Finished<\/dt><dd>—<\/dd>/);
    assert.match(markup, /Spent <strong>3<\/strong> of <strong>12<\/strong>/);
    assert.match(markup, /Reserved <strong>1<\/strong>/);
    assert.match(markup, /Spent <strong>2<\/strong> of <strong>8<\/strong>/);
    assert.match(markup, /Spent <strong>512<\/strong> of <strong>4096<\/strong>/);
    assert.match(markup, /Reserved <strong>128<\/strong>/);
    assert.match(markup, /Created/);
    assert.match(markup, /Updated/);
    assert.match(markup, /Deadline/);
    assert.doesNotMatch(markup, /%/);

    const unknownBudget = renderBody(detailFixture({ budget: budget({ spent_model_calls: Number.NaN }) }));
    assert.match(unknownBudget, /Spent <strong>Unknown<\/strong> of <strong>12<\/strong>/);
    assert.doesNotMatch(unknownBudget, /NaN/);
  });

  it("renders findings with mapped source attribution and no URLs or raw provider data", () => {
    const fixture = detailFixture({
      findings: [
        {
          id: "find-1",
          assignment_id: ASSIGN_A,
          summary: "Synthetic search finding",
          source: "public_search",
          created_at: at(3),
          reference: "https://provider.invalid/secret-reference",
          raw: { provider: "synthetic-provider" },
        },
        {
          id: "find-2",
          assignment_id: ASSIGN_B,
          summary: "Synthetic fetch finding",
          source: "public_fetch",
          created_at: at(4),
          source_url: "https://provider.invalid/fetch",
        },
      ],
      trace_id: null,
    });
    const markup = renderBody(fixture);
    assert.match(markup, /Synthetic search finding/);
    assert.match(markup, /Synthetic fetch finding/);
    assert.match(markup, /Source: Public search/);
    assert.match(markup, /Source: Public fetch/);
    assert.match(markup, /Scout aaaaaaaa/);
    assert.match(markup, /Worker bbbbbbbb/);
    assert.doesNotMatch(markup, /public_search|public_fetch/);
    assert.doesNotMatch(markup, /<a\b|href=|https?:\/\//);
    assert.doesNotMatch(markup, /provider\.invalid|synthetic-provider|secret-reference|source_url/);
  });

  it("renders proposals as status-only rows and ignores unexpected fields", () => {
    const fixture = detailFixture({
      proposals: [
        {
          id: "proposal-1",
          assignment_id: ASSIGN_B,
          status: "awaiting_approval",
          arguments: ["SYNTHETIC_ARGUMENT"],
          targets: ["synthetic.target"],
          ledger_ref: "ledger-secret-9",
        },
        { id: "proposal-2", assignment_id: ASSIGN_A, status: "denied" },
      ],
      trace_id: null,
    });
    const markup = renderBody(fixture);
    assert.match(markup, /Worker bbbbbbbb/);
    assert.match(markup, />Awaiting approval</);
    assert.match(markup, />Denied</);
    assert.equal((markup.match(/class="mission-proposal"/g) ?? []).length, 2);
    assert.doesNotMatch(markup, /SYNTHETIC_ARGUMENT|synthetic\.target|ledger-secret-9/);
    assert.doesNotMatch(markup, /arguments|targets|ledger/i);
    assert.doesNotMatch(markup, /proposal-1|proposal-2/);
  });
});

describe("trace fetching", () => {
  function recorder(handler) {
    const calls = [];
    const request = (path, body, method, options) => {
      calls.push({ path, body, method, options });
      return handler(path, options, calls.length);
    };
    return { calls, request };
  }

  it("fetches the console trace route and publishes the parsed trace", async () => {
    const traces = [];
    const errors = [];
    const fixture = traceFixture();
    const { calls, request } = recorder(() => Promise.resolve(fixture));
    const loader = detail.startMissionTraceLoader({
      request,
      missionId: MISSION_ID,
      onTrace: value => traces.push(value),
      onError: error => errors.push(error),
    });
    loader.load();
    await tick();
    assert.equal(calls.length, 1);
    assert.equal(calls[0].path, `/colony/missions/${MISSION_ID}/trace`);
    assert.ok(calls[0].options.signal instanceof AbortSignal);
    assert.deepEqual(traces, [fixture]);
    assert.deepEqual(errors, []);
    loader.dispose();
  });

  it("clears the trace and stops on 404 or 401 without reporting an error", async () => {
    for (const status of [404, 401]) {
      const traces = [];
      const errors = [];
      let stops = 0;
      let calls = 0;
      const request = path => {
        calls += 1;
        assert.ok(path.endsWith("/trace"));
        return calls === 1
          ? Promise.resolve(traceFixture())
          : Promise.reject(new api.APIError(status, "Colony resource not found"));
      };
      const loader = detail.startMissionTraceLoader({
        request,
        missionId: MISSION_ID,
        onTrace: value => traces.push(value),
        onError: error => errors.push(error),
        onStop: () => { stops += 1; },
      });
      loader.load();
      await tick();
      loader.load();
      await tick();
      assert.equal(traces.length, 2, `${status} clears the previous trace`);
      assert.equal(traces[0].mission_id, MISSION_ID);
      assert.equal(traces[1], null);
      assert.deepEqual(errors, [], `${status} is an empty state, not an error`);
      assert.equal(stops, 1);
      loader.load();
      await tick();
      assert.equal(calls, 2, `${status} stops later loads`);
      loader.dispose();
    }
  });

  it("reports a non-fatal trace error once and keeps the last trace for the next load", async () => {
    const traces = [];
    const errors = [];
    let calls = 0;
    const first = traceFixture();
    const second = traceFixture([rootSpan({ status: "succeeded", finished_at: at(9), duration_ms: 5000 })]);
    const request = () => {
      calls += 1;
      if (calls === 1) return Promise.resolve(first);
      if (calls === 2) return Promise.reject(new api.APIError(503, "Synthetic unavailable"));
      return Promise.resolve(second);
    };
    const loader = detail.startMissionTraceLoader({
      request,
      missionId: MISSION_ID,
      onTrace: value => traces.push(value),
      onError: error => errors.push(error),
    });
    loader.load();
    await tick();
    loader.load();
    await tick();
    assert.equal(errors.length, 1);
    assert.equal(errors[0].status, 503);
    assert.deepEqual(traces, [first], "the last good trace stays while a refresh fails");
    loader.load();
    await tick();
    assert.deepEqual(traces, [first, second]);
    loader.dispose();
  });

  it("recovers from a temporary failure on a terminal mission and stops after the next success", async () => {
    const traces = [];
    const errors = [];
    let stops = 0;
    let calls = 0;
    const fixture = traceFixture([
      rootSpan({ status: "succeeded", finished_at: at(9), duration_ms: 5000 }),
    ]);
    const request = () => {
      calls += 1;
      if (calls === 1) return Promise.reject(new api.APIError(503, "Synthetic unavailable"));
      return Promise.resolve(fixture);
    };
    const loader = detail.startMissionTraceLoader({
      request,
      missionId: MISSION_ID,
      onTrace: value => traces.push(value),
      onError: error => errors.push(error),
      onStop: () => { stops += 1; },
    });
    loader.load({ terminal: true });
    await tick();
    assert.equal(calls, 1);
    assert.equal(errors.length, 1);
    assert.equal(errors[0].status, 503);
    assert.equal(stops, 0, "a temporary failure does not stop the terminal loader");
    assert.deepEqual(traces, [], "no trace is published before a successful load");
    loader.load({ terminal: true });
    await tick();
    assert.equal(calls, 2);
    assert.deepEqual(traces, [fixture], "the next load recovers the trace");
    assert.equal(stops, 1, "terminal success stops future fetches");
    loader.load();
    await tick();
    assert.equal(calls, 2, "a load after terminal success is ignored");
    assert.deepEqual(traces, [fixture]);
    assert.equal(errors.length, 1);
    loader.dispose();
  });

  it("aborts superseded requests and ignores stale results", async () => {
    const traces = [];
    const errors = [];
    const pending = [];
    const signals = [];
    const request = (path, body, method, options) => {
      signals.push(options.signal);
      return new Promise((resolve, reject) => pending.push({ resolve, reject }));
    };
    const loader = detail.startMissionTraceLoader({
      request,
      missionId: MISSION_ID,
      onTrace: value => traces.push(value),
      onError: error => errors.push(error),
    });
    loader.load();
    loader.load();
    assert.equal(pending.length, 2);
    assert.equal(signals[0].aborted, true, "the superseded request is aborted");
    assert.equal(signals[1].aborted, false);
    const stale = traceFixture([rootSpan({ status: "failed" })]);
    const fresh = traceFixture([rootSpan({ status: "succeeded" })]);
    pending[1].resolve(fresh);
    await tick();
    pending[0].resolve(stale);
    await tick();
    assert.deepEqual(traces, [fresh], "a late stale result never overwrites the newer one");
    assert.deepEqual(errors, []);
    loader.dispose();
  });

  it("stops after a terminal load and aborts everything on dispose", async () => {
    const traces = [];
    let stops = 0;
    let calls = 0;
    const request = () => {
      calls += 1;
      return Promise.resolve(traceFixture());
    };
    const loader = detail.startMissionTraceLoader({
      request,
      missionId: MISSION_ID,
      onTrace: value => traces.push(value),
      onStop: () => { stops += 1; },
    });
    loader.load({ terminal: true });
    await tick();
    assert.equal(traces.length, 1);
    assert.equal(stops, 1);
    loader.load();
    await tick();
    assert.equal(calls, 1, "a terminal mission never fetches the trace again");

    let signal;
    const deferred = [];
    const pendingLoader = detail.startMissionTraceLoader({
      request: (path, body, method, options) => {
        signal = options.signal;
        return new Promise((resolve, reject) => deferred.push({ resolve, reject }));
      },
      missionId: MISSION_ID,
      onTrace: value => traces.push(value),
    });
    pendingLoader.load();
    pendingLoader.dispose();
    assert.equal(signal.aborted, true);
    deferred[0].resolve(traceFixture([rootSpan({ status: "failed" })]));
    await tick();
    assert.equal(traces.length, 1, "a disposed loader ignores a late result");
  });
});

describe("trace view and controls integration", () => {
  it("renders trace success with the authorized numeric turn link only", () => {
    const traced = renderBody(detailFixture({ trace_id: 42 }), { trace: traceFixture() });
    assert.match(traced, /class="mission-trace/);
    assert.match(traced, /data-span="mission:/);
    assert.equal((traced.match(/<a\b/g) ?? []).length, 1);
    assert.match(traced, /href="#\/monitor\/turns\/42"/);

    for (const unauthorized of [null, 0, -1, 1.5, Number.NaN, "42"]) {
      const hidden = renderBody(detailFixture({ trace_id: unauthorized }), { trace: traceFixture() });
      assert.doesNotMatch(hidden, /<a\b|monitor\/turns/, `${String(unauthorized)} must not render a turn link`);
    }
    const unlinked = renderBody(detailFixture({ trace_id: null }), {
      trace: traceFixture([rootSpan({ status: "running" })], { origin: { turn_id: TURN, trace_id: 7 } }),
    });
    assert.doesNotMatch(unlinked, /<a\b|monitor\/turns/);
    assert.doesNotMatch(unlinked, new RegExp(TURN));
  });

  it("shows a missing trace as an empty state, not an error or alert", () => {
    const empty = renderBody(detailFixture({ trace_id: null }), { trace: null });
    assert.match(empty, /No trace yet/);
    assert.match(empty, /class="mission-trace/);
    assert.doesNotMatch(empty, /role="alert"/);
    const emptySpans = renderBody(detailFixture({ trace_id: null }), { trace: traceFixture([]) });
    assert.match(emptySpans, /No trace yet/);
  });

  it("announces mission status in its own polite region without duplicating the trace", () => {
    const view = renderView(read({
      data: detailFixture({ trace_id: 42 }),
      collectedAt: at(10),
      receivedAt: Date.parse(at(10)),
    }), { trace: traceFixture(), now: Date.parse(at(10)) + 1000 });
    assert.equal((view.match(/aria-live=/g) ?? []).length, 2);
    assert.match(view, /class="colony-freshness" role="status" aria-live="polite" aria-atomic="true"/);
    assert.match(view, /<p class="visually-hidden colony-status-note" role="status" aria-live="polite" aria-atomic="true">Mission Running\. Assignments: 1 Running, 1 Succeeded\.<\/p>/);
    assert.doesNotMatch(view, /mission-trace-live|role="alert"|aria-live="assertive"/);
    for (const heading of ["Mission detail", "Summarise the synthetic release notes", "Budget", "Assignments",
      "Dependencies", "Findings", "Proposals", "Trace"]) {
      assert.match(view, new RegExp(escape(heading)));
    }
  });

  it("mounts an empty status note before the first detail arrives", () => {
    const loading = renderView(read({ loading: true }));
    assert.match(loading, /<p class="visually-hidden colony-status-note" role="status" aria-live="polite" aria-atomic="true"><\/p>/);
    assert.match(loading, /class="colony-freshness" role="status" aria-live="polite" aria-atomic="true"/);
    assert.doesNotMatch(loading, /Mission Running\.|Assignments:/);
  });

  it("passes detail and refresh to renderControls in the page header area", () => {
    const fixture = detailFixture();
    const refresh = () => {};
    let received = null;
    const markup = renderView(read({
      data: fixture,
      collectedAt: fixture.collected_at,
      receivedAt: Date.parse(fixture.collected_at),
    }), {
      refresh,
      renderControls: (value, reload) => {
        received = { value, reload };
        return createElement("button", { type: "button", className: "probe-control" }, "Probe control");
      },
    });
    assert.equal(received.value, fixture);
    assert.equal(received.reload, refresh);
    assert.match(markup, /class="probe-control"/);
    const header = markup.slice(markup.indexOf('<header class="page-title">'), markup.indexOf("</header>"));
    assert.match(header, /class="probe-control"/, "controls live in the page header");
  });

  it("never invents cancel or retry controls when renderControls is omitted", () => {
    let called = 0;
    const loading = renderView(read({ loading: true }), {
      renderControls: () => { called += 1; return createElement("span", null, "probe"); },
    });
    assert.equal(called, 0, "controls are not called before a detail exists");
    assert.doesNotMatch(loading, /probe/);

    for (const state of [
      read({ error: new api.APIError(404, "Colony resource not found"), stopped: true }),
      read({ loading: true }),
    ]) {
      const markup = renderView(state, { renderControls: () => createElement("span", null, "probe") });
      assert.equal(called, 0, "no detail, no controls");
      assert.doesNotMatch(markup, /probe/);
    }

    const fixture = detailFixture({ can_cancel: true, can_retry: true });
    const markup = renderView(read({
      data: fixture,
      collectedAt: fixture.collected_at,
      receivedAt: Date.parse(fixture.collected_at),
    }));
    assert.doesNotMatch(markup, /<button|<input|<select|<textarea/i);
    assert.doesNotMatch(markup, />\s*(Cancel|Retry)\b|Cancel mission|Retry mission/i);
    assert.doesNotMatch(markup, /class="page-actions"/);
  });

  it("renders no foreign links or raw payloads", () => {
    const fixture = detailFixture({
      trace_id: null,
      findings: [{
        id: "find-1", assignment_id: ASSIGN_A, summary: "Plain finding", source: "public_search", created_at: at(3),
      }],
      proposals: [{ id: "proposal-1", assignment_id: ASSIGN_B, status: "proposed" }],
    });
    const markup = renderState(fixture);
    assert.doesNotMatch(markup, /<a\b|href=|https?:\/\//);
    assert.doesNotMatch(markup, /agent\/api|admin\/api|colony\/missions/);
    assert.doesNotMatch(markup, /<pre\b|<code\b/);
    assert.doesNotMatch(markup, /proposal-1/);

    const source = readFileSync(new URL("../src/pages/missions/detail.tsx", import.meta.url), "utf8");
    assert.match(source, /useColonyPoll\(\{ kind: "mission", id \}, \{ request, onError: errors \}\)/);
    assert.match(source, /getMissionTrace\(request, missionId, active\.signal\)/);
    assert.match(source, /key=\{assignment\.id\}/);
    assert.match(source, /key=\{finding\.id\}/);
    assert.match(source, /key=\{proposal\.id\}/);
    assert.match(source, /key=\{edge\.key\}/);
    assert.doesNotMatch(source, /autoFocus|\.focus\(/);
  });

  it("renders the exported page in its loading state without issuing requests on SSR", () => {
    const calls = [];
    const markup = renderToStaticMarkup(createElement(detail.MissionDetailPage, {
      request: path => { calls.push(path); return Promise.resolve({}); },
      errors: () => {},
      id: MISSION_ID,
    }));
    assert.match(markup, /Loading colony data/);
    assert.doesNotMatch(markup, /<button|<a /);
    assert.deepEqual(calls, []);
  });
});
