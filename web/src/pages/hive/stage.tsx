// The hive stage: every bee in the one place that says what it is up to. Out working over the
// flower of its trade, at the door when it needs a person, on the landing board with what it just
// brought back, or resting in its cell. When a bee's place changes it flies there, so a glance
// shows who left and who came home. Each bee is a link whose name says the same in words.
import { useEffect, useLayoutEffect, useRef, useState, type ReactNode } from "react";

import { clockTime, combColumns, combRows, relativeTime, type HiveBee } from "../../lib/hive";
import { jobIcon, jobLine, nextOut, stopwatch, type Place, type Placed } from "../../lib/hive-stage";
import { href, Link } from "../../lib/router";
import { useHiveStage } from "../../lib/use-hive-stage";
import { BeePortrait, JobIcon } from "../../ui";

/** Resting cell width and gap in px; they match `.stage-comb` in style.css. */
const CELL = 168;
const GAP = 8;
/** Below this width the comb becomes a list: a job does not fit in a phone-sized hexagon. */
const LIST_BELOW = 520;
const FLIGHT_MS = 1_400;

const beeHref = (bee: HiveBee) => href(`/bees/${encodeURIComponent(bee.id)}`);
const plain = (text: string | null | undefined) => (text ?? "").replace(/[*_`#]+/g, "").replace(/\s+/g, " ").trim();

/** What a bee out working is on. A run just heard about has no title until the next refresh. */
const doing = (bee: HiveBee) => plain(bee.automation_title) || (bee.state === "running" ? plain(bee.text) : "") || "Working on it";

function nextWords(bee: HiveBee, now: number): string {
  const at = bee.next_run_at ? Date.parse(bee.next_run_at) : NaN;
  if (!Number.isFinite(at)) return bee.automations ? "Waits for a signal" : "Ready when you ask";
  return at - now < 60_000 ? "Any moment" : at - now < 3_600_000 ? relativeTime(bee.next_run_at, now) : clockTime(bee.next_run_at, now);
}

/** The bee itself. Its box is what flies between places, so it never sits inside a clipped shape. */
function Flyer({ bee, place, size }: { bee: HiveBee; place: Place; size: number }) {
  return <span className="stage-flyer" data-bee={bee.id} data-place={place} aria-hidden="true">
    <span className="stage-hover"><BeePortrait bee={bee} size={size} /></span>
  </span>;
}

/** Flies a bee from where it was last drawn to where it is now, along an arc. */
function useFlights(root: React.RefObject<HTMLDivElement | null>) {
  const last = useRef(new Map<string, { place: string; x: number; y: number; width: number }>());
  useLayoutEffect(() => {
    const box = root.current;
    if (!box) return;
    const origin = box.getBoundingClientRect();
    const still = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    const seen = new Set<string>();
    for (const element of box.querySelectorAll<HTMLElement>(".stage-flyer")) {
      const id = element.dataset.bee ?? "", place = element.dataset.place ?? "";
      seen.add(id);
      const before = last.current.get(id);
      // Mid-flight its box is not where it will land; keep the old spot until it has.
      if (before?.place === place && element.getAnimations().length) continue;
      const rect = element.getBoundingClientRect();
      const here = { place, x: rect.left - origin.left + rect.width / 2, y: rect.top - origin.top + rect.height / 2, width: rect.width };
      last.current.set(id, here);
      if (!before || before.place === place || still || !element.animate) continue;
      const dx = before.x - here.x, dy = before.y - here.y, scale = before.width / here.width;
      const lift = Math.min(90, 30 + Math.hypot(dx, dy) / 6), tilt = dx > 0 ? -12 : 12;
      element.style.zIndex = "5";
      const flight = element.animate([
        { transform: `translate(${dx}px, ${dy}px) scale(${scale})` },
        { transform: `translate(${dx * .75}px, ${dy * .7 - lift}px) scale(${(scale * 2 + 1) / 3}) rotate(${tilt}deg)`, offset: .3 },
        { transform: `translate(${dx * .25}px, ${dy * .2 - lift}px) scale(${(scale + 2) / 3}) rotate(${tilt / 2}deg)`, offset: .7 },
        { transform: "none" },
      ], { duration: FLIGHT_MS, easing: "ease-in-out" });
      flight.onfinish = flight.oncancel = () => { element.style.zIndex = ""; };
    }
    for (const id of last.current.keys()) if (!seen.has(id)) last.current.delete(id);
  });
}

function useWidth(ref: React.RefObject<HTMLDivElement | null>) {
  const [width, setWidth] = useState(0);
  useEffect(() => {
    const element = ref.current;
    if (!element) return;
    const measure = () => setWidth(element.clientWidth);
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(element);
    return () => observer.disconnect();
  }, []);
  return width;
}

function Zone({ place, title, count, children }: { place: Place; title: string; count: number; children: ReactNode }) {
  return <section className={`stage-zone stage-${place}`} aria-labelledby={`stage-${place}`}>
    <h3 id={`stage-${place}`}>{title}{count > 0 && <span className="stage-count">{count}</span>}</h3>
    {children}
  </section>;
}

function Out({ bee, since, now }: Placed<HiveBee> & { now: number }) {
  return <li><a className="stage-worker" href={beeHref(bee)}
    aria-label={`${bee.name}, ${jobLine(bee)}. Working now: ${doing(bee)}`}>
    <span className="stage-bubble">{doing(bee)}</span>
    <Flyer bee={bee} place="out" size={84} />
    <span className="stage-flower" aria-hidden="true"><JobIcon name={jobIcon(bee)} size={24} /></span>
    <span className="stage-name">{bee.name}</span>
    <span className="stage-clock">{stopwatch(since, now)}</span>
  </a></li>;
}

function NextOut({ bee, now, paused }: { bee?: HiveBee; now: number; paused: boolean }) {
  if (paused) return <p className="stage-calm">Paused. Nobody leaves until you resume.</p>;
  if (!bee?.next_run_at) return <p className="stage-calm">Nobody is out right now.</p>;
  return <p className="stage-calm">Nobody is out right now. <a href={beeHref(bee)}>{bee.name}</a> leaves next
    {bee.next_title ? <> for <strong>{plain(bee.next_title)}</strong></> : null}, <strong>{Date.parse(bee.next_run_at) - now < 60_000 ? "any moment" : relativeTime(bee.next_run_at, now)}</strong>.</p>;
}

function Resting({ bee, now }: { bee: HiveBee; now: number }) {
  const next = nextWords(bee, now);
  const scheduled = Boolean(bee.next_run_at);
  return <a className="stage-cell" href={beeHref(bee)} title={bee.next_title ? `Next: ${plain(bee.next_title)}` : undefined}
    aria-label={`${bee.name}, ${jobLine(bee)}. Resting. ${scheduled ? `Next job: ${next}` : next}`}>
    <span className="stage-cell-shape" aria-hidden="true" />
    <Flyer bee={bee} place="comb" size={48} />
    <span className="stage-cell-text">
      <span className="stage-name">{bee.name}</span>
      <span className="stage-job">{jobLine(bee)}</span>
    </span>
    <span className={`stage-next${scheduled ? " scheduled" : ""}`}>{next}</span>
  </a>;
}

export function HiveStage({ bees, paused = false }: { bees: HiveBee[]; paused?: boolean }) {
  const root = useRef<HTMLDivElement>(null);
  const width = useWidth(root);
  const { places, now } = useHiveStage(bees);
  useFlights(root);

  // The comb's own padding is 16px a side.
  const list = width > 0 && width < LIST_BELOW;
  const cells = places.comb.length + 1;
  const rows = list ? [{ start: 0, end: cells, offset: false }] : combRows(cells, combColumns(width - 32, CELL, GAP));
  const add = <a className="stage-cell stage-cell-add" href={href("/hive/bees/new")} aria-label="Add bee: start from a role or describe it">
    <span className="stage-cell-shape" aria-hidden="true" /><span className="stage-plus" aria-hidden="true">+</span>
    <span className="stage-cell-text"><span className="stage-name">Add bee</span></span>
  </a>;

  return <div ref={root} className={`stage${paused ? " stage-paused" : ""}${list ? " stage-narrow" : ""}`}>
    <Zone place="out" title="Out working" count={places.out.length}>
      {places.out.length ? <ul role="list">{places.out.map(item => <Out key={item.bee.id} {...item} now={now} />)}</ul>
        : <NextOut bee={nextOut(places)} now={now} paused={paused} />}
    </Zone>

    {places.door.length > 0 && <Zone place="door" title="Needs you" count={places.door.length}>
      <ul role="list">{places.door.map(({ bee }) => <li key={bee.id} className="stage-row">
        <Flyer bee={bee} place="door" size={56} />
        <span className="stage-row-text">
          <a className="stage-name" href={beeHref(bee)} aria-label={`${bee.name}, ${jobLine(bee)}. Needs you`}>{bee.name}</a>
          <span className="stage-result">{plain(bee.text) || (bee.automation_title ? `${plain(bee.automation_title)} failed` : "Its last job failed")}</span>
        </span>
        <Link className="action small" to={bee.automation_id ? `/hive/automations/${bee.automation_id}` : `/bees/${encodeURIComponent(bee.id)}`}
          aria-label={`Take a look at what ${bee.name} needs`}>Take a look</Link>
      </li>)}</ul>
    </Zone>}

    {places.back.length > 0 && <Zone place="back" title="Just back" count={places.back.length}>
      <ul role="list">{places.back.map(({ bee }) => <li key={bee.id}>
        <a className="stage-row" href={beeHref(bee)} aria-label={`${bee.name}, ${jobLine(bee)}. Finished ${relativeTime(bee.updated_at, now)}: ${plain(bee.text) || plain(bee.automation_title) || "its last job"}`}>
          <Flyer bee={bee} place="back" size={48} />
          <span className="stage-row-text">
            <span className="stage-name">{bee.name} <span className="stage-ago">{relativeTime(bee.updated_at, now)}</span></span>
            <span className="stage-result">{plain(bee.text) || plain(bee.automation_title) || "Finished its last job"}</span>
          </span>
          <span className="stage-trade" aria-hidden="true"><JobIcon name={jobIcon(bee)} size={18} /></span>
        </a>
      </li>)}</ul>
    </Zone>}

    <Zone place="comb" title="Resting" count={places.comb.length}>
      <div className="stage-comb" role="list" aria-label="Resting bees">
        {width > 0 && rows.map(row => <div key={row.start} role="presentation" className={`stage-comb-row${row.offset ? " offset" : ""}`}>
          {places.comb.slice(row.start, row.end).map(({ bee }) => <div role="listitem" key={bee.id}><Resting bee={bee} now={now} /></div>)}
          {row.end === cells && <div role="listitem" key="add">{add}</div>}
        </div>)}
      </div>
    </Zone>
  </div>;
}

/** Now, last and next for one bee, for the top of its own page. */
export function BeeNow({ bee, now }: { bee: HiveBee; now: number }) {
  const running = bee.state === "running", stuck = bee.state === "needs_you";
  const last = plain(bee.text);
  return <dl className={`bee-now${running ? " running" : stuck ? " stuck" : ""}`}>
    <div><dt>Now</dt><dd>{running ? doing(bee) : stuck ? "Needs you" : "Resting"}</dd></div>
    {!running && last && <div><dt>{stuck ? "What happened" : "Last job"}</dt>
      <dd>{last} <span className="quiet">{relativeTime(bee.updated_at, now)}</span></dd></div>}
    <div><dt>Next</dt><dd>{bee.next_run_at
      ? <>{plain(bee.next_title) || "Next job"} <span className="quiet">{relativeTime(bee.next_run_at, now)}</span></>
      : bee.automations ? "Waits for a signal" : "Ready when you ask"}</dd></div>
  </dl>;
}
