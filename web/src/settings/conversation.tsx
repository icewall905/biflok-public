// Conversation: the one conversation setting left here is how much history a reply carries.
// The lab's own fields live on the Lab page and the reply timings live under Models.
import { api } from "../lib/api";
import { Card, NumberField, SaveBar, useSettingsForm } from "../ui";
import { type ConversationView, loadConversation, saveConversation } from "./conversation-form";
import { LoadPanel, useLoaded } from "./loaded";

/** What the settings search matches, beyond the section title. */
export const keywords = ["history", "previous turns", "conversation history", "memory of the thread"];

type Overview = { conversation: ConversationView };

export function ConversationSettings() {
  const overview = useLoaded(async () => await api<Overview>("/settings"));
  if (overview.problem || !overview.value) {
    return <LoadPanel title="History" problem={overview.problem} onRetry={overview.reload}
      description="How many earlier turns travel with each new request." />;
  }
  return <HistoryCard conversation={overview.value.conversation} />;
}

function HistoryCard({ conversation }: { conversation: ConversationView }) {
  const form = useSettingsForm<ConversationView>({
    load: loadConversation,
    save: draft => saveConversation({ history_turns: draft.history_turns }),
    initial: conversation,
    leaveMessage: "You have an unsaved history setting. Leave it?",
  });
  return <Card title="History" appliesTo="Whole household"
    description="How many earlier turns travel with each new request, so a reply can follow the thread.">
    <form onSubmit={event => { event.preventDefault(); void form.save(); }}>
      <NumberField label="Previous turns" min={0} max={20} step={1} value={form.draft.history_turns}
        onChange={history_turns => form.set({ history_turns: history_turns ?? 0 })}
        hint="0 sends none. Every extra turn costs tokens and slows the first word of a reply." />
      <SaveBar saving={form.saving} dirty={form.dirty} onSave={() => void form.save()} onDiscard={form.discard}
        status={form.status} error={form.error} at={form.draft.updated_at} by={form.draft.updated_by} />
    </form>
  </Card>;
}
