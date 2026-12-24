// SOL-20 trace-view contract (SW-D12): the nested mission → assignment → attempt list, the
// typed reader behind it, and the rules the view must not break.
//
// Run from `web/`: `node --test tests/mission-trace.test.mjs`. The console modules are
// TypeScript + JSX, so they load through Vite's SSR loader in middleware mode, the same idiom
// as `console-navigation.test.mjs`. Dependency discovery is skipped (`noDiscovery`) because
// every module is imported by path, and the dev server is closed in teardown.
//
// Every fixture is synthetic. C11 owns the endpoint and the projection; until it merges the
// view is driven by `MissionTrace` objects shaped exactly like SOL-20's field table.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { after, before, describe, it } from "node:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { createServer } from "vite";

const root = fileURLToPath(new URL("..", import.meta.url));

let server;
let colony;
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
  colony = await server.ssrLoadModule("/src/lib/colony.ts");
  view = await server.ssrLoadModule("/src/pages/missions/trace.tsx");
});

after(async () => {
  await server.close();
});

const MISSION = "11111111-1111-4111-8111-111111111111";
const RETRY = "22222222-2222-4222-8222-222222222222";
const TURN = "44444444-4444-4444-8444-444444444444";

/** A timestamp inside one synthetic hour, so a fixture reads in the order it happened. */
const at = minute => `2026-01-02T03:${String(minute).padStart(2, "0")}:00Z`;

/** One span, with every SOL-20 field explicit, exactly as the projection sends it. */
const span = overrides => ({
  id: "", parent_id: null, stage: "mission", assignment_id: null, attempt_no: null, role: null,
  status: "running", reason: null, started_at: at(0), work_started_at: null,
  finished_at: null, duration_ms: null, ...overrides,
});

/** One `MissionTrace`. */
const traced = (spans, overrides = {}) => ({
  mission_id: MISSION, collected_at: "2026-01-02T04:00:00Z", origin: null, spans, ...overrides,
});

const rootSpan = overrides => span({ id: `mission:${MISSION}`, ...overrides });
const assignmentSpan = overrides => span({
  id: `assignment:${RETRY}`, parent_id: `mission:${MISSION}`, stage: "assignment",
  assignment_id: RETRY, role: "worker", started_at: at(1), ...overrides,
});
const attemptSpan = (no, overrides) => span({
  id: `attempt:${RETRY}:${no}`, parent_id: `assignment:${RETRY}`, stage: "attempt",
  assignment_id: RETRY, attempt_no: no, role: "worker", started_at: at(no), ...overrides,
});

/** A shadow mission: a metadata-only root and nothing beneath it. */
const shadow = traced([rootSpan({ status: "running" })]);

/** A retried assignment: its parent, then three attempts ascending, the last still running. */
const retried = traced([
  rootSpan({ status: "failed", finished_at: at(9), duration_ms: 540_000 }),
  assignmentSpan({ status: "failed", finished_at: at(8), duration_ms: 420_000 }),
  attemptSpan(1, { status: "failed", reason: "transient", work_started_at: at(1),
    finished_at: at(2), duration_ms: 61_000 }),
  attemptSpan(2, { status: "expired", reason: "lease_expired", work_started_at: at(3),
    finished_at: at(4), duration_ms: 62_000 }),
  attemptSpan(3, { status: "running", work_started_at: null }),
]);

const render = props => renderToStaticMarkup(createElement(view.MissionTraceView, props));

/** Every `data-span` in document order: the row identity a poll has to preserve. */
const rows = markup => [...markup.matchAll(/data-span="([^"]+)"/g)].map(([, id]) => id);

/** The markup of one row, up to the first `</li>`; enough for a leaf row's own text. */
const rowOf = (markup, id) => {
  const start = markup.indexOf(`data-span="${id}"`);
  assert.notEqual(start, -1, `row ${id} is rendered`);
  return markup.slice(start, markup.indexOf("</li>", start));
};

