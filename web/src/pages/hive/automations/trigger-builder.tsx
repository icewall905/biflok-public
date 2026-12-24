// Trigger builder (UP-63): presets for daily, weekly, hourly, every N minutes, manual and webhook,
// a Home Assistant state, plus a custom RRULE. It edits a TriggerForm; the words under it say what will happen.
import { formToTrigger, MIN_INTERVAL_MINUTES, triggerWords, WEEKDAYS, type TriggerForm, type TriggerPreset } from "../../../lib/automations";
import { emptyHouseForm, type HouseForm } from "../../../lib/house-view";
import { TextField } from "../../../ui";

const PRESETS: { value: TriggerPreset; label: string }[] = [
  { value: "daily", label: "Every day" },
  { value: "weekly", label: "On some weekdays" },
  { value: "hourly", label: "Every few hours" },
  { value: "minutes", label: "Every few minutes" },
  { value: "manual", label: "Only when I run it" },
  { value: "webhook", label: "When a webhook is called" },
  { value: "ha_state", label: "When something happens in the house" },
  { value: "custom", label: "Custom (RRULE)" },
];
const DAY_LABELS: Record<string, string> = { MO: "Mon", TU: "Tue", WE: "Wed", TH: "Thu", FR: "Fri", SA: "Sat", SU: "Sun" };

export function TriggerBuilder({ value, onChange, slug, idPrefix = "trigger" }: {
  value: TriggerForm;
  onChange: (value: TriggerForm) => void;
  slug: string;
  idPrefix?: string;
}) {
  const set = (patch: Partial<TriggerForm>) => onChange({ ...value, ...patch });
  const result = formToTrigger(value, slug);
  return <fieldset className="trigger-builder">
    <legend>When it runs</legend>
    <div className="trigger-row">
      <label className="field"><span className="field-label">Schedule</span>
        <select value={value.preset} onChange={event => set({ preset: event.target.value as TriggerPreset })}>
          {PRESETS.map(preset => <option key={preset.value} value={preset.value}>{preset.label}</option>)}
        </select>
      </label>
      {(value.preset === "daily" || value.preset === "weekly") &&
        <label className="field"><span className="field-label">At</span>
          <input type="time" value={value.time} onChange={event => set({ time: event.target.value })} required />
        </label>}
      {value.preset === "hourly" &&
        <label className="field"><span className="field-label">Every … hours</span>
          <input type="number" min={1} max={24} value={value.every} onChange={event => set({ every: Number(event.target.value) })} />
        </label>}
      {value.preset === "minutes" &&
        <label className="field"><span className="field-label">Every … minutes</span>
          <input type="number" min={MIN_INTERVAL_MINUTES} max={1440} step={5} value={value.every}
            onChange={event => set({ every: Number(event.target.value) })} />
        </label>}
      {!["manual", "webhook"].includes(value.preset) &&
        <label className="field"><span className="field-label">Time zone</span>
          <input value={value.timezone} onChange={event => set({ timezone: event.target.value })} />
        </label>}
    </div>
    {value.preset === "weekly" && <fieldset className="weekday-picker">
      <legend className="field-label">Days</legend>
      {WEEKDAYS.map(day => <label key={day} className="weekday">
        <input type="checkbox" checked={value.weekdays.includes(day)}
          onChange={event => set({ weekdays: event.target.checked ? [...value.weekdays, day] : value.weekdays.filter(item => item !== day) })} />
        <span>{DAY_LABELS[day]}</span>
      </label>)}
    </fieldset>}
    {value.preset === "custom" &&
      <label className="field"><span className="field-label">RRULE</span>
        <input id={`${idPrefix}-rrule`} className="mono" value={value.rrule} placeholder="FREQ=WEEKLY;BYDAY=MO;BYHOUR=7"
          onChange={event => set({ rrule: event.target.value })} />
        <span className="field-hint">At most {MIN_INTERVAL_MINUTES}-minute intervals. The check below catches mistakes.</span>
      </label>}
    {value.preset === "webhook" && <p className="field-hint">
      After you save, use Make a secret below to get the URL and its secret. Webhook runs can only use read-only tools.
    </p>}
    {value.preset === "ha_state" && <HouseFields value={value.house ?? emptyHouseForm} onChange={house => set({ house })} />}
    <p className="trigger-words" aria-live="polite">
      {result.error ? <span className="field-error">{result.error}</span> : triggerWords(result.trigger)}
    </p>
  </fieldset>;
}

function HouseFields({ value, onChange }: { value: HouseForm; onChange: (value: HouseForm) => void }) {
  const field = (key: keyof HouseForm) => ({ value: value[key], onChange: (text: string) => onChange({ ...value, [key]: text }) });
  return <div className="trigger-house">
    <TextField label="Home Assistant entity" {...field("entity")} placeholder="binary_sensor.front_door" maxLength={255}
      hint="It must also be picked in the Biflok integration in Home Assistant." />
    <TextField label="Becomes" {...field("to")} placeholder="on" maxLength={255} hint="A state. Leave it empty to use a number." />
    <TextField label="Goes above" {...field("above")} inputMode="decimal" />
    <TextField label="Goes below" {...field("below")} inputMode="decimal" />
    <TextField label="Coming from (optional)" {...field("from")} maxLength={255} />
    <TextField label="And stays that way (minutes)" {...field("minutes")} inputMode="decimal" />
    {([["Only from", "start"], ["Until", "end"]] as const).map(([label, key]) => <label key={key} className="field">
      <span className="field-label">{label}</span>
      <input type="time" value={value[key]} onChange={event => onChange({ ...value, [key]: event.target.value })} />
    </label>)}
    <TextField label="Pause between two times (minutes)" {...field("cooldown")} inputMode="decimal" />
    <label className="field wide"><span className="field-label">Only while (optional)</span>
      <textarea className="mono" rows={2} value={value.conditions} placeholder="person.anna = not_home"
        onChange={event => onChange({ ...value, conditions: event.target.value })} />
      <span className="field-hint">One per line, at most five. All of them must hold.</span>
    </label>
    <div className="wide"><TextField label="Say exactly this (optional)" {...field("message")} maxLength={500}
      placeholder="The {name} has been open for {minutes} minutes."
      hint="With a message no model runs. Without one the bee carries out the instruction, with read-only tools." /></div>
    <p className="field-hint wide">A new rule only records what it would have done. Switch it on under House.</p>
  </div>;
}
