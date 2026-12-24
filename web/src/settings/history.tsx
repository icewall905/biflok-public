// Change history: every settings revision, each row naming the section it changed.
import { api } from "../lib/api";
import { capitalised, date, readable } from "../lib/format";
import { Link } from "../lib/router";
import type { SettingRevision } from "../lib/types";
import { Card, DataTable, StatusMessage } from "../ui";
import { useLoaded } from "./loaded";

/** What the settings search matches, beyond the section title. */
export const keywords = ["change history", "revisions", "who changed", "snapshot", "audit"];

/** The section names the server writes, and the settings section each one is edited in. */
const sections: Record<string, string> = {
  home_assistant: "home-assistant",
  home_assistant_control: "device-control",
  model_endpoints: "models",
  conversation: "conversation",
  memory_v2: "memory",
  curation: "memory",
  music_assistant: "music",
  notifications: "household-alerts",
  matrix_bot: "matrix",
  locale: "locale",
};

function sectionLabel(section: string) {
  return section === "model_endpoints" ? "Models & runtime" : capitalised(readable(section));
}

export function HistorySettings() {
  const revisions = useLoaded(async () => (await api<{ revisions: SettingRevision[] }>("/settings/revisions")).revisions);
  return <Card title="Change history" appliesTo="Whole household"
    description="Every settings revision, newest first; open a row to change that section again.">
    {revisions.problem ? <StatusMessage tone="error">{revisions.problem}</StatusMessage>
      : <DataTable rows={revisions.value ?? []} rowKey={revision => revision.id}
        loading={!revisions.value} empty="No settings changes recorded yet."
        columns={[
          { key: "id", header: "#", text: revision => `#${revision.id}`,
            render: revision => `#${revision.id}` },
          { key: "section", header: "Section", text: revision => sectionLabel(revision.section),
            render: revision => sections[revision.section]
              ? <Link to={`/settings/${sections[revision.section]}`}>{sectionLabel(revision.section)}</Link>
              : sectionLabel(revision.section) },
          { key: "author", header: "Who", text: revision => revision.author },
          { key: "created_at", header: "When", align: "end",
            text: revision => date.format(new Date(revision.created_at)),
            render: revision => <time dateTime={revision.created_at}>
              {date.format(new Date(revision.created_at))}
            </time> },
        ]} />}
  </Card>;
}
