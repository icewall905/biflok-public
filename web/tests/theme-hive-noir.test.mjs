// W2-60 / W2-65: the Hive Noir theme keeps AA contrast, gives hex shapes a gold edge, and every
// avatar in the library exists on disk with a valid bees.avatar id.
import assert from "node:assert/strict";
import { existsSync, readFileSync } from "node:fs";
import { describe, it } from "node:test";

const css = readFileSync(new URL("../src/style.css", import.meta.url), "utf8");
const lib = readFileSync(new URL("../src/ui/avatar-library.ts", import.meta.url), "utf8");

function lum(hex) {
  const c = [0, 2, 4].map(i => parseInt(hex.slice(1 + i, 3 + i), 16) / 255)
    .map(x => (x <= 0.03928 ? x / 12.92 : ((x + 0.055) / 1.055) ** 2.4));
  return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2];
}
const ratio = (a, b) => { const [x, y] = [lum(a), lum(b)].sort((p, q) => q - p); return (x + 0.05) / (y + 0.05); };
function token(name) {
  const dark = css.slice(0, css.indexOf(':root[data-theme="light"]'));
  const match = dark.match(new RegExp(`--${name}: (?:var\\(--[a-z-]+, )?(#[0-9A-Fa-f]{6})`));
  assert.ok(match, `token --${name}`);
  return match[1];
}

describe("Hive Noir theme", () => {
  it("keeps text and status colours at WCAG AA on every dark surface", () => {
    for (const surface of ["bg", "surface", "raised", "field"]) {
      for (const fg of ["text", "muted", "faint", "accent", "ok", "bad", "warn", "focus"]) {
        assert.ok(ratio(token(fg), token(surface)) >= 4.5, `${fg} on ${surface}`);
      }
    }
    assert.ok(ratio(token("accent-ink"), token("accent")) >= 4.5, "button text on honey");
  });

  it("draws portraits with the gold edge", () => {
    assert.match(css, /--gold-edge: linear-gradient/);
    assert.match(css, /\.bee-portrait \{[^}]*background: var\(--gold-edge\)/);
  });
});

describe("avatar library", () => {
  const ids = [...lib.matchAll(/\{ id: "([^"]+)"/g)].map(m => m[1]);
  it("has a file and a valid id for every portrait", () => {
    assert.ok(ids.length >= 200);
    assert.equal(new Set(ids).size, ids.length);
    for (const id of ids) {
      assert.match(id, /^[a-z0-9][a-z0-9-]{0,63}$/);
      assert.ok(existsSync(new URL(`../public/avatars/bees/${id}.webp`, import.meta.url)), id);
    }
  });
  it("points every default at a real portrait", () => {
    const block = lib.slice(lib.indexOf("DEFAULT_AVATARS"), lib.indexOf("};", lib.indexOf("DEFAULT_AVATARS")));
    for (const [, id] of block.matchAll(/: "([^"]+)"/g)) assert.ok(ids.includes(id), id);
  });
});

describe("honeycomb primitives (W2-61)", () => {
  const hex = readFileSync(new URL("../src/ui/hex.tsx", import.meta.url), "utf8");
  it("exports the loader, dot, divider and progress with text for screen readers", () => {
    for (const name of ["HexLoader", "HexDot", "HexDivider", "HexProgress"]) assert.match(hex, new RegExp(`export function ${name}`));
    assert.match(hex, /aria-label=\{`\$\{label\}: \$\{value\} of \$\{max\}`\}/);
  });
  it("stops the loader under reduced motion and uses tokens only", () => {
    assert.match(css, /prefers-reduced-motion: reduce\) \{ \.hex-loader i \{ animation: none !important; \}/);
    const block = css.slice(css.indexOf("/* ── Honeycomb primitives (W2-61)"));
    assert.doesNotMatch(block.replace(/var\(--[a-z-]+\)/g, "").replace(/rgba\([^)]*\)/g, ""), /#[0-9A-Fa-f]{6}\b/);
  });
});
