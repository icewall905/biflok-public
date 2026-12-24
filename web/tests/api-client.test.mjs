// The admin API client: a dropped connection on a read is retried once; a write never is.
import assert from "node:assert/strict";
import { after, before, describe, it } from "node:test";
import { fileURLToPath } from "node:url";
import { createServer } from "vite";

const root = fileURLToPath(new URL("..", import.meta.url));
let server;
let lib;
const realFetch = globalThis.fetch;
before(async () => {
  server = await createServer({ root, configFile: false, logLevel: "error", appType: "custom",
    server: { middlewareMode: true, ws: false }, optimizeDeps: { noDiscovery: true, include: [] } });
  lib = await server.ssrLoadModule("/src/lib/api.ts");
});
after(async () => { globalThis.fetch = realFetch; await server.close(); });

const dropped = () => new TypeError("NetworkError when attempting to fetch resource.");
const ok = body => new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } });

describe("api client", () => {
  it("retries a read once when the connection drops", async () => {
    let calls = 0;
    globalThis.fetch = async () => { calls += 1; if (calls === 1) throw dropped(); return ok({ fine: true }); };
    assert.deepEqual(await lib.api("/thing"), { fine: true });
    assert.equal(calls, 2);
  });
  it("gives a readable error when the retry fails too", async () => {
    let calls = 0;
    globalThis.fetch = async () => { calls += 1; throw dropped(); };
    await assert.rejects(lib.api("/thing"), error => error.status === 0 && error.message === lib.UNREACHABLE);
    assert.equal(calls, 2);
  });
  it("never retries a write", async () => {
    let calls = 0;
    globalThis.fetch = async () => { calls += 1; throw dropped(); };
    await assert.rejects(lib.api("/thing", { a: 1 }), error => error.message === lib.UNREACHABLE);
    assert.equal(calls, 1);
  });
});
