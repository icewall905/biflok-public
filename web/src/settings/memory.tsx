// Memory: the curation schedule and the memory v2 switches a turn reads.
import { api } from "../lib/api";
import { date } from "../lib/format";
import type { CurationSettings, MemoryV2Settings } from "../lib/types";
import { Button, Card, NumberField, SaveBar, StatusMessage, Toggle, useAction, useSettingsForm } from "../ui";
import { Link } from "../lib/router";
import { LoadPanel, useLoaded } from "./loaded";

/** What the settings search matches, beyond the section title. */
export const keywords = ["curation", "interval", "run now", "last run", "memory v2", "recall",
  "session gap", "sticky seconds", "history turns", "episodes", "duplicates"];

type Overview = { curation: CurationSettings; memory_v2: MemoryV2Settings };

const defaultIntervalHours = 24;

const memoryV2Payload = (draft: MemoryV2Settings) => ({
  enabled: draft.enabled,
  session_gap_min: draft.session_gap_min,
  personal_history_turns: draft.personal_history_turns,
  satellite_thread_turns: draft.satellite_thread_turns,
  satellite_window_min: draft.satellite_window_min,
  sticky_seconds: draft.sticky_seconds,
  recall_budget_chars: draft.recall_budget_chars,
  recall_max_items: draft.recall_max_items,
  recall_min_score: draft.recall_min_score,
  episode_min_turns: draft.episode_min_turns,
});

export function MemorySettings() {
  const overview = useLoaded(async () => await api<Overview>("/settings"));
  if (overview.problem || !overview.value) {
    return <LoadPanel title="Curation" problem={overview.problem} onRetry={overview.reload}
      description="When Biflok tidies the household's memories, and what a reply may recall." />;
  }
  return <>
    <CurationCard curation={overview.value.curation} />
    <MemoryV2Card settings={overview.value.memory_v2} />
  </>;
}

function CurationCard({ curation }: { curation: CurationSettings }) {
  const run = useAction(async () => api<{ removed: number }>("/memories/curate", {}));
  const form = useSettingsForm<CurationSettings>({
    load: async () => (await api<Overview>("/settings")).curation,
    save: draft => api<CurationSettings>("/settings/curation",
      { enabled: draft.enabled, interval_hours: draft.interval_hours }, "PUT"),
    initial: curation,
    leaveMessage: "You have an unsaved curation setting. Leave it?",
  });
  const removed = run.result?.removed;
  return <Card title="Curation" appliesTo="Whole household"
    description="A scheduled tidy-up that removes duplicate memories and low-importance ones nobody touched for 180 days."
    actions={<Button variant="secondary" busy={run.busy} disabled={form.dirty || form.saving}
      onClick={() => void run.run()}>Run now</Button>}>
    <form onSubmit={event => { event.preventDefault(); void form.save(); }}>
      <Toggle label="Curate memories on a schedule" checked={form.draft.enabled}
        onChange={enabled => form.set({ enabled })}
        hint="Off, memories are only removed by hand." />
      <NumberField label="Hours between runs" min={1} max={168} step={1} value={form.draft.interval_hours}
        onChange={interval_hours => form.set({ interval_hours: interval_hours ?? defaultIntervalHours })}
        hint="The worker runs one pass per interval, so 24 is once a day." />
      <p className="helper">
        Run now tidies every person at once, whatever the schedule says. Review what it keeps
        under <Link to="/memory">Memory</Link>.
      </p>
      <SaveBar saving={form.saving} dirty={form.dirty} onSave={() => void form.save()} onDiscard={form.discard}
        status={form.status} error={form.error} at={form.draft.updated_at} by={form.draft.updated_by} />
    </form>
    {run.error && <StatusMessage tone="error">{run.error}</StatusMessage>}
    {removed !== undefined && <StatusMessage tone={removed > 0 ? "ok" : "info"}>
      {removed > 0 ? `Removed ${removed} ${removed === 1 ? "memory" : "memories"}.` : "Nothing to remove."}
    </StatusMessage>}
    <p className="helper">{curation.last_run_at
      ? `Last run ${date.format(new Date(curation.last_run_at))} · removed ${curation.removed} of ${curation.decisions} considered.`
      : "Has not run yet."}</p>
  </Card>;
}

