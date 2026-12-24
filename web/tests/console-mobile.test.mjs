// SW-D14: mobile layout contract for the Colony, Missions and Overview colony surfaces.
// Checks the responsive CSS rules alongside the rendered markup: one-column phone layouts,
// scrollable table wrappers around every new table, full-width slot drawer with an inner
// scroll region, responsive dependency graph, bounded confirmation dialog and wrapping for
// long unbroken IDs/goals/objectives. Run from `web/`: `node --test tests/console-mobile.test.mjs`.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { after, before, describe, it } from "node:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { createServer } from "vite";

const root = fileURLToPath(new URL("..", import.meta.url));
const css = readFileSync(new URL("../src/style.css", import.meta.url), "utf8");

function mediaRules(query) {
  const blocks = [];
  let index = 0;
  const marker = `@media (${query})`;
  while ((index = css.indexOf(marker, index)) !== -1) {
    const open = css.indexOf("{", index);
    let depth = 0;
    let pos = open;
    for (; pos < css.length; pos += 1) {
      if (css[pos] === "{") depth += 1;
      else if (css[pos] === "}") {
        depth -= 1;
        if (depth === 0) {
          blocks.push(css.slice(open + 1, pos));
          break;
        }
      }
    }
    index = pos + 1;
  }
  return blocks.join("\n");
}

const narrow700 = mediaRules("max-width: 700px");
const narrow760 = mediaRules("max-width: 760px");

const MISSION = "11111111-1111-4111-8111-111111111111";
const ASSIGN_A = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa";
const ASSIGN_B = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb";
const LONG_GOAL = `https://example.invalid/${"a".repeat(120)}`;
const LONG_OBJECTIVE = `Inspect ${"b".repeat(140)}`;
const NOW = new Date().toISOString();

let server;
let colonyPage;
let colonyDetails;
let colonyOverview;
let missionsPage;
let missionsDetail;
let missionControls;
let missionTrace;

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
  colonyDetails = await server.ssrLoadModule("/src/pages/colony/details.tsx");
  colonyOverview = await server.ssrLoadModule("/src/pages/home/colony.tsx");
  missionsPage = await server.ssrLoadModule("/src/pages/missions/index.tsx");
  missionsDetail = await server.ssrLoadModule("/src/pages/missions/detail.tsx");
  missionControls = await server.ssrLoadModule("/src/pages/missions/controls.tsx");
  missionTrace = await server.ssrLoadModule("/src/pages/missions/trace.tsx");
});

after(async () => {
  await server.close();
});

const pool = (overrides = {}) => ({
  pool: "pool-alpha", capacity: 4, used: 1, foreground: 1, background: 0,
  queued: 0, quarantined: 0, state: "busy", ...overrides,
});
const slot = (overrides = {}) => ({
  mission_id: MISSION, assignment_id: ASSIGN_A, role: "worker", capability: "public_search",
  started_at: "2026-01-02T03:02:00Z", pool: "pool-alpha", trace_id: null, ...overrides,
});
const mission = (overrides = {}) => ({
  id: MISSION, mode: "read_only", status: "running", goal: LONG_GOAL,
  persona_id: "dddddddd-dddd-4ddd-8ddd-dddddddddddd", origin_channel: "web",
  created_at: "2026-01-02T03:00:00Z", updated_at: "2026-01-02T03:03:00Z",
  deadline_at: "2026-01-02T04:00:00Z", finished_at: null, ...overrides,
});
const assignment = (id, role, overrides = {}) => ({
  id, role, capability: `capability.${"c".repeat(60)}`, objective: LONG_OBJECTIVE,
  required: true, status: "running", ready_at: "2026-01-02T03:01:00Z",
  updated_at: "2026-01-02T03:02:00Z", finished_at: null, ...overrides,
});
const detail = (overrides = {}) => ({
  collected_at: "2026-01-02T03:04:00Z",
  mission: mission(),
  result_summary: `Result ${"d".repeat(150)}`,
  budget: {
    max_model_calls: 10, max_tool_calls: 10, max_output_tokens: 1000,
    spent_model_calls: 1, spent_tool_calls: 1, spent_output_tokens: 100,
    reserved_model_calls: 0, reserved_tool_calls: 0, reserved_output_tokens: 0,
  },
  assignments: [assignment(ASSIGN_A, "worker")],
  dependencies: [],
  findings: [{
    id: "finding-1", assignment_id: ASSIGN_A, summary: `Finding ${"e".repeat(140)}`,
    source: "public_search", created_at: "2026-01-02T03:03:00Z",
  }],
  proposals: [{ id: "proposal-1", assignment_id: ASSIGN_A, status: "pending" }],
  can_cancel: true, can_retry: false, trace_id: null,
  ...overrides,
});
const state = (data = detail(), overrides = {}) => ({
  data, collectedAt: data?.collected_at ?? null, receivedAt: data ? Date.now() : null,
  loading: false, stale: false, offline: false, error: null, stopped: false, interval: 5000,
  ...overrides,
});
const trace = {
  mission_id: MISSION,
  collected_at: "2026-01-02T04:00:00Z",
  origin: null,
  spans: [
    { id: `mission:${MISSION}`, parent_id: null, stage: "mission", assignment_id: null,
      attempt_no: null, role: null, status: "running", reason: null,
      started_at: "2026-01-02T03:00:00Z", work_started_at: null, finished_at: null,
      duration_ms: null },
    { id: `assignment:${ASSIGN_A}`, parent_id: `mission:${MISSION}`, stage: "assignment",
      assignment_id: ASSIGN_A, attempt_no: null, role: "worker", status: "running",
      reason: null, started_at: "2026-01-02T03:01:00Z", work_started_at: null,
      finished_at: null, duration_ms: null },
    { id: `attempt:${ASSIGN_A}:1`, parent_id: `assignment:${ASSIGN_A}`, stage: "attempt",
      assignment_id: ASSIGN_A, attempt_no: 1, role: "worker", status: "failed",
      reason: "transient", started_at: "2026-01-02T03:02:00Z",
      work_started_at: "2026-01-02T03:02:00Z", finished_at: "2026-01-02T03:03:00Z",
      duration_ms: 61_000 },
  ],
};

