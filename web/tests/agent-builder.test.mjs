// W2-03 agent builder: pure helpers, and the panels' contract with the wave-2 routes.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { after, before, describe, it } from "node:test";
import { createServer } from "vite";

const root = fileURLToPath(new URL("..", import.meta.url));
let server;
let lib;
before(async () => {
  server = await createServer({ root, configFile: false, logLevel: "error", appType: "custom",
    server: { middlewareMode: true, ws: false }, optimizeDeps: { noDiscovery: true, include: [] } });
  lib = await server.ssrLoadModule("/src/lib/agent-builder.ts");
});
after(async () => { await server.close(); });

describe("agent builder", () => {
  it("turns a description into a starter prompt", () => {
    const prompt = lib.promptFromDescription("  tracks the  freezer ");
    assert.match(prompt, /Your job: tracks the freezer/);
    assert.equal(lib.promptFromDescription("   "), "");
  });
  it("labels test calls that never ran as would-call", () => {
    assert.equal(lib.callLine({ tool: "ha.call_service", arguments: { entity: "light.office" }, executed: false }),
      'Would call ha.call_service (entity: "light.office")');
    assert.equal(lib.callLine({ tool: "web_search", arguments: {}, executed: true }), "Called web_search");
  });
  it("lists only pack grants the bee doesn't already have", () => {
    assert.deepEqual(lib.packOnlyGrants({ grants: ["a", "b"] }, ["b"]), ["a"]);
    assert.deepEqual(lib.packOnlyGrants(undefined, []), []);
  });
  it("uses the wave-2 routes and the dry-run preview", () => {
    const source = readFileSync(new URL("../src/lib/agent-builder.ts", import.meta.url), "utf8");
    for (const route of ["/hive/packs", "/hive/roles", "/hive/bees/preview", "/hive/bees/try", "/reset`"]) {
      assert.ok(source.includes(route), route);
    }
    const page = readFileSync(new URL("../src/pages/hive/bees/new.tsx", import.meta.url), "utf8");
    assert.match(page, /<DraftCheck request=\{request\} draft=\{draft\} \/>/);
    assert.match(page, /<TryPanel request=\{request\} target=\{draft \? \{ draft \} : null\} \/>/);
  });
});
