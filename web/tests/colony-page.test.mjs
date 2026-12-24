// SOL-19 Colony page (SW-D04): operational pools, owned running assignments, the grid
// and table equivalents, and the shared loading/offline/stale/empty states.
//
// Run from `web/`: `node --test tests/colony-page.test.mjs`. The console modules are
// TypeScript + JSX, so they load through Vite's SSR loader in middleware mode, the same
// idiom as `colony-data-state.test.mjs`; dependency discovery is skipped because every
// module is imported by path, and the dev server is closed in teardown. Every fixture is
// synthetic — no household data.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { after, before, beforeEach, describe, it } from "node:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { createServer } from "vite";

const root = fileURLToPath(new URL("..", import.meta.url));

/** The pinned clock so freshness text and state resolution are exact. */
const NOW = Date.parse("2024-05-01T12:00:00Z");
const INTERVAL = 5_000;
const COLLECTED_AT = "2024-05-01T11:59:58Z";

const MISSION_A = "11111111-1111-4111-8111-111111111111";
const MISSION_B = "22222222-2222-4222-8222-222222222222";
const ASSIGN_A = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa";
const ASSIGN_B = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb";

let server;
let page;
let states;
let format;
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
  page = await server.ssrLoadModule("/src/pages/colony/index.tsx");
  states = await server.ssrLoadModule("/src/pages/colony/data-state.tsx");
  format = await server.ssrLoadModule("/src/lib/format.ts");
  poll = await server.ssrLoadModule("/src/lib/use-colony-poll.ts");
});

after(async () => {
  await server.close();
});

beforeEach(() => {
  poll.resetColonyAccess();
});

/** One SOL-19 slot, all fields explicit. */
const slot = (overrides = {}) => ({
  mission_id: MISSION_A,
  assignment_id: ASSIGN_A,
  role: "worker",
  capability: "public_search",
  started_at: "2024-05-01T11:58:00Z",
  pool: "pool-alpha",
  trace_id: null,
  ...overrides,
});

/** One SOL-19 pool aggregate, all fields explicit. */
const pool = (overrides = {}) => ({
  pool: "pool-alpha",
  capacity: 4,
  used: 1,
  foreground: 1,
  background: 0,
  queued: 0,
  quarantined: 0,
  state: "busy",
  ...overrides,
});

/** One `GET /slots` snapshot. */
const slots = (overrides = {}) => ({
  collected_at: COLLECTED_AT,
  pools: [pool()],
  assignments: [slot()],
  ...overrides,
});

/** A poll state, structurally what `useColonyPoll` publishes. */
function read(data = null, overrides = {}) {
  return {
    data,
    collectedAt: data ? data.collected_at : null,
    receivedAt: data ? NOW - 1_000 : null,
    loading: false,
    stale: false,
    offline: false,
    error: null,
    stopped: false,
    interval: INTERVAL,
    ...overrides,
  };
}

const renderView = (state, props = {}) =>
  renderToStaticMarkup(createElement(page.ColonySlotsView, { state, now: NOW, ...props }));
const renderSnapshot = (data, props = {}) =>
  renderToStaticMarkup(createElement(page.ColonySlotsSnapshot, { data, ...props }));

const stripTags = html => html.replace(/<[^>]*>/g, "").replace(/\s+/g, " ").trim();

/** The `<li data-colony-slot>` blocks of the grid, keyed by their stable slot key. */
function gridBlocks(markup) {
  return [...markup.matchAll(/<li[^>]*data-colony-slot="([^"]+)"[^>]*>([\s\S]*?)<\/li>/g)]
    .map(([, key, body]) => ({ key, body }));
}

/** The `<tr data-colony-slot>` blocks of the table, keyed by their stable slot key. */
function tableBlocks(markup) {
  return [...markup.matchAll(/<tr[^>]*data-colony-slot="([^"]+)"[^>]*>([\s\S]*?)<\/tr>/g)]
    .map(([, key, body]) => ({ key, body }));
}

