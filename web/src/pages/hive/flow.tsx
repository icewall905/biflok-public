// Flow view (W2-63): Triggers → Automations → Agents → Outputs. Every node is a link with its
// text label in the DOM, so Tab walks the lanes in reading order and screen readers hear
// "Morning brief: every day at 06:30, working now"; the SVG edges are decoration (aria-hidden).
// Edges along a running automation light up. On narrow screens the Hive page shows the honeycomb
// instead (CSS), so this view never has to squeeze four lanes onto a phone.
import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";

import type { Request } from "../../lib/api";
import { listAutomations } from "../../lib/automations";
import { buildFlow, nodeLabel, type FlowAutomation, type FlowBee, type FlowLane, type FlowNode } from "../../lib/flow-view";
import { listPets, type PetSummary } from "../../lib/pets";
import { Link, pathFor } from "../../lib/router";
import { listTeams, type Team } from "../../lib/teams";
import { MemberCluster } from "./teams";
import { BeePortrait, HexLoader, StatusMessage } from "../../ui";

const LANES: { lane: FlowLane; title: string }[] = [
  { lane: "trigger", title: "Triggers" },
  { lane: "automation", title: "Automations" },
  { lane: "agent", title: "Agents" },
  { lane: "output", title: "Outputs" },
];

type Path = { key: string; d: string; live: boolean };

function useAutomations(request: Request, tick: number) {
  const [items, setItems] = useState<FlowAutomation[] | null>(null);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    let cancelled = false;
    listAutomations(request)
      .then(result => { if (!cancelled) { setItems(result.automations ?? []); setFailed(false); } })
      .catch(() => { if (!cancelled) setFailed(true); });
    return () => { cancelled = true; };
  }, [request, tick]);
  return { items, failed };
}

function Node({ node, register }: { node: FlowNode; register: (id: string, element: HTMLElement | null) => void }) {
  return <li className={`flow-node flow-${node.lane} flow-${node.tone ?? "idle"}`} ref={element => register(node.id, element)}>
    <Link to={node.href} aria-label={nodeLabel(node)}>
      {node.bee && <BeePortrait bee={node.bee} size={30} />}
      <span className="flow-text">
        <span className="flow-label">{node.label}</span>
        {node.detail && <span className="flow-detail">{node.detail}</span>}
      </span>
      {node.lane === "automation" && node.count != null && <span className="flow-count" aria-hidden="true">{node.count}</span>}
    </Link>
  </li>;
}

export function FlowView({ request, bees, tick }: { request: Request; bees: readonly FlowBee[]; tick: number }) {
  const { items, failed } = useAutomations(request, tick);
  // Pets live in the garden below the lanes, so their activity automations stay out of the flow.
  const flow = useMemo(() => buildFlow(
    (items ?? []).filter(item => item.kind !== "pet_activity"),
    bees.filter(bee => (bee as { kind?: string | null }).kind !== "pet"),
  ), [items, bees]);
  const box = useRef<HTMLDivElement | null>(null);
  const nodes = useRef(new Map<string, HTMLElement>());
  const [paths, setPaths] = useState<Path[]>([]);
  const [size, setSize] = useState({ width: 0, height: 0 });

  const register = (id: string, element: HTMLElement | null) => {
    if (element) nodes.current.set(id, element); else nodes.current.delete(id);
  };

  useLayoutEffect(() => {
    const container = box.current;
    if (!container) return;
    const draw = () => {
      const origin = container.getBoundingClientRect();
      setSize({ width: container.scrollWidth, height: container.scrollHeight });
      const next: Path[] = [];
      for (const edge of flow.edges) {
        const from = nodes.current.get(edge.from)?.getBoundingClientRect();
        const to = nodes.current.get(edge.to)?.getBoundingClientRect();
        if (!from || !to) continue;
        const x1 = from.right - origin.left, y1 = from.top + from.height / 2 - origin.top;
        const x2 = to.left - origin.left, y2 = to.top + to.height / 2 - origin.top;
        const bend = Math.max(24, (x2 - x1) / 2);
        next.push({ key: `${edge.from}>${edge.to}`, live: edge.live,
          d: `M${x1.toFixed(1)} ${y1.toFixed(1)} C${(x1 + bend).toFixed(1)} ${y1.toFixed(1)} ${(x2 - bend).toFixed(1)} ${y2.toFixed(1)} ${x2.toFixed(1)} ${y2.toFixed(1)}` });
      }
      setPaths(next);
    };
    draw();
    const observer = new ResizeObserver(draw);
    observer.observe(container);
    return () => observer.disconnect();
  }, [flow]);

  if (!items && !failed) return <div className="flow-loading"><HexLoader label="Loading the flow" /></div>;
  if (failed && !items) return <StatusMessage tone="warn">The automations could not be loaded. The honeycomb view still works.</StatusMessage>;
  if (flow.empty) return <><p className="hive-quiet">No automations yet, so nothing flows. Ask Biflok to set one up.</p>
    <FlowExtras request={request} tick={tick} /></>;

  return <><div className="flow" ref={box}>
    <svg className="flow-edges" width={size.width} height={size.height} aria-hidden="true" focusable="false">
      {paths.map(path => <path key={path.key} d={path.d} className={path.live ? "live" : undefined} />)}
    </svg>
    {LANES.map(({ lane, title }) => <section key={lane} className={`flow-lane flow-lane-${lane}`} aria-labelledby={`flow-${lane}`}>
      <h3 id={`flow-${lane}`}>{title}{lane === "automation" && flow.grouped ? " (by agent)" : ""}</h3>
      <ol>{flow.lanes[lane].map(node => <Node key={node.id} node={node} register={register} />)}</ol>
    </section>)}
  </div>
  <FlowExtras request={request} tick={tick} /></>;
}

/** Teams as hex clusters and the pets' garden, under the lanes. Each shows only once its server part exists. */
function FlowExtras({ request, tick }: { request: Request; tick: number }) {
  const [teams, setTeams] = useState<Team[]>([]);
  const [pets, setPets] = useState<PetSummary[]>([]);
  useEffect(() => {
    listTeams(request).then(result => setTeams(result.teams ?? [])).catch(() => setTeams([]));
    listPets(request).then(result => setPets(result.pets ?? [])).catch(() => setPets([]));
  }, [request, tick]);
  if (!teams.length && !pets.length) return null;
  return <div className="flow-extras">
    {teams.length > 0 && <section aria-labelledby="flow-teams">
      <h3 id="flow-teams">Teams</h3>
      <ul role="list">{teams.map(team => <li key={team.id}>
        <Link className="flow-extra" to={pathFor("hive.team", { id: team.id })}>
          <MemberCluster members={team.members} size={26} /><span className="flow-label">{team.name}</span>
        </Link></li>)}</ul>
    </section>}
    {pets.length > 0 && <section className="flow-garden" aria-labelledby="flow-garden">
      <h3 id="flow-garden">Garden</h3>
      <ul role="list">{pets.map(pet => <li key={pet.id}>
        <Link className="flow-extra" to={pathFor("hive.pet", { id: pet.id })}>
          <BeePortrait bee={{ id: pet.id, avatar: pet.avatar }} size={30} />
          <span className="flow-text"><span className="flow-label">{pet.name}</span>
            <span className="flow-detail">{pet.last_activity?.text ?? (pet.mood ? `Feeling ${pet.mood}` : pet.enabled ? "Pottering about" : "Asleep")}</span></span>
        </Link></li>)}</ul>
    </section>}
  </div>;
}
