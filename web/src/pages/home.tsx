// Home: what the console opens on. Two endpoints, each read once and then every 30 s while visible,
// the widget strip under the hero (one small card per sub page with something going on), plus the colony block, which polls its own authorised snapshot every 15 s when access grants it.
import type { Request } from "../lib/api";
import { YourDay } from "./home/day";
import { FirstSteps } from "./home/first-steps";
import { Hero } from "./home/hero";
import { Homelab } from "./home/lab";
import { Household } from "./home/household";
import { LastWeek } from "./home/week";
import { RightNow } from "./home/right-now";
import { Services } from "./home/services";
import { YourSetup } from "./home/setup";
import { Today } from "./home/today";
import { ColonyOverview } from "./home/colony";
import { HiveCard } from "./home/hive";
import { useOverview, type MeOverview, type WorkbenchOverview } from "./home/shared";
import { Widgets } from "./home/widgets";
import type { HiveLive } from "../lib/hive-view";

export function HomePage({ request, errors, admin }: {
  request: Request;
  errors: (error: unknown) => void;
  admin: boolean;
}) {
  const me = useOverview<MeOverview>(request, "/me/overview", { onAuth: errors });
  const workbench = useOverview<WorkbenchOverview>(request, "/workbench/overview", {
    enabled: admin, onAuth: errors,
  });
  // The Hive's live snapshot feeds both the Active bees widget and the Hive card.
  const live = useOverview<HiveLive>(request, "/hive/live", { enabled: admin, onAuth: errors, every: 15_000 });
  // A Basic sign-in never sees these cards; a Full one sees them unless the server says 403.
  const adminCards = admin && !workbench.denied;

  return <article className="page home">
    <Hero data={me.data} loading={me.loading} failed={me.failed} />
    {admin && <Widgets request={request} onAuth={errors} live={live} />}
    <div className="home-grid">
      {adminCards && <FirstSteps probes={workbench.data?.services} refresh={workbench.refresh} />}
      <YourDay data={me.data?.today} loading={me.loading} />
      <YourSetup assistant={me.data?.assistant} memory={me.data?.memory}
        accounts={me.data?.accounts} loading={me.loading} />
      {me.data?.lab && <Homelab data={me.data.lab} />}
      {adminCards && <>
        <HiveCard live={live} />
        <Services probes={workbench.data?.services} loading={workbench.loading}
          refresh={workbench.refresh} />
        <RightNow data={workbench.data?.now} loading={workbench.loading} />
        <Today data={workbench.data?.today} hourly={workbench.data?.hourly}
          loading={workbench.loading} />
        <Household data={workbench.data?.household} loading={workbench.loading} />
        <LastWeek data={workbench.data?.last_7d} loading={workbench.loading} />
      </>}
      <ColonyOverview request={request} onAuth={errors} />
    </div>
  </article>;
}
