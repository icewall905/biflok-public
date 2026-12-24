// My assistant: who answers you, what it knows about you, and what it has done.
import type { PageProps } from "../../lib/api";
import { useRoute } from "../../lib/router";
import { ActivityPanels, KnowledgePanels, PreferencesForm, type PersonScope } from "../../person";
import { Page, Tabs } from "../../ui";
import { AssistantPanel } from "./assistant-panel";

const tabs = [
  { id: "assistant", label: "Assistant", to: "/me/assistant" },
  { id: "knowledge", label: "What it knows", to: "/me/knowledge" },
  { id: "activity", label: "Activity", to: "/me/activity" },
] as const;

const me: PersonScope = { kind: "me" };

export function MyAssistantPage({ request, errors, admin = false }: PageProps & { admin?: boolean }) {
  const current = useRoute();
  const panels = { request, errors, admin };
  return <Page title="My assistant">
    <Tabs tabs={tabs} active={current.page} />
    {current.page === "knowledge" ? <KnowledgePanels {...panels} scope={me} />
      : current.page === "activity" ? <ActivityPanels {...panels} scope={me} />
        : <>
          <AssistantPanel request={request} errors={errors} />
          <PreferencesForm {...panels} scope={me} />
        </>}
  </Page>;
}
