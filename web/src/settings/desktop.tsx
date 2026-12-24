// Desktop Bee: what the bee on your PC may do. Its own screen and input tools are always there;
// this page adds Biflok's other tools (web search, lists, reminders...) so it can work as a
// general assistant while you sit at the computer.
import { useEffect, useState } from "react";
import { api } from "../lib/api";
import { toolCatalog, type CatalogTool } from "../lib/automations";
import { Card, Checkbox, NumberField, SaveBar, Toggle, useSettingsForm } from "../ui";
import { LoadPanel, useLoaded } from "./loaded";

/** What the settings search matches, beyond the section title. */
export const keywords = ["desktop", "desktop bee", "computer", "pc", "screen", "assistant", "tools",
  "remote", "phone", "steps"];

export type DesktopView = {
  enabled: boolean;
  max_steps: number;
  observe_min_seconds: number;
  confirm_tools: string[];
  allowed_server_tools: string[];
  allow_server_writes: boolean;
  retain_turn_text: boolean;
  remote_enabled: boolean;
  updated_at: string | null;
  updated_by: string | null;
};

const load = () => api<DesktopView>("/settings/desktop");

async function save(draft: DesktopView): Promise<DesktopView> {
  const { updated_at: _at, updated_by: _by, ...value } = draft;
  return api<DesktopView>("/settings/desktop", value, "PUT");
}

/** The tools this page can add: Biflok's own, not the bee's screen tools, which it always has. */
export function assistantTools(catalog: readonly CatalogTool[]): CatalogTool[] {
  return catalog.filter(tool => !tool.id.startsWith("desktop.")).sort((a, b) => a.id.localeCompare(b.id));
}

/** Add or remove one tool id, keeping the rest of the list (wildcards included) as it was. */
export function toggled(list: readonly string[], id: string, on: boolean): string[] {
  return on ? (list.includes(id) ? [...list] : [...list, id]) : list.filter(item => item !== id);
}

export function DesktopSettings() {
  const loaded = useLoaded(load);
  const [catalog, setCatalog] = useState<CatalogTool[] | null>(null);
  useEffect(() => {
    void toolCatalog(api).then(result => setCatalog(result.tools ?? [])).catch(() => setCatalog([]));
  }, []);
  if (loaded.problem || !loaded.value) {
    return <LoadPanel title="Desktop Bee" problem={loaded.problem} onRetry={loaded.reload}
      description="What the bee on your computer may do." />;
  }
  return <DesktopCard desktop={loaded.value} catalog={catalog ?? []} />;
}

function DesktopCard({ desktop, catalog }: { desktop: DesktopView; catalog: readonly CatalogTool[] }) {
  const form = useSettingsForm<DesktopView>({
    load, save, initial: desktop, leaveMessage: "You have unsaved Desktop Bee settings. Leave them?",
  });
  const draft = form.draft;
  const tools = assistantTools(catalog);
  const reads = tools.filter(tool => tool.access === "read");
  const writes = tools.filter(tool => tool.access !== "read");
  const picked = (id: string) => draft.allowed_server_tools.includes(id);
  const pick = (id: string, on: boolean) =>
    form.set({ allowed_server_tools: toggled(draft.allowed_server_tools, id, on) });
  const listed = new Set(tools.map(tool => tool.id));
  const other = draft.allowed_server_tools.filter(id => !listed.has(id));

  return <Card title="Desktop Bee" appliesTo="Whole household"
    description="The bee in the Desktop Bee app sees your screen and can use the mouse and keyboard. Add Biflok's other tools here to use it as a general assistant at your computer.">
    <form onSubmit={event => { event.preventDefault(); void form.save(); }}>
      <Toggle label="Desktop Bee may connect" checked={draft.enabled}
        onChange={enabled => form.set({ enabled })}
        hint="Off refuses every Desktop Bee session." />
      <NumberField label="Steps per request" min={1} max={60} step={1} value={draft.max_steps}
        onChange={value => form.set({ max_steps: value ?? 25 })}
        hint="How many looks and actions one request may take." />
      <NumberField label="Background note at most every (seconds)" min={10} max={300} step={5}
        value={draft.observe_min_seconds}
        onChange={value => form.set({ observe_min_seconds: value ?? 20 })} />

      <fieldset className="tool-picker">
        <legend>Tools that look things up</legend>
        {reads.length === 0 && <p className="hint">No read tools are available.</p>}
        {reads.map(tool => <Checkbox key={tool.id} label={<><code>{tool.id}</code> {tool.description}</>}
          checked={picked(tool.id)} onChange={on => pick(tool.id, on)} />)}
      </fieldset>

      <Checkbox label="Also allow tools that change things" checked={draft.allow_server_writes}
        onChange={allow_server_writes => form.set({ allow_server_writes })}
        hint="Reminders, lists, notes, notifications and similar. Biflok's tool rules still apply. A tool that asks for confirmation is refused here, because Desktop Bee cannot confirm it." />
      {draft.allow_server_writes && <fieldset className="tool-picker">
        <legend>Tools that change things</legend>
        {writes.length === 0 && <p className="hint">No write tools are available.</p>}
        {writes.map(tool => <Checkbox key={tool.id}
          label={<><code>{tool.id}</code> {tool.description}{tool.confirmation ? " (asks for confirmation, so it is refused here)" : ""}</>}
          checked={picked(tool.id)} onChange={on => pick(tool.id, on)} />)}
      </fieldset>}
      {other.length > 0 && <p className="hint">Also allowed: {other.map(id => <code key={id}>{id} </code>)}</p>}

      <Checkbox label="Allow control from the phone app" checked={draft.remote_enabled}
        onChange={remote_enabled => form.set({ remote_enabled })}
        hint="Each computer also has to allow it in its own Desktop Bee settings." />
      <Checkbox label="Keep typed text in traces" checked={draft.retain_turn_text}
        onChange={retain_turn_text => form.set({ retain_turn_text })}
        hint="Off: a trace says that something was typed, not what." />
      <SaveBar saving={form.saving} dirty={form.dirty} onSave={() => void form.save()} onDiscard={form.discard}
        status={form.status} error={form.error} at={draft.updated_at} by={draft.updated_by} />
    </form>
  </Card>;
}