describe("SOL-20 span types", () => {
  const source = () => readFileSync(new URL("../src/lib/colony.ts", import.meta.url), "utf8");
  const block = (name) => {
    const source_ = source();
    const start = source_.indexOf(`export type ${name} = {`);
    assert.notEqual(start, -1, `${name} is declared in colony.ts`);
    const end = source_.indexOf("\n};", start);
    assert.notEqual(end, -1, `${name} is closed`);
    return source_.slice(start, end);
  };

  it("lists every field SOL-20 names, as a required field", () => {
    for (const [name, fields] of Object.entries({
      MissionTrace: ["mission_id", "collected_at", "origin", "spans"],
      TraceOrigin: ["turn_id", "trace_id"],
      TraceSpan: ["id", "parent_id", "stage", "assignment_id", "attempt_no", "role", "status", "reason",
        "started_at", "work_started_at", "finished_at", "duration_ms"],
    })) {
      const text = block(name);
      for (const field of fields) {
        assert.match(text, new RegExp(`\\n\\s*${field}: `), `${name}.${field} is required`);
      }
      assert.doesNotMatch(text, /\?:/, `${name} has no optional field: every null is explicit`);
    }
  });

  it("keeps the stage union, the free-text status and the nullable duration the server sends", () => {
    assert.match(block("TraceSpan"), /stage: "mission" \| "assignment" \| "attempt";/);
    assert.match(block("TraceSpan"), /status: string;/);
    assert.match(block("TraceSpan"), /duration_ms: number \| null;/);
    assert.match(block("TraceSpan"), /reason: string \| null;/);
    assert.match(block("MissionTrace"), /origin: TraceOrigin \| null;/);
  });

  it("appends the SOL-20 types after the SOL-19 payloads instead of rewriting them", () => {
    const source_ = source();
    const sol19 = source_.lastIndexOf("export const isFatalFailure");
    assert.ok(source_.indexOf("export type TraceOrigin") > sol19);
    assert.ok(source_.indexOf("export const getMissionTrace") > sol19);
    assert.ok(source_.lastIndexOf("export type MissionTrace") > sol19);
  });
});

describe("the console trace reader", () => {
  /** A request stand-in that records what the reader sent. */
  const recorder = () => {
    const calls = [];
    const request = (path, body, method, options) => {
      calls.push({ path, body, method, options });
      return Promise.resolve({});
    };
    return { calls, request };
  };

  it("reads the colony trace route with the owner-scoped session request", async () => {
    const { calls, request } = recorder();
    await colony.getMissionTrace(request, MISSION);
    assert.deepEqual(calls, [{
      path: `/colony/missions/${MISSION}/trace`, body: undefined, method: undefined, options: undefined,
    }]);
  });

  it("encodes the mission id and forwards the abort signal", async () => {
    const { calls, request } = recorder();
    const signal = new AbortController().signal;
    await colony.getMissionTrace(request, "a b/c", signal);
    assert.equal(calls[0].path, "/colony/missions/a%20b%2Fc/trace");
    assert.equal(calls[0].options.signal, signal);
  });
});

