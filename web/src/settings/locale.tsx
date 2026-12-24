// Region and formats: how every page writes dates, times, numbers and temperatures, and
// which clock and units the assistant answers with. Denmark is the default.
import { api } from "../lib/api";
import { type Locale, colonTime, defaultLocale, setLocale } from "../lib/locale";
import { Card, SaveBar, SelectField, useSettingsForm, type Option } from "../ui";
import { LoadPanel, useLoaded } from "./loaded";

/** What the settings search matches, beyond the section title. */
export const keywords = ["locale", "region", "language", "time zone", "timezone", "clock", "24-hour", "12-hour",
  "metric", "imperial", "celsius", "fahrenheit", "date format", "week start", "denmark"];

export type LocaleView = Locale & { updated_at: string | null; updated_by: string | null };

const regions: Option[] = [
  { value: "en-DK", label: "English (Denmark)" },
  { value: "da-DK", label: "Dansk (Danmark)" },
  { value: "en-GB", label: "English (United Kingdom)" },
  { value: "en-IE", label: "English (Ireland)" },
  { value: "en-US", label: "English (United States)" },
  { value: "sv-SE", label: "Svenska (Sverige)" },
  { value: "nb-NO", label: "Norsk bokmål (Norge)" },
  { value: "de-DE", label: "Deutsch (Deutschland)" },
  { value: "nl-NL", label: "Nederlands (Nederland)" },
  { value: "fr-FR", label: "Français (France)" },
];

function zones(current: string): string[] {
  const listed = typeof Intl.supportedValuesOf === "function" ? Intl.supportedValuesOf("timeZone") : [];
  return [...new Set([current, defaultLocale.timezone, ...listed])].sort();
}

const load = () => api<LocaleView>("/locale");

async function save(draft: LocaleView): Promise<LocaleView> {
  const { updated_at: _at, updated_by: _by, ...value } = draft;
  const saved = await api<LocaleView>("/settings/locale", value, "PUT");
  setLocale(saved);
  return saved;
}

export function LocaleSettings() {
  const loaded = useLoaded(load);
  if (loaded.problem || !loaded.value) {
    return <LoadPanel title="Region and formats" problem={loaded.problem} onRetry={loaded.reload}
      description="How dates, times, numbers and units are written." />;
  }
  return <LocaleCard locale={loaded.value} />;
}

function LocaleCard({ locale }: { locale: LocaleView }) {
  const form = useSettingsForm<LocaleView>({
    load, save, initial: locale, leaveMessage: "You have unsaved region settings. Leave them?",
  });
  const draft = form.draft;
  const sample = new Date();
  const preview = new Intl.DateTimeFormat(draft.region, {
    dateStyle: "full", timeStyle: "short", timeZone: draft.timezone, hourCycle: draft.clock === "24h" ? "h23" : "h12",
  });
  return <Card title="Region and formats" appliesTo="Whole household"
    description="How the console writes dates, times, numbers and temperatures, and the clock and units replies use.">
    <form onSubmit={event => { event.preventDefault(); void form.save(); }}>
      <SelectField label="Region format" value={draft.region} options={regions}
        onChange={region => form.set({ region })}
        hint="Sets date order, month names and number separators. English (Denmark) keeps English words in Danish order. Times always use a colon (14:30)." />
      <SelectField label="Time zone" value={draft.timezone} options={zones(draft.timezone)}
        onChange={timezone => form.set({ timezone })}
        hint="Europe/Copenhagen follows CET in winter and CEST in summer. A person's own time zone still wins for their replies." />
      <SelectField label="Clock" value={draft.clock}
        options={[{ value: "24h", label: "24-hour (14:30)" }, { value: "12h", label: "12-hour (2:30 pm)" }]}
        onChange={clock => form.set({ clock: clock as Locale["clock"] })} />
      <SelectField label="Units" value={draft.units}
        options={[{ value: "metric", label: "Metric (km, kg, litres)" }, { value: "imperial", label: "Imperial (miles, lb, gallons)" }]}
        onChange={units => form.set({ units: units as Locale["units"] })}
        hint="A person's own units preference still wins for their replies." />
      <SelectField label="Temperature" value={draft.temperature}
        options={[{ value: "celsius", label: "Celsius (°C)" }, { value: "fahrenheit", label: "Fahrenheit (°F)" }]}
        onChange={value => form.set({ temperature: value as Locale["temperature"] })} />
      <SelectField label="Week starts on" value={draft.week_start}
        options={[{ value: "monday", label: "Monday" }, { value: "sunday", label: "Sunday" }]}
        onChange={week_start => form.set({ week_start: week_start as Locale["week_start"] })} />
      <p className="helper" role="status">Preview: {colonTime(preview, sample)} · {previewTemperature(draft)}</p>
      <SaveBar saving={form.saving} dirty={form.dirty} onSave={() => void form.save()} onDiscard={form.discard}
        status={form.status} error={form.error} at={draft.updated_at} by={draft.updated_by} />
    </form>
  </Card>;
}

function previewTemperature(draft: Locale): string {
  const degrees = draft.temperature === "fahrenheit" ? 21 * 9 / 5 + 32 : 21;
  return new Intl.NumberFormat(draft.region, {
    style: "unit", unit: draft.temperature, maximumFractionDigits: 0,
  }).format(degrees);
}

