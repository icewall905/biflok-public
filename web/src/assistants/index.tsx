// Hive › Home Assistant bee: the personas the household talks to, as one bee.
import type { PageProps } from "../lib/api";
import { AssistantDesigner } from "./designer";
import { Page, Tabs } from "../ui";
import { HowRepliesWork } from "./how-replies-work";

/** The Home Assistant bee's row in Hive › Bees; its edit, runs and history pages are the usual bee pages. */
export const HOME_ASSISTANT_BEE = "home-assistant";

export const assistantTabs = [
  { id: "assistants", label: "Personas", to: "/hive/bees/home-assistant" },
  { id: "assistants.shared", label: "Shared instructions", to: "/hive/bees/home-assistant/instructions" },
  { id: "assistants.routing", label: "Routing", to: "/hive/bees/home-assistant/routing" },
  { id: "hive.bee.edit", label: "Bee settings", to: "/hive/bees/home-assistant/edit" },
  { id: "hive.bee.history", label: "History", to: "/hive/bees/home-assistant/history" },
] as const;

export function AssistantsPage({ request, errors }: PageProps) {
  return <Page title="Home Assistant bee">
    <Tabs tabs={assistantTabs} active="assistants" />
    <HowRepliesWork />
    <AssistantDesigner request={request} errors={errors} />
  </Page>;
}
