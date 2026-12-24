// MT-24: mail-triage-view.ts and its types are imported as code. Every value is synthetic.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { describe, it } from "node:test";

import {
  actionLabel, confidencePct, decisionLabel, diffDecisions, filtersToQuery, profileStatus, profileStatusLabel,
  queryToFilters, rulesValidateClient,
} from "../src/lib/mail-triage-view.ts";
import { relativeTime } from "../src/lib/hive-view.ts";

const root = fileURLToPath(new URL("..", import.meta.url));
const read = (path) => readFileSync(`${root}/${path}`, "utf8");

describe("mail triage labels", () => {
  it("names every decision, including the uncertain upgrade", () => {
    assert.equal(decisionLabel("important"), "Important");
    assert.equal(decisionLabel("not_important"), "Not important");
    assert.equal(decisionLabel("upgraded"), "Uncertain → important");
    assert.equal(decisionLabel("deferred"), "Deferred");
    assert.equal(decisionLabel("skipped"), "Skipped");
    assert.equal(decisionLabel("pending"), "Processing");
    assert.equal(decisionLabel(null), "");
    assert.equal(decisionLabel(undefined), "");
    assert.equal(decisionLabel("weird"), "weird");
  });

  it("names every action, including failed alerts and left unread", () => {
    assert.equal(actionLabel("notified"), "Notified");
    assert.equal(actionLabel("notified_failed"), "Alert failed");
    assert.equal(actionLabel("marked_read"), "Marked read");
    assert.equal(actionLabel("dry_run"), "Dry run");
    assert.equal(actionLabel("none"), "Left unread");
    assert.equal(actionLabel(null), "");
    assert.equal(actionLabel("weird"), "weird");
  });

  it("shows confidence as a whole percentage", () => {
    assert.equal(confidencePct(0.92), "92%");
    assert.equal(confidencePct(0.795), "80%");
    assert.equal(confidencePct(0), "0%");
    assert.equal(confidencePct(1), "100%");
    assert.equal(confidencePct(null), "");
    assert.equal(confidencePct(undefined), "");
    assert.equal(confidencePct(Number.NaN), "");
  });
});

describe("mail triage URL filters", () => {
  const full = {
    profile: 4, decision: "upgraded", category: "work", action: "notified_failed", state: "done",
    corrected: true, q: "bank payment", since: "2026-12-01", until: "2026-12-18", limit: 25,
  };

  it("round-trips every filter through the query string", () => {
    const query = filtersToQuery(full);
    assert.ok(query.startsWith("?"), "the query is ready to append to the path");
    assert.deepEqual(queryToFilters(query), full);
    assert.deepEqual(queryToFilters(query.slice(1)), full, "a query without ? parses too");
  });

  it("drops empty filters and returns no ? when there is nothing to send", () => {
    assert.equal(filtersToQuery({}), "");
    assert.equal(filtersToQuery(null), "");
    assert.equal(filtersToQuery({ q: "", profile: undefined, category: undefined }), "");
    assert.deepEqual(queryToFilters(""), {});
    assert.deepEqual(queryToFilters(null), {});
  });

  it("keeps corrected=false distinct from an absent filter", () => {
    const query = filtersToQuery({ corrected: false });
    assert.equal(query, "?corrected=false");
    assert.deepEqual(queryToFilters(query), { corrected: false });
  });

  it("ignores values the API would reject and unknown keys", () => {
    const filters = queryToFilters("?decision=bogus&action=bogus&profile=abc&limit=500&cursor=2026-12-18T10:00:00Z,9&other=1");
    assert.deepEqual(filters, { cursor: "2026-12-18T10:00:00Z,9", limit: 100 });
  });

  it("round-trips the cursor used for Load more", () => {
    const filters = queryToFilters(filtersToQuery({ cursor: "2026-12-18T10:00:00Z,9" }));
    assert.equal(filters.cursor, "2026-12-18T10:00:00Z,9");
  });
});