const gridHeaders = body =>
  [...body.matchAll(/<dt>([\s\S]*?)<\/dt>/g)].map(([, text]) => stripTags(text));

const assignmentTable = markup =>
  /<table aria-label="Your running assignments table">[\s\S]*?<\/table>/.exec(markup)?.[0] ?? "";

const tableHeaders = markup =>
  [...markup.matchAll(/<th scope="col"[^>]*>([\s\S]*?)<\/th>/g)].map(([, text]) => stripTags(text));

const gridValues = body =>
  [...body.matchAll(/<dd>([\s\S]*?)<\/dd>/g)].map(([, value]) => stripTags(value));

const tableValues = (body, count) =>
  [...body.matchAll(/<td[^>]*>([\s\S]*?)<\/td>/g)]
    .slice(0, count).map(([, value]) => stripTags(value));

describe("colony data states", () => {
  it("shows the loading state before the first result", () => {
    const markup = renderView(read(null, { loading: true }));
    assert.match(markup, /aria-busy="true"/);
    assert.match(markup, /<strong>Loading colony data<\/strong>/);
    assert.match(markup, /Waiting for the first snapshot from the colony API\./);
    assert.doesNotMatch(markup, /Operational capacity|Your running assignments|Offline|Stale/);
  });

  it("says Offline when the API is unreachable and no snapshot is stored", () => {
    const markup = renderView(read(null, { offline: true, error: new Error("Failed to fetch") }));
    assert.match(markup, /<strong>Offline<\/strong>/);
    assert.match(markup, /could not be reached and no snapshot is stored/);
    assert.doesNotMatch(markup, /Operational capacity|Your running assignments|Loading colony data|Stale/);
  });

  it("keeps the last snapshot under a stale label when a refresh fails", () => {
    const data = slots();
    const markup = renderView(read(data, { stale: true, error: new Error("HTTP 503 internal") }));
    assert.match(markup, /Could not refresh\./);
    assert.match(markup, /class="badge warn"[^>]*>Stale</);
    assert.match(markup, /Operational capacity/);
    assert.match(markup, /Your running assignments/);
    assert.match(markup, /public_search/);
    assert.doesNotMatch(markup, /HTTP 503|internal/, "the failure detail is not rendered");
  });

  it("treats online empty assignments as an empty result, not an error", () => {
    const data = slots({ assignments: [], pools: [pool()] });
    const markup = renderView(read(data));
    assert.match(markup, /<strong>No running assignments<\/strong>/);
    assert.match(markup, /This account has no running colony assignments right now\./);
    assert.match(markup, /Updated just now/);
    assert.match(markup, /Operational capacity/);
    assert.match(markup, /pool-alpha/, "the pool aggregate is still shown");
    assert.doesNotMatch(markup, /role="alert"|Could not load|Offline|Stale/);
    assert.doesNotMatch(markup, /colony-assignment-grid|colony-assignments-table-wrap/);
  });
});

