// UP-61: mascots, moods, the hex cell and the Hive hero. mood.ts is imported as code (Node strips
// its types); the components and assets are checked as files.
import assert from "node:assert/strict";
import { readFileSync, readdirSync, statSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { describe, it } from "node:test";

import {
  ACCENTS, accentColor, BEE_STATES, cellLabel, EXCITED_FOR_MS, EYES, moodFor, normaliseState, stateLabel,
} from "../src/ui/mood.ts";

const root = fileURLToPath(new URL("..", import.meta.url));
const mascotDir = `${root}/src/assets/mascots`;
const mascots = readdirSync(mascotDir).filter((name) => name.endsWith(".svg"));
const read = (path) => readFileSync(`${root}/${path}`, "utf8");

describe("mood mapping", () => {
  const now = Date.parse("2026-12-15T12:00:00Z");

  it("maps every server state to its mood", () => {
    assert.equal(moodFor("idle", null, now), "happy");
    assert.equal(moodFor("running", null, now), "focused");
    assert.equal(moodFor("needs_you", null, now), "curious");
    assert.equal(moodFor("done", "2026-12-15T11:55:00Z", now), "excited");
  });

  it("settles a done bee back to happy after ten minutes", () => {
    assert.equal(moodFor("done", now - EXCITED_FOR_MS + 1, now), "excited");
    assert.equal(moodFor("done", now - EXCITED_FOR_MS, now), "happy");
    assert.equal(moodFor("done", new Date(now - 3_600_000), now), "happy");
  });

  it("keeps a done bee without a usable time excited", () => {
    assert.equal(moodFor("done", undefined, now), "excited");
    assert.equal(moodFor("done", "not a date", now), "excited");
  });

  it("treats unknown states as idle", () => {
    assert.equal(normaliseState("exploding"), "idle");
    assert.equal(normaliseState(undefined), "idle");
    assert.equal(moodFor(42, null, now), "happy");
  });

  it("labels every state in words", () => {
    assert.deepEqual(BEE_STATES.map(stateLabel), ["Idle", "Working", "Done", "Needs you"]);
    assert.equal(stateLabel("bogus"), "Idle");
  });

  it("has a distinct face for every mood", () => {
    assert.equal(new Set(Object.values(EYES)).size, 4);
  });
});

describe("hex cell accessible name", () => {
  it("says who, what and the line", () => {
    assert.equal(cellLabel("Scout", "running", "checking 3 car sites", 2),
      "Scout, working: checking 3 car sites. 2 automations");
  });
  it("drops empty parts and handles one automation", () => {
    assert.equal(cellLabel("Sentinel", "idle", "", 0), "Sentinel, idle");
    assert.equal(cellLabel("Sentinel", "needs_you", null, 1), "Sentinel, needs you. 1 automation");
    assert.equal(cellLabel("  ", "done"), "Unnamed bee, done");
    assert.equal(cellLabel("Scout", "idle", "", 0, "Scout role"), "Scout, Scout role, idle");
  });
});

describe("accents", () => {
  it("map only to existing tokens and fall back to honey", () => {
    for (const accent of ACCENTS) assert.match(accentColor(accent), /^var\(--/);
    assert.equal(accentColor("hotpink"), accentColor("honey"));
  });
});

describe("mascot files", () => {
  it("cover every brand role, including the new Planner", () => {
    for (const role of ["archivist", "coordinator", "planner", "scout", "sentinel", "speaker", "verifier", "worker"]) {
      assert.ok(mascots.includes(`${role}.svg`), `${role}.svg missing`);
    }
  });

  for (const name of mascots) {
    it(`${name} stays in the size budget and has a named visor with happy eyes`, () => {
      const svg = readFileSync(`${mascotDir}/${name}`, "utf8");
      assert.ok(svg.length <= 2048, `${name} is ${svg.length} bytes`);
      assert.match(svg, /<g id="visor">/);
      assert.ok(svg.includes(`id="eyes" fill="none" stroke="#fff1d2" stroke-width="4" d="${EYES.happy}"`),
        `${name}: eyes are not the happy default`);
    });
  }

  it("are all reachable from the Mascot component", () => {
    const source = read("src/ui/mascot.tsx");
    for (const name of mascots) assert.match(source, new RegExp(`assets/mascots/${name.replace(".", "\\.")}`));
  });
});

describe("hive hero", () => {
  it("is a WebP under 200 KB", () => {
    const path = `${root}/src/assets/hive-hero.webp`;
    assert.ok(statSync(path).size <= 200 * 1024);
    assert.equal(readFileSync(path).subarray(8, 12).toString("ascii"), "WEBP");
  });
});

describe("mascot art under the console's CSP (UP-67)", () => {
  it("never inlines SVG art as a data: URI, which default-src 'self' blocks", () => {
    const config = readFileSync(new URL("../vite.config.ts", import.meta.url), "utf8");
    assert.match(config, /assetsInlineLimit: \(file: string\) => \(file\.endsWith\("\.svg"\) \? false : undefined\)/);
  });
});

it("the image build uses the Vite config that keeps SVGs out of data URIs", () => {
  const dockerfile = readFileSync(new URL("../../deploy/Dockerfile", import.meta.url), "utf8");
  assert.match(dockerfile, /COPY [^\n]*web\/vite\.config\.ts/);
});

it("the Docker build context lets the Vite config through", () => {
  const ignore = readFileSync(new URL("../../.dockerignore", import.meta.url), "utf8");
  assert.match(ignore, /^!web\/vite\.config\.ts$/m);
});
