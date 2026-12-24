// SOL-19 polling contract (SW-D10): the pure rules behind `useColonyPoll`, the shared
// access read, and the colony request helpers. No React rendering, no network.
//
// Run from `web/`: `node --test tests/colony-poll.test.mjs`. The console modules are
// TypeScript, so they load through Vite's SSR loader in middleware mode, the same idiom
// as `console-navigation.test.mjs`. Dependency discovery is skipped because every module
// is imported by path, and the dev server is closed in teardown.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { after, before, beforeEach, describe, it } from "node:test";
import { createServer } from "vite";

const root = fileURLToPath(new URL("..", import.meta.url));

let server;
let api;
let colony;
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
  api = await server.ssrLoadModule("/src/lib/api.ts");
  colony = await server.ssrLoadModule("/src/lib/colony.ts");
  poll = await server.ssrLoadModule("/src/lib/use-colony-poll.ts");
});

after(async () => {
  await server.close();
});

beforeEach(() => {
  poll.resetColonyAccess();
});

/** A request stand-in that records what the helpers sent. */
function recorder() {
  const calls = [];
  const request = (path, body, method) => {
    calls.push({ path, body, method });
    return Promise.resolve({});
  };
  return { calls, request };
}

describe("SOL-19 payload types", () => {
  it("states every payload and field type the spec names", () => {
    const source = readFileSync(new URL("../src/lib/colony.ts", import.meta.url), "utf8");
    for (const [name, fields] of Object.entries({
      Access: ["colony", "missions", "capacity"],
      Overview: ["collected_at", "queued", "active", "recent_missions", "pools"],
      Slots: ["collected_at", "pools", "assignments"],
      MissionsPage: ["collected_at", "items", "next_cursor"],
      MissionDetail: ["collected_at", "mission", "result_summary", "budget", "assignments", "dependencies",
        "findings", "proposals", "can_cancel", "can_retry", "trace_id"],
      MissionSummary: ["id", "mode", "status", "goal", "persona_id", "origin_channel", "created_at",
        "updated_at", "deadline_at", "finished_at"],
      Pool: ["pool", "capacity", "used", "foreground", "background", "queued", "quarantined", "state"],
      Slot: ["mission_id", "assignment_id", "role", "capability", "started_at", "pool", "trace_id"],
      Budget: ["max_model_calls", "max_tool_calls", "max_output_tokens", "spent_model_calls",
        "spent_tool_calls", "spent_output_tokens", "reserved_model_calls", "reserved_tool_calls",
        "reserved_output_tokens"],
      Assignment: ["id", "role", "capability", "objective", "required", "status", "ready_at", "updated_at",
        "finished_at"],
      Dependency: ["assignment_id", "needs_id"],
      Finding: ["id", "assignment_id", "summary", "source", "created_at"],
      Proposal: ["id", "assignment_id", "status"],
    })) {
      const declaration = new RegExp(`export type ${name} = \\{([\\s\\S]*?)\\};`).exec(source);
      assert.ok(declaration, `${name} is an exported object type`);
      for (const field of fields) {
        assert.match(declaration[1], new RegExp(`(^|[\\s{,])${field}\\??:`, "m"), `${name}.${field}`);
      }
    }
    // Nullability the console has to render: a shadow goal, optional timestamps, the reserved trace ID.
    assert.match(source, /goal: string \| null/);
    assert.match(source, /finished_at: string \| null/);
    assert.match(source, /trace_id: number \| null/);
    assert.match(source, /next_cursor: string \| null/);
    assert.match(source, /queued: number \| null/);
    assert.match(source, /pools: Pool\[\] \| null/);
  });

  it("keeps the server's terminal status vocabulary", () => {
    assert.deepEqual([...colony.TERMINAL_MISSION_STATUSES],
      ["succeeded", "partial", "failed", "cancelled", "timed_out"]);
    for (const status of colony.TERMINAL_MISSION_STATUSES) assert.equal(colony.isTerminalMissionStatus(status), true);
    for (const status of ["queued", "running", "awaiting_approval"]) {
      assert.equal(colony.isTerminalMissionStatus(status), false);
    }
    assert.equal(colony.isTerminalAssignmentStatus("blocked"), true);
    assert.equal(colony.isTerminalAssignmentStatus("ready"), false);
  });
});

