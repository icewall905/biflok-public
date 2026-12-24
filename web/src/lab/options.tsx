// Lab options: the four conversation defaults only the lab uses, saved with the whole section.
import { useEffect, useState } from "react";
import { api } from "../lib/api";
import type { AssistantProfile, ConversationSettings, SettingsView } from "../lib/types";
import { Button, Card, NumberField, SaveBar, SelectField, Toggle, useSettingsForm } from "../ui";

export type ConversationView = ConversationSettings & {
  updated_at?: string | null;
  updated_by?: string | null;
};

type PersonRow = { key: string; display_name: string };

/** Written by the console for its own use; the server rejects them in a PUT body. */
const consoleOnly = new Set(["has_weather_key", "updated_at", "updated_by"]);

/** The whole section as it arrived, with only the lab's own fields changed. */
export function conversationPayload(draft: ConversationView): Record<string, unknown> {
  const payload: Record<string, unknown> = {};
  for (const [key, value] of Object.entries(draft)) if (!consoleOnly.has(key)) payload[key] = value;
  payload.lab_memory_person = draft.lab_memory_person?.trim() || null;
  return payload;
}

const undefaulted: ConversationView = {
  mixed_home_control: false,
  lab_assistant: "biflok",
  weather_city: null,
  weather_language: "en",
  weather_units: "metric",
  has_weather_key: false,
  history_turns: 10,
  lab_memory_person: null,
  lab_memory_limit: 5,
  hold_after_seconds: 4,
  acknowledge_after_seconds: 0.2,
  handoff_after_seconds: 20,
  background_max_seconds: 300,
};

export function LabOptions({ errors }: { errors: (error: unknown) => void }) {
  const [open, setOpen] = useState(false);
  const [assistants, setAssistants] = useState<AssistantProfile[]>([]);
  const [people, setPeople] = useState<PersonRow[]>([]);
  const form = useSettingsForm<ConversationView>({
    load: async () => (await api<SettingsView>("/settings")).conversation,
    save: async draft => await api<ConversationView>("/settings/conversation", conversationPayload(draft), "PUT"),
    initial: undefaulted,
    errors,
    leaveMessage: "You have unsaved lab options. Leave the lab?",
  });

  useEffect(() => {
    void api<AssistantProfile[]>("/assistants").then(setAssistants).catch(errors);
    void api<PersonRow[]>("/people").then(setPeople).catch(errors);
  }, []);

  // Never fold away a pending edit or a save in flight.
  const shown = open || form.dirty || form.saving;
  return <Card title="Lab options" appliesTo="Whole household"
    description="What a test turn may do, which assistant it starts with, and whose memories it recalls."
    actions={<Button variant="secondary" aria-expanded={shown} disabled={form.dirty || form.saving}
      onClick={() => setOpen(!open)}>
      {shown ? "Hide options" : "Show options"}
    </Button>}>
    {shown && <form onSubmit={event => { event.preventDefault(); void form.save(); }}>
      <Toggle label="Handle a device command followed by a question" checked={form.draft.mixed_home_control}
        onChange={mixed_home_control => form.set({ mixed_home_control })}
        hint="A test turn may switch a device and answer a question in the same turn. Home Assistant must allow device control." />
      <SelectField label="Default assistant" value={form.draft.lab_assistant}
        onChange={lab_assistant => form.set({ lab_assistant })}
        options={assistants.map(assistant => ({ value: assistant.id, label: assistant.name }))}
        hint="The assistant the lab opens with." />
      <NumberField label="Memories recalled per turn" min={1} max={10} step={1} value={form.draft.lab_memory_limit}
        onChange={limit => form.set(current => ({ ...current, lab_memory_limit: limit ?? current.lab_memory_limit }))}
        hint="How many memories one reply may recall. It applies to every turn, not only the lab." />
      <SelectField label="Memory person" value={form.draft.lab_memory_person ?? ""}
        onChange={person => form.set({ lab_memory_person: person || null })}
        options={[{ value: "", label: "Not set" },
          ...people.map(person => ({ value: person.key, label: person.display_name }))]}
        hint="Whose memories the lab recalls." />
      <SaveBar saving={form.saving} dirty={form.dirty} onSave={() => void form.save()} onDiscard={form.discard}
        status={form.status} error={form.error} at={form.draft.updated_at} by={form.draft.updated_by} />
    </form>}
  </Card>;
}
