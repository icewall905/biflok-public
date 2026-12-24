// Settings › Tokens: the write checkbox is offered for full tokens only and shown
// as "writes allowed" only on full tokens that carry the flag. Fixtures are synthetic.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { after, before, describe, it } from "node:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { createServer } from "vite";

const root = fileURLToPath(new URL("..", import.meta.url));
let server;
let tokens;

before(async () => {
  server = await createServer({
    root,
    configFile: false,
    logLevel: "error",
    appType: "custom",
    server: { middlewareMode: true, ws: false },
    optimizeDeps: { noDiscovery: true, include: [] },
  });
  tokens = await server.ssrLoadModule("/src/settings/tokens.tsx");
});

after(async () => {
  await server.close();
});

const base = {
  id: 1,
  person_key: null,
  created_by: "admin",
  created_at: "2026-01-01T00:00:00Z",
  last_used_at: null,
  revoked_at: null,
};

describe("token writes checkbox", () => {
  it("labels scopes and shows writes allowed only on full write tokens", () => {
    assert.equal(tokens.tokenScopeLabel("full"), "Full access");
    assert.equal(tokens.tokenScopeLabel("limited"), "Limited to one person");
    const markup = renderToStaticMarkup(createElement(tokens.TokensCard, {
      initial: [
        { ...base, id: 1, name: "Full writer", scope: "full", can_write: true },
        { ...base, id: 2, name: "Limited reader", scope: "limited", person_key: "alice", can_write: false },
      ],
      user: { username: "admin", role: "admin" },
    }));
    assert.match(markup, /Full writer/);
    assert.match(markup, /Limited reader/);
    assert.equal(markup.match(/writes allowed/g)?.length, 1);
    assert.doesNotMatch(markup, /Allow writes/);
  });

  it("renders the checkbox only for full tokens and sends can_write", () => {
    const source = readFileSync(new URL("../src/settings/tokens.tsx", import.meta.url), "utf8");
    assert.match(source, /scope === "full" && <Checkbox label="Allow writes"/);
    assert.match(source, /if \(next !== "full"\) setAllowWrites\(false\)/);
    assert.match(source, /can_write: scope === "full" && allowWrites/);
    assert.match(source, /token\.scope === "full" && token\.can_write \? " · writes allowed"/);
  });
});
