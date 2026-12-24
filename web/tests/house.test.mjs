// House: house-view.ts and the trigger builder's mapping are imported as code; wiring is checked as files.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { describe, it } from "node:test";

import { blueprintToForm, formToTrigger, minimalPatch, triggerToForm, triggerWords } from "../src/lib/automations-view.ts";
import { duration, emptyHouseForm, formToHouse, HOUSE_STARTERS, houseWords, ruleProblem } from "../src/lib/house-view.ts";

const root = fileURLToPath(new URL("..", import.meta.url));
const door = { ...emptyHouseForm, entity: "binary_sensor.front_door" };
const full = {
  type: "ha_state", entity_id: "sensor.washer_power", from_state: null, to: null, above: 1, below: 10, for_seconds: 90,
  between: ["22:00", "06:00"], timezone: "Europe/Copenhagen", cooldown_seconds: 3600,
  conditions: [{ entity_id: "person.anna", state: "not_home" }], message: "The {name} is done.",
};

describe("the Home Assistant trigger", () => {
  it("comes back from the builder as it was saved", () => {
    const form = triggerToForm(full);
    assert.equal(form.preset, "ha_state");
    assert.deepEqual(formToTrigger(form).trigger, full);
  });

  it("is not a change when only the order of the keys differs", () => {
    const stored = Object.fromEntries(Object.entries(full).reverse());
    assert.deepEqual(minimalPatch({ trigger: stored }, { trigger: full }), {});
    assert.deepEqual(minimalPatch({ trigger: stored }, { trigger: { ...full, below: 11 } }), { trigger: { ...full, below: 11 } });
  });

  it("says what is missing or wrong", () => {
    const wrong = {
      entity: "door", to: "", above: "x", cooldown: "0", start: "22:00", minutes: "2000", from: "on",
      conditions: "nonsense", message: "{secret}",
    };
    for (const [key, value] of Object.entries(wrong)) {
      const { trigger, error } = formToHouse({ ...door, [key]: value }, "UTC");
      assert.equal(trigger, undefined, key);
      assert.ok(error, key);
    }
    assert.equal(formToHouse(door, "UTC").trigger.to, "on");
    assert.equal(formToHouse({ ...door, to: "", below: "4,5" }, "UTC").trigger.below, 4.5);
  });

  it("has starting points that only need an entity", () => {
    for (const item of HOUSE_STARTERS) {
      const form = blueprintToForm(item, "Europe/Copenhagen");
      assert.match(formToTrigger(form.trigger).error, /entity/, item.key);
      form.trigger.house.entity = "binary_sensor.front_door";
      assert.equal(formToTrigger(form.trigger).error, undefined, item.key);
    }
  });

  it("is told in words", () => {
    assert.equal(triggerWords(full), "When sensor.washer_power goes above 1 and below 10 for 2 min, "
      + "between 22:00 and 06:00, while person.anna is not_home");
    assert.equal(houseWords({ entity_id: "light.a", to: "off" }), "When light.a becomes off");
    assert.equal(triggerWords({ type: "ha_state" }), "When a Home Assistant state changes");
    assert.equal(duration(5400), "1 h 30 min");
  });
});

describe("the House page", () => {
  it("says why a rule is not used", () => {
    const rule = { status: "active", owner_is_admin: true };
    assert.equal(ruleProblem(rule), null);
    assert.match(ruleProblem({ ...rule, owner_is_admin: false }), /administrator/);
    assert.match(ruleProblem({ ...rule, status: "paused" }), /not active/);
  });

  it("erases only after a second click", () => {
    const page = readFileSync(`${root}/src/pages/house/index.tsx`, "utf8");
    assert.match(page, /<ConfirmButton onConfirm=\{\(\) => void erase\(\)\}/);
  });
});
