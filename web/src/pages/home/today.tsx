// Today: how much Biflok did, where it came from and how fast it answered.
import { Link } from "../../lib/router";
import { Card } from "../../ui";
import { Sparkline, SplitBar } from "./charts";
import { Skeleton, Unreadable, millis, number, type DayStats, type HourPoint,
  type SpeechStats } from "./shared";

function Speech({ label, stats }: { label: string; stats: SpeechStats | null }) {
  if (!stats) return <div><dt>{label}</dt><dd className="home-unreadable">Couldn't read this right now.</dd></div>;
  return <div>
    <dt>{label}</dt>
    <dd>
      {number.format(stats.calls)} {stats.calls === 1 ? "call" : "calls"}
      {stats.failed > 0 && <span className="home-bad"> · {number.format(stats.failed)} failed</span>}
      <span className="home-muted"> · p95 {millis(stats.p95_ms)}</span>
    </dd>
  </div>;
}

function Body({ data, hourly }: { data: DayStats; hourly: HourPoint[] | null | undefined }) {
  const { voice, chat, api, other } = data.by_source
    ?? { voice: 0, chat: 0, api: 0, other: 0 };
  return <>
    <div className="home-figure">
      <strong>{number.format(data.turns)}</strong>
      <span>{data.turns === 1 ? "turn today" : "turns today"}</span>
    </div>
    {hourly ? <Sparkline hours={hourly} /> : <Unreadable />}
    <SplitBar parts={[
      { label: "Voice", value: voice, tone: "voice" },
      { label: "Chat", value: chat, tone: "chat" },
      { label: "API", value: api, tone: "api" },
      { label: "Other", value: other, tone: "other" },
    ]} />
    <dl className="home-stats home-stats-wide">
      <div><dt>Median turn</dt><dd>{millis(data.p50_ms)}</dd></div>
      <div><dt>Slowest tenth</dt><dd>{millis(data.p95_ms)}</dd></div>
      <div><dt>First token p95</dt><dd>{millis(data.first_token_p95_ms)}</dd></div>
      <div>
        <dt>Failed turns</dt>
        <dd className={data.failed > 0 ? "home-bad" : undefined}>{number.format(data.failed)}</dd>
      </div>
      <div><dt>Overheard</dt><dd>{number.format(data.overheard)}</dd></div>
      <Speech label="Speech to text" stats={data.stt} />
      <Speech label="Text to speech" stats={data.tts} />
    </dl>
  </>;
}

export function Today({ data, hourly, loading }: {
  data: DayStats | null | undefined;
  hourly: HourPoint[] | null | undefined;
  loading: boolean;
}) {
  return <Card title="Today" className="home-card home-span-12"
    description="How much Biflok did today, and how fast it answered."
    actions={<>
      <Link to="/monitor/performance">Performance →</Link>
      <Link to="/monitor/turns">Turns →</Link>
    </>}>
    {loading && data === undefined ? <Skeleton rows={6} />
      : !data ? <Unreadable />
        : <Body data={data} hourly={hourly} />}
  </Card>;
}
