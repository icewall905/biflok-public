// Words for the House page and the Home Assistant trigger. No imports, so `node --test` loads it as code.

export type HouseTrigger = {
  type: "ha_state";
  entity_id: string;
  from_state?: string | null;
  to?: string | null;
  above?: number | null;
  below?: number | null;
  for_seconds?: number;
  between?: [string, string] | null;
  timezone?: string;
  conditions?: { entity_id: string; state: string }[];
  cooldown_seconds?: number;
  message?: string | null;
};

/** The builder's text fields; everything is a string so a half-typed number stays as typed. */
export type HouseForm = {
  entity: string; from: string; to: string; above: string; below: string; minutes: string;
  start: string; end: string; conditions: string; cooldown: string; message: string;
};

export const emptyHouseForm: HouseForm = {
  entity: "", from: "", to: "on", above: "", below: "", minutes: "0", start: "", end: "", conditions: "",
  cooldown: "30", message: "",
};

const minutes = (seconds: number | undefined, fallback: number) => String(+((seconds ?? fallback) / 60).toFixed(4));

export function houseToForm(trigger: HouseTrigger): HouseForm {
  return {
    entity: trigger.entity_id, from: trigger.from_state ?? "", to: trigger.to ?? "",
    above: trigger.above == null ? "" : String(trigger.above), below: trigger.below == null ? "" : String(trigger.below),
    minutes: minutes(trigger.for_seconds, 0), start: trigger.between?.[0] ?? "", end: trigger.between?.[1] ?? "",
    conditions: (trigger.conditions ?? []).map(item => `${item.entity_id} = ${item.state}`).join("\n"),
    cooldown: minutes(trigger.cooldown_seconds, 1800), message: trigger.message ?? "",
  };
}

const ENTITY = /^[a-z0-9_]+\.[a-z0-9_]+$/;

export function formToHouse(form: HouseForm, timezone: string): { trigger?: HouseTrigger; error?: string } {
  const entity = form.entity.trim();
  if (!ENTITY.test(entity)) return { error: "Give a Home Assistant entity, like binary_sensor.front_door." };
  const to = form.to.trim();
  const number = (text: string) => text.trim() === "" ? null : Number(text.trim().replace(",", "."));
  const above = number(form.above);
  const below = number(form.below);
  if (Number.isNaN(above) || Number.isNaN(below)) return { error: "Above and below must be numbers." };
  if (to ? above !== null || below !== null : above === null && below === null) {
    return { error: "Give either a state it becomes, or a number it goes above or below." };
  }
  if (above !== null && below !== null && above >= below) return { error: "Above must be lower than below." };
  const from = form.from.trim();
  if (from && from === to) return { error: "It cannot come from the state it becomes." };
  const held = number(form.minutes) ?? 0;
  if (!(held >= 0 && held <= 1440)) return { error: "It can stay that way for at most 1440 minutes." };
  const cooldown = number(form.cooldown) ?? 30;
  if (!(cooldown >= 1 && cooldown <= 1440)) return { error: "The pause between two times is 1 to 1440 minutes." };
  if (!form.start !== !form.end) return { error: "Give both times, or neither." };
  if (form.start && form.start === form.end) return { error: "The two times are the same." };
  const conditions: { entity_id: string; state: string }[] = [];
  for (const line of form.conditions.split("\n").map(item => item.trim()).filter(Boolean)) {
    const [name, state] = line.split(/=(.*)/s).map(part => (part ?? "").trim());
    if (!ENTITY.test(name) || !state) return { error: `“${line}” must look like person.anna = not_home.` };
    conditions.push({ entity_id: name, state });
  }
  if (conditions.length > 5) return { error: "At most five conditions." };
  const message = form.message.trim();
  const unknown = [...message.matchAll(/\{([^{}]*)\}/g)].find(match => !["name", "state", "minutes"].includes(match[1]));
  if (unknown) return { error: `The message cannot use ${unknown[0]}.` };
  return { trigger: {
    type: "ha_state", entity_id: entity, from_state: from || null, to: to || null, above, below,
    for_seconds: Math.round(held * 60), between: form.start ? [form.start, form.end] : null, timezone, conditions,
    cooldown_seconds: Math.round(cooldown * 60), message: message || null,
  } };
}

