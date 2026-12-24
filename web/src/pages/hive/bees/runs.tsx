// Bee Runs tab (UP-64): every run this bee did, across automations. Each opens the run replay on
// its automation's Runs tab.
import { useEffect, useState } from "react";

import type { PageProps } from "../../../lib/api";
import { duration } from "../../../lib/automations";
import { beeRuns, type BeeRun } from "../../../lib/bees";
import { relativeTime, runOutcome } from "../../../lib/hive-view";
import { Link, pathFor } from "../../../lib/router";
import { Badge, Button, Card } from "../../../ui";
import { BeeFrame, useBee } from "./shared";

export function BeeRunsPage({ request, errors, id }: PageProps & { id: string }) {
  const { bee, missing } = useBee(request, errors, id);
  const [items, setItems] = useState<BeeRun[] | null>(null);
  const [more, setMore] = useState(false);
  const [loading, setLoading] = useState(false);
  const now = Date.now();

  async function load(before?: number) {
    setLoading(true);
    try {
      const page = await beeRuns(request, id, before);
      setItems(current => before ? [...(current ?? []), ...page.runs] : page.runs);
      setMore(page.more);
    } catch (error) {
      errors(error);
    } finally {
      setLoading(false);
    }
  }
  useEffect(() => { void load(); }, [request, id]);

  return <BeeFrame bee={bee} missing={missing} tab="runs">
    <Card title="Runs">
      {items === null ? <p className="quiet" role="status">Loading…</p>
        : items.length === 0 ? <p className="quiet">This bee hasn&apos;t run anything yet.</p>
          : <ol className="run-list" role="list">{items.map(item => {
            const outcome = runOutcome(item.outcome);
            return <li key={item.id}>
              <Link to={pathFor("hive.automation.run", { id: String(item.automation_id), run: String(item.id) })} className="run-row">
                <Badge tone={outcome.tone || "muted"}>{outcome.label}</Badge>
                <span className="run-summary"><strong>{item.automation_title}</strong> · {item.summary || item.error || "No summary"}</span>
                <span className="quiet run-meta">
                  <time dateTime={item.started_at}>{relativeTime(item.started_at, now)}</time>
                  {item.duration_ms ? ` · ${duration(item.duration_ms)}` : ""}
                </span>
              </Link>
            </li>;
          })}</ol>}
      {more && <Button busy={loading} onClick={() => void load(items?.at(-1)?.id)}>Older runs</Button>}
    </Card>
  </BeeFrame>;
}
