// Device control: which Home Assistant entities a conversation may command.
import { useState } from "react";
import { api } from "../lib/api";
import { Button, Card, Checkbox, SaveBar, SelectField, StatusMessage, TextField, Toggle, useAction,
  useSettingsForm } from "../ui";
import type { HomeAssistantSettings } from "../lib/types";
import { LoadPanel, useLoaded } from "./loaded";

/** What the server stores for the policy, with the revision it was read at. */
export type HomeControlPolicy = {
  enabled: boolean;
  mode: "all" | "allowlist" | "blocklist";
  allowlist: string[];
  blocklist: string[];
  connection_revision: string | null;
  updated_at: string | null;
  updated_by: string | null;
};

/** What the settings search matches, beyond the section title. */
export const keywords = ["device control", "entity", "allowlist", "blocklist", "whitelist", "blacklist",
  "lights", "locks", "where commands may go"];

type Entity = { id: string; name: string };
type Overview = {
  home_assistant: HomeAssistantSettings;
  home_assistant_control: HomeControlPolicy;
  secret_storage: boolean;
};

export function DeviceControlSettings() {
  const overview = useLoaded(async () => await api<Overview>("/settings"));
  if (overview.problem || !overview.value) {
    return <LoadPanel title="Device control" problem={overview.problem} onRetry={overview.reload}
      description="Which entities may receive a command from a conversation." />;
  }
  const connection = overview.value.home_assistant;
  const ready = Boolean(connection.url && connection.has_token && overview.value.secret_storage);
  return <ControlCard policy={overview.value.home_assistant_control} ready={ready} />;
}

function ControlCard({ policy, ready }: { policy: HomeControlPolicy; ready: boolean }) {
  const form = useSettingsForm<HomeControlPolicy>({
    load: async () => (await api<Overview>("/settings")).home_assistant_control,
    save: draft => api<HomeControlPolicy>("/settings/home-assistant/control", {
      enabled: draft.enabled, mode: draft.mode, allowlist: draft.allowlist, blocklist: draft.blocklist,
      connection_revision: draft.connection_revision,
    }, "PUT"),
    initial: policy,
    leaveMessage: "You have unsaved device control settings. Leave them?",
  });
  const entities = useAction(async () => (await api<{ entities: Entity[] }>("/settings/home-assistant/entities")).entities);
  const draft = form.draft;
  const listMode = draft.mode === "all" ? undefined : draft.mode;
  const selected = listMode ? draft[listMode] : [];
  const names = new Map(entities.result?.map(entity => [entity.id, entity.name]));
  const [search, setSearch] = useState("");
  const query = search.trim().toLowerCase();
  const matches = entities.result?.filter(entity => `${entity.name} ${entity.id}`.toLowerCase().includes(query));

  function select(entity: string, checked: boolean) {
    if (!listMode) return;
    const current = draft[listMode];
    const next = checked ? [...current, entity].sort() : current.filter(id => id !== entity);
    form.set(listMode === "allowlist" ? { allowlist: next } : { blocklist: next });
  }

  return <Card title="Device control" appliesTo="Whole household"
    description="Which Home Assistant entities a conversation may switch, open or lock.">
    <form onSubmit={event => { event.preventDefault(); void form.save(); }}>
      <Toggle label="Allow device commands" checked={draft.enabled} disabled={!ready}
        onChange={enabled => form.set({ enabled })}
        hint="Explicit on/off, open/close and lock/unlock commands, never a guess." />
      <SelectField label="Which entities" value={draft.mode} disabled={!ready || !draft.enabled}
        onChange={mode => form.set({ mode: mode as HomeControlPolicy["mode"] })}
        options={[
          { value: "all", label: "Every entity" },
          { value: "allowlist", label: "Only the listed entities" },
          { value: "blocklist", label: "Every entity except the listed" },
        ]}
        hint="Each entry names the entity itself; Home Assistant can still run the automations and groups around it." />
      {listMode && <>
        {selected.length > 0 && <ul className="revision-list">
          {selected.map(id => <li key={id}>
            <span>{names.get(id) ?? id}</span>
            <Button variant="link" disabled={!ready || form.saving} onClick={() => select(id, false)}>
              {`Remove ${names.get(id) ?? id}`}
            </Button>
          </li>)}
        </ul>}
        <div className="button-line">
          <Button variant="secondary" busy={entities.busy} disabled={!ready} onClick={() => void entities.run()}>
            {entities.result ? "Reload the entity list" : "Load the entity list"}
          </Button>
        </div>
        {entities.error && <StatusMessage tone="error">{entities.error}</StatusMessage>}
        {matches && <>
          <TextField label="Find an entity" value={search} onChange={setSearch} />
          <div className="home-control-entities">
            {matches.slice(0, 60).map(entity => <Checkbox key={entity.id} checked={selected.includes(entity.id)}
              disabled={!ready || form.saving} label={<span>{entity.name}<small>{entity.id}</small></span>}
              onChange={checked => select(entity.id, checked)} />)}
            {!matches.length && <p className="helper">No matching entities.</p>}
          </div>
          {matches.length > 60 && <p className="helper">Showing 60 of {matches.length}. Search to narrow the list.</p>}
        </>}
      </>}
      {!ready && <p className="helper">Save the Home Assistant URL and access token first.</p>}
      <SaveBar saving={form.saving} dirty={form.dirty} onSave={() => void form.save()} onDiscard={form.discard}
        status={form.status} error={form.error} at={draft.updated_at} by={draft.updated_by} />
    </form>
  </Card>;
}
