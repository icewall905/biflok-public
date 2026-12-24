// Your day: the next thing, and the counts that are worth a glance.
import { Link } from "../../lib/router";
import { Card, EmptyState } from "../../ui";
import { Skeleton, Unreadable, clock, number, parsed, shortWeekday, type TodayBrief } from "./shared";

const plural = (count: number, one: string, many: string) => `${number.format(count)} ${count === 1 ? one : many}`;

const when = (at: Date) => at.toDateString() === new Date().toDateString()
  ? clock.format(at) : `${shortWeekday.format(at)} ${clock.format(at)}`;

function Body({ data }: { data: TodayBrief }) {
  const quiet = !data.next_event && !data.reminders_due_today && !data.packages_on_way
    && !data.active_watches && !data.pending_suggestions;
  if (quiet) return <EmptyState title="Nothing on the calendar — enjoy it.">
    Reminders, packages and watches appear here as they arrive.
  </EmptyState>;

  const start = parsed(data.next_event?.start);
  return <ul className="home-rows">
    <li>
      <span className="home-row-label">Next up</span>
      <span className="home-row-value">
        {data.next_event
          ? <><strong>{data.next_event.summary || "Untitled event"}</strong>{start && <> · {when(start)}</>}</>
          : "Nothing on the calendar."}
      </span>
      <Link className="home-row-link" to="/today" aria-label="Open Today">→</Link>
    </li>
    {data.reminders_due_today > 0 && <li>
      <span className="home-row-label">Reminders</span>
      <span className="home-row-value">{plural(data.reminders_due_today, "reminder", "reminders")} due today</span>
      <Link className="home-row-link" to="/planner/reminders" aria-label="Open reminders">→</Link>
    </li>}
    {data.packages_on_way > 0 && <li>
      <span className="home-row-label">Packages</span>
      <span className="home-row-value">{plural(data.packages_on_way, "package", "packages")} on the way</span>
      <Link className="home-row-link" to="/planner/packages" aria-label="Open packages">→</Link>
    </li>}
    {data.active_watches > 0 && <li>
      <span className="home-row-label">Watches</span>
      <span className="home-row-value">{plural(data.active_watches, "watch", "watches")} running</span>
      <Link className="home-row-link" to="/planner/watches" aria-label="Open watches">→</Link>
    </li>}
    {data.pending_suggestions > 0 && <li>
      <span className="home-row-label">Suggestions</span>
      <span className="home-row-value">{plural(data.pending_suggestions, "suggestion", "suggestions")} waiting for you</span>
      <Link className="home-row-link" to="/me/knowledge" aria-label="Open what it knows">→</Link>
    </li>}
  </ul>;
}

export function YourDay({ data, loading }: {
  data: TodayBrief | null | undefined;
  loading: boolean;
}) {
  return <Card title="Your day" appliesTo="You" className="home-card home-span-7"
    description="What is ahead, and what is waiting for you."
    actions={<Link to="/today">Today →</Link>}>
    {loading && data === undefined ? <Skeleton rows={4} />
      : !data ? <Unreadable />
        : <Body data={data} />}
  </Card>;
}
