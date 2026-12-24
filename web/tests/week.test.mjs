// Week: week-view.ts is imported as code; the page's own promises are checked as files.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { describe, it } from "node:test";

import {
  addDays, clock, dinnerWords, dutyToForm, dutyWords, emptyDuty, eventWords, formToDuty, mondayOf, ruleWords,
} from "../src/lib/week-view.ts";

const root = fileURLToPath(new URL("..", import.meta.url));
const names = { a: "Alex", b: "Bo" };
const duty = { id: 1, title: "Pickup", rrule: "FREQ=WEEKLY;INTERVAL=2;BYDAY=MO,WE", starts_on: "2027-01-11",
  start_time: "16:00", minutes: 45, eligible: ["a", "b"], usual: "a", enabled: true };

describe("a duty", () => {
  it("comes back from the builder as it was saved", () => {
    const { id, ...saved } = duty;
    assert.deepEqual(formToDuty(dutyToForm(duty)).duty, saved);
    assert.equal(ruleWords(duty.rrule), "Monday, Wednesday, every 2 weeks");
    assert.equal(ruleWords("FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR"), "Weekdays");
  });

  it("keeps a rule the day buttons cannot show until days are chosen", () => {
    const form = dutyToForm({ ...duty, rrule: "FREQ=DAILY;INTERVAL=3" });
    assert.equal(formToDuty(form).duty.rrule, "FREQ=DAILY;INTERVAL=3");
    assert.equal(formToDuty({ ...form, days: ["FR"] }).duty.rrule, "FREQ=WEEKLY;BYDAY=FR");
  });

  it("says what is missing and never keeps a usual person who can't do it", () => {
    const form = { ...emptyDuty("2027-01-11"), title: "Bins", eligible: ["a"], usual: "b" };
    assert.equal(formToDuty(form).duty.usual, null);
    for (const change of [{ title: " " }, { days: [] }, { start_time: "" }, { minutes: null }, { eligible: [] }]) {
      assert.ok(formToDuty({ ...form, ...change }).error, JSON.stringify(change));
    }
  });

  it("is told to the person reading", () => {
    const day = { state: "proposed", person: "b" };
    assert.equal(dutyWords(day, names, "b"), "Nobody yet. You are free");
    assert.equal(dutyWords(day, names, "a"), "Nobody yet. Bo is free");
  });
});

describe("the week", () => {
  it("shows an event without a title as busy, in the household's own time", () => {
    const event = { people: ["a"], title: null, all_day: false, start: "2027-01-11T22:30:00+01:00", end: "2027-01-12T01:00:00+01:00" };
    assert.equal(clock(event.start), "22:30");
    assert.equal(eventWords(event, "2027-01-11", names, "b"), "22:30–24:00 Alex: busy");
    assert.equal(eventWords(event, "2027-01-12", names, "a"), "00:00–01:00 You: busy");
  });

  it("never words a suggestion as the plan", () => {
    const suggested = { state: "suggested", name: null, suggested: ["Stew", "Soup"], nobody_home: false };
    assert.equal(dinnerWords(suggested), "Not decided. Hale suggests Stew or Soup");
    assert.equal(dinnerWords({ ...suggested, state: "chosen", name: "Pie" }), "Pie");
  });

  it("counts days across months and finds Monday", () => {
    assert.equal(addDays("2027-02-27", 3), "2027-03-02");
    assert.equal(mondayOf("2027-01-17"), "2027-01-11");
    assert.equal(mondayOf("2027-01-11"), "2027-01-11");
  });

  it("deletes a duty only after a second click", () => {
    const page = readFileSync(`${root}/src/pages/planner/week.tsx`, "utf8");
    assert.match(page, /<ConfirmButton onConfirm=\{\(\) => void remove\(\)\}/);
  });
});
