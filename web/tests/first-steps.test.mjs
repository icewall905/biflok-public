// First steps: the order in which a new installation is connected, and pages that exist.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { describe, it } from "node:test";

import { firstSteps } from "../src/lib/first-steps.ts";

const check = (id, state) => ({ id, state, detail: null });

describe("first steps", () => {
  it("lists the essentials first and leaves out what the server did not check", () => {
    const steps = firstSteps([check("home.assistant", "off"), check("model.primary", "up"), check("lab.mcp", "off")]);
    assert.deepEqual(steps.map(step => [step.id, step.state, step.needed]),
      [["model.primary", "up", true], ["home.assistant", "off", true]]);
  });

  it("sends people to settings pages that exist", () => {
    const pages = readFileSync(new URL("../src/settings/index.tsx", import.meta.url), "utf8");
    for (const { path } of firstSteps(["model.primary", "model.fallback", "home.assistant", "voice.stt", "voice.tts",
      "messaging.matrix"].map(id => check(id, "off")))) {
      assert.ok(pages.includes(`case "${path.replace("/settings/", "")}"`), path);
    }
  });
});
