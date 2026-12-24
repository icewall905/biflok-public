// Shared pieces for the Automations pages (UP-63): the bee lookup, the one-automation loader,
// the bee chip, the author chip and the detail header with its tabs.
import { useCallback, useEffect, useState } from "react";
import type { ReactNode } from "react";

import type { Request } from "../../../lib/api";
import { APIError } from "../../../lib/api";
import {
  getAutomation, listBees, statusBadge, type AutomationRun, type BeeSummary, type ListedAutomation,
} from "../../../lib/automations";
import { Link, pathFor } from "../../../lib/router";
import { Badge, Mascot, Page, StatusMessage, Tabs } from "../../../ui";

export type LoadedAutomation = ListedAutomation & { runs?: AutomationRun[] };

export function useBees(request: Request, errors: (error: unknown) => void) {
  const [bees, setBees] = useState<BeeSummary[]>([]);
  useEffect(() => {
    void listBees(request).then(result => setBees(result.bees ?? [])).catch(errors);
  }, [request]);
  return bees;
}

export function beeName(bees: readonly BeeSummary[], id: string): string {
  return bees.find(bee => bee.id === id)?.name ?? id;
}

/** One automation, reloadable; `missing` is true on a 404. */
export function useAutomation(request: Request, errors: (error: unknown) => void, id: string) {
  const [automation, setAutomation] = useState<LoadedAutomation | null>(null);
  const [missing, setMissing] = useState(false);
  const reload = useCallback(async () => {
    try {
      const value = await getAutomation(request, id);
      setAutomation(value);
      setMissing(false);
      return value;
    } catch (error) {
      if (error instanceof APIError && error.status === 404) setMissing(true);
      else errors(error);
      return null;
    }
  }, [request, id]);
  useEffect(() => { setAutomation(null); void reload(); }, [reload]);
  return { automation, missing, reload, setAutomation };
}

export function BeeChip({ bees, id }: { bees: readonly BeeSummary[]; id: string }) {
  const bee = bees.find(item => item.id === id);
  return <span className="bee-chip">
    <Mascot role={bee?.role} accent={bee?.accent ?? undefined} size={24} bee={bee} />
    <span>{bee?.name ?? id}</span>
  </span>;
}

/** Person, bee (with its mascot) or token, as on the Changes feed. */
export function AuthorChip({ bees, kind, author }: { bees: readonly BeeSummary[]; kind: string; author?: string | null }) {
  if (kind === "bee") return <BeeChip bees={bees} id={author ?? ""} />;
  const name = kind === "token" ? "API token" : kind === "system" ? "Biflok" : author || "Someone";
  return <span className="bee-chip">
    <span className="hive-avatar mini" aria-hidden="true">{name.charAt(0).toUpperCase()}</span>
    <span>{name}</span>
  </span>;
}

export type DetailTab = "overview" | "edit" | "runs" | "history";

export function AutomationFrame({ automation, missing, tab, actions, children }: {
  automation: LoadedAutomation | null;
  missing: boolean;
  tab: DetailTab;
  actions?: ReactNode;
  children: ReactNode;
}) {
  if (missing) {
    return <Page title="Automation not found">
      <StatusMessage tone="warn">It may have been removed. <Link to="/hive/automations">Back to automations</Link></StatusMessage>
    </Page>;
  }
  const id = String(automation?.id ?? "");
  const badge = automation ? statusBadge(automation.status) : null;
  const tabs = [
    { id: "overview", label: "Overview", to: pathFor("hive.automation", { id }) },
    { id: "edit", label: "Edit", to: pathFor("hive.automation.edit", { id }) },
    { id: "runs", label: "Runs", to: pathFor("hive.automation.runs", { id }) },
    { id: "history", label: "History", to: pathFor("hive.automation.history", { id }) },
  ];
  return <Page className="automation-page"
    title={<>{automation?.title ?? "Loading…"} {badge && <Badge tone={badge.tone}>{badge.label}</Badge>}</>}
    blurb={<Link to="/hive/automations">← All automations</Link>} actions={actions}>
    {automation && <Tabs tabs={tabs} active={tab} label="Automation" />}
    {automation ? children : <p className="quiet" role="status">Loading…</p>}
  </Page>;
}
