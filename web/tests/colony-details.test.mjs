import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { after, before, beforeEach, describe, it } from "node:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { createServer } from "vite";

const root = fileURLToPath(new URL("..", import.meta.url));

let server;
let api;
let details;
let poll;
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
  api = await server.ssrLoadModule("/src/lib/api.ts");
  details = await server.ssrLoadModule("/src/pages/colony/details.tsx");
  poll = await server.ssrLoadModule("/src/lib/use-colony-poll.ts");
  format = await server.ssrLoadModule("/src/lib/format.ts");
});

after(async () => {
  await server.close();
});

beforeEach(() => {
  poll.resetColonyAccess();
});

const MISSION = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa";
const OTHER_MISSION = "abababab-abab-4bab-8bab-abababababab";
const ASSIGNMENT = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb";
const SIBLING = "cccccccc-cccc-4ccc-8ccc-cccccccccccc";
const OTHER_ASSIGNMENT = "cdcdcdcd-cdcd-4dcd-8dcd-cdcdcdcdcdcd";
const POOL = "pool-synthetic-secret";

const assignment = (overrides = {}) => ({
  id: ASSIGNMENT,
  role: "worker",
  capability: "web.read",
  objective: "Inspect the synthetic fixture",
  required: true,
  status: "succeeded",
  ready_at: "2026-01-02T03:01:00Z",
  updated_at: "2026-01-02T03:02:00Z",
  finished_at: "2026-01-02T03:03:00Z",
  ...overrides,
});

const mission = (overrides = {}) => ({
  id: MISSION,
  mode: "read_only",
  status: "running",
  goal: "Compare the synthetic sources",
  persona_id: "dddddddd-dddd-4ddd-8ddd-dddddddddddd",
  origin_channel: "web",
  created_at: "2026-01-02T03:00:00Z",
  updated_at: "2026-01-02T03:03:00Z",
  deadline_at: "2026-01-02T04:00:00Z",
  finished_at: null,
  ...overrides,
});

const detail = (overrides = {}) => ({
  collected_at: "2026-01-02T03:04:00Z",
  mission: mission(),
  result_summary: null,
  budget: {
    max_model_calls: 10, max_tool_calls: 10, max_output_tokens: 1000,
    spent_model_calls: 1, spent_tool_calls: 1, spent_output_tokens: 100,
    reserved_model_calls: 0, reserved_tool_calls: 0, reserved_output_tokens: 0,
  },
  assignments: [
    assignment({
      id: SIBLING, role: "verifier", capability: "sibling.capability",
      objective: "Sibling objective must not appear", required: false, status: "queued",
    }),
    assignment(),
  ],
  dependencies: [],
  findings: [],
  proposals: [],
  can_cancel: true,
  can_retry: false,
  trace_id: null,
  ...overrides,
});

const slot = (overrides = {}) => ({
  mission_id: MISSION,
  assignment_id: ASSIGNMENT,
  role: "worker",
  capability: "web.read",
  started_at: "2026-01-02T03:02:00Z",
  pool: POOL,
  trace_id: null,
  ...overrides,
});