describe("colony request helpers", () => {
  it("calls the SOL-19 paths through the console request model", async () => {
    const { calls, request } = recorder();
    await colony.getAccess(request);
    await colony.getOverview(request);
    await colony.getSlots(request);
    await colony.getMissions(request);
    await colony.getMissions(request, { status: "failed", q: "  solar  ", limit: 2, cursor: "abc" });
    await colony.getMission(request, "0f0e");
    await colony.cancelMission(request, "0f0e");
    assert.deepEqual(calls, [
      { path: "/colony/access", body: undefined, method: undefined },
      { path: "/colony/overview", body: undefined, method: undefined },
      { path: "/colony/slots", body: undefined, method: undefined },
      { path: "/colony/missions", body: undefined, method: undefined },
      { path: "/colony/missions?status=failed&q=solar&limit=2&cursor=abc", body: undefined, method: undefined },
      { path: "/colony/missions/0f0e", body: undefined, method: undefined },
      { path: "/colony/missions/0f0e/cancel", body: undefined, method: "POST" },
    ]);
  });

  it("encodes a query and drops cleared filters", () => {
    assert.equal(colony.missionsQuery(), "");
    assert.equal(colony.missionsQuery({ status: null, q: "", limit: null, cursor: null }), "");
    assert.equal(colony.missionsQuery({ status: "running" }), "?status=running");
    assert.equal(colony.missionsQuery({ q: "  cat & dog  " }), "?q=cat%20%26%20dog");
    const { calls, request } = recorder();
    colony.getMission(request, "a/b");
    assert.equal(calls[0].path, "/colony/missions/a%2Fb");
  });

  it("classifies each failure the way polling needs it", () => {
    const { APIError } = api;
    assert.equal(colony.describeColonyFailure(new APIError(401, "signed out")), "unauthorized");
    assert.equal(colony.describeColonyFailure(new APIError(404, "Colony resource not found")), "missing");
    assert.equal(colony.describeColonyFailure(new APIError(409, "Mission cannot be cancelled")), "conflict");
    assert.equal(colony.describeColonyFailure(new APIError(422, "Invalid colony cursor")), "invalid");
    assert.equal(colony.describeColonyFailure(new APIError(429, "slow down")), "temporary");
    assert.equal(colony.describeColonyFailure(new APIError(503, "unavailable")), "temporary");
    assert.equal(colony.describeColonyFailure(new APIError(418, "teapot")), "failed");
    assert.equal(colony.describeColonyFailure(new TypeError("fetch failed")), "offline");
    for (const fatal of ["unauthorized", "missing"]) assert.equal(colony.isFatalFailure(fatal), true);
    for (const temporary of ["temporary", "offline"]) assert.equal(colony.isRetryableFailure(temporary), true);
    for (const final of ["conflict", "invalid", "failed"]) {
      assert.equal(colony.isRetryableFailure(final), false);
      assert.equal(colony.isFatalFailure(final), false);
    }
  });
});