function MemoryV2Card({ settings }: { settings: MemoryV2Settings }) {
  const form = useSettingsForm<MemoryV2Settings>({
    load: () => api<MemoryV2Settings>("/settings/memory-v2"),
    save: draft => api<MemoryV2Settings>("/settings/memory-v2", memoryV2Payload(draft), "PUT"),
    initial: settings,
    leaveMessage: "You have unsaved memory v2 settings. Leave them?",
  });
  const draft = form.draft;
  return <Card title="Memory v2" appliesTo="Whole household"
    description="How much history, how much recall and how long a voice keeps the thread in one reply.">
    <form onSubmit={event => { event.preventDefault(); void form.save(); }}>
      <Toggle label="Use memory v2" checked={draft.enabled} onChange={enabled => form.set({ enabled })}
        hint="Off, every prompt is built exactly as it was before memory v2." />
      <NumberField label="Gap that ends a session (minutes)" min={1} max={1440} step={1}
        value={draft.session_gap_min} onChange={session_gap_min => form.set({ session_gap_min: session_gap_min ?? 30 })}
        hint="Turns closer together than this count as one session; a longer gap starts a new one." />
      <NumberField label="Earlier turns of the person's own thread" min={0} max={30} step={1}
        value={draft.personal_history_turns}
        onChange={personal_history_turns => form.set({ personal_history_turns: personal_history_turns ?? 12 })}
        hint="How many past exchanges of that person go in front of the turn." />
      <NumberField label="Earlier turns at the same satellite" min={0} max={30} step={1}
        value={draft.satellite_thread_turns}
        onChange={satellite_thread_turns => form.set({ satellite_thread_turns: satellite_thread_turns ?? 6 })}
        hint="What was said in that room, whoever said it." />
      <NumberField label="How far back the room's thread goes (minutes)" min={0} max={1440} step={1}
        value={draft.satellite_window_min}
        onChange={satellite_window_min => form.set({ satellite_window_min: satellite_window_min ?? 10 })}
        hint="Older turns in that room are left out." />
      <NumberField label="Keep the thread for an unknown voice (seconds)" min={0} max={3600} step={10}
        value={draft.sticky_seconds} onChange={sticky_seconds => form.set({ sticky_seconds: sticky_seconds ?? 180 })}
        hint="An unrecognised voice this soon after a recognised one keeps the same thread." />
      <NumberField label="Room for recalled memories (characters)" min={0} max={8000} step={100}
        value={draft.recall_budget_chars}
        onChange={recall_budget_chars => form.set({ recall_budget_chars: recall_budget_chars ?? 1600 })}
        hint="0 recalls nothing. A larger budget pushes the reply later." />
      <NumberField label="Most memories in one reply" min={0} max={20} step={1} value={draft.recall_max_items}
        onChange={recall_max_items => form.set({ recall_max_items: recall_max_items ?? 6 })}
        hint="The best matches, up to this many." />
      <NumberField label="Lowest match score a memory needs" min={0} max={1} step={0.05}
        value={draft.recall_min_score}
        onChange={recall_min_score => form.set({ recall_min_score: recall_min_score ?? 0.35 })}
        hint="Higher is stricter: fewer memories, closer to the question." />
      <NumberField label="Shortest session worth an episode" min={1} max={50} step={1}
        value={draft.episode_min_turns}
        onChange={episode_min_turns => form.set({ episode_min_turns: episode_min_turns ?? 2 })}
        hint="A session with fewer exchanges than this is not written up as an episode." />
      <SaveBar saving={form.saving} dirty={form.dirty} onSave={() => void form.save()} onDiscard={form.discard}
        status={form.status} error={form.error} at={draft.updated_at} by={draft.updated_by} />
    </form>
  </Card>;
}