describe("operational pools", () => {
  it("labels an empty pool list Capacity unavailable, never idle workers", () => {
    const markup = renderSnapshot(slots({ pools: [], assignments: [] }));
    assert.match(markup, /<strong>Capacity unavailable<\/strong>/);
    assert.match(markup, /No runtime capacity has been reported\. This is not the same as idle workers\./);
    assert.doesNotMatch(markup, /<strong>Idle<\/strong>|class="badge[^>]*>Idle</);
    assert.doesNotMatch(stripTags(markup), /\d/, "an empty pool list reports no capacity figure");
  });

  it("hides the admin-only pool explanation from a null pool list and keeps assignments", () => {
    const data = slots({ pools: null, assignments: [slot({ pool: null, capability: "public_fetch" })] });
    const markup = renderSnapshot(data);
    assert.match(markup, /<strong>Capacity unavailable<\/strong>/);
    assert.match(markup, /console admin view/);
    assert.doesNotMatch(markup, /No runtime capacity/);
    assert.match(markup, /public_fetch/);
    assert.doesNotMatch(markup, /<th scope="col">Pool<\/th>|<dt>Pool<\/dt>/);
    assert.doesNotMatch(markup, /pool-alpha/);
    assert.doesNotMatch(markup, /\bnull\b/, "a null pool is absent, not printed");
  });

  it("renders each reported pool state with the shared labels, including Retired", () => {
    assert.equal(states.POOL_STATE_LABELS.offline, "Retired");
    const pools = [
      pool({ pool: "pool-idle", state: "idle", used: 0, foreground: 0, background: 0 }),
      pool({ pool: "pool-busy", state: "busy" }),
      pool({ pool: "pool-degraded", state: "degraded", quarantined: 1 }),
      pool({ pool: "pool-retired", state: "offline", capacity: 0, used: 0, foreground: 0 }),
    ];
    const markup = renderSnapshot(slots({ pools, assignments: [] }));
    assert.doesNotMatch(markup, /Capacity unavailable/);
    assert.match(markup, /pool-idle/);
    assert.match(markup, />Idle</);
    assert.match(markup, />Busy</);
    assert.match(markup, />Degraded</);
    assert.match(markup, />Retired</);
    assert.doesNotMatch(markup, />Offline</, "the offline pool state reads Retired");
    for (const header of ["Pool", "State", "In use", "Capacity", "Foreground", "Background", "Queued", "Quarantined"]) {
      assert.match(markup, new RegExp(`<th scope="col"[^>]*>${header}</th>`), `${header} header`);
    }
    assert.doesNotMatch(markup, /<a\b|<button\b|href=/, "a pool aggregate never offers a link or action");
  });

  it("caps the pool aggregate at the API's 32 rows", () => {
    const pools = Array.from({ length: 40 }, (_, index) =>
      pool({ pool: `pool-${String(index).padStart(2, "0")}`, state: "idle" }));
    const markup = renderSnapshot(slots({ pools, assignments: [] }));
    assert.match(markup, /pool-31/);
    assert.doesNotMatch(markup, /pool-32/, "the 33rd pool is not rendered");
  });

  it("keeps the pool section free of actions even when Details is supplied", () => {
    const markup = renderSnapshot(slots(), { onOpenSlot: () => {} });
    const start = markup.indexOf("Operational capacity");
    const end = markup.indexOf("Your running assignments");
    assert.notEqual(start, -1);
    assert.ok(end > start);
    const poolSection = markup.slice(start, end);
    assert.doesNotMatch(poolSection, /<a\b|<button\b|href=|Details/);
  });
});

describe("owned assignments", () => {
  it("hides the pool field and pool column for a Basic session", () => {
    const data = slots({ pools: null, assignments: [slot({ pool: null })] });
    const markup = renderSnapshot(data);
    assert.match(markup, /Assignment/);
    assert.match(markup, /public_search/);
    assert.match(markup, />Worker</);
    assert.match(markup, />Running</);
    assert.doesNotMatch(markup, /<th scope="col">Pool<\/th>/);
    assert.doesNotMatch(markup, /<dt>Pool<\/dt>/);
    assert.doesNotMatch(markup, /pool-alpha/);
  });

  it("shows the pool column and operational pools to an administrator", () => {
    const data = slots({
      pools: [pool({ pool: "pool-alpha", state: "busy" })],
      assignments: [slot({ pool: "pool-alpha" })],
    });
    const markup = renderSnapshot(data);
    assert.match(markup, /<th scope="col">Pool<\/th>/);
    assert.match(markup, /<dt>Pool<\/dt>/);
    assert.match(markup, /pool-alpha/);
    assert.match(markup, /Operational capacity/);
  });

  it("shows role, capability, started time and status text for each slot", () => {
    const startedAt = "2024-05-01T11:58:00Z";
    const data = slots({
      assignments: [slot({ role: "archivist", capability: "public_fetch", started_at: startedAt })],
    });
    const markup = renderSnapshot(data);
    assert.match(markup, />Archivist</);
    assert.match(markup, /public_fetch/);
    assert.match(markup, new RegExp(format.date.format(new Date(startedAt)).replace(/[.*+?^${}()|[\]\\]/g, "\\$&")));
    assert.match(markup, />Status<\/dt>\s*<dd>Running<\/dd>/);
    assert.equal(page.SLOT_STATUS_TEXT, "Running");
  });

  it("caps the owned assignments at 16 rows", () => {
    const assignments = Array.from({ length: 20 }, (_, index) => slot({
      mission_id: `mission-${String(index).padStart(2, "0")}`,
      assignment_id: `assignment-${String(index).padStart(2, "0")}`,
    }));
    const rows = page.assignmentRows(assignments);
    assert.equal(page.MAX_ASSIGNMENTS, 16);
    assert.equal(rows.length, 16);
    assert.equal(rows[0].assignmentId, "assignment-00");
    assert.equal(rows[15].assignmentId, "assignment-15");
    const markup = renderSnapshot(slots({ pools: null, assignments }));
    assert.equal(gridBlocks(markup).length, 16);
    assert.equal(tableBlocks(markup).length, 16);
    assert.match(markup, /assignment-15/);
    assert.doesNotMatch(markup, /assignment-16/);
  });

  it("offers Details only when a callback is supplied and calls it with the slot", () => {
    const data = slots();
    const without = renderSnapshot(data);
    assert.doesNotMatch(without, /<button\b|>Details<|Details for/);

    const withDetails = renderSnapshot(data, { onOpenSlot: () => {} });
    assert.equal((withDetails.match(/<button\b/g) ?? []).length, 2, "one Details button in each representation");
    assert.match(withDetails, new RegExp(`aria-label="Details for Worker assignment ${ASSIGN_A}"`));

    assert.equal(page.slotDetailsHandler(undefined, slot()), undefined);
    const received = [];
    const click = page.slotDetailsHandler(target => received.push(target), slot());
    assert.equal(typeof click, "function");
    click();
    assert.equal(received.length, 1);
    assert.deepEqual(received[0], slot());
  });

  it("fabricates no per-worker rows and no links", () => {
    const data = slots({
      pools: null,
      assignments: [slot({ role: "scout", capability: "public_search", pool: null })],
    });
    const markup = renderSnapshot(data);
    assert.equal(gridBlocks(markup).length, 1);
    assert.equal(tableBlocks(markup).length, 1);
    assert.doesNotMatch(markup, /<a\b|href=/);
    assert.doesNotMatch(markup, /worker/i, "only the role from the payload is shown");
    assert.doesNotMatch(markup, /Worker\s*\d|workers?\s*:/i);
  });
});

describe("grid and accessible table parity", () => {
  it("renders the same rows, fields, headers and status text in both views", () => {
    const startedA = "2024-05-01T11:58:00Z";
    const startedB = "2024-05-01T11:57:00Z";
    const assignments = [
      slot({ mission_id: MISSION_A, assignment_id: ASSIGN_A, role: "scout",
        capability: "public_search", started_at: startedA, pool: "pool-alpha" }),
      slot({ mission_id: MISSION_B, assignment_id: ASSIGN_B, role: "worker",
        capability: "public_fetch", started_at: startedB, pool: "pool-beta" }),
    ];
    const data = slots({ assignments });
    const markup = renderSnapshot(data, { onOpenSlot: () => {} });

    const grid = gridBlocks(markup);
    const table = tableBlocks(markup);
    const expectedKeys = [
      `${MISSION_A}:${ASSIGN_A}`,
      `${MISSION_B}:${ASSIGN_B}`,
    ];
    assert.deepEqual(grid.map(row => row.key), expectedKeys, "grid order follows the snapshot");
    assert.deepEqual(table.map(row => row.key), expectedKeys, "table order follows the snapshot");

    const headers = page.assignmentFields(true).map(field => field.header);
    assert.deepEqual(headers, ["Assignment", "Mission", "Role", "Capability", "Started", "Status", "Pool"]);
    assert.deepEqual(gridHeaders(grid[0].body), headers);
    const tHeaders = tableHeaders(assignmentTable(markup));
    assert.deepEqual(tHeaders, [...headers, "Actions"]);
    assert.doesNotMatch(markup, /<th\b(?![^>]*scope="col")/, "every table header has scope=col");

    for (let index = 0; index < expectedKeys.length; index += 1) {
      const gridValuesForRow = gridValues(grid[index].body);
      const tableValuesForRow = tableValues(table[index].body, headers.length);
      assert.deepEqual(gridValuesForRow, tableValuesForRow, `row ${index} agrees in both views`);
      assert.equal(gridValuesForRow[5], "Running");
    }
    assert.match(markup, new RegExp(`${format.date.format(new Date(startedA)).replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}`));
    assert.match(markup, new RegExp(`${format.date.format(new Date(startedB)).replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}`));

    assert.match(markup, /<ul class="colony-assignment-grid" aria-label="Your running assignments as cards">/);
    assert.match(markup, /<table aria-label="Your running assignments table">/);
    assert.match(markup, /<caption class="visually-hidden">Your running colony assignments<\/caption>/);
    assert.match(markup, new RegExp(`aria-label="Scout assignment ${ASSIGN_A}"`));
    assert.match(markup, new RegExp(`aria-label="Details for Scout assignment ${ASSIGN_A}"`));
    assert.doesNotMatch(markup, /href=|<a\b/);
  });

  it("keys rows by stable slot identities across polls", () => {
    const data = slots();
    const before = renderSnapshot(data, { onOpenSlot: () => {} });
    const after = renderSnapshot(slots({ assignments: [slot({ role: "verifier" })] }), { onOpenSlot: () => {} });
    assert.deepEqual(gridBlocks(after).map(row => row.key), gridBlocks(before).map(row => row.key));
    assert.deepEqual(tableBlocks(after).map(row => row.key), tableBlocks(before).map(row => row.key));
    assert.equal(page.slotKey(slot()), `${MISSION_A}:${ASSIGN_A}`);
    assert.equal((after.match(/<button\b/g) ?? []).length, 2, "controls remain present across a poll");

    const source = readFileSync(new URL("../src/pages/colony/index.tsx", import.meta.url), "utf8");
    assert.match(source, /key=\{row\.key\}/);
    for (const stealsFocus of [/\.focus\(/, /autoFocus/, /tabIndex/]) {
      assert.doesNotMatch(source, stealsFocus, "the page does not move focus");
    }
  });
});

describe("status announcements and keyboard structure", () => {
  it("mounts a polite status note before the snapshot and announces the summary once", () => {
    const loading = renderView(read(null, { loading: true }));
    assert.match(loading, /<p class="visually-hidden colony-status-note" role="status" aria-live="polite" aria-atomic="true"><\/p>/);
    const markup = renderView(read(slots()));
    assert.match(markup, /<p class="visually-hidden colony-status-note" role="status" aria-live="polite" aria-atomic="true">1 running assignment\. Pools: 1 Busy\.<\/p>/);
    const regions = [...markup.matchAll(/<p class="[^"]*colony-(?:freshness|status-note)[^"]*"[^>]*>([\s\S]*?)<\/p>/g)]
      .map(match => stripTags(match[1]));
    assert.deepEqual(regions, ["1 running assignment. Pools: 1 Busy.", "Updated just now"]);
    assert.equal(markup.match(/aria-live=/g)?.length ?? 0, 2);
    assert.doesNotMatch(markup, /role="alert"|aria-live="assertive"/);
  });

  it("keeps the summary stable across identical polls and changes it with status", () => {
    const base = slots();
    const same = slots({
      collected_at: "2024-05-01T11:59:59Z",
      assignments: [slot({ started_at: "2024-05-01T11:57:00Z" })],
    });
    assert.equal(page.colonySlotsSummary(base), "1 running assignment. Pools: 1 Busy.");
    assert.equal(page.colonySlotsSummary(same), page.colonySlotsSummary(base));
    assert.equal(page.colonySlotsSummary(slots({ assignments: [] })), "No running assignments. Pools: 1 Busy.");
    assert.equal(page.colonySlotsSummary(slots({ assignments: [slot(), slot({ assignment_id: ASSIGN_B })] })),
      "2 running assignments. Pools: 1 Busy.");
    assert.equal(page.colonySlotsSummary(slots({ pools: [] })), "1 running assignment. Capacity unavailable.");
    assert.equal(page.colonySlotsSummary(slots({ assignments: [], pools: [] })),
      "No running assignments. Capacity unavailable.");
    assert.equal(page.colonySlotsSummary(slots({ pools: null, assignments: [] })), "No running assignments.");
    assert.notEqual(page.colonySlotsSummary(slots({ pools: [pool({ state: "degraded" })] })),
      page.colonySlotsSummary(base));
  });

  it("gives every control an accessible name and a logical heading order", () => {
    const markup = renderView(read(slots()), { onOpenSlot: () => {} });
    assert.match(markup, /<h2>Operational capacity<\/h2>/);
    assert.match(markup, /<h2>Your running assignments<\/h2>/);
    assert.match(markup, /<section class="colony-assignment-view" aria-label="Assignment cards"><h3 class="colony-subhead">Grid<\/h3>/);
    assert.match(markup, /<section class="colony-assignment-view" aria-label="Assignment table"><h3 class="colony-subhead">Table<\/h3>/);
    const buttons = [...markup.matchAll(/<button\b[^>]*>[\s\S]*?<\/button>/g)].map(match => match[0]);
    assert.equal(buttons.length, 2);
    for (const button of buttons) {
      assert.match(button, /type="button"/);
      assert.match(button, /aria-label="Details for Worker assignment [^"]+"/);
    }
    assert.doesNotMatch(markup, /aria-current=|<a\b|tabindex="[1-9]/i);
  });
});

describe("access gate", () => {
  it("does not mount the poller or request slots when access denies", async () => {
    const accessCalls = [];
    await poll.loadColonyAccess(async path => {
      accessCalls.push(path);
      return { colony: false, missions: false, capacity: false };
    });
    assert.deepEqual(accessCalls, ["/colony/access"]);

    const calls = [];
    const request = path => { calls.push(path); return Promise.resolve({}); };
    const markup = renderToStaticMarkup(createElement(page.ColonyPage, {
      request, errors: () => {},
    }));
    assert.match(markup, /<h1>Colony<\/h1>/);
    assert.match(markup, /Colony unavailable/);
    assert.doesNotMatch(markup, /Loading colony data|Operational capacity|Your running assignments/);
    assert.deepEqual(calls, []);
    assert.equal(poll.colonyCapability({ kind: "slots" }), "colony");

    const source = readFileSync(new URL("../src/pages/colony/index.tsx", import.meta.url), "utf8");
    assert.match(source, /const granted = access\.access\?\.colony === true;/);
    assert.match(source, /granted\s*\n?\s*\? <ColonySlotsLive/);
    assert.match(source, /useColonyPoll\(\{ kind: "slots" \}, \{ request, onError: errors \}\)/);
  });

  it("mounts the slot poller once access grants colony", async () => {
    await poll.loadColonyAccess(async () => ({ colony: true, missions: true, capacity: false }));
    const calls = [];
    const request = path => { calls.push(path); return Promise.resolve({}); };
    const markup = renderToStaticMarkup(createElement(page.ColonyPage, {
      request, errors: () => {},
    }));
    assert.match(markup, /<h1>Colony<\/h1>/);
    assert.match(markup, /<strong>Loading colony data<\/strong>/);
    // SSR runs no effects; the loading state proves the gated poller is mounted.
    assert.deepEqual(calls, []);
  });
});