const state = (overrides = {}) => ({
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

const renderBody = (detailValue, slotValue = slot()) =>
  renderToStaticMarkup(createElement(details.SlotDetailsBody, { slot: slotValue, detail: detailValue }));

const renderView = ({ stateValue = state(), slotValue = slot(), onClose = () => {} } = {}) =>
  renderToStaticMarkup(createElement(details.SlotDetailsView, {
    slot: slotValue, state: stateValue, onClose,
  }));

const escape = text => text.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
const timestamp = value => format.date.format(new Date(value));
const calls = [];

const request = (path, body, method, options) => {
  calls.push({ path, body, method, options });
  return Promise.resolve({});
};

describe("pure helpers", () => {
  it("accepts only positive integer trace ids and never coerces strings", () => {
    for (const value of [1, 42, 999]) assert.equal(details.traceIdValue(value), value);
    for (const value of [null, undefined, 0, -1, 1.5, Number.NaN, Infinity, -Infinity, "42", true, {}, []]) {
      assert.equal(details.traceIdValue(value), null, `${String(value)} is not a trace id`);
    }
  });

  it("uses the slot trace id first and falls back to the detail only when valid", () => {
    assert.equal(details.slotTraceId({ trace_id: 42 }, { trace_id: 7 }), 42);
    assert.equal(details.slotTraceId({ trace_id: null }, { trace_id: 7 }), 7);
    assert.equal(details.slotTraceId({ trace_id: 0 }, { trace_id: 7 }), 7);
    assert.equal(details.slotTraceId({ trace_id: 5 }, { trace_id: 0 }), 5);
    assert.equal(details.slotTraceId({ trace_id: null }, { trace_id: null }), null);
    assert.equal(details.slotTraceId({ trace_id: 1.5 }, { trace_id: "9" }), null);
  });

  it("renders a null goal as Research observation and otherwise keeps the goal", () => {
    assert.equal(details.missionGoalText(null), "Research observation");
    assert.equal(details.missionGoalText("Compare the synthetic sources"), "Compare the synthetic sources");
  });

  it("matches the assignment id exactly and never a sibling", () => {
    const snapshot = detail();
    assert.equal(details.findSlotAssignment(snapshot, ASSIGNMENT).id, ASSIGNMENT);
    assert.equal(details.findSlotAssignment(snapshot, SIBLING).id, SIBLING);
    assert.equal(details.findSlotAssignment(snapshot, OTHER_ASSIGNMENT), null);
    assert.equal(details.findSlotAssignment(null, ASSIGNMENT), null);
  });

  it("summarises slot detail status without timestamps so a quiet poll does not repeat", () => {
    assert.equal(details.slotDetailsSummary(null, slot()), "");
    assert.equal(details.slotDetailsSummary(detail({ assignments: [assignment({ id: SIBLING })] }), slot()),
      "Assignment unavailable");
    const base = details.slotDetailsSummary(detail(), slot());
    assert.equal(base, "Mission Running. Assignment Succeeded.");
    const later = detail({
      collected_at: "2026-01-02T03:05:00Z",
      mission: mission({ updated_at: "2026-01-02T03:04:00Z" }),
      assignments: [
        assignment({ updated_at: "2026-01-02T03:04:00Z" }),
        assignment({ id: SIBLING, role: "verifier", capability: "sibling.capability",
          objective: "Sibling objective must not appear", required: false, status: "queued" }),
      ],
    });
    assert.equal(details.slotDetailsSummary(later, slot()), base);
    assert.equal(details.slotDetailsSummary(detail({
      mission: mission({ status: "failed" }),
      assignments: [assignment({ status: "failed" })],
    }), slot()), "Mission Failed. Assignment Failed.");
  });

  it("maps missing, foreign and forbidden alike and keeps 401 distinct", () => {
    const { APIError } = api;
    assert.equal(details.detailFailure(new APIError(404, "Colony resource not found")), "missing");
    assert.equal(details.detailFailure(new APIError(403, "Forbidden")), "missing");
    assert.equal(details.detailFailure(new APIError(401, "Not signed in")), "unauthorized");
    assert.equal(details.detailFailure(new APIError(503, "Unavailable")), "error");
    assert.equal(details.detailFailure(new Error("network")), "error");
    assert.equal(details.detailFailure(null), null);
  });
});

describe("assignment and mission detail", () => {
  it("shows every assignment field from the assignment matched by assignment_id", () => {
    const markup = renderBody(detail());
    assert.match(markup, /<dt>Role<\/dt><dd>Worker<\/dd>/);
    assert.match(markup, /<dt>Capability<\/dt><dd>web\.read<\/dd>/);
    assert.match(markup, /<dt>Objective<\/dt><dd>Inspect the synthetic fixture<\/dd>/);
    assert.match(markup, /<dt>Required<\/dt><dd>Yes<\/dd>/);
    assert.match(markup, /<dt>Status<\/dt><dd>Succeeded<\/dd>/);
    for (const [label, value] of [
      ["Ready at", "2026-01-02T03:01:00Z"],
      ["Updated at", "2026-01-02T03:02:00Z"],
      ["Finished at", "2026-01-02T03:03:00Z"],
    ]) {
      assert.match(markup, new RegExp(`<dt>${label}<\\/dt><dd><time dateTime="${value}">${escape(timestamp(value))}<\\/time><\\/dd>`));
    }
    assert.match(markup, /Compare the synthetic sources/);
    assert.match(markup, /<dt>Mission status<\/dt><dd>Running<\/dd>/);
  });

  it("does not show a sibling assignment's fields", () => {
    const markup = renderBody(detail());
    assert.doesNotMatch(markup, /Sibling objective must not appear/);
    assert.doesNotMatch(markup, /sibling\.capability/);
    assert.doesNotMatch(markup, />Verifier</);
    assert.doesNotMatch(markup, />Queued</);
  });

  it("shows Required No and a null goal as Research observation", () => {
    const snapshot = detail({
      mission: mission({ goal: null, status: "awaiting_approval" }),
      assignments: [assignment({ required: false, ready_at: null, finished_at: null })],
    });
    const markup = renderBody(snapshot);
    assert.match(markup, /<dt>Required<\/dt><dd>No<\/dd>/);
    assert.match(markup, /Research observation/);
    assert.match(markup, /<dt>Mission status<\/dt><dd>Awaiting approval<\/dd>/);
    assert.match(markup, /<dt>Ready at<\/dt><dd>—<\/dd>/);
    assert.match(markup, /<dt>Finished at<\/dt><dd>—<\/dd>/);
  });

  it("never prints the slot's pool label or turns a pool into a link", () => {
    const markup = renderBody(detail());
    assert.doesNotMatch(markup, new RegExp(POOL));
    assert.doesNotMatch(markup, /<a\b/);
    assert.doesNotMatch(markup, /href=/);
    assert.doesNotMatch(markup, new RegExp(MISSION));
    assert.doesNotMatch(markup, new RegExp(ASSIGNMENT));
  });
});

describe("missing and unauthorized states", () => {
  it("treats a missing assignment and a missing detail as the same empty state", () => {
    const noAssignment = renderBody(detail({ assignments: [assignment({ id: SIBLING })] }));
    const noAssignments = renderBody(detail({ assignments: [] }));
    const noDetail = renderBody(null);
    assert.match(noAssignment, /class="empty-state"/);
    assert.match(noAssignment, /Assignment unavailable/);
    assert.equal(noAssignment, noAssignments);
    assert.equal(noAssignment, noDetail);
    assert.doesNotMatch(noAssignment, /<dl\b|<a\b|Objective|Capability|Role|Mission status|role="alert"/);
    assert.doesNotMatch(noAssignment, /Sibling objective|web\.read|Compared|\d/);
  });

  it("renders a 404, a foreign 404, a 403 and a denied scope identically to a nonexistent one", () => {
    const { APIError } = api;
    const gone = renderView({ stateValue: state({
      error: new APIError(404, "Colony resource not found"), stopped: true,
    }) });
    const foreign = renderView({
      slotValue: slot({ mission_id: OTHER_MISSION, assignment_id: OTHER_ASSIGNMENT }),
      stateValue: state({ error: new APIError(404, "Colony resource not found"), stopped: true }),
    });
    const forbidden = renderView({ stateValue: state({
      error: new APIError(403, "Forbidden"), stopped: true,
    }) });
    const denied = renderView({ stateValue: state({ stopped: true }) });
    const missingAssignment = renderView({ stateValue: state({
      data: detail({ assignments: [assignment({ id: SIBLING })] }),
      collectedAt: "2026-01-02T03:04:00Z",
      receivedAt: Date.now(),
    }) });
    assert.equal(gone, missingAssignment);
    assert.equal(foreign, gone);
    assert.equal(forbidden, gone);
    assert.equal(denied, gone);
    assert.match(gone, /Assignment unavailable/);
    assert.doesNotMatch(gone, /403|Forbidden|foreign|Colony resource not found/);
  });

  it("treats a 401 and a withdrawn mission grant as the same unavailable empty state", () => {
    const { APIError } = api;
    const signedOut = renderView({ stateValue: state({
      error: new APIError(401, "Not signed in"), stopped: true,
    }) });
    assert.match(signedOut, /Assignment unavailable/);
    assert.doesNotMatch(signedOut, /Not signed in|401|Compare the synthetic|web\.read|<a\b/);
  });

  it("does not request the mission when the shared missions grant is false", async () => {
    calls.length = 0;
    await poll.loadColonyAccess(async path => {
      assert.equal(path, "/colony/access");
      return { colony: true, missions: false, capacity: false };
    });
    const markup = renderToStaticMarkup(createElement(details.SlotDetails, {
      request, errors: () => {}, slot: slot(), onClose: () => {},
    }));
    assert.match(markup, /Assignment unavailable/);
    assert.deepEqual(calls, []);
    assert.equal(poll.colonyCapability({ kind: "mission", id: MISSION }), "missions");
  });

  it("renders the shared loading state while the shared access check has not settled", () => {
    const markup = renderToStaticMarkup(createElement(details.SlotDetails, {
      request, errors: () => {}, slot: slot(), onClose: () => {},
    }));
    assert.match(markup, /Loading colony data/);
    assert.match(markup, /aria-busy="true"/);
    assert.match(markup, /Close assignment details/);
    assert.doesNotMatch(markup, /<a\b|Objective|Capability|Role/);
  });

  it("renders the shared unauthorized error state through the shared access gate", async () => {
    const { APIError } = api;
    await poll.loadColonyAccess(async () => { throw new APIError(401, "Not signed in"); });
    const markup = renderToStaticMarkup(createElement(details.SlotDetails, {
      request, errors: () => {}, slot: slot(), onClose: () => {},
    }));
    assert.match(markup, /Assignment unavailable/);
    assert.doesNotMatch(markup, /Compare the synthetic|web\.read|<a\b|<dl\b/);
  });
});

describe("loading, offline, stale and error presentation", () => {
  it("delegates loading to DataState while keeping the drawer controls", () => {
    const markup = renderView({ stateValue: state({ loading: true }) });
    assert.match(markup, /aria-busy="true"/);
    assert.match(markup, /<strong>Loading colony data<\/strong>/);
    assert.match(markup, /role="dialog"/);
    assert.match(markup, /Close assignment details/);
  });

  it("delegates offline and error with no snapshot to DataState", () => {
    const offline = renderView({ stateValue: state({ offline: true, error: new Error("Failed to fetch") }) });
    assert.match(offline, /<strong>Offline<\/strong>/);
    assert.match(offline, /could not be reached and no snapshot is stored/);
    assert.doesNotMatch(offline, /<a\b|Objective|Compare the synthetic/);
    const failed = renderView({ stateValue: state({ error: new api.APIError(503, "Unavailable") }) });
    assert.match(failed, /Could not load colony data/);
    assert.doesNotMatch(failed, /<a\b|Objective|Compare the synthetic/);
  });

  it("keeps the last snapshot under the shared stale label after a failed refresh", () => {
    const now = Date.now();
    const markup = renderView({ stateValue: state({
      data: detail(),
      collectedAt: new Date(now - 1000).toISOString(),
      receivedAt: now - 1000,
      stale: true,
      error: new api.APIError(503, "Unavailable"),
    }) });
    assert.match(markup, /Could not refresh\./);
    assert.match(markup, /Inspect the synthetic fixture/);
    assert.match(markup, /<dt>Role<\/dt><dd>Worker<\/dd>/);
    assert.doesNotMatch(markup, /503|Unavailable/);
  });
});

describe("trace link", () => {
  it("shows the existing TurnLink for a positive integer slot trace id", () => {
    const markup = renderBody(detail(), slot({ trace_id: 42 }));
    assert.match(markup, /<a[^>]*href="#\/monitor\/turns\/42"[^>]*>From turn #42<\/a>/);
    assert.equal((markup.match(/<a\b/g) ?? []).length, 1);
  });

  it("uses the detail trace id when the slot has none", () => {
    const markup = renderBody(detail({ trace_id: 77 }), slot({ trace_id: null }));
    assert.match(markup, /<a[^>]*href="#\/monitor\/turns\/77"[^>]*>From turn #77<\/a>/);
    assert.equal((markup.match(/<a\b/g) ?? []).length, 1);
  });

  it("hides the link for null, zero, negative, fractional, non-finite and string trace ids", () => {
    const invalid = [null, 0, -1, 1.5, Number.NaN, Infinity, "12", undefined];
    for (const value of invalid) {
      const slotOnly = renderBody(detail(), slot({ trace_id: value }));
      assert.doesNotMatch(slotOnly, /<a\b|From turn|monitor\/turns/, `slot trace ${String(value)}`);
      const detailOnly = renderBody(detail({ trace_id: value }), slot({ trace_id: null }));
      assert.doesNotMatch(detailOnly, /<a\b|From turn|monitor\/turns/, `detail trace ${String(value)}`);
      const both = renderBody(detail({ trace_id: value }), slot({ trace_id: value }));
      assert.doesNotMatch(both, /<a\b|From turn|monitor\/turns/, `both trace ${String(value)}`);
    }
  });

  it("never builds a turn or trace URL from mission or assignment identifiers", () => {
    const markup = renderBody(detail({ trace_id: 9 }), slot({ trace_id: 42 }));
    const hrefs = [...markup.matchAll(/href="([^"]*)"/g)].map(([, href]) => href);
    assert.deepEqual(hrefs, ["#/monitor/turns/42"]);
    assert.doesNotMatch(markup, new RegExp(MISSION));
    assert.doesNotMatch(markup, new RegExp(ASSIGNMENT));
    assert.doesNotMatch(markup, /\/trace\b|getMissionTrace/);
  });
});

describe("drawer status announcements", () => {
  it("mounts an empty polite region before detail and announces loaded and unavailable states once", () => {
    const loading = renderView({ stateValue: state({ loading: true }) });
    assert.match(loading, /<p class="visually-hidden colony-status-note" role="status" aria-live="polite" aria-atomic="true"><\/p>/);
    assert.match(loading, /class="colony-freshness" role="status" aria-live="polite" aria-atomic="true"/);

    const now = Date.now();
    const loaded = renderView({ stateValue: state({
      data: detail(),
      collectedAt: new Date(now).toISOString(),
      receivedAt: now,
    }) });
    assert.match(loaded, /<p class="visually-hidden colony-status-note" role="status" aria-live="polite" aria-atomic="true">Mission Running\. Assignment Succeeded\.<\/p>/);
    assert.equal(loaded.match(/aria-live=/g)?.length ?? 0, 2);
    assert.doesNotMatch(loaded, /role="alert"|aria-live="assertive"/);

    const gone = renderView({ stateValue: state({
      error: new api.APIError(404, "Colony resource not found"), stopped: true,
    }) });
    assert.match(gone, /<p class="visually-hidden colony-status-note" role="status" aria-live="polite" aria-atomic="true">Assignment unavailable<\/p>/);
    assert.equal(gone.match(/aria-live=/g)?.length ?? 0, 1);
    assert.doesNotMatch(gone, /role="alert"|aria-live="assertive"/);
  });
});

describe("drawer accessibility and wiring", () => {
  const source = () => readFileSync(new URL("../src/pages/colony/details.tsx", import.meta.url), "utf8");

  it("is a labelled dialog with a labelled Close button calling onClose", () => {
    const markup = renderView({ stateValue: state({ loading: true }) });
    const labelled = /aria-labelledby="([^"]+)"/.exec(markup);
    assert.ok(labelled, "the dialog is labelled");
    assert.match(markup, /role="dialog"/);
    assert.match(markup, /aria-modal="false"/);
    assert.ok(markup.includes(`<h2 id="${labelled[1]}" class="colony-slot-details-title">Assignment details</h2>`));
    assert.match(markup, /<button type="button" class="secondary colony-slot-details-close"[^>]*aria-label="Close assignment details">Close<\/button>/);
    assert.match(source(), /onClick=\{onClose\}/);
  });

  it("closes on Escape and moves focus once without stealing it on updates", () => {
    const text = source();
    assert.match(text, /addEventListener\("keydown", onKeyDown\)/);
    assert.match(text, /event\.key === "Escape"/);
    assert.match(text, /closeSink\.current\(\)/);
    assert.match(text, /closeRef\.current\?\.focus\(\)/);
    assert.match(text, /previous\.focus\(\)/);
    assert.match(text, /\}, \[\]\);/);
    assert.doesNotMatch(text, /autoFocus|tabIndex/);
    const markup = renderView();
    assert.doesNotMatch(markup, /autofocus|tabindex/i);
  });

  it("does not navigate or reference unmounted colony or mission route ids", () => {
    const text = source();
    assert.doesNotMatch(text, /\bnavigate\b|\blocation\b|\bhistory\b|pathFor/);
    assert.doesNotMatch(text, /\/colony\/|\/missions\/|"colony"|"missions"/);
    assert.doesNotMatch(text, /getMissionTrace/);
  });

  it("polls the owner-scoped mission detail with abortable shared gating and the errors sink", () => {
    const text = source();
    assert.match(text, /useColonyPoll\(\s*\{\s*kind:\s*"mission",\s*id:\s*slot\.mission_id\s*\}/);
    assert.match(text, /onError:\s*errors/);
    assert.match(text, /request/);
    assert.doesNotMatch(text, /window\.location|history\.|href=/);
  });

  it("does not render a percentage, raw payload or demo number in empty states", () => {
    for (const stateValue of [
      state({ loading: true }),
      state({ offline: true, error: new Error("Failed to fetch") }),
      state({ error: new api.APIError(404, "Colony resource not found"), stopped: true }),
    ]) {
      const markup = renderView({ stateValue });
      assert.doesNotMatch(markup, /%|<pre\b|<code\b|\{\"|\[\{/);
      assert.doesNotMatch(markup, /Sibling objective|web\.read|Inspect the synthetic/);
    }
  });
});
