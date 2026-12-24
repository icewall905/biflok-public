// The topbar crumb is the page title. It must wrap between crumbs, never inside a word: an
// inline-flex crumb with `overflow-wrap: anywhere` split "Automations" into "Automatio / n / s"
// in Firefox even with the whole bar free.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { describe, it } from "node:test";

const css = readFileSync(new URL("../src/style.css", import.meta.url), "utf8");

/** The declarations of the rule that starts a line with exactly this selector. */
function declarationsOf(selector) {
  const start = css.indexOf(`\n${selector} {`);
  assert.notEqual(start, -1, `${selector} exists`);
  const open = css.indexOf("{", start);
  const close = css.indexOf("}", open);
  const parts = css.slice(open + 1, close).split(";").map(part => part.trim()).filter(Boolean);
  return new Map(parts.map(part => [part.slice(0, part.indexOf(":")).trim(), part.slice(part.indexOf(":") + 1).trim()]));
}

describe("topbar page title", () => {
  it("lays each crumb out as plain block text so its words stay whole", () => {
    assert.equal(declarationsOf(".breadcrumb li").get("display"), "block",
      "a crumb box that shrinks to its own inline size let browsers break inside a word");
  });

  it("never lets a crumb break inside a word", () => {
    const crumbRules = [...css.matchAll(/\.breadcrumb[^{]*\{([^}]*)\}/g)].map(([, body]) => body);
    assert.ok(crumbRules.length > 0);
    for (const body of crumbRules) {
      assert.doesNotMatch(body, /overflow-wrap|word-break/,
        "anywhere/break-all on a crumb splits labels mid-word even when the bar has room");
    }
  });

  it("wraps the trail between crumbs", () => {
    assert.equal(declarationsOf(".breadcrumb ol").get("flex-wrap"), "wrap");
  });

  it("trails the separator on the crumb it follows", () => {
    assert.equal(declarationsOf(".breadcrumb li:not(:last-child)::after").get("content"), '"›"');
    assert.ok(!css.includes(".breadcrumb li + li::before"),
      "a leading separator would start the next line with the wrapped crumb");
  });
});
