// Right now: the few numbers that say what Biflok is doing this minute.
import { Card } from "../../ui";
import { Meter } from "./charts";
import { Skeleton, Unreadable, number, type NowBrief } from "./shared";

function Body({ data }: { data: NowBrief }) {
  return <>
    <dl className="home-stats">
      <div>
        <dt>Answering now</dt>
        <dd>{number.format(data.in_flight)}</dd>
      </div>
      <div>
        <dt>Bridges connected</dt>
        <dd>{number.format(data.bridges_connected)}</dd>
      </div>
      <div>
        <dt>Jobs in the next hour</dt>
        <dd>{number.format(data.jobs_due_next_hour)}</dd>
      </div>
    </dl>
    <h3 className="home-subhead">Model slots</h3>
    {(data.llm_slots ?? []).length === 0
      ? <p className="helper">No streaming slots reported.</p>
      : <ul className="home-slots">
        {(data.llm_slots ?? []).map(slot => <li key={slot.backend}>
          <span className="home-slot-name">{slot.backend}</span>
          <Meter used={slot.used} max={slot.max} label={slot.backend} />
          <span className="home-slot-count">{number.format(slot.used)} / {number.format(slot.max)}</span>
        </li>)}
      </ul>}
  </>;
}

export function RightNow({ data, loading }: { data: NowBrief | null | undefined; loading: boolean }) {
  return <Card title="Right now" className="home-card home-span-5"
    description="What Biflok is doing this minute.">
    {loading && data === undefined ? <Skeleton rows={4} />
      : !data ? <Unreadable />
        : <Body data={data} />}
  </Card>;
}
