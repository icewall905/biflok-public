// Tools: the extra tool sets Biflok may call, and the weather lookup they answer with.
import { useState } from "react";
import { api } from "../lib/api";
import { Card, SaveBar, SecretField, SelectField, StatusMessage, TextField, useAction,
  useSettingsForm } from "../ui";
import { type ConversationView, loadConversation, saveConversation } from "./conversation-form";
import { LoadPanel, useLoaded } from "./loaded";
import { ToolSourcesCard } from "./tool-sources";

/** What the settings search matches, beyond the section title. */
export const keywords = ["tool sources", "mcp server", "openapi", "sql function", "registered tools",
  "weather", "weather city", "weather language", "weather units", "openweathermap key",
  "tool calling"];

type SettingsKey = { tools_enabled: boolean };
type Overview = { conversation: ConversationView; secret_storage: boolean; biflok: SettingsKey };

export function ToolsSettings({ errors }: { errors: (error: unknown) => void }) {
  const overview = useLoaded(async () => await api<Overview>("/settings"));
  if (overview.problem || !overview.value) {
    return <LoadPanel title="Weather" problem={overview.problem} onRetry={overview.reload}
      description="The city, language and units a forecast is answered in." />;
  }
  const { conversation, secret_storage } = overview.value;
  const settingsKey = overview.value.biflok;
  return <>
    <ToolSourcesCard toolsEnabled={settingsKey?.tools_enabled === true} errors={errors} />
    <WeatherCard conversation={conversation} canStoreKey={secret_storage} onCleared={overview.reload} />
  </>;
}

function WeatherCard({ conversation, canStoreKey, onCleared }: {
  conversation: ConversationView;
  canStoreKey: boolean;
  onCleared: () => void;
}) {
  const [key, setKey] = useState("");
  const remove = useAction(() => saveConversation({}, { clear: true }));
  const form = useSettingsForm<ConversationView>({
    load: loadConversation,
    save: async draft => {
      const saved = await saveConversation({
        weather_city: draft.weather_city?.trim() || null,
        weather_language: draft.weather_language.trim(),
        weather_units: draft.weather_units,
      }, { key });
      setKey("");
      return saved;
    },
    initial: conversation,
    leaveMessage: "You have unsaved weather settings. Leave them?",
  });

  async function removeKey() {
    if (await remove.run()) onCleared();
  }

  return <Card title="Weather" appliesTo="Whole household"
    description="Where a forecast comes from, and how it is worded, when somebody asks about the weather.">
    <form onSubmit={event => { event.preventDefault(); void form.save(); }}>
      <TextField label="City" value={form.draft.weather_city ?? ""} maxLength={100}
        placeholder="City, country code" onChange={weather_city => form.set({ weather_city })}
        hint="Used when nobody names a place. Leave it blank to ask every time." />
      <TextField label="Language code" value={form.draft.weather_language} required
        pattern="[a-z]{2}(_[a-z]{2})?" maxLength={5} placeholder="en"
        onChange={weather_language => form.set({ weather_language })}
        hint="The language the forecast is written in, as two letters." />
      <SelectField label="Units" value={form.draft.weather_units}
        onChange={weather_units => form.set({ weather_units: weather_units as ConversationView["weather_units"] })}
        options={[{ value: "metric", label: "Celsius" }, { value: "imperial", label: "Fahrenheit" },
          { value: "standard", label: "Kelvin" }]}
        hint="How temperatures are spoken and written." />
      <SecretField label="OpenWeatherMap key" value={key} onChange={setKey} stored={form.draft.has_weather_key}
        canStore={canStoreKey} clearing={remove.busy} onClear={() => void removeKey()}
        hint="Blank keeps the stored key. Without a key the weather lookup is not offered." />
      {!canStoreKey && <p className="helper">
        Set BIFLOK_SECRET_KEY in the deployment to store the key from the console.
      </p>}
      {remove.error && <StatusMessage tone="error">{remove.error}</StatusMessage>}
      <SaveBar saving={form.saving} dirty={form.dirty} onSave={() => void form.save()} onDiscard={form.discard}
        status={form.status} error={form.error} at={form.draft.updated_at} by={form.draft.updated_by} />
    </form>
  </Card>;
}
