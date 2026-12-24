// Bee pages: the Bees menu lists each bee, and tool schemas and results turn into forms and lists.
// bee-console-view.ts is imported as code; the nav model loads through Vite's SSR loader. Every value is synthetic.
import assert from "node:assert/strict";
import { fileURLToPath } from "node:url";
import { after, before, describe, it } from "node:test";
import { createServer } from "vite";

import {
  decisionProblem, itemFacts, itemTitle, resultItems, resultView, runsWithoutInput, toolArguments, toolFields, toolLabel,
} from "../src/lib/bee-console-view.ts";

const root = fileURLToPath(new URL("..", import.meta.url));
let server;
let pages;

before(async () => {
  server = await createServer({ root, configFile: false, logLevel: "error", appType: "custom",
    server: { middlewareMode: true, ws: false }, optimizeDeps: { noDiscovery: true, include: [] } });
  pages = await server.ssrLoadModule("/src/shell/pages.tsx");
});
after(async () => { await server?.close(); });

const bees = [
  { id: "media", name: "Media", mascot: "worker", accent: "honey", enabled: true },
  { id: "kitchen", name: "Kitchen", mascot: "worker", accent: "honey", enabled: true },
  { id: "old", name: "Old", mascot: "bee", accent: "teal", enabled: false },
  { id: "pip", name: "Pip", mascot: "bee", accent: "honey", enabled: true, kind: "pet" },
];

describe("Bees menu", () => {
  it("lists every switched-on bee first, by name, then All bees", () => {
    const branch = pages.buildNav({ bees }).branches.find(item => item.id === "Bees");
    assert.equal(branch.label, "Bees");
    assert.deepEqual(branch.leaves.map(leaf => [leaf.id, leaf.label, leaf.to]), [
      ["bee:kitchen", "Kitchen", "/bees/kitchen"],
      ["bee:media", "Media", "/bees/media"],
      ["hive.bees", "All bees", "/hive/bees"],
      ["hive.bees.new", "New agent", "/hive/bees/new"],
      ["me.assistant", "My assistant", "/me/assistant"],
    ]);
    assert.equal(pages.buildNav({ bees }).branches[6].label, "Hive");
  });

  it("keeps pets out of the Bees menu and on their own entry", () => {
    const model = pages.buildNav({ bees });
    assert.ok(!model.branches.find(item => item.id === "Bees").leaves.some(leaf => leaf.id === "bee:pip"));
    assert.deepEqual(model.branches.find(item => item.id === "Pets").leaves.map(leaf => leaf.to), ["/hive/pets"]);
    assert.equal(pages.activeLeafId({ id: "hive.pet" }, { id: "pip" }), "hive.pets");
    const entry = pages.paletteEntries(undefined, { bees }).find(item => item.id === "bee:pip");
    assert.deepEqual([entry.to, entry.group], ["/hive/pets/pip", "Pets"]);
  });

  it("keeps the Bees menu away from a Basic session", () => {
    const basic = pages.buildNav({ admin: false, bees }).branches.find(item => item.id === "Bees");
    assert.deepEqual(basic.leaves.map(leaf => leaf.id), ["me.assistant"], "a Basic session sees only its own assistant");
    assert.ok(!pages.paletteEntries(undefined, { admin: false, bees }).some(entry => entry.id.startsWith("bee:")));
  });

  it("lights the bee's leaf on its page, its definition pages and the Home Assistant bee's pages", () => {
    const leaf = (id, params = {}) => pages.activeLeafId({ id }, params);
    assert.equal(leaf("bees.bee", { id: "media" }), "bee:media");
    assert.equal(leaf("bees.bee.tab", { id: "media", tab: "tools" }), "bee:media");
    assert.equal(leaf("hive.bee.edit", { id: "media" }), "bee:media");
    assert.equal(leaf("assistants.routing"), "bee:home-assistant");
    assert.equal(leaf("hive.bees"), "hive.bees");
    assert.equal(leaf("hive.bees.new"), "hive.bees.new");
  });

  it("finds each bee in the palette", () => {
    const entry = pages.paletteEntries(undefined, { bees }).find(item => item.id === "bee:media");
    assert.equal(entry.to, "/bees/media");
    assert.equal(entry.label, "Media bee");
  });
});

const seerrRequest = {
  type: "object", required: ["tmdb_id", "media_type"],
  properties: {
    tmdb_id: { type: "integer", minimum: 1, description: "The tmdb_id jellyseerr.search returned" },
    media_type: { enum: ["movie", "tv"], type: "string" },
    seasons: { anyOf: [{ type: "array", items: { type: "integer" } }, { const: "all", type: "string" }], default: "all" },
  },
};

describe("tool forms", () => {
  it("turns a schema into fields", () => {
    assert.deepEqual(toolFields(seerrRequest).map(field => [field.name, field.kind, field.required]), [
      ["tmdb_id", "integer", true], ["media_type", "choice", true], ["seasons", "choice", false],
    ]);
    assert.equal(toolFields({ properties: { q: { type: "string" } }, required: ["q"] })[0].label, "Search");
    assert.equal(toolFields({ properties: { days: { anyOf: [{ type: "integer" }, { type: "null" }], default: null } } })[0].kind, "integer");
  });

  it("sends typed arguments and leaves blanks to the tool's defaults", () => {
    const fields = toolFields(seerrRequest);
    assert.deepEqual(toolArguments(fields, { tmdb_id: "438631", media_type: "movie", seasons: "" }),
      { tmdb_id: 438631, media_type: "movie" });
    const list = toolFields({ properties: { seasons: { type: "array", items: { type: "integer" } } } });
    assert.deepEqual(toolArguments(list, { seasons: "1, 2" }), { seasons: [1, 2] });
  });

  it("runs a tool straight from a button only when nothing is required", () => {
    assert.equal(runsWithoutInput({ parameters: seerrRequest }), false);
    assert.equal(runsWithoutInput({ parameters: { properties: { days: { type: "integer", default: 3 } } } }), true);
  });
});

describe("tool results", () => {
  it("lists items under their own heading and keeps loose facts", () => {
    const view = resultView({ query: "dune", results: [{ title: "Dune", year: 2021, status: "available" }],
      note: "available means it is in the library" });
    assert.deepEqual(view.facts, [["Query", "dune"]]);
    assert.equal(view.sections[0].label, "Results");
    assert.equal(view.note, "available means it is in the library");
    assert.equal(itemTitle(view.sections[0].items[0]), "Dune");
    assert.deepEqual(itemFacts(view.sections[0].items[0]), [["Year", "2021"], ["Status", "available"]]);
    assert.deepEqual(resultItems({ recently_added: [{ name: "Bluey" }] }), [{ name: "Bluey" }]);
  });

  it("says why a call did not do what was asked", () => {
    assert.equal(decisionProblem({ status: "read", tool: "x", data: {} }), null);
    assert.equal(decisionProblem({ status: "applied", tool: "x", verified: true, data: {} }), null);
    assert.match(decisionProblem({ status: "denied", reason: "confirmation_required", tool: "x" }), /confirmation/);
    assert.equal(decisionProblem({ status: "read", tool: "x", verified: false, data: { message: "Connect PantryNanny" } }),
      "Connect PantryNanny");
    assert.match(decisionProblem({ status: "read", tool: "x", data: { outcome: "syndex_unavailable", message: "Down" } }), /Down/);
  });

  it("names tools the way a person reads them", () => {
    assert.equal(toolLabel("jellyseerr.search"), "Jellyseerr search");
    assert.equal(toolLabel("pantry.low_stock"), "Pantry low stock");
  });
});
