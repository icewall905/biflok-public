// UP-32: the model role map. Every payload is synthetic; nothing is fetched.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { describe, it } from "node:test";

const root = fileURLToPath(new URL("..", import.meta.url));
const roles = readFileSync(`${root}/src/settings/model-roles.ts`, "utf8");
const models = readFileSync(`${root}/src/settings/models.tsx`, "utf8");
const types = readFileSync(`${root}/src/lib/types.ts`, "utf8");

describe("the console's model role map", () => {
  it("reads the persisted roles and keeps the server's defaults as the reset target", () => {
    assert.match(roles, /role_endpoints/);
    assert.match(roles, /roleEndpointsPayload/);
  });

  it("takes the reset target from the server's reported defaults", () => {
    assert.match(models, /deployment_role_endpoints/);
    assert.match(models, /roleEntries\(models\.deployment_role_endpoints\)/);
  });

  it("offers only the two endpoints the server already keeps", () => {
    assert.match(roles, /\{ value: "primary"/);
    assert.match(roles, /\{ value: "fallback"/);
  });

  it("renders the role map from the models card", () => {
    assert.match(models, /<ModelRolesCard/);
  });

  it("types the map additively so an older server still parses", () => {
    assert.match(types, /role_endpoints\?:/);
    assert.match(types, /deployment_role_endpoints\?:/);
  });

  it("restates every saved model setting when only the role map changes", () => {
    // The settings route rebuilds the whole record from the PUT body, so a role save must
    // carry the household's timeout, tool, fallback and endpoint state unchanged.
    const payload = roles.slice(roles.indexOf("export function roleEndpointsPayload"));
    for (const field of ["primary", "fallback_mode", "fallback", "attempt_timeout",
      "tools_enabled", "tool_selection", "role_endpoints"]) {
      assert.match(payload, new RegExp(`\\b${field}:`), `the role save must carry ${field}`);
    }
    assert.match(payload, /models\.timeout_override/);
    assert.match(payload, /models\.tools_override/);
    assert.match(payload, /models\.tool_selection_override/);
    assert.match(payload, /models\.fallback_mode/);
    // A key change is never invented: the stored key stays when the URL is unchanged.
    assert.match(payload, /api_key: ""/);
    assert.match(payload, /remove_key: false/);
    assert.doesNotMatch(payload, /has_key/);
  });

  it("keys the models card on the saved roles so a role save cannot leave a stale draft", () => {
    assert.match(models, /<ModelsCard key=\{JSON\.stringify\(models\.role_endpoints\)\}/);
  });
});
