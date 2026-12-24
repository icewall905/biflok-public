// The Hive card on Home (UP-66): the Hive is the console's landing page now, and Home keeps a way
// there with the colony's counts and whether anything needs you.
import { hiveStatus, type HiveLive } from "../../lib/hive-view";
import { Link } from "../../lib/router";
import { Badge, Card } from "../../ui";
import { Skeleton, Unreadable, number, type Polled } from "./shared";

export function HiveCard({ live }: { live: Polled<HiveLive> }) {
  if (live.denied) return null;
  const status = hiveStatus(live.data);
  const counts = live.data?.counts;
  return <Card title="Hive" appliesTo="Whole household" className="home-card home-span-12 home-hive"
    description="Every bee and automation, what each is doing now, and what needs you."
    actions={<Link className="action" to="/hive">Open the Hive</Link>}>
    {live.loading && !live.data ? <Skeleton rows={1} />
      : !live.data || !counts ? <Unreadable />
        : <p className="home-hive-line">
          <Badge tone={status.tone}>{status.label}</Badge>{" "}
          {number.format(counts.bees)} {counts.bees === 1 ? "bee" : "bees"},{" "}
          {number.format(counts.automations)} {counts.automations === 1 ? "automation" : "automations"},{" "}
          {number.format(counts.runs_today)} {counts.runs_today === 1 ? "run" : "runs"} and{" "}
          {number.format(counts.changes_today)} {counts.changes_today === 1 ? "change" : "changes"} today.
        </p>}
  </Card>;
}
