// RepeatPicker and WhenField: the repeat presets, their RRULEs and the "parse a phrase" button.
import { useState } from "react";
import type { ReactNode } from "react";
import { useAction } from "./form";
import { Field, SelectField, TextField } from "./field";
import { StatusMessage } from "./status";
import { dateTime } from "../lib/locale";

export type RepeatPreset = { id: string; label: string; rule: string };

export const customPreset = "custom";

/** Every preset either page offered, plus the two clock-time ones watches use. */
export const repeatPresets: readonly RepeatPreset[] = [
  { id: "none", label: "Does not repeat", rule: "" },
  { id: "hourly", label: "Every hour", rule: "FREQ=HOURLY" },
  { id: "daily", label: "Every day", rule: "FREQ=DAILY" },
  { id: "daily-09", label: "Every day at 09:00", rule: "FREQ=DAILY;BYHOUR=9;BYMINUTE=0" },
  { id: "daily-18", label: "Every day at 18:00", rule: "FREQ=DAILY;BYHOUR=18;BYMINUTE=0" },
  { id: "weekdays", label: "Weekdays", rule: "FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR" },
  { id: "weekdays-09", label: "Weekdays at 09:00", rule: "FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR;BYHOUR=9;BYMINUTE=0" },
  { id: "weekly", label: "Every week", rule: "FREQ=WEEKLY" },
  { id: "monthly", label: "Every month", rule: "FREQ=MONTHLY" },
];

export type RepeatValue = { preset: string; custom: string };

export const bareRule = (rule: string) => rule.trim().toUpperCase().replace(/^RRULE:/, "");

/** The rule to send for a value: empty when it does not repeat, the typed phrase when custom. */
export function repeatRule(value: RepeatValue, presets: readonly RepeatPreset[] = repeatPresets): string {
  if (value.preset === customPreset) return value.custom.trim();
  return presets.find(preset => preset.id === value.preset)?.rule ?? "";
}

/** The preset a stored rule came from, or `custom` when it matches none. */
export function presetFor(rule: string | null | undefined,
  presets: readonly RepeatPreset[] = repeatPresets): string {
  if (!rule) return presets[0]?.id ?? "none";
  const wanted = bareRule(rule);
  return presets.find(preset => preset.rule && bareRule(preset.rule) === wanted)?.id ?? customPreset;
}

export function RepeatPicker({ value, onChange, presets = repeatPresets, label = "Repeat", disabled = false,
  hint }: {
  value: RepeatValue;
  onChange: (value: RepeatValue) => void;
  presets?: readonly RepeatPreset[];
  label?: string;
  disabled?: boolean;
  hint?: ReactNode;
}) {
  return <>
    <SelectField label={label} value={value.preset} disabled={disabled} hint={hint}
      options={[...presets.map(preset => ({ value: preset.id, label: preset.label })),
        { value: customPreset, label: "Custom phrase" }]}
      onChange={preset => onChange({ ...value, preset })} />
    {value.preset === customPreset && <>
      <TextField label="Repeat phrase" value={value.custom} maxLength={200} disabled={disabled}
        placeholder="every Thursday" hint="Words such as every Thursday or every 2 days, or an RRULE such as FREQ=WEEKLY;BYDAY=TH."
        onChange={custom => onChange({ ...value, custom })} />
    </>}
  </>;
}

const pad = (value: number) => String(value).padStart(2, "0");

/** ISO instant to the value a datetime-local input expects, in local time. */
export function pickerValue(iso: string): string {
  if (!iso) return "";
  const at = new Date(iso);
  if (Number.isNaN(at.valueOf())) return "";
  return `${at.getFullYear()}-${pad(at.getMonth() + 1)}-${pad(at.getDate())}T${pad(at.getHours())}:${pad(at.getMinutes())}`;
}

export function fromPicker(value: string): string {
  return value ? new Date(value).toISOString() : "";
}

export type ParsedWhen = { at: string; echo: string; timezone: string; repeat?: string };

export function WhenField({ value, onChange, parse, disabled = false, label = "When", phrasePlaceholder,
  hint }: {
  value: { phrase: string; when: string };
  onChange: (patch: { phrase?: string; when?: string; preset?: string; custom?: string }) => void;
  parse?: (text: string) => Promise<ParsedWhen>;
  disabled?: boolean;
  label?: string;
  phrasePlaceholder?: string;
  hint?: ReactNode;
}) {
  const [parsed, setParsed] = useState("");
  const action = useAction(async () => {
    const text = value.phrase.trim();
    if (!text || !parse) return undefined;
    const result = await parse(text);
    onChange({ when: result.at, ...(result.repeat ? { preset: customPreset, custom: result.repeat } : {}) });
    setParsed(`Parsed in ${result.timezone}: ${result.echo}.`);
    return result;
  });

  return <>
    <Field label={label} hint={hint}>
      <input value={value.phrase} maxLength={200} disabled={disabled || action.busy}
        placeholder={phrasePlaceholder ?? "tomorrow at 08:00"}
        onChange={event => { setParsed(""); onChange({ phrase: event.target.value, when: "" }); }} />
    </Field>
    <div className="row-actions">
      {parse && <button type="button" className="secondary" disabled={disabled || action.busy || !value.phrase.trim()}
        onClick={() => void action.run()}>
        {action.busy ? "Parsing…" : "Parse"}
      </button>}
      {value.when && <span className="helper">{dateTime(value.when)}</span>}
    </div>
    {parsed && <p className="helper">{parsed}</p>}
    {action.error && <StatusMessage tone="error">{action.error}</StatusMessage>}
    <Field label="Or choose the exact time">
      <input type="datetime-local" value={pickerValue(value.when)} disabled={disabled}
        onChange={event => { setParsed(""); onChange({ when: fromPicker(event.target.value) }); }} />
    </Field>
  </>;
}
