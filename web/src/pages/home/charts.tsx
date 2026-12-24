// Inline SVG for the Home charts: no dependencies, theme tokens for colour.
import { number, momentOf, shortWeekday, type DayPoint, type HourPoint } from "./shared";

const fallbackHours: HourPoint[] = Array.from({ length: 24 }, (_, hour) =>
  ({ hour, turns_today: 0, turns_avg_7d: 0 }));

/** Turns per hour today, with the seven-day average as a dashed companion line. */
export function Sparkline({ hours }: { hours: HourPoint[] }) {
  const points = hours.length ? [...hours].sort((a, b) => a.hour - b.hour) : fallbackHours;
  const width = 320;
  const height = 76;
  const pad = 7;
  const peak = Math.max(1, ...points.map(point => Math.max(point.turns_today, point.turns_avg_7d)));
  const at = (index: number) => pad + (index * (width - pad * 2)) / Math.max(1, points.length - 1);
  const top = (value: number) => height - pad - (value / peak) * (height - pad * 2);
  const line = (pick: (point: HourPoint) => number) =>
    points.map((point, index) => `${index ? "L" : "M"}${at(index).toFixed(1)} ${top(pick(point)).toFixed(1)}`).join(" ");
  const last = at(points.length - 1);
  const area = `${line(point => point.turns_today)} L${last.toFixed(1)} ${height - pad} L${at(0).toFixed(1)} ${height - pad} Z`;
  const peakHour = points.reduce((best, point) => point.turns_today > best.turns_today ? point : best, points[0]);

  return <figure className="home-chart-figure">
    <svg viewBox={`0 0 ${width} ${height}`} className="home-chart" role="img"
      aria-label={`Turns per hour today, compared with the seven-day average. Busiest hour ${peakHour.hour}:00 with ${peakHour.turns_today} turns.`}>
      <line className="home-axis" x1={pad} x2={width - pad} y1={height - pad} y2={height - pad} />
      <path className="home-spark-area" d={area} />
      <path className="home-spark-avg" d={line(point => point.turns_avg_7d)} />
      <path className="home-spark" d={line(point => point.turns_today)} />
    </svg>
    <div className="home-chart-axis" aria-hidden="true">
      <span>00</span><span>06</span><span>12</span><span>18</span><span>23</span>
    </div>
    <figcaption className="helper">Solid is today, dashed is your seven-day average.</figcaption>
  </figure>;
}

export type SplitPart = { label: string; value: number; tone: "voice" | "chat" | "api" | "other" };

/** One bar for the voice, chat and API share of today's turns. */
export function SplitBar({ parts }: { parts: SplitPart[] }) {
  const total = parts.reduce((sum, part) => sum + part.value, 0);
  return <div className="home-split">
    <div className="home-split-bar" role="img"
      aria-label={parts.map(part => `${part.label} ${part.value}`).join(", ")}>
      {total === 0
        ? <span className="home-split-empty" />
        : parts.filter(part => part.value > 0).map(part =>
          <span key={part.label} className={`home-split-part tone-${part.tone}`} style={{ width: `${(part.value / total) * 100}%` }} />)}
    </div>
    <ul className="home-legend">
      {parts.map(part => <li key={part.label}>
        <span className={`home-dot tone-${part.tone}`} aria-hidden="true" />
        {part.label} <strong>{number.format(part.value)}</strong>
      </li>)}
    </ul>
  </div>;
}

/** Seven days of turns, with the failed ones stacked at the top of each bar. */
export function WeekBars({ days }: { days: DayPoint[] }) {
  const width = 320;
  const height = 92;
  const pad = 8;
  const gap = 3;
  const peak = Math.max(1, ...days.map(day => day.turns));
  const slot = (width - pad * 2) / Math.max(1, days.length);
  const barWidth = Math.max(6, Math.min(26, slot - gap * 2));
  return <figure className="home-chart-figure">
    <svg viewBox={`0 0 ${width} ${height}`} className="home-chart" role="img"
      aria-label={days.map(day => `${day.day}: ${day.turns} turns, ${day.failed} failed`).join(". ")}>
      <line className="home-axis" x1={pad} x2={width - pad} y1={height - pad} y2={height - pad} />
      {days.map((day, index) => {
        const x = pad + index * slot + (slot - barWidth) / 2;
        const turned = (day.turns / peak) * (height - pad * 2 - 4);
        const failed = day.turns ? (day.failed / day.turns) * turned : 0;
        return <g key={day.day}>
          <rect className="home-bar" x={x} y={height - pad - turned} width={barWidth}
            height={Math.max(turned, 1.5)} rx="2" />
          {failed > 0 && <rect className="home-bar-bad" x={x} y={height - pad - turned}
            width={barWidth} height={Math.max(failed, 1.5)} rx="2" />}
          <title>{`${day.day}: ${day.turns} turns, ${day.failed} failed`}</title>
        </g>;
      })}
    </svg>
    <ul className="home-chart-axis home-week-days" aria-hidden="true">
      {days.map(day => <li key={day.day}>{shortWeekday.format(momentOf(day.day))}</li>)}
    </ul>
    <figcaption className="helper">Failed turns sit on top of each day's bar.</figcaption>
  </figure>;
}

/** A share of a stream slot pool, used for the loaded models. */
export function Meter({ used, max, label }: { used: number; max: number; label: string }) {
  const share = max > 0 ? Math.min(1, Math.max(0, used / max)) : 0;
  return <span className="home-meter" role="img" aria-label={`${label}: ${used} of ${max} in use`}>
    <span className={`home-meter-fill${share >= 1 ? " full" : ""}`} style={{ width: `${share * 100}%` }} />
  </span>;
}
