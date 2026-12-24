import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { describe, it } from "node:test";

const root = fileURLToPath(new URL("..", import.meta.url));
const models = readFileSync(`${root}/src/settings/models.tsx`, "utf8");
const types = readFileSync(`${root}/src/lib/types.ts`, "utf8");
const chat = readFileSync(`${root}/src/chat/use-chat.ts`, "utf8");

describe("the decaying tool selection setting", () => {
  it("offers decay as a separate console choice", () => {
    assert.match(models, /\{ value: "decay", label: "Keywords \+ 5-turn decay" \}/);
    assert.match(models, /toolSelectionLabel\(saved\.deployment_tool_selection\)/);
    assert.match(models, /Decay keeps keyword-matched tools for five more turns/);
  });

  it("keeps the setting type in step with the server", () => {
    assert.match(types, /tool_selection: "keywords" \| "all" \| "decay"/);
    assert.match(types, /tool_selection_override: "keywords" \| "all" \| "decay" \| null/);
    assert.match(types, /deployment_tool_selection: "keywords" \| "all" \| "decay"/);
  });

  it("isolates console leases by chat and resets the ID on Restart", () => {
    assert.match(chat, /endpoint === "\/me\/chat" \|\| endpoint === "\/test"/);
    assert.match(chat, /conversation\.current = null/);
    assert.match(chat, /crypto\.randomUUID\(\)/);
    assert.match(chat, /conversation_id: session\.id/);
  });
});
