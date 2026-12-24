// HB-32: HealthHub and Life Hub account kinds (08 §8.5), Hale's dashboard (08 §8.4) and the
// bee page's Health links. Every value is synthetic; no request leaves the process.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { after, before, describe, it } from "node:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { createServer } from "vite";

globalThis.location ??= { hash: "", search: "", protocol: "http:" };
globalThis.window ??= { addEventListener() {}, removeEventListener() {} };

const root = fileURLToPath(new URL("..", import.meta.url));
const read = (path) => readFileSync(`${root}/${path}`, "utf8");
const pending = () => new Promise(() => {});

let server;
let accounts;
let dashboards;
let locale;

before(async () => {
  server = await createServer({
    root, configFile: false, logLevel: "error", appType: "custom",
    server: { middlewareMode: true, ws: false }, optimizeDeps: { noDiscovery: true, include: [] },
  });
  accounts = await server.ssrLoadModule("/src/pages/connections/accounts.tsx");
  dashboards = await server.ssrLoadModule("/src/pages/bees/dashboards.tsx");
  locale = await server.ssrLoadModule("/src/lib/locale.ts");
});

after(async () => { await server?.close(); });

const account = (kind, over = {}) => ({
  id: 9, person_key: "p1", kind, label: kind === "healthhub" ? "Health" : "Life Hub",
  config: { url: kind === "healthhub" ? "https://health.example.org" : "https://life.example.org/mcp" },
  configured: true, enabled: true, verified_at: null,
  created_at: "2026-12-01T00:00:00Z", updated_at: "2026-12-01T00:00:00Z", ...over,
});

describe("HealthHub and Life Hub connected accounts (08 §8.5)", () => {
  it("offers both kinds with their labels, blurbs, URL examples and secret labels", () => {
    const source = read("src/pages/connections/accounts.tsx");
    for (const marker of [
      'healthhub: { label: "HealthHub", secret: "Agent token", host: false,',
      'blurb: "Your HealthHub dashboard. Hale reads and logs through it."',
      'lifehub_mcp: { label: "Life Hub", secret: "MCP token", host: false,',
      'healthhub: "https://health.example.org"',
      'lifehub_mcp: "https://life.example.org/mcp"',
      '"pantrynanny", "healthhub", "lifehub_mcp", "ntfy"',
      '"pantrynanny", "healthhub", "lifehub_mcp", "ntfy", "gotify"',
    ]) assert.ok(source.includes(marker), marker);
    const html = renderToStaticMarkup(createElement(accounts.AccountsPage, {
      request: pending, errors: () => {},
    }));
    assert.match(html, /HealthHub/);
    assert.match(html, /Life Hub/);
  });

  it("maps the draft to a URL-only config and validates the URL before saving", () => {
    const health = accounts.draftOf(account("healthhub"));
    assert.equal(health.kind, "healthhub");
    assert.equal(health.url, "https://health.example.org");
    assert.equal(health.secret, "", "the secret is never echoed into the form");
    assert.deepEqual(accounts.configOf(health), { url: "https://health.example.org" });
    const life = accounts.draftOf(account("lifehub_mcp"));
    assert.deepEqual(accounts.configOf(life), { url: "https://life.example.org/mcp" });

    const good = { ...accounts.blank, kind: "healthhub", label: "Health", url: "https://health.example.org" };
    assert.equal(accounts.validateAccountDraft(good), null);
    assert.match(accounts.validateAccountDraft({ ...good, url: "" }),
      /A HealthHub account needs its URL, including http:\/\/ or https:\/\/\./);
    assert.match(accounts.validateAccountDraft({ ...good, url: "health.example.org" }),
      /The URL must start with http:\/\/ or https:\/\/\./);
    assert.match(accounts.validateAccountDraft({ ...good, kind: "lifehub_mcp", label: "Life Hub", url: "" }),
      /A Life Hub account needs its URL/);
    const leftovers = accounts.configOf({ ...good, host: "imap.example.test", username: "hugo" });
    assert.deepEqual(leftovers, { url: "https://health.example.org" }, "health accounts keep only their URL");
  });

  it("tests and deletes through the existing accounts API and shows subject and scopes", () => {
    const source = read("src/pages/connections/accounts.tsx");
    assert.match(source, /request<TestResult>\(`\/me\/accounts\/\$\{account\.id\}\/test`, \{\}\)/);
    assert.match(source, /request<Account>\(`\/me\/accounts\/\$\{editing\}`, body, "PUT"\)/);
    assert.match(source, /request\(`\/me\/accounts\/\$\{account\.id\}`, \{\}, "DELETE"\)/);
    assert.equal(accounts.testResultText({ label: "Health" }, { ok: true, message: "Connected to HealthHub." }),
      "Health: Connected to HealthHub.");
    assert.equal(accounts.testResultText({ label: "Health" }, {
      ok: true, message: "Connected to HealthHub.", subject: "@me:example.org", scopes: ["read", "write"],
    }), "Health: Connected to HealthHub. Subject @me:example.org. Scopes: read, write.");
    assert.match(source, /label=\{HEALTH_KINDS\.has\(draft\.kind\) \? info\.secret : "Secret"\}/);
    assert.match(source, /!HEALTH_KINDS\.has\(draft\.kind\) && <TextField/);
  });
});

