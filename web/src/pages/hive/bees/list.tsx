// Bees list (UP-64): the live stage (the Hive page's) or a table of every bee,
// switched-off ones included.
import { useEffect, useState } from "react";

import type { PageProps } from "../../../lib/api";
import { listAllBees, type Bee } from "../../../lib/bees";
import { useHiveLive } from "../../../lib/hive";
import { jobLine } from "../../../lib/hive-stage";
import { beeLine } from "../../../lib/hive-view";
import { Link, pathFor } from "../../../lib/router";
import { Badge, Mascot, Page, stateLabel } from "../../../ui";
import { HiveStage } from "../stage";

const VIEW_KEY = "biflok.bees.view";

export function BeesPage({ request, errors }: PageProps) {
  const { data: live } = useHiveLive(request);
  const [all, setAll] = useState<Bee[] | null>(null);
  const [view, setView] = useState<"comb" | "table">(() => localStorage.getItem(VIEW_KEY) === "table" ? "table" : "comb");
  const now = Date.now();
  useEffect(() => { void listAllBees(request).then(result => setAll((result.bees ?? []).filter(bee => bee.kind !== "pet"))).catch(errors); }, [request]);
  const choose = (value: "comb" | "table") => { setView(value); localStorage.setItem(VIEW_KEY, value); };
  const liveById = new Map((live?.bees ?? []).map(bee => [bee.id, bee]));

  return <Page title="Bees" blurb={<>The bees that work for you. <Link to="/hive/pets">Pets live on their own page</Link>.</>} actions={<>
    <div className="segmented" role="radiogroup" aria-label="View">
      {(["comb", "table"] as const).map(value => <button key={value} type="button" role="radio" aria-checked={view === value}
        className={view === value ? "active" : ""} onClick={() => choose(value)}>{value === "comb" ? "Live" : "Table"}</button>)}
    </div>
    <Link to="/hive/bees/new" className="action">New bee</Link>
  </>}>
    {view === "comb"
      ? live ? <HiveStage bees={live.bees.filter(bee => bee.kind !== "pet")} paused={live.paused} /> : <p className="quiet" role="status">Loading…</p>
      : all === null ? <p className="quiet" role="status">Loading…</p>
        : <div className="table-wrap"><table className="automations-table bees-table">
          <thead><tr>
            <th scope="col">Bee</th><th scope="col">Job</th><th scope="col">Now</th><th scope="col">Automations</th>
            <th scope="col">Tools</th><th scope="col">Model</th>
          </tr></thead>
          <tbody>{all.map(bee => {
            const state = liveById.get(bee.id);
            return <tr key={bee.id} className={bee.enabled ? undefined : "off"}>
              <th scope="row"><Link to={pathFor("bees.bee", { id: bee.id })} className="bee-chip">
                <Mascot role={bee.mascot} accent={bee.accent} size={28} bee={bee} /><span>{bee.name}</span>
              </Link></th>
              <td>{jobLine(bee)}</td>
              <td>{!bee.enabled ? <Badge>Off</Badge>
                : state ? <span title={beeLine(state, now)}>{stateLabel(state.state)}</span> : <span className="quiet">—</span>}</td>
              <td>{state?.automations ?? 0}</td>
              <td>{bee.tool_grants.length}</td>
              <td>{bee.model_role}</td>
            </tr>;
          })}</tbody>
        </table></div>}
  </Page>;
}
