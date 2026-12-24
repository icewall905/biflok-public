// Services: every probe the server checked, grouped, with the one thing that needs attention on top.
import { Badge, Button, Card } from "../../ui";
import { Skeleton, Unreadable, clock, millis, parsed, type Probe, type ProbeGroup } from "./shared";

const groups: readonly { id: ProbeGroup; label: string }[] = [
  { id: "core", label: "Core" },
  { id: "models", label: "Models" },
  { id: "voice", label: "Voice" },
  { id: "home", label: "Home" },
  { id: "messaging", label: "Messaging" },
  { id: "lab", label: "Lab" },
];

const stateWord: Record<Probe["state"], string> = {
  up: "Up", degraded: "Degraded", down: "Down", off: "Off",
};

function Summary({ probes }: { probes: Probe[] }) {
  const configured = probes.some(probe => probe.state !== "off");
  const attention = probes.filter(probe => probe.state === "down" || probe.state === "degraded").length;
  if (!configured) return <Badge>Nothing configured yet</Badge>;
  if (attention === 0) return <Badge tone="ok">All systems normal</Badge>;
  return <Badge tone="warn">{attention} need{attention === 1 ? "s" : ""} attention</Badge>;
}

function Body({ probes }: { probes: Probe[] }) {
  const checked = parsed(probes.map(probe => probe.checked_at).sort().at(-1));
  return <>
    {groups.map(group => {
      const members = probes.filter(probe => probe.group === group.id);
      if (members.length === 0) return null;
      return <section className="home-service-group" key={group.id}>
        <h3>{group.label}</h3>
        <ul className="home-pills">
          {members.map(probe => <li key={probe.id} className={`home-pill ${probe.state}`} title={probe.detail ?? undefined}>
            <span className="home-dot" aria-hidden="true" />
            <span className="home-pill-label">{probe.label}</span>
            {probe.state !== "off" && probe.latency_ms !== null
              && <span className="home-pill-meta">{millis(probe.latency_ms)}</span>}
            <span className="visually-hidden">
              {stateWord[probe.state]}{probe.detail ? `. ${probe.detail}` : ""}
            </span>
          </li>)}
        </ul>
      </section>;
    })}
    <p className="helper home-services-foot">
      {checked ? `Checked at ${clock.format(checked)}. ` : ""}
      Refreshes every 30 seconds while this page is open.
    </p>
  </>;
}

export function Services({ probes, loading, refresh }: {
  probes: Probe[] | null | undefined;
  loading: boolean;
  refresh: (fresh?: boolean) => void;
}) {
  return <Card title="Services" className="home-card home-span-7"
    description="Everything behind Biflok, and whether it is answering."
    actions={<>
      {probes && <Summary probes={probes} />}
      <Button variant="secondary" onClick={() => refresh(true)} disabled={!probes}>Refresh</Button>
    </>}>
    {loading && probes === undefined ? <Skeleton rows={5} />
      : !probes ? <Unreadable />
        : <Body probes={probes} />}
  </Card>;
}
