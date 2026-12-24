// Research search settings helpers: the summary line and the engine filter.
import assert from "node:assert/strict";
import { after, before, describe, it } from "node:test";
import { fileURLToPath } from "node:url";
import { createServer } from "vite";

const root = fileURLToPath(new URL("..", import.meta.url));
let server;
let lib;
before(async () => {
  server = await createServer({ root, configFile: false, logLevel: "error", appType: "custom",
    server: { middlewareMode: true, ws: false }, optimizeDeps: { noDiscovery: true, include: [] } });
  lib = await server.ssrLoadModule("/src/lib/hive-research.ts");
});
after(async () => { await server.close(); });

describe("research search settings", () => {
  it("summarises the saved settings in one line", () => {
    assert.equal(lib.searchSummary({ engines: [], categories: [], language: null, safesearch: 1 }),
      "SearXNG's default engines · SearXNG's default · safe search moderate");
    assert.equal(lib.searchSummary({ engines: ["duckduckgo", "arxiv"], categories: ["science"], language: "da", safesearch: 0 }),
      "duckduckgo, arxiv in science · Danish · safe search off");
  });
  it("filters engines by name or category", () => {
    const engines = [{ name: "arxiv", categories: ["science"] }, { name: "bing news", categories: ["news"] }];
    assert.deepEqual(lib.filterEngines(engines, "SCI").map(item => item.name), ["arxiv"]);
    assert.deepEqual(lib.filterEngines(engines, "bing").map(item => item.name), ["bing news"]);
    assert.equal(lib.filterEngines(engines, " ").length, 2);
  });
});