describe("SOL-19 polling rules", () => {
  it("polls Overview every 15 s and Colony and a mission detail every 5 s", () => {
    assert.equal(poll.POLL_INTERVAL_MS.overview, 15_000);
    assert.equal(poll.colonyInterval({ kind: "overview" }), 15_000);
    assert.equal(poll.colonyInterval({ kind: "slots" }), 5_000);
    assert.equal(poll.colonyInterval({ kind: "mission", id: "m1" }), 5_000);
    assert.equal(poll.colonyInterval({ kind: "missions", filters: { status: "running" } }), null);
  });

  it("gates each scope on its own capability boolean", () => {
    assert.equal(poll.colonyCapability({ kind: "overview" }), "colony");
    assert.equal(poll.colonyCapability({ kind: "slots" }), "colony");
    assert.equal(poll.colonyCapability({ kind: "missions" }), "missions");
    assert.equal(poll.colonyCapability({ kind: "mission", id: "m1" }), "missions");
  });

  it("changes the scope key with the query, not with object identity", () => {
    const key = poll.colonyScopeKey({ kind: "missions", filters: { status: "failed", q: " solar " } });
    assert.equal(key, poll.colonyScopeKey({ kind: "missions", filters: { q: "solar", status: "failed" } }));
    assert.notEqual(key, poll.colonyScopeKey({ kind: "missions", filters: { status: "failed", q: "wind" } }));
    assert.notEqual(key, poll.colonyScopeKey({ kind: "missions", filters: { status: "failed", q: "solar", limit: 50 } }));
    assert.notEqual(key, poll.colonyScopeKey({ kind: "missions", filters: { status: "failed", q: "solar", cursor: "c2" } }));
    assert.equal(poll.colonyScopeKey({ kind: "mission", id: "m1" }), "mission:m1");
    assert.notEqual(poll.colonyScopeKey({ kind: "mission", id: "m1" }), poll.colonyScopeKey({ kind: "mission", id: "m2" }));
    assert.equal(poll.colonyScopeKey({ kind: "overview" }), "overview");
    assert.equal(poll.colonyScopeKey({ kind: "slots" }), "slots");
  });

  it("doubles the retry delay and caps it at 60 s", () => {
    assert.equal(poll.RETRY_CEILING_MS, 60_000);
    assert.equal(poll.retryDelay(5_000, 1), 10_000);
    assert.equal(poll.retryDelay(5_000, 2), 20_000);
    assert.equal(poll.retryDelay(5_000, 3), 40_000);
    assert.equal(poll.retryDelay(5_000, 4), 60_000);
    assert.equal(poll.retryDelay(5_000, 12), 60_000);
    assert.equal(poll.retryDelay(15_000, 1), 30_000);
    assert.equal(poll.retryDelay(15_000, 2), 60_000);
    assert.equal(poll.retryDelay(15_000, 3), 60_000);
    assert.equal(poll.retryDelay(0, 1), 60_000);
  });

  it("marks a snapshot stale after two intervals or on a transient failure", () => {
    const now = 1_000_000;
    assert.equal(poll.isStale(null, 5_000, now), false, "no snapshot yet is loading, not stale");
    assert.equal(poll.isStale(now - 1_000, 5_000, now), false);
    assert.equal(poll.isStale(now - 10_000, 5_000, now), false, "exactly two intervals is still fresh");
    assert.equal(poll.isStale(now - 10_001, 5_000, now), true);
    assert.equal(poll.isStale(now - 1_000, 5_000, now, true), true, "a failed poll stales the last snapshot");
    assert.equal(poll.isStale(now - 1_000, null, now), false, "the on-demand list never ages out");
    assert.equal(poll.isStale(now - 1_000, null, now, true), true);
  });

  it("stops a mission detail at terminal state only", () => {
    assert.equal(poll.isTerminalDetail({ mission: { status: "running" } }), false);
    assert.equal(poll.isTerminalDetail({ mission: { status: "awaiting_approval" } }), false);
    for (const status of colony.TERMINAL_MISSION_STATUSES) {
      assert.equal(poll.isTerminalDetail({ mission: { status } }), true, status);
    }
  });

  it("never imports the conversational SSE reader or an interval timer", () => {
    const source = readFileSync(new URL("../src/lib/use-colony-poll.ts", import.meta.url), "utf8");
    assert.doesNotMatch(source, /conversationEvents/);
    assert.doesNotMatch(source, /admin\/api\/test/);
    assert.doesNotMatch(source, /setInterval\(/);
    assert.match(source, /visibilitychange/);
    assert.match(source, /document\.removeEventListener\("visibilitychange"/);
  });
});

describe("shared shell access", () => {
  it("sends one request for concurrent readers and resets on demand", async () => {
    let calls = 0;
    let deliver;
    const deferred = new Promise(resolve => { deliver = resolve; });
    const request = () => { calls += 1; return deferred; };
    const first = poll.loadColonyAccess(request);
    const second = poll.loadColonyAccess(request);
    assert.equal(first, second, "concurrent readers join the request in flight");
    assert.equal(calls, 1);
    assert.equal(poll.colonyAccessState().status, "loading");
    deliver({ colony: true, missions: true, capacity: false });
    await first;
    assert.deepEqual(poll.colonyAccessState().access, { colony: true, missions: true, capacity: false });
    assert.equal(poll.colonyAccessState().status, "ready");
    assert.ok(poll.colonyAccessState().receivedAt > 0);
    poll.resetColonyAccess();
    assert.deepEqual(poll.colonyAccessState(), { status: "idle", access: null, error: null, receivedAt: null });
  });

  it("re-reads after a resource 404 through refresh", async () => {
    let calls = 0;
    const request = () => { calls += 1; return Promise.resolve({ colony: false, missions: false, capacity: false }); };
    await poll.loadColonyAccess(request);
    await poll.refreshColonyAccess(request);
    assert.equal(calls, 2, "a refresh asks the server again instead of reusing the session answer");
    assert.equal(poll.colonyAccessState().access.colony, false);
  });

  it("stops gating on 401 and reports an unreachable API", async () => {
    const { APIError } = api;
    const signedOut = () => Promise.reject(new APIError(401, "Not signed in"));
    await poll.loadColonyAccess(signedOut);
    assert.equal(poll.colonyAccessState().status, "unauthorized");
    assert.equal(poll.colonyAccessState().access, null);
    poll.resetColonyAccess();
    await poll.loadColonyAccess(() => Promise.reject(new TypeError("fetch failed")));
    assert.equal(poll.colonyAccessState().status, "error");
    assert.match(String(poll.colonyAccessState().error.message), /fetch failed/);
  });
});

const IDLE = {
  data: null, collectedAt: null, receivedAt: null, loading: true, error: null, offline: false, stopped: false,
};
const sleep = ms => new Promise(resolve => { setTimeout(resolve, ms); });
const page = () => ({ collected_at: "2026-12-14T10:00:00Z", queued: 0, active: 0, recent_missions: [], pools: [] });
const detail = status => ({
  collected_at: "2026-12-14T10:00:00Z", mission: { status }, result_summary: null, budget: {},
  assignments: [], dependencies: [], findings: [], proposals: [], can_cancel: false, can_retry: false, trace_id: null,
});

/** Start one scope with a 20 ms interval so the contract runs in milliseconds. */
function engine(source, request, extra = {}) {
  const states = [];
  const errors = [];
  const poller = poll.startColonyPoll({
    source, request, interval: 20, initial: IDLE,
    onState: state => states.push(state), onError: error => errors.push(error), ...extra,
  });
  return { poller, states, errors, latest: () => states.at(-1) ?? IDLE };
}

describe("the polling engine", () => {
  it("fetches at once, then on its interval, and stops on cleanup", async t => {
    let calls = 0;
    const request = () => { calls += 1; return Promise.resolve(page()); };
    const { poller, latest } = engine({ kind: "overview" }, request);
    t.after(() => poller.stop());
    await sleep(0);
    assert.equal(calls, 1, "one immediate request on a visible page");
    await sleep(40);
    assert.ok(calls >= 2, "the interval keeps it fresh");
    assert.equal(latest().loading, false);
    assert.equal(latest().data.queued, 0);
    poller.stop();
    const settled = calls;
    await sleep(80);
    assert.equal(calls, settled, "cleanup clears the timer");
  });

  it("never starts a second request before the first settles", async t => {
    let calls = 0;
    let release;
    const gate = new Promise(resolve => { release = resolve; });
    const request = () => {
      calls += 1;
      return calls === 1 ? gate.then(() => detail("running")) : Promise.resolve(detail("running"));
    };
    const { poller, latest } = engine({ kind: "mission", id: "m1" }, request);
    t.after(() => poller.stop());
    await sleep(120);
    assert.equal(calls, 1, "four intervals pass without stacking a request");
    release();
    await sleep(50);
    assert.ok(calls >= 2, "the next request runs after the first settles");
    assert.equal(latest().data.mission.status, "running");
  });

  it("stops at terminal state and keeps the final snapshot", async t => {
    let calls = 0;
    const request = () => { calls += 1; return Promise.resolve(detail("succeeded")); };
    let notify;
    const { poller, latest } = engine({ kind: "mission", id: "m1" }, request, {
      listen: handler => { notify = handler; return () => {}; },
    });
    t.after(() => poller.stop());
    await sleep(10);
    assert.equal(latest().stopped, true);
    assert.equal(latest().data.mission.status, "succeeded");
    const settled = calls;
    notify();
    await sleep(80);
    assert.equal(calls, settled, "visibility changes do not restart a terminal mission");
  });

  it("waits twice the interval after a temporary failure and resets on success", async t => {
    let calls = 0;
    const request = () => {
      calls += 1;
      return calls === 1 ? Promise.reject(new api.APIError(503, "unavailable")) : Promise.resolve(page());
    };
    const { poller, latest, errors } = engine({ kind: "overview" }, request);
    t.after(() => poller.stop());
    await sleep(30);
    assert.equal(calls, 1, "the first retry is two intervals away, not one");
    assert.equal(errors.length, 1);
    assert.equal(latest().loading, false);
    assert.equal(latest().error.status, 503);
    assert.equal(latest().stopped, false, "a temporary failure keeps polling");
    await sleep(60);
    assert.ok(calls >= 2);
    assert.equal(latest().error, null);
    assert.equal(latest().data.queued, 0);
  });

  it("clears the scope and stops on a 404 or a 401", async t => {
    for (const [status, key] of [[404, "onMissing"], [401, "onUnauthorized"]]) {
      let calls = 0;
      let fired = 0;
      const request = () => { calls += 1; return Promise.reject(new api.APIError(status, "gone")); };
      const { poller, latest } = engine({ kind: "slots" }, request, { [key]: () => { fired += 1; } });
      t.after(() => poller.stop());
      await sleep(10);
      assert.equal(fired, 1, `${status} reports its scope`);
      assert.equal(latest().stopped, true);
      assert.equal(latest().data, null);
      assert.equal(latest().error.status, status);
      const settled = calls;
      await sleep(60);
      assert.equal(calls, settled, `${status} stops polling`);
      poller.stop();
    }
  });

  it("drops a late result once the query changed", async t => {
    const queue = { current: Promise.resolve() };
    const calls = [];
    let release;
    const gate = new Promise(resolve => { release = resolve; });
    const first = [];
    const second = [];
    let signal;
    const a = poll.startColonyPoll({
      source: { kind: "mission", id: "m1" }, queue, interval: 20, initial: IDLE,
      request: (_path, _body, _method, options) => {
        signal = options.signal;
        calls.push("first");
        return gate.then(() => detail("running"));
      },
      onState: state => first.push(state),
    });
    t.after(() => a.stop());
    await sleep(0);
    assert.deepEqual(calls, ["first"]);
    const b = poll.startColonyPoll({
      source: { kind: "mission", id: "m2" }, queue, interval: 20, initial: IDLE,
      request: () => { calls.push("second"); return Promise.resolve(detail("succeeded")); },
      onState: state => second.push(state),
    });
    t.after(() => b.stop());
    assert.deepEqual(calls, ["first"], "the new query cannot start before the old request settles");
    a.stop();
    assert.equal(signal.aborted, true);
    release();
    await sleep(30);
    assert.deepEqual(calls, ["first", "second"]);
    assert.equal(first.length, 0, "the superseded scope publishes nothing");
    assert.equal(second.at(-1).data.mission.status, "succeeded");
  });

  it("resumes on visibility return only while eligible", async t => {
    let hidden = true;
    let notify = () => {};
    let calls = 0;
    const request = () => { calls += 1; return Promise.resolve(page()); };
    const { poller, latest } = engine({ kind: "overview" }, request, {
      hidden: () => hidden,
      listen: handler => { notify = handler; return () => { notify = () => {}; }; },
    });
    t.after(() => poller.stop());
    await sleep(30);
    assert.equal(calls, 0, "a hidden page makes no request");
    assert.equal(latest().data, null);
    hidden = false;
    notify();
    await sleep(10);
    assert.equal(calls, 1, "visibility return fetches at once");
    await sleep(40);
    assert.ok(calls >= 2, "and polling continues");
    poller.stop();
    const settled = calls;
    notify();
    await sleep(40);
    assert.equal(calls, settled, "a stopped scope ignores visibility changes");
  });
});


it("clears an earlier session's access request and accepts only the new answer", async () => {
  let signal;
  let finish;
  const old = poll.loadColonyAccess((_path, _body, _method, options) => {
    signal = options.signal;
    return new Promise(resolve => { finish = resolve; });
  });
  poll.resetColonyAccess();
  assert.equal(signal.aborted, true);
  await poll.loadColonyAccess(() => Promise.resolve({ colony: false, missions: false, capacity: false }));
  finish({ colony: true, missions: true, capacity: true });
  await old;
  assert.equal(poll.colonyAccessState().access.missions, false);
});

it("retries a transient shared access failure on one bounded timer", async t => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  t.after(() => t.mock.timers.reset());
  const unsubscribe = poll.subscribeColonyAccess(() => {});
  t.after(unsubscribe);
  let calls = 0;
  const request = () => {
    calls += 1;
    return calls === 1 ? Promise.reject(new api.APIError(503, "unavailable"))
      : Promise.resolve({ colony: true, missions: true, capacity: false });
  };
  await poll.loadColonyAccess(request);
  assert.equal(poll.colonyAccessState().status, "error");
  t.mock.timers.tick(9_999);
  assert.equal(calls, 1);
  t.mock.timers.tick(1);
  assert.equal(calls, 2);
  await poll.loadColonyAccess(request);
  assert.equal(poll.colonyAccessState().status, "ready");
});

it("passes the AbortSignal to the real console fetch wrapper", async t => {
  t.mock.method(globalThis, "fetch", async (_url, init) => {
    assert.equal(init.signal, control.signal);
    return new Response(JSON.stringify({ colony: true, missions: true, capacity: false }));
  });
  const control = new AbortController();
  assert.equal((await colony.getAccess(api.api, control.signal)).missions, true);
});
