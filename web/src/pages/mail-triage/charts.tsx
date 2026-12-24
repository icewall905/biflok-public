// Mail triage charts: small, dependency-free SVG/CSS visuals drawn only with theme tokens, so every
// console palette (dark and light) gets them right. Each chart carries an accessible summary and a
// "Show as table" fallback, so the numbers stay readable without the picture.
import type { ReactNode } from "react";

import type { CategoryCount, TimelineBucket, TopSender } from "../../lib/mail-triage-types";

/** Human label for a category id: `appointment` → `Appointment`. */
export function categoryLabel(category: string): string {
  if (!category) return "Other";
  return category.charAt(0).toUpperCase() + category.slice(1).replace(/_/g, " ");
}

/** The share of `part` in `whole`, as 0–100 and never NaN. */
export function share(part: number, whole: number): number {
  return whole > 0 ? Math.max(0, Math.min(100, (part / whole) * 100)) : 0;
}

/** A short bucket label: the hour for hourly buckets, the weekday + day for daily ones. */
export function bucketLabel(bucket: string, hourly: boolean): string {
  const at = new Date(bucket.length <= 10 ? `${bucket}T12:00:00` : bucket);
  if (Number.isNaN(at.getTime())) return bucket;
  return hourly
    ? at.toLocaleTimeString(undefined, { hour: "2-digit" })
    : at.toLocaleDateString(undefined, { weekday: "short", day: "numeric" });
}

/** A disclosure under each chart with the same numbers as a plain table. */
function AsTable({ caption, head, rows }: { caption: string; head: string[]; rows: Array<Array<ReactNode>> }) {
  return <details className="mt-astable">
    <summary>Show as table</summary>
    <table>
      <caption className="visually-hidden">{caption}</caption>
      <thead><tr>{head.map(cell => <th key={cell} scope="col">{cell}</th>)}</tr></thead>
      <tbody>{rows.map((row, index) => <tr key={index}>{row.map((cell, i) => <td key={i}>{cell}</td>)}</tr>)}</tbody>
    </table>
  </details>;
}

/** The legend shared by every important/not-important chart. */
export function Legend() {
  return <ul className="mt-legend" aria-hidden="true">
    <li><span className="mt-swatch important" />Needed you</li>
    <li><span className="mt-swatch quiet" />Handled quietly</li>
  </ul>;
}

/** One horizontal bar split into the two outcomes. */
export function SplitBar({ important, quiet, label }: { important: number; quiet: number; label: string }) {
  const total = important + quiet;
  return <div className="mt-split" role="img"
    aria-label={`${label}: ${important} needed you, ${quiet} handled quietly`}>
    <span className="important" style={{ width: `${share(important, total)}%` }} />
    <span className="quiet" style={{ width: `${share(quiet, total)}%` }} />
  </div>;
}

/** Stacked columns over time: honey for mail that needed you, a muted tone for the rest. */
export function TimelineChart({ rows, hourly }: { rows: TimelineBucket[]; hourly: boolean }) {
  if (rows.length === 0) return <p className="mt-chart-empty">No messages in this range.</p>;
  const peak = Math.max(1, ...rows.map(row => row.important + row.not_important));
  const width = 640;
  const height = 168;
  const gap = rows.length > 40 ? 1 : 3;
  const bar = Math.max(2, (width - gap * (rows.length - 1)) / rows.length);
  const every = Math.ceil(rows.length / 8);
  const total = rows.reduce((sum, row) => sum + row.important + row.not_important, 0);
  return <figure className="mt-chart">
    <svg viewBox={`0 0 ${width} ${height + 22}`} role="img" preserveAspectRatio="none"
      aria-label={`${total} messages over ${rows.length} ${hourly ? "hours" : "days"}, at most ${peak} in one ${hourly ? "hour" : "day"}`}>
      {[0.25, 0.5, 0.75, 1].map(step => <line key={step} className="mt-grid" x1="0" x2={width}
        y1={height - height * step} y2={height - height * step} />)}
      {rows.map((row, index) => {
        const x = index * (bar + gap);
        const quietH = (row.not_important / peak) * height;
        const importantH = (row.important / peak) * height;
        return <g key={row.bucket}>
          <title>{`${bucketLabel(row.bucket, hourly)}: ${row.important} needed you, ${row.not_important} handled quietly`}</title>
          <rect className="mt-bar quiet" x={x} width={bar} y={height - quietH} height={quietH} rx={Math.min(3, bar / 3)} />
          <rect className="mt-bar important" x={x} width={bar} y={height - quietH - importantH} height={importantH}
            rx={Math.min(3, bar / 3)} />
          {index % every === 0 && <text className="mt-axis" x={x + bar / 2} y={height + 16} textAnchor="middle">
            {bucketLabel(row.bucket, hourly)}</text>}
        </g>;
      })}
    </svg>
    <AsTable caption="Messages over time" head={["When", "Needed you", "Handled quietly"]}
      rows={rows.map(row => [bucketLabel(row.bucket, hourly), row.important, row.not_important])} />
  </figure>;
}

