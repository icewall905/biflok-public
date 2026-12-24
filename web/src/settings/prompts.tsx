// Settings → Prompts (UP-65): every system prompt key with its description and an "Overridden"
// badge; an editor that shows the built-in default beside the override; Reset to default. Saves
// use base_rev, so a change from elsewhere is never overwritten.
import { useEffect, useState } from "react";

import { api, APIError } from "../lib/api";
import { Link } from "../lib/router";
import { Badge, Button, Card, ConfirmButton, StatusMessage } from "../ui";
import { LoadPanel, useLoaded } from "./loaded";

/** What the settings search matches, beyond the section title. */
export const keywords = ["prompts", "system prompt", "instructions", "morning brief", "research guidance",
  "delegation", "override", "reset to default"];

export type PromptRow = {
  key: string;
  description: string;
  default: string;
  override: string | null;
  max_length: number;
  rev: number;
  updated_at: string | null;
};

export function PromptsSettings() {
  const prompts = useLoaded(async () => (await api<{ prompts: PromptRow[] }>("/hive/prompts")).prompts);
  if (prompts.problem || !prompts.value) {
    return <LoadPanel title="Prompts" problem={prompts.problem} onRetry={prompts.reload}
      description="The built-in instructions Biflok gives its models." />;
  }
  return <div className="prompt-settings">
    <p className="field-hint">Each prompt starts as Biflok&apos;s built-in default. An override replaces it for the whole household
      until you reset it. Every save shows up in <Link to="/hive/changes">Changes</Link>.</p>
    {prompts.value.map(row => <PromptCard key={row.key} initial={row} />)}
  </div>;
}

export function PromptCard({ initial }: { initial: PromptRow }) {
  const [row, setRow] = useState(initial);
  const [open, setOpen] = useState(false);
  const [draft, setDraft] = useState(initial.override ?? initial.default);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<{ tone: "ok" | "error" | "warn"; text: string } | null>(null);
  useEffect(() => { setDraft(row.override ?? row.default); }, [row]);

  const effective = row.override ?? row.default;
  const dirty = draft !== effective;
  const tooLong = draft.length > row.max_length;
  const id = `prompt-${row.key.replace(/[^a-z0-9]+/gi, "-")}`;

  async function reload() {
    setRow(await api<PromptRow>(`/hive/prompts/${encodeURIComponent(row.key)}`));
  }

  async function act(work: () => Promise<unknown>, done: string) {
    setBusy(true);
    setNotice(null);
    try {
      await work();
      await reload();
      setNotice({ tone: "ok", text: done });
    } catch (error) {
      if (error instanceof APIError && error.status === 409) {
        await reload();
        setNotice({ tone: "warn", text: "Someone changed this prompt since you opened it. It now shows their version; your edit wasn't saved." });
      } else {
        setNotice({ tone: "error", text: error instanceof Error ? error.message : "Couldn't save." });
      }
    } finally {
      setBusy(false);
    }
  }

  const save = () => act(() => api(`/hive/prompts/${encodeURIComponent(row.key)}`, { body: draft, base_rev: row.rev }, "PUT"), "Saved.");
  const reset = () => act(() => api(`/hive/prompts/${encodeURIComponent(row.key)}/reset`, { base_rev: row.rev }), "Back to the default.");

  return <Card className="prompt-card" title={<span className="prompt-key"><code>{row.key}</code>
    {row.override !== null ? <Badge tone="accent">Overridden</Badge> : <Badge>Default</Badge>}</span>}
    description={row.description}
    actions={<Button aria-expanded={open} aria-controls={id} onClick={() => setOpen(!open)}>{open ? "Close" : "Edit"}</Button>}>
    {open && <div id={id} className="prompt-editor">
      <div className="prompt-columns">
        <label className="field"><span className="field-label">{row.override !== null ? "Your override" : "Prompt (editing makes an override)"}</span>
          <textarea rows={12} value={draft} onChange={event => setDraft(event.target.value)} spellCheck />
          <span className={tooLong ? "field-error" : "field-hint"}>{draft.length} / {row.max_length} characters</span>
        </label>
        <div className="field">
          <span className="field-label" id={`${id}-default`}>Built-in default</span>
          <pre className="prompt-default" aria-labelledby={`${id}-default`} tabIndex={0}>{row.default}</pre>
        </div>
      </div>
      <div aria-live="polite">{notice && <StatusMessage tone={notice.tone}>{notice.text}</StatusMessage>}</div>
      <div className="button-line">
        <Button variant="primary" busy={busy} disabled={!dirty || tooLong || !draft.trim()} onClick={() => void save()}>Save</Button>
        <Button variant="secondary" disabled={!dirty || busy} onClick={() => setDraft(effective)}>Discard</Button>
        {row.override !== null && <ConfirmButton variant="secondary" busy={busy} confirmLabel="Reset to default"
          onConfirm={() => void reset()}>Reset to default</ConfirmButton>}
      </div>
    </div>}
  </Card>;
}
