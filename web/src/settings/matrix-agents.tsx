// Agents on Matrix: every bee's own account, and who they write to first.
import { useState } from "react";
import { api } from "../lib/api";
import type { MatrixAgents, MatrixPersonOption } from "../lib/types";
import { Card, ConfirmButton, SaveBar, StatusMessage, TextField, Toggle, reportProblem, useSettingsForm } from "../ui";
import { Link } from "../lib/router";

type Draft = { enabled: boolean; greet: string[] };
type Line = { tone: "ok" | "error"; text: string };

function save(name: string, content: string) {
  const url = URL.createObjectURL(new Blob([content], { type: "application/yaml" }));
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = name;
  anchor.click();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

/** One agent's state in a few words. */
export function agentState(agent: MatrixAgents["agents"][number]): string {
  if (agent.problem) return agent.problem;
  if (!agent.user_id) return "No account yet";
  if (!agent.enabled) return "Switched off";
  return agent.rooms === 1 ? "1 chat" : agent.rooms ? `${agent.rooms} chats` : "No chats yet";
}

export function AgentsCard({ agents, people, linked, canStore, onChanged }: {
  agents: MatrixAgents;
  people: MatrixPersonOption[];
  linked: string[];
  canStore: boolean;
  onChanged: () => void;
}) {
  const draftFrom = (value: MatrixAgents): Draft => ({ enabled: value.enabled, greet: value.greet });
  const form = useSettingsForm<Draft>({
    load: async () => draftFrom(await api<MatrixAgents>("/settings/matrix/agents")),
    save: async draft => {
      const saved = await api<MatrixAgents>("/settings/matrix/agents", draft, "PUT");
      onChanged();
      return draftFrom(saved);
    },
    initial: draftFrom(agents),
    leaveMessage: "You have unsaved Matrix settings. Leave them?",
  });
  const draft = form.draft;
  const [pushUrl, setPushUrl] = useState(agents.push_url ?? window.location.origin);
  const [busy, setBusy] = useState(false);
  const [line, setLine] = useState<Line>();

  async function createFile() {
    setBusy(true);
    try {
      const file = await api<{ filename: string; content: string }>(
        "/settings/matrix/agents/registration", { push_url: pushUrl.trim() }, "POST");
      save(file.filename, file.content);
      setLine({ tone: "ok", text: "Downloaded. Add the file to app_service_config_files on the homeserver, restart it, then turn the agents on." });
      form.set({ enabled: false });
      onChanged();
    } catch (error) {
      reportProblem(error);
      setLine({ tone: "error", text: (error as Error).message });
    } finally {
      setBusy(false);
    }
  }

  const greetable = people.filter(person => linked.includes(person.key));
  return <Card title="Agents" appliesTo="Whole household"
    description="Every agent has a Matrix account of its own. A new agent gets one within seconds, says hello to its owner, and answers direct messages as itself.">
    <form onSubmit={event => { event.preventDefault(); void form.save(); }}>
      <Toggle label="Agents on Matrix" checked={draft.enabled} disabled={!agents.configured}
        onChange={enabled => form.set({ enabled })}
        hint={agents.configured ? "Off, the accounts stay but nobody is answered or written to."
          : "Create the registration file below first."} />
      {greetable.length > 0 && <fieldset>
        <legend>Every agent says hello to</legend>
        {greetable.map(person => <Toggle key={person.key} label={person.display_name}
          checked={draft.greet.includes(person.key)}
          onChange={on => form.set({
            greet: on ? [...draft.greet, person.key] : draft.greet.filter(key => key !== person.key),
          })} />)}
        <p className="helper">Anybody else can start a chat, and an agent writes to them when it has something for them.</p>
      </fieldset>}
      <SaveBar saving={form.saving} dirty={form.dirty} onSave={() => void form.save()} onDiscard={form.discard}
        status={form.status} error={form.error} at={agents.updated_at} by={agents.updated_by} />
    </form>
    <h3 className="subheading">Accounts</h3>
    <ul className="revision-list">
      {agents.agents.map(agent => <li key={agent.id}>
        <span><Link to={`/hive/bees/${encodeURIComponent(agent.id)}`}>{agent.name}</Link>
          {agent.user_id && <> <code>{agent.user_id}</code></>}</span>
        <span className="revision-meta">{agentState(agent)}</span>
      </li>)}
    </ul>
    <h3 className="subheading">Homeserver registration</h3>
    <TextField label="Address the homeserver reaches Biflok at" value={pushUrl} maxLength={2048}
      onChange={setPushUrl}
      hint="The file lets Biflok create and use accounts named @bee_… on the homeserver, and nothing else." />
    <div className="button-line">
      <ConfirmButton variant="secondary" busy={busy} disabled={!canStore || !pushUrl.trim()}
        confirmLabel={agents.configured ? "Replace the tokens and turn the agents off" : "Create it"}
        onConfirm={() => void createFile()}>
        {agents.configured ? "Create a new registration file" : "Create registration file"}
      </ConfirmButton>
    </div>
    {line && <StatusMessage tone={line.tone}>{line.text}</StatusMessage>}
  </Card>;
}
