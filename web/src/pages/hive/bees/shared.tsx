// Shared pieces for the Bees pages (UP-64): the one-bee loader and the detail header with tabs.
import { useCallback, useEffect, useState } from "react";
import type { ReactNode } from "react";

import { APIError, type Request } from "../../../lib/api";
import { getBee, type Bee } from "../../../lib/bees";
import { Link, pathFor } from "../../../lib/router";
import { Badge, Mascot, Page, StatusMessage, Tabs } from "../../../ui";

export function useBee(request: Request, errors: (error: unknown) => void, id: string) {
  const [bee, setBee] = useState<Bee | null>(null);
  const [missing, setMissing] = useState(false);
  const reload = useCallback(async () => {
    try {
      const value = await getBee(request, id);
      setBee(value);
      setMissing(false);
      return value;
    } catch (error) {
      if (error instanceof APIError && error.status === 404) setMissing(true);
      else errors(error);
      return null;
    }
  }, [request, id]);
  useEffect(() => { setBee(null); void reload(); }, [reload]);
  return { bee, missing, reload };
}

export type BeeTab = "overview" | "edit" | "runs" | "history";

export function BeeFrame({ bee, missing, tab, actions, children }: {
  bee: Bee | null;
  missing: boolean;
  tab: BeeTab;
  actions?: ReactNode;
  children: ReactNode;
}) {
  if (missing) {
    return <Page title="Bee not found">
      <StatusMessage tone="warn">It may have been removed. <Link to="/hive/bees">Back to bees</Link></StatusMessage>
    </Page>;
  }
  const id = bee?.id ?? "";
  const tabs = [
    { id: "overview", label: "Overview", to: pathFor("hive.bee", { id }) },
    { id: "edit", label: "Edit", to: pathFor("hive.bee.edit", { id }) },
    { id: "runs", label: "Runs", to: pathFor("hive.bee.runs", { id }) },
    { id: "history", label: "History", to: pathFor("hive.bee.history", { id }) },
  ];
  return <Page className="automation-page bee-page"
    title={bee ? <span className="bee-title"><Mascot role={bee.mascot} accent={bee.accent} size={40} bee={bee} />
      {bee.name}{!bee.enabled && <Badge>Off</Badge>}</span> : "Loading…"}
    blurb={<>{bee && <Link to={pathFor("bees.bee", { id: bee.id })}>← {bee.name}'s page</Link>} · <Link to="/hive/bees">All bees</Link></>}
    actions={actions}>
    {bee && <Tabs tabs={tabs} active={tab} label="Bee" />}
    {bee ? children : <p className="quiet" role="status">Loading…</p>}
  </Page>;
}
