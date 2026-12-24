// The colony block on the Overview page (SW-D03, SOL-19): the work this account owns
// and, for an administrator, the operational pool summary. Nothing here replaces the
// existing Overview cards — health, deliveries and recent turns keep their own
// authorised endpoints in `home.tsx`.
//
// The whole block hangs on the shared `GET /access` read that the shell already primes:
// while `colony` is false it renders nothing and never mounts the poller, so no
// `/admin/api/colony/overview` request leaves the page. A Basic or linked account sees
// only its own queued/active counts and recent missions. Pools need the admin
// capability, and an unlinked admin gets pools with null counts and no missions.
//
// Loading, offline, stale, empty and capacity presentation comes from SW-D09's shared
// `pages/colony/data-state.tsx`, so this block uses the same wording as the Colony and
// Missions pages. Each recent mission links to its route through the router's own encoder.

import { APIError, type Request } from "../../lib/api";
import type { Access, MissionSummary, Overview, Pool } from "../../lib/colony";
import { capitalised, date } from "../../lib/format";
import { href, pathFor } from "../../lib/router";
import { useColonyAccess, useColonyPoll } from "../../lib/use-colony-poll";
import { Card } from "../../ui";
import {
  CapacityState, DataState, EmptyResult, PoolStateBadge, StatusNote, poolStateSummary,
  type ColonyDataStateInput,
} from "../colony/data-state";
import { number } from "./shared";

/** What the shared access read allows this block to show. */
export type ColonyOverviewAccess = {
  /** False keeps the block off the page and keeps the poller unmounted. */
  show: boolean;
  /** Owning missions is a separate grant from reading operational pools. */
  missions: boolean;
  /** Pools are the admin capability. */
  capacity: boolean;
};

/**
 * Read the block's grants out of `GET /access`. `colony` is the server's union of the
 * two narrower grants, so a false sub-grant always wins here even if a payload says
 * otherwise: no mission counts without `missions`, no pools without `capacity`.
 */
export function colonyOverviewAccess(access: Access | null | undefined): ColonyOverviewAccess {
  const colony = access?.colony === true;
  const missions = colony && access?.missions === true;
  const capacity = colony && access?.capacity === true;
  return { show: missions || capacity, missions, capacity };
}

/** A shadow mission has no goal; SOL-19 displays it as a research observation. */
export const missionGoal = (mission: MissionSummary) => mission.goal ?? "Research observation";

/** `awaiting_approval` reads as "Awaiting approval", not as a machine key. */
export const missionStatusLabel = (status: MissionSummary["status"]) =>
  capitalised(status.replaceAll("_", " "));

function recentMissionSummary(missions: readonly MissionSummary[]): string {
  if (missions.length === 0) return "No recent missions.";
  const counts = new Map<string, number>();
  for (const mission of missions) {
    const label = missionStatusLabel(mission.status);
    counts.set(label, (counts.get(label) ?? 0) + 1);
  }
  const parts = [...counts]
    .sort(([leftLabel, leftCount], [rightLabel, rightCount]) =>
      rightCount - leftCount || (leftLabel < rightLabel ? -1 : leftLabel > rightLabel ? 1 : 0))
    .map(([label, count]) => `${count} ${label}`);
  return `Recent missions: ${parts.join(", ")}.`;
}

export function overviewSummary(data: Overview | null | undefined, access: ColonyOverviewAccess): string {
  if (!data) return "";
  const parts: string[] = [];
  if (access.missions) {
    if (data.queued === null || data.active === null) parts.push("Owned counts unavailable.");
    else parts.push(`Queued: ${data.queued}. Active: ${data.active}.`);
    parts.push(recentMissionSummary(data.recent_missions.slice(0, 5)));
  }
  if (access.capacity) parts.push(poolStateSummary(data.pools));
  return parts.join(" ");
}

function RecentMissionsTable({ missions }: { missions: readonly MissionSummary[] }) {
  return <div className="data-table">
    <div className="table-wrap">
      <table className="home-colony-table">
        <caption className="visually-hidden">Five most recent missions you own</caption>
        <thead>
          <tr>
            <th scope="col">Mission</th>
            <th scope="col">Status</th>
            <th scope="col">Started</th>
          </tr>
        </thead>
        <tbody>
          {missions.map(mission => <tr key={mission.id}>
            <td><a href={href(pathFor("missions.detail", { id: mission.id }))}>{missionGoal(mission)}</a></td>
            <td>{missionStatusLabel(mission.status)}</td>
            <td>{date.format(new Date(mission.created_at))}</td>
          </tr>)}
        </tbody>
      </table>
    </div>
  </div>;
}

