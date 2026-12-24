// The server's Content-Security-Policy allows images from the site itself, not data: URLs, so a
// data: image in the stylesheet is silently left out by the browser.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { it } from "node:test";

it("the stylesheet has no data: images, which the security policy blocks", () => {
  const css = readFileSync(new URL("../src/style.css", import.meta.url), "utf8");
  assert.doesNotMatch(css, /url\(\s*["']?data:/i);
  for (const [, path] of css.matchAll(/--comb-texture: url\("\.\/([^"]+)"\)/g)) {
    assert.match(readFileSync(new URL(`../src/${path}`, import.meta.url), "utf8"), /^<svg /);
  }
});

it("the page texture is set on :root after the :root background, which would otherwise reset it", () => {
  const css = readFileSync(new URL("../src/style.css", import.meta.url), "utf8");
  const texture = css.indexOf(":root { background-image: var(--comb-texture); }");
  assert.ok(texture > 0);
  assert.ok(texture > css.search(/^:root \{[^}]*\bbackground: var\(--bg\)/m));
});
