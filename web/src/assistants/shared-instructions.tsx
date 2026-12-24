// Assistants › Shared instructions: the household's system prompt and its revisions.
import { useState } from "react";
import { APIError, api } from "../lib/api";
import { date } from "../lib/format";
import type { Revision, User } from "../lib/types";
import { Badge, Button, Card, Field, Page, SaveBar, StatusMessage, Tabs, TextField,
  useSettingsForm } from "../ui";
import { assistantTabs } from "./index";
import { HowRepliesWork } from "./how-replies-work";

type Draft = { assistant_name: string; system_prompt: string };

const blank: Draft = { assistant_name: "", system_prompt: "" };
const toDraft = (revision?: Revision): Draft => revision
  ? { assistant_name: revision.assistant_name, system_prompt: revision.system_prompt }
  : blank;

export function SharedInstructionsPage({ user, errors }: {
  user: User;
  errors: (error: unknown) => void;
}) {
  const [revisions, setRevisions] = useState<Revision[]>();
  const [problem, setProblem] = useState("");
  const [loaded, setLoaded] = useState("");
  const canEdit = user.role === "admin";
  const active = revisions?.[0];

  function report(error: unknown) {
    if (error instanceof APIError && error.status === 401) errors(error);
    else setProblem((error as Error).message);
  }

  async function history() {
    const rows = await api<Revision[]>("/revisions");
    setRevisions(rows);
    return rows;
  }

  const form = useSettingsForm<Draft>({
    initial: blank,
    errors,
    load: async () => toDraft((await history())[0]),
    save: async draft => {
      const current = revisions?.[0];
      if (!current) throw new Error("The active revision could not be read. Reload the page.");
      const result = await api<{ id: number }>("/revisions", { base_revision: current.id, ...draft });
      setProblem("");
      setLoaded(`Revision ${result.id} is active.`);
      return toDraft((await history())[0]);
    },
  });

  function set(patch: Partial<Draft>) {
    setLoaded("");
    form.set(patch);
  }

  return <Page title="Home Assistant bee">
    <Tabs tabs={assistantTabs} active="assistants.shared" />
    <HowRepliesWork />
    <Card title="Shared instructions" appliesTo="Whole household"
      description="The system prompt every reply starts from, and the name the assistant answers to. Saving one makes it the active revision.">
      {revisions === undefined && <StatusMessage tone="info">Loading the active revision…</StatusMessage>}
      <TextField label="Assistant name" value={form.draft.assistant_name} maxLength={80} readOnly={!canEdit}
        onChange={assistant_name => set({ assistant_name })} />
      <Field label="System instructions"
        hint="Up to 12,000 characters. Written for the household, not for one person.">
        <textarea value={form.draft.system_prompt} rows={8} maxLength={12000} readOnly={!canEdit}
          onChange={event => set({ system_prompt: event.target.value })} />
      </Field>
      {active && <p className="helper">Active revision {active.id} · {active.author} ·{" "}
        {date.format(new Date(active.created_at))}</p>}
      {canEdit
        ? <SaveBar saving={form.saving} dirty={form.dirty} saveLabel="Save revision"
          onSave={() => void form.save()} onDiscard={form.discard}
          status={loaded || form.status} error={form.error || problem} />
        : <>
          {problem && <StatusMessage tone="error">{problem}</StatusMessage>}
          <StatusMessage tone="info">Only an admin may change the shared instructions.</StatusMessage>
        </>}
    </Card>
    <Card title="Revision history" appliesTo="Whole household"
      description="Every published system prompt, newest first. Loading one puts it in the editor; saving it makes it active.">
      {revisions?.length
        ? <ul className="revision-list">{revisions.map(revision => <li key={revision.id}>
          <span>Revision {revision.id}</span>
          <span className="revision-meta">{revision.assistant_name} · {revision.author} ·{" "}
            {date.format(new Date(revision.created_at))}</span>
          {revision.id === active?.id
            ? <Badge tone="ok">Active</Badge>
            : canEdit && <Button onClick={() => {
              form.set(toDraft(revision));
              setLoaded(`Revision ${revision.id} is in the editor. Save it to make it active.`);
            }}>Load into editor</Button>}
        </li>)}</ul>
        : <p className="helper">{revisions ? "No revisions yet." : "Loading revision history…"}</p>}
    </Card>
  </Page>;
}