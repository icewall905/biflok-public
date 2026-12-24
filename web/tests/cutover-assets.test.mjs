// Cutover-candidate web metadata and asset names: Biflok canonical paths, preserved PWA identity.
import assert from "node:assert/strict";
import { existsSync, readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { describe, it } from "node:test";

const root = fileURLToPath(new URL("..", import.meta.url));
const read = path => readFileSync(`${root}/${path}`, "utf8");

describe("Biflok cutover web assets", () => {
  it("uses the Biflok package name and preserves the PWA install identity", () => {
    const pkg = JSON.parse(read("package.json"));
    assert.equal(pkg.name, "biflok-console");
    const manifest = JSON.parse(read("public/manifest.webmanifest"));
    assert.equal(manifest.id, "/");
    assert.equal(manifest.start_url, "/");
    assert.equal(manifest.scope, "/");
    assert.equal(manifest.name, "Biflok");
    assert.equal(manifest.short_name, "Biflok");
    assert.deepEqual(manifest.icons.map(icon => icon.src), [
      "/icon-192.png", "/icon-512.png", "/icon-maskable-192.png", "/icon-maskable-512.png",
    ]);
    assert.match(read("index.html"), /<title>Biflok<\/title>/);
  });

  it("uses the Biflok worklet, CSS variables and mark asset", () => {
    const voice = read("src/chat/voice.ts");
    assert.match(voice, /class BiflokCapture extends AudioWorkletProcessor/);
    assert.match(voice, /registerProcessor\("biflok-capture", BiflokCapture\)/);
    assert.match(voice, /new AudioWorkletNode\(context, "biflok-capture"\)/);
    assert.doesNotMatch(voice, /retinue-capture|RetinueCapture/);
    const css = read("src/style.css");
    assert.match(css, /--biflok-honey:/);
    assert.match(css, /--biflok-bronze:/);
    assert.match(css, /--biflok-teal:/);
    assert.match(css, /--biflok-hive:/);
    assert.match(css, /--biflok-cream:/);
    assert.doesNotMatch(css, /--bifolk-/);
    assert.match(read("src/shell/brand.tsx"), /biflok-mark-simple\.svg/);
    assert.equal(existsSync(`${root}/src/assets/biflok-mark-simple.svg`), true);
    assert.equal(existsSync(`${root}/src/assets/bifolk-mark-simple.svg`), false);
  });

  it("uses Biflok export names and HA settings compatibility reads", () => {
    const turns = read("src/monitor/turns.tsx");
    assert.match(turns, /downloadCsv\("biflok-turns"/);
    const detail = read("src/monitor/turn-detail.tsx");
    assert.match(detail, /biflok-turn-\$\{id\}\.json/);
    const evaluation = read("src/monitor/evaluation.tsx");
    assert.match(evaluation, /biflok-evaluation\.json/);
    const queue = read("src/monitor/queue.tsx");
    assert.match(queue, /name: "biflok-jobs"/);
    const person = read("src/pages/people/person.tsx");
    assert.match(person, /download=\{`\$\{expected\}-biflok\.json`\}/);
    const ha = read("src/settings/home-assistant.tsx");
    assert.match(ha, /view\.biflok\.api_key/);
    assert.doesNotMatch(ha, /view\.retinue|\?\? view/);
    assert.match(ha, /biflok-home-assistant-\{version\}\.zip/);
    assert.match(ha, /custom_components\/biflok/);
    assert.match(ha, /github\.com\/example\/biflok-home-assistant/);
    const types = read("src/lib/types.ts");
    assert.match(types, /biflok: \{ api_key: string; tools_enabled: boolean \};/);
    assert.doesNotMatch(types, /^\s*retinue:/m);
    const tools = read("src/settings/tools.tsx");
    assert.match(tools, /overview\.value\.biflok/);
    assert.doesNotMatch(tools, /retinue/);
  });
});
