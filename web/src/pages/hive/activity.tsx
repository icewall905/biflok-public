// Recent activity: finished runs and definition changes in one feed, with Undo on changes (UP-62).
import { useState } from "react";

import type { Request } from "../../lib/api";
import { changeSentence, relativeTime, runOutcome, undoChange, type HiveActivity, type HiveBee } from "../../lib/hive";
import { Link } from "../../lib/router";
import { Badge, Button, Mascot, moodFor } from "../../ui";

export function Activity({ items, bees, now, request, errors, onChanged }: {
  items: HiveActivity[];
  bees: HiveBee[];
  now: number;
  request: Request;
  errors: (error: unknown) => void;
  onChanged: () => void;
}) {
  const [busy, setBusy] = useState<number | null>(null);
  const [notice, setNotice] = useState("");
  const byId = new Map(bees.map(bee => [bee.id, bee]));
  const names = new Map(bees.map(bee => [bee.id, bee.name]));

  async function undo(item: Extract<HiveActivity, { type: "change" }>) {
    setBusy(item.id);
    try {
      await undoChange(request, item.kind as "automation" | "bee", item.ref, item.rev);
      setNotice(`Undid the change to ${item.title ?? item.ref}.`);
      onChanged();
    } catch (error) {
      const status = (error as { status?: number }).status;
      if (status === 409) setNotice("That changed again since. Open the change to see the latest version.");
      else errors(error);
    } finally {
      setBusy(null);
    }
  }

  if (!items.length) return <p className="hive-quiet">Nothing has happened yet today. Finished jobs and changes show up here.</p>;

  return <>
    <p className="hive-notice" role="status" aria-live="polite">{notice}</p>
    <ol className="hive-activity">
      {items.map(item => {
        const bee = item.bee_id ? byId.get(item.bee_id) : undefined;
        const when = relativeTime(item.at, now);
        if (item.type === "run") {
          const outcome = runOutcome(item.outcome);
          return <li key={`run-${item.id}`}>
            <Mascot role={bee?.role} accent={bee?.accent} size={36} bee={bee}
              mood={item.outcome === "success" ? moodFor("done", item.at, now) : item.outcome === "failed" ? "curious" : "happy"} />
            <div className="hive-activity-text">
              <p><strong>{bee?.name ?? "A bee"}</strong> ran{" "}
                <Link to={`/hive/automations/${item.automation_id}/runs`}>{item.title}</Link></p>
              {item.summary && <p className="hive-activity-detail">{item.summary}</p>}
            </div>
            <div className="hive-activity-side">
              <Badge tone={outcome.tone || "muted"}>{outcome.label}</Badge>
              <time dateTime={item.at}>{when}</time>
            </div>
          </li>;
        }
        const sentence = changeSentence(item, names);
        const target = item.kind === "automation" ? `/hive/automations/${encodeURIComponent(item.ref)}/history`
          : item.kind === "bee" ? `/hive/bees/${encodeURIComponent(item.ref)}/history` : "/hive/changes";
        return <li key={`change-${item.id}`}>
          {item.author_kind === "bee"
            ? <Mascot role={byId.get(item.author_ref ?? "")?.role} accent={byId.get(item.author_ref ?? "")?.accent} size={36}
              bee={byId.get(item.author_ref ?? "")} />
            : <span className="hive-avatar" aria-hidden="true">{sentence.who.trim().charAt(0).toUpperCase() || "?"}</span>}
          <div className="hive-activity-text">
            <p>{sentence.who} {sentence.verb} <Link to={target}><em>{sentence.what}</em></Link>
              <span className="hive-activity-rev"> · rev {item.rev}</span></p>
            {item.reason && <p className="hive-activity-detail">“{item.reason}”</p>}
          </div>
          <div className="hive-activity-side">
            <span className="button-line">
              <Link className="secondary small" to={target}>Diff</Link>
              {item.undoable && <Button variant="secondary" className="small" busy={busy === item.id}
                onClick={() => void undo(item)}
                aria-label={`Undo: ${sentence.who} ${sentence.verb} ${sentence.what}`}>Undo</Button>}
            </span>
            <time dateTime={item.at}>{when}</time>
          </div>
        </li>;
      })}
    </ol>
  </>;
}
