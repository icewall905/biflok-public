// P05a: every preference a person can set about how Biflok answers them, in one form.
//
// The field set is PreferenceValues (server/biflok/people_api.py). `default_channel` belongs
// to the notifications editor, so it is not here. Scheduled help is an administrator's to
// change: the server refuses it for everybody else (people_api.py, put_preferences).
// Callers key this component by person, because a scope change is a different person.
import { useRef, useState } from "react";
import { APIError } from "../lib/api";
import { Card, Field, SaveBar, SelectField, StatusMessage, TextField, Toggle, useSettingsForm } from "../ui";
import { appliesTo, isAdmin, personPath, type PersonPanelProps } from "./scope";

type Brief = { enabled: boolean; time: string };
type Digest = Brief & { weekday: number };

export type PreferenceValues = {
  assistant_name: string;
  announce_name: string;
  reply_length: string;
  tone: string;
  formality: string;
  emoji: string;
  language: string;
  units: string;
  news_topics: string;
  music_taste: string;
  diet: string;
  morning_time: string;
  evening_time: string;
  night_time: string;
  wake_greeting: string;
  morning_brief: Brief;
  weekly_digest: Digest;
  brief_sections: string;
  routine_suggestions: boolean;
  default_list: string;
};

const blank: PreferenceValues = {
  assistant_name: "", announce_name: "", reply_length: "", tone: "", formality: "", emoji: "",
  language: "", units: "", news_topics: "", music_taste: "", diet: "",
  morning_time: "", evening_time: "", night_time: "", wake_greeting: "",
  morning_brief: { enabled: false, time: "07:00" },
  weekly_digest: { enabled: false, time: "18:00", weekday: 6 },
  brief_sections: "", routine_suggestions: false, default_list: "",
};

const voiceAndStyle = ["assistant_name", "announce_name", "reply_length", "tone", "formality", "emoji",
  "language", "units"] as const;
const interests = ["news_topics", "music_taste", "diet"] as const;
const yourDay = ["morning_time", "evening_time", "night_time", "wake_greeting"] as const;
const scheduledHelp = ["morning_brief", "weekly_digest", "brief_sections", "routine_suggestions"] as const;
const defaultKeys = ["default_list"] as const;

type Key = keyof PreferenceValues;
// Every key of the form, in card order: what a save compares against what was loaded.
const keys: readonly Key[] = [...voiceAndStyle, ...interests, ...yourDay, ...scheduledHelp, ...defaultKeys];

type RowKey = Exclude<Key, "morning_brief" | "weekly_digest" | "routine_suggestions">;

type Shape = { label: string; hint?: string } & (
  | { kind: "text"; placeholder?: string; maxLength?: number }
  | { kind: "time" }
  | { kind: "list" }
  | { kind: "choice"; options: readonly (readonly [string, string])[] }
);

// One entry per plain field, in the order the card lists them.
const shapes: Record<RowKey, Shape> = {
  assistant_name: { kind: "text", label: "Assistant name", placeholder: "Biflok", maxLength: 128,
    hint: "The name it answers to, if you would rather not call it Biflok." },
  announce_name: { kind: "text", label: "Name when announcing", placeholder: "Dad", maxLength: 128,
    hint: "How the house hears who is asking when it broadcasts." },
  reply_length: { kind: "choice", label: "Reply length",
    options: [["short", "Short"], ["normal", "Normal"], ["detailed", "Detailed"]],
    hint: "How much it says before it stops." },
  tone: { kind: "text", label: "Tone", placeholder: "Warm and dry", maxLength: 128,
    hint: "The manner you want, in your own words." },
  formality: { kind: "choice", label: "Formality",
    options: [["casual", "Casual"], ["neutral", "Neutral"], ["formal", "Formal"]] },
  emoji: { kind: "choice", label: "Emoji", options: [["yes", "Use emoji"], ["no", "Never use emoji"]] },
  language: { kind: "text", label: "Language", placeholder: "English", maxLength: 35,
    hint: "The language it answers in." },
  units: { kind: "choice", label: "Units",
    options: [["metric", "Metric"], ["imperial", "Imperial"], ["standard", "Kelvin"]] },
  news_topics: { kind: "list", label: "News topics", hint: "Topics for headlines, separated by commas." },
  music_taste: { kind: "list", label: "Music you like", hint: "Artists, genres or moods, separated by commas." },
  diet: { kind: "list", label: "Diet", hint: "What you eat or avoid, separated by commas." },
  morning_time: { kind: "time", label: "Morning" },
  evening_time: { kind: "time", label: "Evening" },
  night_time: { kind: "time", label: "Night" },
  wake_greeting: { kind: "text", label: "Greeting when you wake it", placeholder: "Morning", maxLength: 128 },
  brief_sections: { kind: "list", label: "What the morning brief covers",
    hint: "Weather, calendar, news, reminders, packages or watches, separated by commas." },
  default_list: { kind: "text", label: "Default list", placeholder: "shopping", maxLength: 120,
    hint: "A Home Assistant list as todo.shopping_list, or say shopping or tasks." },
};

