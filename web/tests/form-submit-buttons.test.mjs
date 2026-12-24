// Guard: <Button> defaults to type="button", so a form's submit button must say type="submit"
// (or handle onClick itself). Without it the button silently does nothing.
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync, readdirSync, statSync } from "node:fs";
import { join } from "node:path";

const root = new URL("../src", import.meta.url).pathname;

function files(dir) {
  return readdirSync(dir).flatMap(name => {
    const path = join(dir, name);
    return statSync(path).isDirectory() ? files(path) : path.endsWith(".tsx") ? [path] : [];
  });
}

// The opening tag's text, from "<Button" to the ">" that closes it outside any {...}.
function openingTag(source, start) {
  let depth = 0;
  for (let i = start; i < source.length; i += 1) {
    const ch = source[i];
    if (ch === "{") depth += 1;
    else if (ch === "}") depth -= 1;
    else if (ch === ">" && depth === 0) return source.slice(start, i + 1);
  }
  return source.slice(start);
}

test("every Button inside a form either submits or handles its own click", () => {
  const offenders = [];
  for (const file of files(root)) {
    const source = readFileSync(file, "utf8");
    for (const form of source.matchAll(/<form[\s\S]*?<\/form>/g)) {
      for (const button of form[0].matchAll(/<Button\b/g)) {
        const tag = openingTag(form[0], button.index);
        if (!/\btype=|\bonClick=/.test(tag)) {
          offenders.push(`${file.slice(root.length + 1)}: ${tag.split("\n")[0].trim()}`);
        }
      }
    }
  }
  assert.deepEqual(offenders, []);
});