/** One row per category, longest first, each bar split by outcome. */
export function CategoryChart({ rows }: { rows: CategoryCount[] }) {
  if (rows.length === 0) return <p className="mt-chart-empty">No messages in this range.</p>;
  const sorted = [...rows].sort((a, b) => (b.important + b.not_important) - (a.important + a.not_important));
  const peak = Math.max(1, ...sorted.map(row => row.important + row.not_important));
  return <figure className="mt-chart">
    <ul className="mt-hbars">
      {sorted.map(row => {
        const total = row.important + row.not_important;
        return <li key={row.category}>
          <span className="mt-hbar-label">{categoryLabel(row.category)}</span>
          <span className="mt-hbar-track" role="img"
            aria-label={`${categoryLabel(row.category)}: ${row.important} needed you, ${row.not_important} handled quietly`}>
            <span className="important" style={{ width: `${share(row.important, peak)}%` }} />
            <span className="quiet" style={{ width: `${share(row.not_important, peak)}%` }} />
          </span>
          <span className="mt-hbar-value">{total}</span>
        </li>;
      })}
    </ul>
    <AsTable caption="Messages by category" head={["Category", "Needed you", "Handled quietly"]}
      rows={sorted.map(row => [categoryLabel(row.category), row.important, row.not_important])} />
  </figure>;
}

/** Senders with their volume and how often their mail needed you. */
export function SenderList({ rows }: { rows: TopSender[] }) {
  if (rows.length === 0) return <p className="mt-chart-empty">No messages in this range.</p>;
  const peak = Math.max(1, ...rows.map(row => row.count));
  return <ol className="mt-senders">
    {rows.map(row => <li key={row.from_addr}>
      <span className="mt-sender-name" title={row.from_addr}>{row.from_addr}</span>
      <span className="mt-sender-bar" aria-hidden="true">
        <span style={{ width: `${share(row.count, peak)}%` }}>
          <span className="important" style={{ width: `${share(row.important, row.count)}%` }} />
        </span>
      </span>
      <span className="mt-sender-count">{row.count}</span>
      <span className="mt-sender-share">{Math.round(share(row.important, row.count))}% needed you</span>
    </li>)}
  </ol>;
}

/** A ring gauge for a 0–1 fraction (agreement rate). */
export function Ring({ value, label }: { value: number | null | undefined; label: string }) {
  const known = value != null && Number.isFinite(value);
  const pct = known ? Math.round(Math.max(0, Math.min(1, value)) * 100) : 0;
  const radius = 15.9155;
  return <svg className="mt-ring" viewBox="0 0 36 36" role="img" aria-label={known ? `${label}: ${pct}%` : `${label}: no data`}>
    <circle className="mt-ring-track" cx="18" cy="18" r={radius} />
    {known && <circle className="mt-ring-value" cx="18" cy="18" r={radius} strokeDasharray={`${pct} ${100 - pct}`}
      strokeDashoffset="25" />}
  </svg>;
}

/** A decision pill: the colour says the outcome, the dot pulses while Postmaster is still working. */
export function DecisionPill({ decision, children }: { decision: string; children: ReactNode }) {
  return <span className={`mt-decision ${decision}`}>{children}</span>;
}

/** A small confidence meter; under 80% (the default uncertainty line) it turns to the warning tone. */
export function ConfidenceMeter({ value }: { value: number | null | undefined }) {
  if (value == null || !Number.isFinite(value)) return <span className="helper">—</span>;
  const pct = Math.round(Math.max(0, Math.min(1, value)) * 100);
  return <span className={pct < 80 ? "mt-confidence low" : "mt-confidence"} title={`Confidence ${pct}%`}>
    <span aria-hidden="true"><span style={{ width: `${pct}%` }} /></span>
    <span>{pct}%</span>
  </span>;
}
