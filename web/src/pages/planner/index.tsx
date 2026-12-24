// Planner: the household's week, and what Biflok does for you on a schedule.
import type { PageProps } from "../../lib/api";
import { Redirect, useRoute, WATCHES_IN_HIVE } from "../../lib/router";
import { Page, Tabs } from "../../ui";
import { PackagesPage } from "./packages";
import { ResearchPage } from "./research";
import { RemindersPage } from "./reminders";
import { WatchesPage } from "./watches";
import { WeekPage } from "./week";

// An admin's Watches tab opens the Hive's automations filtered to watches; everyone else keeps the
// personal Watches page, because the Hive is an admin area (UP-66).
const tabsFor = (admin: boolean) => [
  { id: "week", label: "Week", to: "/planner/week" },
  { id: "reminders", label: "Reminders", to: "/planner/reminders" },
  { id: "watches", label: "Watches", to: admin ? WATCHES_IN_HIVE : "/planner/watches" },
  { id: "packages", label: "Packages", to: "/planner/packages" },
  { id: "research", label: "Research", to: "/planner/research" },
];

export function PlannerPage({ admin = false, ...props }: PageProps & { admin?: boolean }) {
  const current = useRoute();
  if (admin && current.page === "watches") return <Redirect to={WATCHES_IN_HIVE} />;
  return <Page title="Planner" blurb="The household's week, reminders, watches, packages and research.">
    <Tabs tabs={tabsFor(admin)} active={current.page} />
    {current.page === "week" ? <WeekPage {...props} />
      : current.page === "research" ? <ResearchPage {...props} id={current.params.id} />
      : current.page === "watches" ? <WatchesPage {...props} />
      : current.page === "packages" ? <PackagesPage {...props} />
        : <RemindersPage {...props} />}
  </Page>;
}