function assertTablesWrapped(markup, expected) {
  const tables = markup.match(/<table\b/g) ?? [];
  const wrapped = markup.match(/<div class="table-wrap[^"]*"[^>]*>\s*<table\b/g) ?? [];
  assert.equal(tables.length, expected, "the fixture renders the expected tables");
  assert.equal(wrapped.length, expected, "every table sits inside a .table-wrap scroll container");
}

describe("phone stacking and touch targets", () => {
  it("stacks Colony cards and Mission filters in one column at phone width", () => {
    assert.match(narrow700,
      /\.colony-assignment-grid\s*\{[^}]*grid-template-columns:\s*minmax\(0,\s*1fr\)/);
    assert.match(narrow700,
      /\.missions-filters\s*\{[^}]*grid-template-columns:\s*minmax\(0,\s*1fr\)/);
    assert.match(narrow700,
      /\.missions-filters \.field[^{]*\{[^}]*width:\s*100%/);
    assert.match(narrow700,
      /\.colony-assignment-grid \.secondary[^{]*\{[^}]*min-height:\s*40px/);
    assert.match(narrow700,
      /\.colony-assignments-table-wrap \.secondary[^{]*\{[^}]*min-height:\s*40px/);
    assert.match(narrow700,
      /\.missions-pagination \.secondary[^{]*\{[^}]*min-height:\s*40px/);
    assert.match(css, /\.missions-pagination\s*\{[^}]*flex-wrap:\s*wrap/);
  });

  it("renders the Colony cards with wrapping fields and wrapped table", () => {
    const markup = renderToStaticMarkup(createElement(colonyPage.ColonySlotsSnapshot, {
      data: { collected_at: NOW, pools: [pool()], assignments: [slot()] },
      onOpenSlot: () => {},
    }));
    assert.match(markup, /class="colony-assignment-grid"/);
    assert.match(markup, /class="colony-assignment-card"/);
    assert.match(markup, /class="table-wrap colony-assignments-table-wrap"/);
    assert.match(css, /\.colony-assignment-field dd\s*\{[^}]*overflow-wrap:\s*anywhere/);
    assert.match(css, /\.colony-assignments-table-wrap td\.row-actions\s*\{[^}]*text-align:\s*right/);
    assertTablesWrapped(markup, 2);
  });
});

describe("table wrappers", () => {
  it("wraps the Colony pool and assignment tables", () => {
    const markup = renderToStaticMarkup(createElement(colonyPage.ColonySlotsSnapshot, {
      data: { collected_at: NOW, pools: [pool()], assignments: [slot()] },
      onOpenSlot: () => {},
    }));
    assert.match(markup, /<div class="table-wrap colony-pool-table"><table>/);
    assert.match(markup,
      /<div class="table-wrap colony-assignments-table-wrap"><table aria-label="Your running assignments table">/);
    assert.match(css, /\.table-wrap\s*\{[^}]*position:\s*relative[^}]*overflow-x:\s*auto/);
    assertTablesWrapped(markup, 2);
  });

  it("wraps the Missions list table and keeps long goals wrapping inside it", () => {
    const markup = renderToStaticMarkup(createElement(missionsPage.MissionsView, {
      poll: state({ collected_at: NOW, items: [mission()], next_cursor: null }),
      list: missionsPage.initialMissionListState(),
      onFilters: () => {}, onNext: () => {}, onPrevious: () => {}, onFirst: () => {}, onRefresh: () => {},
      now: Date.parse(NOW),
    }));
    assert.match(markup, /<form class="missions-filters" aria-label="Filter missions"/);
    assert.match(markup, /<div class="table-wrap missions-table-wrap">/);
    assert.match(markup, new RegExp(LONG_GOAL.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")));
    assert.match(css, /\.missions-goal\s*\{[^}]*overflow-wrap:\s*anywhere/);
    assert.match(css, /\.missions-goal a[^{]*\{[^}]*overflow-wrap:\s*anywhere/);
    assert.match(css, /\.table-wrap\s*\{[^}]*overflow-x:\s*auto[^}]*max-width:\s*100%/);
    assert.match(css, /\.missions-table th, \.missions-table td,[\s\S]*?padding: \.5rem \.65rem;/);
    assertTablesWrapped(markup, 1);
  });

  it("wraps both Overview colony tables and lets long links wrap", () => {
    const markup = renderToStaticMarkup(createElement(colonyOverview.ColonyOverviewBody, {
      access: colonyOverview.colonyOverviewAccess({ colony: true, missions: true, capacity: true }),
      state: state({
        collected_at: NOW, queued: 1, active: 1, recent_missions: [mission()],
        pools: [pool({ pool: `pool-${"p".repeat(80)}` })],
      }),
    }));
    assert.match(markup, /class="colony-data-state home-span-12"/);
    assert.equal((markup.match(/<table class="home-colony-table">/g) ?? []).length, 2);
    assert.match(css, /\.home-colony-table td\s*\{[^}]*overflow-wrap:\s*anywhere/);
    assert.match(narrow700, /\.home-grid\s*\{[^}]*grid-template-columns:\s*minmax\(0,\s*1fr\)/);
    assert.match(narrow700, /\.home-span-12[^{]*\{[^}]*grid-column:\s*1 \/ -1/);
    assertTablesWrapped(markup, 2);
  });
});

describe("slot details drawer on narrow screens", () => {
  it("is full width, scrolls its body and stacks wrapping fields", () => {
    const markup = renderToStaticMarkup(createElement(colonyDetails.SlotDetailsView, {
      slot: slot(),
      state: state(detail({ mission: mission({ goal: LONG_GOAL }) })),
      onClose: () => {},
    }));
    assert.match(markup, /class="colony-slot-details"/);
    assert.match(markup, /class="colony-slot-details-body"/);
    assert.match(markup, /aria-label="Close assignment details"/);
    assert.ok(markup.includes(LONG_GOAL));
    assert.ok(markup.includes(LONG_OBJECTIVE));

    assert.match(narrow700,
      /\.colony-slot-details\s*\{[^}]*inset:\s*0;[^}]*width:\s*100%;[^}]*max-width:\s*100%;[^}]*border-left:\s*0/);
    assert.match(narrow700, /\.colony-slot-details-close\s*\{[^}]*min-height:\s*40px/);
    assert.match(narrow700,
      /\.colony-slot-details-fields > div[^{]*\{[^}]*grid-template-columns:\s*1fr/);
    assert.match(css, /\.colony-slot-details-body\s*\{[^}]*flex:\s*1 1 auto[^}]*min-height:\s*0[^}]*overflow-y:\s*auto/);
    assert.match(css, /\.colony-slot-details-goal\s*\{[^}]*overflow-wrap:\s*anywhere/);
    assert.match(css, /\.colony-slot-details-fields dd[^{]*\{[^}]*overflow-wrap:\s*anywhere/);
    assert.match(css, /\.colony-slot-details-trace\s*\{[^}]*overflow-wrap:\s*anywhere/);
  });
});

describe("mission detail and dependency graph", () => {
  const chain = [
    assignment(ASSIGN_A, "scout"),
    assignment(ASSIGN_B, "worker"),
    assignment("assign-c", "verifier"),
    assignment("assign-d", "archivist"),
    assignment("assign-e", "worker"),
  ];
  const chainDependencies = [
    { assignment_id: ASSIGN_B, needs_id: ASSIGN_A },
    { assignment_id: "assign-c", needs_id: ASSIGN_B },
    { assignment_id: "assign-d", needs_id: "assign-c" },
    { assignment_id: "assign-e", needs_id: "assign-d" },
  ];

  it("wraps wide dependency graphs in a horizontal scroller and scales on phones", () => {
    const fixture = detail({ assignments: chain, dependencies: chainDependencies });
    const graph = missionsDetail.buildDependencyGraph(chain, chainDependencies);
    assert.ok(graph.width > 900, "the fixture graph is wider than a phone");
    const markup = renderToStaticMarkup(createElement(missionsDetail.MissionDetailBody, { detail: fixture }));
    assert.match(markup, /<div class="mission-graph-scroll"><svg class="mission-graph" role="img"/);
    assert.match(markup, /viewBox="0 0 \d+ \d+"/);
    assert.match(markup, /preserveAspectRatio="xMinYMin meet"/);
    assert.match(markup, /aria-label="Dependency list"/);
    assert.equal((markup.match(/class="mission-dependency-row"/g) ?? []).length, chainDependencies.length);

    assert.match(css,
      /\.mission-graph-scroll\s*\{[^}]*overflow-x:\s*auto[^}]*max-width:\s*100%[^}]*min-width:\s*0/);
    assert.match(css, /\.mission-graph\s*\{[^}]*width:\s*100%[^}]*height:\s*auto[^}]*max-width:\s*100%/);
    assert.match(narrow760,
      /\.mission-graph\s*\{[^}]*width:\s*auto[^}]*min-width:\s*100%[^}]*max-width:\s*none/);
    assert.match(narrow760, /\.mission-dependency-layout\s*\{[^}]*grid-template-columns:\s*minmax\(0,\s*1fr\)/);
  });

  it("wraps long detail text, IDs and budget rows", () => {
    const markup = renderToStaticMarkup(createElement(missionsDetail.MissionDetailBody, {
      detail: detail({ assignments: chain.slice(0, 1), dependencies: [] }),
      trace,
    }));
    assert.ok(markup.includes(LONG_GOAL));
    assert.ok(markup.includes(LONG_OBJECTIVE));
    for (const selector of [
      "\\.mission-goal",
      "\\.mission-meta dd",
      "\\.mission-result p",
      "\\.mission-assignment-fields dd",
      "\\.mission-finding-summary",
      "\\.mission-finding-meta",
      "\\.mission-dependency-row",
      "\\.mission-trace-row",
    ]) {
      assert.match(css, new RegExp(`${selector}[^{]*\\{[^}]*overflow-wrap:\\s*anywhere|${selector}\\s*\\{[^}]*overflow-wrap:\\s*anywhere`),
        `${selector} wraps long unbroken values`);
    }
    assert.match(css, /\.mission-budget-row dd\s*\{[^}]*flex-wrap:\s*wrap/);
  });
});