export function duration(seconds: number): string {
  if (seconds < 60) return `${Math.round(seconds)} s`;
  if (seconds < 3600) return `${Math.round(seconds / 60)} min`;
  const hours = Math.floor(seconds / 3600);
  const rest = Math.round((seconds % 3600) / 60);
  return rest ? `${hours} h ${rest} min` : `${hours} h`;
}

/** "When binary_sensor.front_door becomes on for 10 min, between 22:00 and 06:00". */
export function houseWords(trigger: Partial<HouseTrigger>): string {
  if (!trigger.entity_id) return "When a Home Assistant state changes";
  const limits = [trigger.above != null && `above ${trigger.above}`, trigger.below != null && `below ${trigger.below}`].filter(Boolean);
  let words = `When ${trigger.entity_id} ${trigger.to != null ? `becomes ${trigger.to}` : `goes ${limits.join(" and ")}`}`;
  if (trigger.from_state) words += ` from ${trigger.from_state}`;
  if (trigger.for_seconds) words += ` for ${duration(trigger.for_seconds)}`;
  if (trigger.between) words += `, between ${trigger.between[0]} and ${trigger.between[1]}`;
  if (trigger.conditions?.length) words += `, while ${trigger.conditions.map(item => `${item.entity_id} is ${item.state}`).join(" and ")}`;
  return words;
}

export const CAUSE_WORDS: Record<string, string> = { user: "a person", automation: "an automation", device: "the device" };

export const OUTCOME_WORDS: Record<string, { text: string; tone: "ok" | "muted" | "warn" | "info" }> = {
  pending: { text: "Waiting", tone: "info" },
  shadow: { text: "Only recorded", tone: "muted" },
  sent: { text: "Told", tone: "ok" },
  run: { text: "Bee started", tone: "ok" },
  merged: { text: "Same thing as before", tone: "muted" },
  limited: { text: "Daily limit reached", tone: "warn" },
};

/** Why a rule cannot fire at all, or null when it can. */
export function ruleProblem(rule: { status: string; owner_is_admin: boolean }): string | null {
  if (!rule.owner_is_admin) return "Only an administrator's rules are used.";
  return rule.status === "active" ? null : "The automation is not active.";
}

const starter = (key: string, title: string, description: string, trigger: Partial<HouseTrigger>) => ({
  key, title, description, instruction: `${title}: say so in one sentence.`, tools: [] as string[], rrule: null,
  condition: "always" as const, kind: "routine", bee_id: "sentinel",
  trigger: { type: "ha_state" as const, entity_id: "", cooldown_seconds: 1800, ...trigger },
});

/** Starting points for house rules. The entity is left open: every house has its own. */
export const HOUSE_STARTERS = [
  starter("house-door-open", "Door left open", "Tell me when an outside door has been open for ten minutes.",
    { to: "on", for_seconds: 600, message: "The {name} has been open for {minutes} minutes." }),
  starter("house-door-night", "Door open at night", "The same after two minutes, between 22:00 and 06:00.",
    { to: "on", for_seconds: 120, between: ["22:00", "06:00"], message: "The {name} is still open." }),
  starter("house-left-on", "Left on when everyone is out",
    "When nobody has been home for 15 minutes and something is still on. Name what under “Only while”.",
    { to: "off", for_seconds: 900, message: "Nobody is home and something is still on." }),
  starter("house-machine-done", "A machine is done", "When its power use has been low for five minutes.",
    { below: 10, for_seconds: 300, message: "The {name} is done." }),
];