const healthBee = {
  id: "health", name: "Hale", role: "keeper", mascot: "keeper", accent: "teal", description: "", skills: [],
  prompt: "", model_role: "primary", tool_grants: [], enabled: true, tool_pack: "health", rev: 1,
};
const healthTool = (id, access = "read") => ({
  id, description: id, access, confirmation: false,
  page_action: access === "write", parameters: { type: "object", properties: {} },
});
const healthConsole = {
  bee: "health", enabled: true, grants: ["health.*"], chat: "/hive/bees/health/chat", house: null,
  tools: [
    "health.profile_get", "health.day_log", "health.weight_trend", "health.training_load", "health.board",
  ].map(id => healthTool(id)).concat(["health.weight_log", "health.manual_entry"].map(id => healthTool(id, "write"))),
};

describe("Hale's bee dashboard and page actions (08 §8.4)", () => {
  it("renders the health panels, Health page links and Hale's questions", () => {
    const html = renderToStaticMarkup(createElement(dashboards.BeeDashboard, {
      request: pending, bee: healthBee, console: healthConsole, ask: () => {}, reloadConsole: () => {},
    }));
    for (const text of ["Health at a glance", "Today", "Weight trend", "Training load", "Week board",
      "Health page", "Health overview", "Connected accounts", "Ask Hale", "How am I doing this week?"]) {
      assert.match(html, new RegExp(text.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")), text);
    }
    assert.match(html, /href="#\/health"/);
    assert.match(html, /href="#\/me\/accounts"/);
  });

  it("reads overview and routines, links the Health page and offers a dry run", () => {
    const source = read("src/pages/bees/dashboards.tsx");
    for (const marker of [
      'probe="health.profile_get" service="HealthHub"',
      'tool="health.day_log"', 'tool="health.weight_trend"', 'tool="health.training_load"', 'tool="health.board"',
      'request<HealthOverview>("/health/overview")', 'request<HealthRoutine[]>("/health/routines")',
      'request<RoutineRunResult>(`/health/routines/${encodeURIComponent(routine)}/run`, { dry_run: true })',
      'formatNextDue({ next_due: item.next_due, enabled: item.enabled })',
      'formatDateTime(row.last_run_at)', 'routineStatusLabel(item.last_status)',
      'overview.profile.healthhub_subject', 'overview.profile.partner_person_key', 'overview.profile.matrix_room',
      'health: HealthDashboard', 'health: HEALTH_ASKS.en',
    ]) assert.ok(source.includes(marker), marker);
  });

  it("uses the English or Danish asks from the household locale", () => {
    assert.deepEqual(dashboards.chatAsks(healthBee), [
      "How am I doing this week?", "Log breakfast: …", "Plan dinners for next week", "What should I train today?",
    ]);
    locale.setLocale({ region: "da-DK" });
    try {
      assert.deepEqual(dashboards.chatAsks(healthBee), [
        "Hvordan har jeg det denne uge?", "Log morgenmad: …", "Planlæg aftensmad til næste uge", "Hvad skal jeg træne i dag?",
      ]);
      const html = renderToStaticMarkup(createElement(dashboards.BeeDashboard, {
        request: pending, bee: healthBee, console: healthConsole, ask: () => {}, reloadConsole: () => {},
      }));
      assert.match(html, /Hvordan har jeg det denne uge\?/);
    } finally {
      locale.setLocale({ region: "en-DK" });
    }
  });

  it("adds HealthHub, Life Hub and Health page links to the bee's Setup connections", () => {
    const source = read("src/pages/bees/page.tsx");
    assert.match(source, /health: \[\s*\["\/me\/accounts", "HealthHub", "Your HealthHub agent account, where Hale reads and logs\."\],\s*\["\/me\/accounts", "Life Hub", "Your Life Hub read-only MCP account\."\],\s*\["\/health", "Health page", "Your health overview, routines and chat with Hale\."\],/);
    const records = source.slice(source.indexOf('const CONNECTIONS'), source.indexOf('function BeeSetup'));
    for (const key of ["home-assistant", "home", "media", "kitchen", "homelab", "sentinel", "planner", "archivist", "scout", "desktop", "coordinator"]) {
      assert.match(records, new RegExp(`(^|\\n)\\s*"?${key}"?:`), `other bee ${key} kept`);
    }
  });
});
