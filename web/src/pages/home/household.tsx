// Household: who is in it, which rooms can hear you, and which voices still need a name.
import { Link } from "../../lib/router";
import { Card } from "../../ui";
import { Skeleton, Unreadable, number, type HouseholdBrief } from "./shared";

function Body({ data }: { data: HouseholdBrief }) {
  return <>
    <dl className="home-stats">
      <div><dt>People</dt><dd>{number.format(data.people)}</dd></div>
      <div><dt>Entities bridged</dt><dd>{number.format(data.entities_bridged)}</dd></div>
      <div>
        <dt>Unknown voices</dt>
        <dd className={data.voices_unrecognized > 0 ? "warn" : undefined}>
          <Link to="/people/voices">{number.format(data.voices_unrecognized)}</Link>
        </dd>
      </div>
    </dl>
    <h3 className="home-subhead">Satellites</h3>
    {(data.satellites ?? []).length === 0
      ? <p className="helper">No satellites have reported in yet.</p>
      : <ul className="home-satellites">
        {(data.satellites ?? []).map(satellite => <li key={`${satellite.room}:${satellite.name}`}>
          <span className={`home-dot ${satellite.online ? "ok" : "bad"}`} aria-hidden="true" />
          <span className="home-satellite-room">{satellite.room}</span>
          <span className="home-muted">{satellite.name}</span>
          <span className="visually-hidden">{satellite.online ? " online" : " offline"}</span>
        </li>)}
      </ul>}
    <p className="helper">
      <Link to="/people">Everyone →</Link>
    </p>
  </>;
}

export function Household({ data, loading }: { data: HouseholdBrief | null | undefined; loading: boolean }) {
  return <Card title="Household" className="home-card home-span-7"
    description="The people and the rooms Biflok listens to.">
    {loading && data === undefined ? <Skeleton rows={4} />
      : !data ? <Unreadable />
        : <Body data={data} />}
  </Card>;
}