function PoolCapacityTable({ pools }: { pools: readonly Pool[] }) {
  return <div className="data-table">
    <div className="table-wrap">
      <table className="home-colony-table">
        <caption className="visually-hidden">Operational pool capacity</caption>
        <thead>
          <tr>
            <th scope="col">Pool</th>
            <th scope="col">State</th>
            <th scope="col" className="align-end">In use</th>
            <th scope="col" className="align-end">Capacity</th>
            <th scope="col" className="align-end">Queued</th>
            <th scope="col" className="align-end">Quarantined</th>
          </tr>
        </thead>
        <tbody>
          {pools.map(pool => <tr key={pool.pool}>
            <td>{pool.pool}</td>
            <td><PoolStateBadge state={pool.state} /></td>
            <td className="align-end">{pool.used}</td>
            <td className="align-end">{pool.capacity}</td>
            <td className="align-end">{pool.queued}</td>
            <td className="align-end">{pool.quarantined}</td>
          </tr>)}
        </tbody>
      </table>
    </div>
  </div>;
}

/**
 * Owned work: queued and active counts plus the five most recent owned missions.
 * Without the mission grant the counts stay null and the list stays empty, whatever the
 * snapshot carries, and the card says so instead of printing a zero.
 */
export function OwnedWork({ data, missions }: { data: Overview; missions: boolean }) {
  const counts = missions
    ? [{ label: "Queued", value: data.queued }, { label: "Active", value: data.active }]
    : [{ label: "Queued", value: null }, { label: "Active", value: null }];
  const recent = missions ? data.recent_missions.slice(0, 5) : [];
  return <Card title="Your colony work" appliesTo="You"
    description="Missions you own; active means running or awaiting approval.">
    <dl className="home-stats home-stats-wide">
      {counts.map(({ label, value }) => <div key={label}>
        <dt>{label}</dt>
        <dd>{value === null ? "—" : number.format(value)}</dd>
      </div>)}
    </dl>
    {!missions
      ? <p className="helper">This account has no mission access, so owned counts and missions are not available.</p>
      : <>
        {(data.queued === null || data.active === null) &&
          <p className="helper">Owned counts are unavailable for this account.</p>}
        <h3 className="home-subhead">Five most recent missions</h3>
        {recent.length === 0
          ? <EmptyResult title="No owned missions yet." />
          : <RecentMissionsTable missions={recent} />}
      </>}
  </Card>;
}

/**
 * Operational pools, administrators only: aggregate counts per opaque pool key. The
 * shared `CapacityState` says "Capacity unavailable" for an empty or absent pool set,
 * never "all idle".
 */
export function Capacity({ pools }: { pools: Pool[] | null | undefined }) {
  return <Card title="Endpoint capacity" appliesTo="Whole household"
    description="Operational pool aggregates; no worker, mission or model detail.">
    <CapacityState pools={pools}>
      <PoolCapacityTable pools={(pools ?? []).slice(0, 32)} />
    </CapacityState>
  </Card>;
}

/** One snapshot, with the shared data-state freshness line and placeholders. */
export function ColonyOverviewBody({ state, access }: {
  state: ColonyDataStateInput & { data: Overview | null };
  access: ColonyOverviewAccess;
}) {
  return <>
    <StatusNote text={overviewSummary(state.data ?? null, access)} />
    <DataState state={state} className="home-span-12">
      {data => <>
        <OwnedWork data={data} missions={access.missions} />
        {access.capacity && <Capacity pools={data.pools} />}
      </>}
    </DataState>
  </>;
}

function ColonyOverviewLive({ request, onAuth, access }: {
  request: Request;
  /** A 401 only: the other Home cards keep transient failures on the card too. */
  onAuth?: (error: unknown) => void;
  access: ColonyOverviewAccess;
}) {
  const poll = useColonyPoll({ kind: "overview" }, {
    request,
    onError: error => {
      if (error instanceof APIError && error.status === 401) onAuth?.(error);
    },
  });
  return <ColonyOverviewBody state={poll} access={access} />;
}

/**
 * The Overview's colony block. The shared access read decides everything: while
 * `colony` is false the component returns before `ColonyOverviewLive` exists, so the
 * polling hook — the only thing that calls `/colony/overview` — never mounts.
 */
export function ColonyOverview({ request, onAuth }: {
  request: Request;
  /** The page's session sink: a lost session leaves the page, a transient failure does not. */
  onAuth?: (error: unknown) => void;
}) {
  const access = useColonyAccess(request);
  const gate = colonyOverviewAccess(access.access);
  if (!gate.show) return null;
  return <ColonyOverviewLive request={request} onAuth={onAuth} access={gate} />;
}
