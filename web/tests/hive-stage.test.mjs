// The hive stage: where each bee is shown, runs held on screen long enough to see, and its job.
import assert from "node:assert/strict";
import { describe, it } from "node:test";

import { applyRunEvent, BACK_FOR_MS, jobIcon, jobLine, MIN_OUT_MS, nextOut, placeOf, pruneFlights, stage, stopwatch } from "../src/lib/hive-stage.ts";

const now = Date.parse("2026-12-23T12:00:00Z");
const ago = ms => new Date(now - ms).toISOString();
const bee = (id, state, rest = {}) => ({ id, state, updated_at: ago(60_000), next_run_at: null, ...rest });
const place = (item, flights = {}, at = now) => placeOf(item, flights, at).place;

describe("places", () => {
  it("puts each state in one place", () => {
    assert.equal(place(bee("a", "running")), "out");
    assert.equal(place(bee("a", "needs_you")), "door");
    assert.equal(place(bee("a", "done")), "back");
    assert.equal(place(bee("a", "idle")), "comb");
    assert.equal(place(bee("a", "bogus")), "comb");
  });
  it("sends a finished bee back to its cell once its news is old", () => {
    assert.equal(place(bee("a", "done", { updated_at: ago(BACK_FOR_MS - 1) })), "back");
    assert.equal(place(bee("a", "done", { updated_at: ago(BACK_FOR_MS) })), "comb");
    assert.equal(place(bee("a", "done", { updated_at: null })), "comb");
  });
  it("orders the comb by who leaves next and just back by newest", () => {
    const places = stage([bee("never", "idle"), bee("late", "idle", { next_run_at: ago(-9e6) }), bee("soon", "idle", { next_run_at: ago(-9e4) }),
      bee("old", "done", { updated_at: ago(9e5) }), bee("new", "done")], {}, now);
    assert.deepEqual(places.comb.map(item => item.bee.id), ["soon", "late", "never"]);
    assert.deepEqual(places.back.map(item => item.bee.id), ["new", "old"]);
  });
  it("names whoever leaves next, also a bee that is just back or needs you", () => {
    const rested = bee("rested", "idle", { next_run_at: ago(-9e6) }), back = bee("back", "done", { next_run_at: ago(-24e4) });
    const door = bee("door", "needs_you", { next_run_at: ago(-12e4) }), out = bee("out", "running", { next_run_at: ago(-1e3) });
    assert.equal(nextOut(stage([rested, back, out], {}, now))?.id, "back");
    assert.equal(nextOut(stage([rested, back, door], {}, now))?.id, "door");
    assert.equal(nextOut(stage([out, bee("never", "idle")], {}, now)), undefined);
  });
});

describe("flights", () => {
  const left = applyRunEvent({}, "run.started", { bee_id: "a", run_id: 1 }, now);
  it("shows a short run for a few seconds, then brings the bee home", () => {
    const home = applyRunEvent(left, "run.finished", { bee_id: "a", run_id: 1, outcome: "success" }, now + 500);
    assert.equal(place(bee("a", "done"), home, now + 1_000), "out");
    assert.equal(place(bee("a", "done"), home, now + MIN_OUT_MS), "back");
    assert.deepEqual(pruneFlights(home, now + MIN_OUT_MS), {});
  });
  it("never sends a bee out for a skipped run, and ignores other runs and bad events", () => {
    assert.deepEqual(applyRunEvent(left, "run.finished", { bee_id: "a", run_id: 1, outcome: "skipped" }, now), {});
    assert.equal(applyRunEvent(left, "run.finished", { bee_id: "a", run_id: 2, outcome: "success" }, now), left);
    assert.equal(applyRunEvent(left, "run.started", {}, now), left);
  });
  it("trusts the poll again when the end of a run was never heard", () => {
    assert.equal(place(bee("a", "idle"), left, now + 5_000), "out");
    assert.equal(place(bee("a", "idle"), left, now + 60_000), "comb");
    assert.equal(pruneFlights(left, now + 1_000), left);
  });
});

describe("words and signs", () => {
  it("says a job in one line", () => {
    assert.equal(jobLine({ tagline: "Reads new mail." }), "Reads new mail");
    assert.equal(jobLine({ tagline: "", description: "Finds things out. Then more." }), "Finds things out");
    assert.equal(jobLine({}), "Helps where it can");
  });
  it("picks a sign by bee, then role, then a tool", () => {
    assert.equal(jobIcon({ id: "postmaster", role: "sentinel" }), "mail");
    assert.equal(jobIcon({ id: "mine", role: "Scout" }), "search");
    assert.equal(jobIcon({ id: "mine", role: null }), "tool");
  });
  it("counts like a stopwatch", () => {
    assert.equal(stopwatch(now - 42_000, now), "0:42");
    assert.equal(stopwatch(now - 3_725_000, now), "1:02:05");
    assert.equal(stopwatch(now + 5_000, now), "0:00");
    assert.equal(stopwatch(null, now), "");
  });
});