type StoredPreference = { key: string; value: unknown; source: string };
type PreferencesResponse = { updated_at: string; preferences: StoredPreference[] };

const text = (value: unknown) => typeof value === "string" ? value : "";
const items = (value: unknown) => Array.isArray(value) ? value.map(String).join(", ") : "";

/** A stored value as the form shows it: strings for text, times and comma lists. */
function fromWire(stored: Record<string, unknown>): PreferenceValues {
  const brief = (stored.morning_brief ?? {}) as Partial<Brief>;
  const digest = (stored.weekly_digest ?? {}) as Partial<Digest>;
  return {
    assistant_name: text(stored.assistant_name),
    announce_name: text(stored.announce_name),
    reply_length: text(stored.reply_length),
    tone: text(stored.tone),
    formality: text(stored.formality),
    emoji: typeof stored.emoji === "boolean" ? (stored.emoji ? "yes" : "no") : "",
    language: text(stored.language),
    units: text(stored.units),
    news_topics: items(stored.news_topics),
    music_taste: items(stored.music_taste),
    diet: items(stored.diet),
    morning_time: text(stored.morning_time),
    evening_time: text(stored.evening_time),
    night_time: text(stored.night_time),
    wake_greeting: text(stored.wake_greeting),
    morning_brief: { enabled: brief.enabled === true, time: text(brief.time) || "07:00" },
    weekly_digest: {
      enabled: digest.enabled === true, time: text(digest.time) || "18:00",
      weekday: typeof digest.weekday === "number" ? digest.weekday : 6,
    },
    brief_sections: items(stored.brief_sections),
    routine_suggestions: stored.routine_suggestions === true,
    default_list: text(stored.default_list),
  };
}

const single = (value: string) => value.trim() || null;
const listed = (value: string) => {
  const entries = value.split(",").map(entry => entry.trim()).filter(Boolean);
  return entries.length ? entries : null;
};

/** One preference as the API holds it; null clears the stored value. */
function toWire(key: Key, values: PreferenceValues): unknown {
  switch (key) {
    case "news_topics":
    case "music_taste":
    case "diet":
    case "brief_sections":
      return listed(values[key]);
    case "emoji":
      return values.emoji === "" ? null : values.emoji === "yes";
    case "morning_brief":
      return { enabled: values.morning_brief.enabled, time: values.morning_brief.time || "07:00" };
    case "weekly_digest":
      return { enabled: values.weekly_digest.enabled, time: values.weekly_digest.time || "18:00",
        weekday: values.weekly_digest.weekday };
    case "routine_suggestions":
      return values.routine_suggestions;
    default:
      return single(values[key]);
  }
}

const same = (left: unknown, right: unknown) => JSON.stringify(left) === JSON.stringify(right);

function PreferenceRow({ shape, value, learned, disabled, onChange }: {
  shape: Shape;
  value: string;
  learned: boolean;
  disabled: boolean;
  onChange: (value: string) => void;
}) {
  const hint = [shape.hint, learned ? "Learned by Biflok" : undefined].filter(Boolean).join(" ") || undefined;
  switch (shape.kind) {
    case "choice":
      return <SelectField label={shape.label} hint={hint} value={value} disabled={disabled} onChange={onChange}
        options={[{ value: "", label: "Default" },
          ...shape.options.map(([option, label]) => ({ value: option, label }))]} />;
    case "time":
      return <Field label={shape.label} hint={hint}>
        <input type="time" value={value} disabled={disabled}
          onChange={event => onChange(event.target.value)} />
      </Field>;
    case "list":
      return <TextField label={shape.label} hint={hint} value={value} disabled={disabled} maxLength={2000}
        placeholder="Separate each item with a comma" onChange={onChange} />;
    case "text":
      return <TextField label={shape.label} hint={hint} value={value} disabled={disabled}
        placeholder={shape.placeholder} maxLength={shape.maxLength} onChange={onChange} />;
  }
}

const weekdays = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];

