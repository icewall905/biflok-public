// Automation History tab (UP-63): every revision with its author chip, via and reason, a
// side-by-side diff against the revision before it, and Revert to this (guarded by base_rev).
import { useEffect, useState } from "react";

import type { PageProps } from "../../../lib/api";
import {
  changedFieldsSentence, conflictOf, diffLines, history, problemOf, revert, sideBySide, type Revision,
} from "../../../lib/automations";
import { relativeTime } from "../../../lib/hive-view";
import { Badge, Card, ConfirmButton, StatusMessage } from "../../../ui";
import { AuthorChip, AutomationFrame, useAutomation, useBees } from "./shared";

const OPS: Record<string, string> = { create: "Created", update: "Changed", revert: "Reverted", delete: "Removed",
  pause: "Paused", resume: "Resumed", seed: "Seeded" };

export function AutomationHistoryPage({ request, errors, id }: PageProps & { id: string }) {
  const bees = useBees(request, errors);
  const { automation, missing, reload } = useAutomation(request, errors, id);
  const [revisions, setRevisions] = useState<Revision[] | null>(null);
  const [busy, setBusy] = useState<number | null>(null);
  const [notice, setNotice] = useState<{ tone: "ok" | "error" | "warn"; text: string } | null>(null);
  const now = Date.now();

  const load = () => history(request, id).then(result => setRevisions(result.revisions ?? [])).catch(errors);
  useEffect(() => { void load(); }, [request, id]);

  async function revertTo(rev: number) {
    if (!automation) return;
    setBusy(rev);
    setNotice(null);
    try {
      const result = await revert(request, automation.id, rev, automation.rev);
      setNotice({ tone: "ok", text: `Reverted to revision ${rev}. That is now revision ${result.rev}.` });
    } catch (error) {
      setNotice(conflictOf(error)
        ? { tone: "warn", text: "Someone changed it while you were looking. The list is reloaded; try again." }
        : { tone: "error", text: problemOf(error) });
    } finally {
      setBusy(null);
      await Promise.all([reload(), load()]);
    }
  }

  return <AutomationFrame automation={automation} missing={missing} tab="history">
    <div aria-live="polite">{notice && <StatusMessage tone={notice.tone}>{notice.text}</StatusMessage>}</div>
    {revisions === null ? <p className="quiet" role="status">Loading…</p>
      : revisions.length === 0 ? <p className="quiet">No revisions recorded.</p>
        : <ol className="revision-list" role="list">{revisions.map(item => {
          const current = item.rev === automation?.rev;
          return <li key={item.id}><Card as="article" className={current ? "revision current" : "revision"}>
            <header className="revision-head">
              <span className="revision-rev">Rev {item.rev}</span>
              {current && <Badge tone="accent">Current</Badge>}
              <AuthorChip bees={bees} kind={item.author_kind} author={item.author_ref} />
              <span>{OPS[item.op] ?? item.op}</span>
              {item.via && <Badge>{item.via}</Badge>}
              <time className="quiet" dateTime={item.created_at}>{relativeTime(item.created_at, now)}</time>
              {!current && automation && <ConfirmButton variant="secondary" className="revision-revert" busy={busy === item.rev}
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
  </AutomationFrame>;
}

export function SideBySide({ text }: { text: string }) {
  const rows = sideBySide(diffLines(text));
  if (!rows.length) return <p className="quiet">No text difference.</p>;
  return <div className="table-wrap"><table className="side-diff">
    <thead><tr><th scope="col">Before</th><th scope="col">After</th></tr></thead>
    <tbody>{rows.map((row, index) => row.kind === "hunk"
      ? <tr key={index} className="hunk"><td colSpan={2}>⋯</td></tr>
      : <tr key={index} className={row.kind}>
        <td className={row.kind === "changed" && row.left !== null ? "del" : undefined}>
          {row.left ?? ""}{row.kind === "changed" && row.left !== null && <span className="visually-hidden"> (removed)</span>}
        </td>
        <td className={row.kind === "changed" && row.right !== null ? "add" : undefined}>
          {row.right ?? ""}{row.kind === "changed" && row.right !== null && <span className="visually-hidden"> (added)</span>}
        </td>
      </tr>)}</tbody>
  </table></div>;
}
