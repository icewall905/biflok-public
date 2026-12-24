// Tracker: find-my-view.ts is imported as code; the page and its wiring are checked as files.
// Every value is synthetic.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { describe, it } from "node:test";

import {
  ageLabel, batteryLabel, formatDistance, initial, isStale, mapPoints, orderPeople, personSummary, placeLabel,
  toggleViewer,
} from "../src/lib/find-my-view.ts";

const root = fileURLToPath(new URL("..", import.meta.url));
const read = (path) => readFileSync(`${root}/${path}`, "utf8");
const now = Date.parse("2026-12-18T12:00:00Z");
const ago = (ms) => new Date(now - ms).toISOString();

describe("find my view", () => {
  it("formats distances in metres and kilometres", () => {
    assert.equal(formatDistance(0), "0 m");
    assert.equal(formatDistance(42.4), "42 m");
    assert.equal(formatDistance(847), "850 m");
    assert.equal(formatDistance(1234), "1.2 km");
    assert.equal(formatDistance(9999), "10.0 km");
    assert.equal(formatDistance(12_600), "13 km");
    assert.equal(formatDistance(1_234_000), "1,234 km");
    assert.equal(formatDistance(-1), "");
    assert.equal(formatDistance(Number.NaN), "");
  });

  it("says at home, the distance from home, or nothing without a home zone", () => {
    assert.equal(placeLabel({ at_home: true, distance_home_m: 40 }), "At home");
    assert.equal(placeLabel({ at_home: false, distance_home_m: 2300 }), "2.3 km from home");
    assert.equal(placeLabel({ at_home: null, distance_home_m: null }), "");
  });

  it("reads ages the way a person would", () => {
    assert.equal(ageLabel(ago(20_000), now), "just now");
    assert.equal(ageLabel(ago(4 * 60_000 + 5_000), now), "4 min ago");
    assert.equal(ageLabel(ago(3 * 3_600_000), now), "3 h ago");
    assert.equal(ageLabel(ago(50 * 3_600_000), now), "2 d ago");
    assert.equal(ageLabel(new Date(now + 60_000).toISOString(), now), "just now", "a clock ahead is not negative");
    assert.equal(ageLabel("not a time", now), "");
    assert.equal(ageLabel(null, now), "");
  });

  it("fades a point once the phone has gone quiet", () => {
    assert.equal(isStale(ago(30 * 60_000), now), false);
    assert.equal(isStale(ago(3 * 3_600_000), now), true);
    assert.equal(isStale("garbage", now), true);
  });

  it("puts the signed-in person first, then everyone by name", () => {
    const people = [
      { key: "zoe", name: "zoe" }, { key: "ava", name: "Ava" },
      { key: "me", name: "Mila", self: true }, { key: "bo", name: "Bo" },
    ];
    assert.deepEqual(orderPeople(people).map(person => person.key), ["me", "ava", "bo", "zoe"]);
    assert.deepEqual(people.map(person => person.key), ["zoe", "ava", "me", "bo"], "the input is not mutated");
  });

  it("builds the list line and marker initial", () => {
    const person = { key: "ava", name: "ava", lat: 1, lon: 2, battery_pct: 80.6, recorded_at: ago(5 * 60_000),
      at_home: false, distance_home_m: 640 };
    assert.equal(personSummary(person, now), "640 m from home · 81% battery · 5 min ago");
    assert.equal(personSummary({ ...person, battery_pct: null, at_home: null, distance_home_m: null }, now), "5 min ago");
    assert.equal(batteryLabel(undefined), "");
    assert.equal(initial("  østen"), "Ø");
    assert.equal(initial(""), "?");
  });

  it("fits the map to everyone and home", () => {
    const people = [{ key: "a", name: "A", lat: 48.78, lon: 2.28, recorded_at: ago(0) }];
    assert.deepEqual(mapPoints(people, null), [[48.78, 2.28]]);
    assert.deepEqual(mapPoints(people, { lat: 48.88, lon: 2.38, radius_m: 100 }), [[48.78, 2.28], [48.88, 2.38]]);
  });

  it("toggles viewers in the household's order and drops keys the server does not list", () => {
    const people = [{ key: "ava" }, { key: "bo" }, { key: "zoe" }];
    assert.deepEqual(toggleViewer(["zoe"], "ava", true, people), ["ava", "zoe"]);
    assert.deepEqual(toggleViewer(["ava", "zoe"], "ava", false, people), ["zoe"]);
    assert.deepEqual(toggleViewer(["gone", "bo"], "zoe", true, people), ["bo", "zoe"]);
  });
});

describe("find my page", () => {
  const page = read("src/pages/find-my/index.tsx");

  it("uses the contract's routes and OpenStreetMap tiles", () => {
    assert.match(page, /"\/me\/find"/);
    assert.match(page, /"\/me\/location"/);
    assert.match(page, /"\/me\/location\/settings", draft, "PUT"/);
    assert.match(page, /https:\/\/tile\.openstreetmap\.org\/\{z\}\/\{x\}\/\{y\}\.png/);
    assert.match(page, /maxZoom: 19/);
    assert.match(page, /https:\/\/www\.openstreetmap\.org\/copyright/);
    assert.match(page, /leaflet\/dist\/leaflet\.css/);
    assert.match(page, /L\.divIcon/);
  });

  it("explains an unlinked account, an empty map and where the location comes from", () => {
    assert.match(page, /status === 404\) setNotLinked\(true\)/);
    assert.match(page, /Nobody is sharing their location with you/);
    assert.match(page, /This browser never reports where you are/);
    assert.match(page, /REFRESH_MS = 60_000/);
  });

  it("is a page every signed-in person can open", () => {
    const router = read("src/lib/router.tsx");
    const spec = /\{ id: "me\.find",[^}]*\}/.exec(router)?.[0] ?? "";
    assert.match(spec, /path: "\/find-my"/);
    assert.doesNotMatch(spec, /admin: true/);
    assert.match(read("src/main.tsx"), /case "me\.find": return <FindMyPage/);
  });
});