describe("mail triage profile status", () => {
  it("follows error → paused → dry run → active", () => {
    assert.equal(profileStatus({ last_error: "IMAP login failed", enabled: true, dry_run: false }), "error");
    assert.equal(profileStatus({ last_error: null, enabled: false, dry_run: true }), "paused");
    assert.equal(profileStatus({ enabled: true, dry_run: true }), "dry_run");
    assert.equal(profileStatus({ enabled: true, dry_run: false }), "active");
  });

  it("labels a status or computes it from a profile", () => {
    assert.equal(profileStatusLabel("error"), "Error");
    assert.equal(profileStatusLabel({ dry_run: true }), "Dry run");
    assert.equal(profileStatusLabel({ enabled: false }), "Paused");
  });
});

describe("mail triage rules", () => {
  it("accepts well-formed rules", () => {
    assert.deepEqual(rulesValidateClient([]), []);
    assert.deepEqual(rulesValidateClient([
      { match: { from: "*@bank.dk" }, then: "important" },
      { match: { subject_regex: "(?i)newsletter" }, then: "not_important" },
      { match: { from: "friend@example.org" }, then: "ask_model" },
    ]), []);
  });

  it("flags missing and double matches and unknown outcomes by index", () => {
    const issues = rulesValidateClient([
      { match: {}, then: "important" },
      { match: { from: "a@b", subject_regex: "x" }, then: "nope" },
      "garbage",
    ]);
    assert.deepEqual(issues.map(issue => [issue.index, issue.field]), [
      [0, "from"], [1, "from"], [1, "then"], [2, "then"],
    ]);
    for (const issue of issues) assert.ok(issue.message.length > 0);
  });

  it("does not compile the regex, so valid Python patterns pass the shape check", () => {
    assert.deepEqual(rulesValidateClient([
      { match: { subject_regex: "(?P<name>invoice)" }, then: "important" },
      { match: { subject_regex: "(?i:newsletter)" }, then: "not_important" },
      { match: { subject_regex: "a(b" }, then: "important" },
    ]), [], "a broken regex is the server's to report, not this check");
  });

  it("rejects a non-list payload", () => {
    assert.equal(rulesValidateClient({}).length, 1);
    assert.deepEqual(rulesValidateClient(null), []);
  });
});

describe("mail triage decision diff", () => {
  const applied = { important: false, category: "marketing", reason: "Promotion.", confidence: 0.91, notification: "" };

  it("reports only the fields a re-run changed", () => {
    const rerun = { important: true, category: "financial", reason: "A card payment failed.", confidence: 0.91, notification: "Pay now" };
    const diff = diffDecisions(applied, rerun);
    assert.deepEqual(diff.map(field => field.field), ["important", "category", "reason", "notification"]);
    assert.deepEqual(diff.find(field => field.field === "important"), {
      field: "important", from: "Not important", to: "Important", changed: true,
    });
  });

  it("is empty when nothing changed and tolerates missing sides", () => {
    assert.deepEqual(diffDecisions(applied, { ...applied }), []);
    assert.deepEqual(diffDecisions(null, null), []);
    const diff = diffDecisions(undefined, applied);
    assert.deepEqual(diff.map(field => field.field), ["important", "category", "reason", "confidence"]);
  });
});

describe("mail triage view files", () => {
  it("the view file imports nothing and keeps no relativeTime duplicate", () => {
    const source = read("src/lib/mail-triage-view.ts");
    assert.equal(/^\s*import\s/m.test(source), false);
    assert.equal(/export\s+(function|const)\s+relativeTime\b/.test(source), false,
      "pages use hive-view.ts relativeTime instead");
    assert.equal(typeof relativeTime, "function");
  });

  it("the types file uses only type exports", () => {
    const source = read("src/lib/mail-triage-types.ts");
    assert.equal(/^\s*import\s/m.test(source), false);
    assert.equal(/export\s+(const|function|class|enum)\s/.test(source), false);
  });
});