export function PreferencesForm({ scope, request, errors, admin }: PersonPanelProps) {
  const path = personPath(scope, "/preferences");
  const maySchedule = isAdmin(scope, admin);
  const revision = useRef("");
  const stored = useRef<PreferenceValues>(blank);
  const [savedAt, setSavedAt] = useState<string>();
  const [sources, setSources] = useState<Record<string, string>>({});
  const [ready, setReady] = useState(false);

  async function load(): Promise<PreferenceValues> {
    const profile = await request<PreferencesResponse>(path);
    revision.current = profile.updated_at;
    setSavedAt(profile.updated_at);
    setSources(Object.fromEntries(profile.preferences.map(item => [item.key, item.source])));
    const values = fromWire(Object.fromEntries(profile.preferences.map(item => [item.key, item.value])));
    stored.current = values;
    setReady(true);
    return values;
  }

  /** Only the preferences this form changed are written, so another card saving its own
      preference at the same time cannot lose its value here. */
  async function persist(next: PreferenceValues): Promise<PreferenceValues> {
    const values = Object.fromEntries(keys
      .filter(key => !same(toWire(key, next), toWire(key, stored.current)))
      .map(key => [key, toWire(key, next)]));
    if (!Object.keys(values).length) return load();
    try {
      await request(path, { updated_at: revision.current, values }, "PUT");
    } catch (problem) {
      if (!(problem instanceof APIError) || problem.status !== 409) throw problem;
      // Somebody saved this person first: keep what was typed, take the current revision, and
      // let the next Save carry it.
      revision.current = (await request<PreferencesResponse>(path)).updated_at;
      throw problem;
    }
    return load();
  }

  const form = useSettingsForm<PreferenceValues>({ load, save: persist, initial: blank, errors });
  const draft = form.draft;
  const edit = (patch: Partial<PreferenceValues>) => form.set(patch);
  const learned = (key: string) => sources[key] === "learned";

  return <form onSubmit={event => { event.preventDefault(); void form.save(); }}>
    {!ready && <Card title="Preferences" appliesTo={appliesTo(scope)}>
      <p className="helper" role="status">Loading these preferences…</p>
    </Card>}
    {ready && <>
      <Card title="Voice &amp; style" appliesTo={appliesTo(scope)}
        description="How it sounds when it answers you, and what it calls itself.">
        <div className="people-fields">
          {voiceAndStyle.map(key => <PreferenceRow key={key} shape={shapes[key]} value={draft[key]}
            learned={learned(key)} disabled={form.saving}
            onChange={value => edit({ [key]: value } as Partial<PreferenceValues>)} />)}
        </div>
      </Card>
      <Card title="Interests" appliesTo={appliesTo(scope)}
        description="What it brings up when it suggests something for you.">
        <div className="people-fields">
          {interests.map(key => <PreferenceRow key={key} shape={shapes[key]} value={draft[key]}
            learned={learned(key)} disabled={form.saving}
            onChange={value => edit({ [key]: value } as Partial<PreferenceValues>)} />)}
        </div>
      </Card>
      <Card title="Your day" appliesTo={appliesTo(scope)}
        description={'What "in the morning" means when you set a reminder.'}>
        <div className="people-fields">
          {yourDay.map(key => <PreferenceRow key={key} shape={shapes[key]} value={draft[key]}
            learned={learned(key)} disabled={form.saving}
            onChange={value => edit({ [key]: value } as Partial<PreferenceValues>)} />)}
        </div>
      </Card>
      <Card title="Scheduled help" appliesTo={appliesTo(scope)}
        description="Summaries Biflok sends you on a schedule of its own.">
        {!maySchedule && <StatusMessage tone="info">
          Only an administrator can change scheduled help. What is set now is shown below.</StatusMessage>}
        <div className="people-fields">
          <Toggle label="Morning brief" checked={draft.morning_brief.enabled} disabled={!maySchedule || form.saving}
            hint="One message in the morning with what is due today."
            onChange={enabled => edit({ morning_brief: { ...draft.morning_brief, enabled } })} />
          <Field label="Morning brief time">
            <input type="time" value={draft.morning_brief.time} disabled={!maySchedule || form.saving}
              onChange={event => edit({ morning_brief: { ...draft.morning_brief, time: event.target.value } })} />
          </Field>
          <Toggle label="Weekly digest" checked={draft.weekly_digest.enabled} disabled={!maySchedule || form.saving}
            hint="What it learned about you in the past week, and what is waiting for review."
            onChange={enabled => edit({ weekly_digest: { ...draft.weekly_digest, enabled } })} />
          <Field label="Weekly digest time">
            <input type="time" value={draft.weekly_digest.time} disabled={!maySchedule || form.saving}
              onChange={event => edit({ weekly_digest: { ...draft.weekly_digest, time: event.target.value } })} />
          </Field>
          <SelectField label="Weekly digest day" value={String(draft.weekly_digest.weekday)}
            disabled={!maySchedule || form.saving}
            options={weekdays.map((day, index) => ({ value: String(index), label: day }))}
            onChange={weekday => edit({ weekly_digest: { ...draft.weekly_digest, weekday: Number(weekday) } })} />
          <PreferenceRow shape={shapes.brief_sections} value={draft.brief_sections} learned={learned("brief_sections")}
            disabled={!maySchedule || form.saving} onChange={brief_sections => edit({ brief_sections })} />
          <Toggle label="Suggest reminders for things you ask for often" checked={draft.routine_suggestions}
            disabled={!maySchedule || form.saving}
            hint="When you ask for the same thing on several days, offer it as a reminder."
            onChange={routine_suggestions => edit({ routine_suggestions })} />
        </div>
      </Card>
      <Card title="Defaults" appliesTo={appliesTo(scope)}
        description="What a request that names no list means.">
        <div className="people-fields">
          {defaultKeys.map(key => <PreferenceRow key={key} shape={shapes[key]} value={draft[key]}
            learned={learned(key)} disabled={form.saving}
            onChange={value => edit({ [key]: value } as Partial<PreferenceValues>)} />)}
        </div>
      </Card>
      <SaveBar saving={form.saving} dirty={form.dirty} onSave={() => void form.save()} onDiscard={form.discard}
        status={form.status} error={form.error} at={savedAt} />
    </>}
  </form>;
}
