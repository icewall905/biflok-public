// Bee History tab (UP-64): revisions with author, via and reason, a side-by-side diff, and
// Revert to this (guarded by base_rev).
import { useEffect, useState } from "react";

import type { PageProps } from "../../../lib/api";
import { changedFieldsSentence, conflictOf, problemOf, type Revision } from "../../../lib/automations";
import { beeHistory, listAllBees, revertBee, type Bee } from "../../../lib/bees";
import { relativeTime } from "../../../lib/hive-view";
import { Badge, Card, ConfirmButton, StatusMessage } from "../../../ui";
import { SideBySide } from "../automations/history";
import { AuthorChip } from "../automations/shared";
import { BeeFrame, useBee } from "./shared";

const OPS: Record<string, string> = { create: "Created", update: "Changed", revert: "Reverted", seed: "Seeded", reset: "Reset" };

export function BeeHistoryPage({ request, errors, id }: PageProps & { id: string }) {
  const { bee, missing, reload } = useBee(request, errors, id);
  const [bees, setBees] = useState<Bee[]>([]);
  const [revisions, setRevisions] = useState<Revision[] | null>(null);
  const [busy, setBusy] = useState<number | null>(null);
  const [notice, setNotice] = useState<{ tone: "ok" | "error" | "warn"; text: string } | null>(null);
  const now = Date.now();

  const load = () => beeHistory(request, id).then(result => setRevisions(result.revisions ?? [])).catch(errors);
  useEffect(() => {
    void load();
    void listAllBees(request).then(result => setBees(result.bees ?? [])).catch(errors);
  }, [request, id]);

  async function revertTo(rev: number) {
    if (!bee) return;
    setBusy(rev);
    setNotice(null);
    try {
      const result = await revertBee(request, bee.id, rev, bee.rev);
      setNotice({ tone: "ok", text: `Reverted to revision ${rev}. That is now revision ${result.rev}.` });
    } catch (error) {
      setNotice(conflictOf(error)
        ? { tone: "warn", text: "Someone changed this bee while you were looking. The list is reloaded; try again." }
        : { tone: "error", text: problemOf(error) });
    } finally {
      setBusy(null);
      await Promise.all([reload(), load()]);
    }
  }

  return <BeeFrame bee={bee} missing={missing} tab="history">
    <div aria-live="polite">{notice && <StatusMessage tone={notice.tone}>{notice.text}</StatusMessage>}</div>
    {revisions === null ? <p className="quiet" role="status">Loading…</p>
      : revisions.length === 0 ? <p className="quiet">No revisions recorded.</p>
        : <ol className="revision-list" role="list">{revisions.map(item => {
          const current = item.rev === bee?.rev;
          return <li key={item.id}><Card as="article" className={current ? "revision current" : "revision"}>
            <header className="revision-head">
              <span className="revision-rev">Rev {item.rev}</span>
              {current && <Badge tone="accent">Current</Badge>}
              <AuthorChip bees={bees} kind={item.author_kind} author={item.author_ref} />
              <span>{OPS[item.op] ?? item.op}</span>
              {item.via && <Badge>{item.via}</Badge>}
              <time className="quiet" dateTime={item.created_at}>{relativeTime(item.created_at, now)}</time>
              {!current && bee && <ConfirmButton variant="secondary" className="revision-revert" busy={busy === item.rev}
                confirmLabel={`Revert to rev ${item.rev}`} aria-label={`Revert to this (revision ${item.rev})`}
                onConfirm={() => void revertTo(item.rev)}>Revert to this</ConfirmButton>}
            </header>
            {item.reason && <p className="revision-reason">“{item.reason}”</p>}
            {item.diff ? <>
              <p className="fine">{changedFieldsSentence(item.diff.changed_fields)}</p>
              <details>
                <summary>Diff against rev {item.diff.previous_rev}</summary>
                <SideBySide text={item.diff.text} />
              </details>
            </> : item.rev === 1 && <p className="fine quiet">First version.</p>}
          </Card></li>;
        })}</ol>}
  </BeeFrame>;
}
