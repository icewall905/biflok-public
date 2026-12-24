// The last seven days at a glance: how many turns, and how many of them failed.
import { Card } from "../../ui";
import { WeekBars } from "./charts";
import { Skeleton, Unreadable, number, type DayPoint } from "./shared";

function Body({ days }: { days: DayPoint[] }) {
  if (days.length === 0) return <p className="helper">No turns in the last seven days.</p>;
  const turns = days.reduce((sum, day) => sum + day.turns, 0);
  const failed = days.reduce((sum, day) => sum + day.failed, 0);
  return <>
    <WeekBars days={days} />
    <p className="home-week-total">
      <strong>{number.format(turns)}</strong> {turns === 1 ? "turn" : "turns"}
      {failed > 0 && <span className="home-bad"> · {number.format(failed)} failed</span>}
    </p>
  </>;
}

export function LastWeek({ data, loading }: { data: DayPoint[] | null | undefined; loading: boolean }) {
  return <Card title="Last 7 days" className="home-card home-span-5"
    description="Turns and failures, day by day.">
    {loading && data === undefined ? <Skeleton rows={4} />
      : !data ? <Unreadable />
        : <Body days={data} />}
  </Card>;
}