describe("mission controls dialog and mobile copy", () => {
  it("fits the confirmation dialog inside 390px and wraps its copy", () => {
    const markup = renderToStaticMarkup(createElement(missionControls.CancelDialog, {
      onConfirm: () => {}, onBack: () => {},
    }));
    assert.match(markup, /<div class="mission-controls-scrim"/);
    assert.match(markup, /class="mission-controls-dialog" role="dialog" aria-modal="true"/);
    assert.match(markup, /class="button-line mission-controls-dialog-actions"/);

    assert.match(css, /\.mission-controls-scrim\s*\{[^}]*grid-template-columns:\s*minmax\(0,\s*1fr\)/);
    assert.match(css, /\.mission-controls-dialog\s*\{[^}]*width:\s*min\(460px,\s*100%\)/);
    assert.match(css, /\.mission-controls-dialog\s*\{[^}]*overflow-wrap:\s*anywhere/);
    assert.match(css, /\.mission-controls-body\s*\{[^}]*overflow-wrap:\s*anywhere/);
    assert.match(narrow700, /\.mission-controls-scrim\s*\{[^}]*padding:\s*var\(--s-4\)/);
    assert.match(narrow700, /\.mission-controls-dialog\s*\{[^}]*padding:\s*var\(--s-4\)/);
    assert.match(narrow700,
      /\.mission-controls-dialog-actions > button\s*\{[^}]*min-height:\s*40px/);
    assert.match(css, /\.mission-controls-dialog-actions\s*\{[^}]*flex-wrap:\s*wrap/);
  });
});

describe("trace rows on phones", () => {
  it("wraps trace rows and shrinks nested indentation on narrow screens", () => {
    const markup = renderToStaticMarkup(createElement(missionTrace.MissionTraceView, { trace }));
    assert.match(markup, /class="mission-trace-row"/);
    assert.equal((markup.match(/class="mission-trace-spans"/g) ?? []).length, 3);
    assert.match(css, /\.mission-trace\s*\{[^}]*min-width:\s*0/);
    assert.match(css, /\.mission-trace-row\s*\{[^}]*display:\s*flex[^}]*flex-wrap:\s*wrap/);
    assert.match(css, /\.mission-trace-row\s*\{[^}]*overflow-wrap:\s*anywhere/);
    assert.match(css,
      /\.mission-trace-spans \.mission-trace-spans\s*\{[^}]*padding-left:\s*var\(--s-3\)/);
    assert.match(narrow700,
      /\.mission-trace-spans \.mission-trace-spans\s*\{[^}]*margin-left:\s*0[^}]*padding-left:\s*var\(--s-2\)/);
    assert.match(narrow700, /\.mission-trace-timing\s*\{[^}]*white-space:\s*normal/);
  });
});