describe("SOL-20 trace view", () => {
  it("renders a shadow mission as one root row and nests nothing beneath it", () => {
    const markup = render({ trace: shadow });
    assert.equal((markup.match(/<li\b/g) ?? []).length, 1);
    assert.equal((markup.match(/<ul\b/g) ?? []).length, 1);
    assert.deepEqual(rows(markup), [`mission:${MISSION}`]);
    assert.match(markup, />Mission</);
    assert.match(markup, />Running</);
    assert.match(markup, /State Running/);
    assert.equal((markup.match(/aria-current="step"/g) ?? []).length, 1);
  });

  it("nests the three attempts of a retried assignment under it, in ascending order", () => {
    const markup = render({ trace: retried });
    assert.deepEqual(rows(markup), [
      `mission:${MISSION}`, `assignment:${RETRY}`,
      `attempt:${RETRY}:1`, `attempt:${RETRY}:2`, `attempt:${RETRY}:3`,
    ]);
    assert.deepEqual([...markup.matchAll(/Attempt ([0-9])</g)].map(([, no]) => no), ["1", "2", "3"]);
    assert.equal((markup.match(/<ul\b/g) ?? []).length, 3, "the root list, the assignments, the attempts");
    assert.equal((markup.match(/<li\b/g) ?? []).length, 5);
    // Each nested list opens inside its parent's own row, not beside it.
    const assignmentAt = markup.indexOf(`data-span="assignment:${RETRY}"`);
    assert.ok(markup.indexOf("<ul", markup.indexOf("</p>", assignmentAt)) > assignmentAt,
      "the attempts hang under their assignment");
    const rootAt = markup.indexOf(`data-span="mission:${MISSION}"`);
    assert.ok(markup.indexOf("<ul", markup.indexOf("</p>", rootAt)) > rootAt,
      "the assignments hang under the mission");
  });

  it("shows the persisted duration, in whole milliseconds, for a finished span", () => {
    const markup = render({ trace: retried });
    assert.match(markup, /Duration 420000 ms/);
    assert.match(markup, /Duration 61000 ms/);
    assert.match(rowOf(markup, `attempt:${RETRY}:1`), />Failed</);
  });

  it("shows the lifecycle state instead of a duration while a span is unfinished", () => {
    const markup = render({ trace: retried });
    const running = rowOf(markup, `attempt:${RETRY}:3`);
    assert.match(running, /State Running · work not started/);
    assert.doesNotMatch(running, /Duration/);
    assert.doesNotMatch(running, /[0-9]+ ms/);
    // The current step is the only unfinished leaf, and it is the one marked current.
    const current = [...markup.matchAll(/<li[^>]*aria-current="step"[^>]*>/g)].map(([tag]) => tag);
    assert.equal(current.length, 1);
    assert.match(current[0], new RegExp(`data-span="attempt:${RETRY}:3"`));
  });

  it("marks nothing current once every span has finished", () => {
    const finished = traced([
      rootSpan({ status: "succeeded", finished_at: at(9), duration_ms: 540_000 }),
      assignmentSpan({ status: "succeeded", finished_at: at(8), duration_ms: 420_000 }),
    ]);
    assert.equal((render({ trace: finished }).match(/aria-current/g) ?? []).length, 0);
  });

  it("renders a known reason and treats an unknown one as absent", () => {
    const known = traced([rootSpan({ status: "failed", reason: "budget_exhausted" })]);
    assert.match(render({ trace: known }), /Reason: Budget exhausted/);

    const unknown = traced([rootSpan({ status: "failed", reason: "provider_blip" })]);
    const markup = render({ trace: unknown });
    assert.doesNotMatch(markup, /Reason:/);
    assert.doesNotMatch(markup, /provider_blip/);
  });

  it("renders only the six reason codes SOL-20 allows", () => {
    assert.deepEqual([
      "transient", "invalid_result", "policy_denied", "budget_exhausted", "lease_expired", "cancelled",
    ].map(code => view.reasonText(code)), [
      "Transient failure", "Invalid result", "Policy denied", "Budget exhausted", "Lease expired", "Cancelled",
    ]);
    for (const absent of [null, undefined, "", "ok", "constructor", "__proto__", "toString"]) {
      assert.equal(view.reasonText(absent), null, `${String(absent)} is not a reason`);
    }
  });

  it("renders an empty state, not an error, when the trace is missing", () => {
    for (const missing of [null, traced([])]) {
      const markup = render({ trace: missing });
      assert.match(markup, /class="empty-state"/);
      assert.match(markup, /No trace yet/);
      assert.doesNotMatch(markup, /<ul\b|<li\b/);
      assert.doesNotMatch(markup, /role="alert"/);
      assert.doesNotMatch(markup, /Mission |Duration|State /);
    }
  });

  it("treats a withdrawn or revoked read as the same empty trace, with no error affordance", () => {
    // SOL-19's poller clears a scope's data on a `missing` failure, so a revoked read reaches
    // this view as `null`; the page's own error sink owns the message.
    const markup = render({ trace: null, turnTraceId: null });
    assert.match(markup, /class="empty-state"/);
    assert.doesNotMatch(markup, /role="alert"|<ul\b|<li\b|<a\b/);
  });

  it("hides the legacy Turn link unless the console authorized a numeric trace id", () => {
    for (const unauthorised of [undefined, null, 0, -1, 1.5, Number.NaN, Number.POSITIVE_INFINITY, "12"]) {
      const markup = render({ trace: retried, turnTraceId: unauthorised });
      assert.doesNotMatch(markup, /<a\b/, `${String(unauthorised)} must not link a turn`);
      assert.doesNotMatch(markup, /monitor\/turns/);
    }
    const markup = render({ trace: retried, turnTraceId: 42 });
    assert.match(markup, /href="#\/monitor\/turns\/42"/);
    assert.equal((markup.match(/<a\b/g) ?? []).length, 1);
    assert.ok(markup.indexOf("<a ") < markup.indexOf("<li "), "the one link sits above the list");
  });

  it("never builds a trace URL from the mission id or from the origin identifiers", () => {
    const linked = traced([rootSpan({ status: "running" })],
      { origin: { turn_id: TURN, trace_id: 7 } });
    const markup = render({ trace: linked, turnTraceId: 42 });
    for (const [, href] of markup.matchAll(/href="([^"]*)"/g)) {
      assert.equal(href, "#/monitor/turns/42", "the only URL is the console's own turn link");
      assert.ok(!href.includes(MISSION) && !href.includes("trace"), "no trace route is constructed here");
    }
    assert.doesNotMatch(markup, new RegExp(TURN), "the origin turn id is not rendered");
  });

  it("keys every row by its server span id so a poll reconciles in place", () => {
    const polled = traced(retried.spans.map(entry => (
      entry.id === `attempt:${RETRY}:3`
        ? { ...entry, status: "succeeded", work_started_at: at(5), finished_at: at(6), duration_ms: 1000 }
        : entry
    )));
    const before = render({ trace: retried });
    const after = render({ trace: polled });
    assert.deepEqual(rows(after), rows(before), "the same rows, in the same order, after a poll");
    assert.match(after, /Duration 1000 ms/, "the polled snapshot really is the one rendered");
    assert.doesNotMatch(after, /work not started/);

    const source = readFileSync(new URL("../src/pages/missions/trace.tsx", import.meta.url), "utf8");
    assert.match(source, /key=\{node\.span\.id\}/);
    assert.match(source, /key=\{child\.span\.id\}/);
    for (const stealsFocus of [/autoFocus/, /\.focus\(/, /tabIndex/, /onKeyDown/]) {
      assert.doesNotMatch(source, stealsFocus, "the view holds no focus of its own");
    }
    assert.doesNotMatch(before, /tabindex|<button|<input|<select|<textarea/i);
  });

  it("announces status changes politely only when the page has no live region", () => {
    assert.doesNotMatch(render({ trace: retried }), /aria-live|role="status"/);
    const markup = render({ trace: retried, announceStatus: true });
    assert.match(markup, /role="status" aria-live="polite" aria-atomic="true"/);
    assert.match(markup, /Mission Failed\. Assignments: 1 Failed\. Attempts: 1 Expired, 1 Failed, 1 Running\./);
    assert.equal(markup.match(/aria-live=/g)?.length ?? 0, 1);
    assert.equal(view.traceSummary(shadow), "Mission Running. No assignments.");
  });

  it("mounts the optional polite region empty before a trace arrives", () => {
    const empty = render({ trace: null, announceStatus: true });
    assert.match(empty, /<p class="mission-trace-live helper" role="status" aria-live="polite" aria-atomic="true"><\/p>/);
    assert.equal(empty.match(/aria-live=/g)?.length ?? 0, 1);
    assert.doesNotMatch(render({ trace: null }), /aria-live|role="status"/);
  });

  it("keeps the announced summary stable across identical polls and changes it with status", () => {
    const base = view.traceSummary(retried);
    assert.equal(view.traceSummary({ ...retried, collected_at: "2026-01-02T05:00:00Z" }), base);
    const progress = traced([
      rootSpan({ status: "failed", finished_at: at(9), duration_ms: 540_000 }),
      assignmentSpan({ status: "failed", finished_at: at(8), duration_ms: 420_000 }),
      attemptSpan(1, { status: "failed", reason: "transient", work_started_at: at(1),
        finished_at: at(2), duration_ms: 61_000 }),
      attemptSpan(2, { status: "expired", reason: "lease_expired", work_started_at: at(3),
        finished_at: at(4), duration_ms: 62_000 }),
      attemptSpan(3, { status: "succeeded", work_started_at: at(5), finished_at: at(6), duration_ms: 1000 }),
    ]);
    assert.notEqual(view.traceSummary(progress), base);
  });

  it("renders no percentage and no raw payload", () => {
    const markup = render({ trace: retried, turnTraceId: 42 });
    assert.doesNotMatch(markup, /%/);
    assert.doesNotMatch(markup, /<pre\b|<code\b/);
    assert.doesNotMatch(markup, /\{\"|\"\}|\[\{/);
  });
});

describe("trace tree helpers", () => {
  it("hangs a span under the parent the server named and nowhere else", () => {
    const nodes = view.traceTree(retried.spans);
    assert.equal(nodes.length, 1);
    assert.equal(nodes[0].span.id, `mission:${MISSION}`);
    assert.equal(nodes[0].children.length, 1);
    assert.equal(nodes[0].children[0].span.id, `assignment:${RETRY}`);
    assert.deepEqual(nodes[0].children[0].children.map(node => node.span.attempt_no), [1, 2, 3]);
  });

  it("leaves an uncorrelated span where it arrived instead of guessing a parent", () => {
    const orphan = attemptSpan(1, { parent_id: "assignment:not-in-this-payload" });
    const nodes = view.traceTree([rootSpan({}), assignmentSpan({}), orphan]);
    assert.deepEqual(nodes.map(node => node.span.id), [`mission:${MISSION}`, `attempt:${RETRY}:1`]);
    assert.deepEqual(nodes[0].children.map(node => node.span.id), [`assignment:${RETRY}`]);
    assert.deepEqual(nodes[0].children[0].children, []);
    assert.deepEqual(nodes[1].children, []);

    const markup = render({ trace: traced([rootSpan({}), assignmentSpan({}), orphan]) });
    assert.deepEqual(rows(markup), [`mission:${MISSION}`, `assignment:${RETRY}`, `attempt:${RETRY}:1`]);
    assert.equal((markup.match(/<ul\b/g) ?? []).length, 2, "no level is invented for it");
    const closing = markup.indexOf("</ul>", markup.indexOf(`data-span="assignment:${RETRY}"`));
    assert.ok(closing < markup.indexOf(`data-span="attempt:${RETRY}:1"`),
      "the uncorrelated attempt is a sibling of the mission, not one of its attempts");
  });

  it("truncates a duration to whole milliseconds and states an unfinished span", () => {
    assert.deepEqual(view.spanTiming({ stage: "assignment", status: "succeeded", work_started_at: null, duration_ms: 1490.9 }),
      { kind: "duration", text: "1490 ms" });
    assert.deepEqual(view.spanTiming({ stage: "mission", status: "succeeded", work_started_at: null, duration_ms: -4 }),
      { kind: "duration", text: "0 ms" });
    assert.deepEqual(view.spanTiming({ stage: "assignment", status: "running", work_started_at: null, duration_ms: null }),
      { kind: "state", text: "Running" });
    assert.deepEqual(view.spanTiming({ stage: "attempt", status: "running", work_started_at: at(2), duration_ms: null }),
      { kind: "state", text: "Running" });
    assert.deepEqual(view.spanTiming({ stage: "attempt", status: "running", work_started_at: null, duration_ms: null }),
      { kind: "state", text: "Running · work not started" });
  });

  it("labels the stage, which is also the row's level", () => {
    assert.equal(view.stageText({ stage: "mission", attempt_no: null }), "Mission");
    assert.equal(view.stageText({ stage: "assignment", attempt_no: null }), "Assignment");
    assert.equal(view.stageText({ stage: "attempt", attempt_no: 2 }), "Attempt 2");
    assert.equal(view.stageText({ stage: "attempt", attempt_no: null }), "Attempt");
    assert.equal(view.stageText({ stage: "mystery", attempt_no: null }), "Mystery",
      "an unknown stage is shown as it arrived, never relabelled as a level it is not");
  });
});
