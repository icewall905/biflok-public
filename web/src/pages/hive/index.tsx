// The Hive (UP-62): who is busy, what they are doing, what finished and what needs you, at a glance.
//
// Layout follows upgrade-plan/04-console.md § Hive page: a header with Pause all, the stage
// where every bee is in the place that says what it is up to, counters that link to their lists, recent activity with Undo, the Ask
// Biflok panel, and a health strip. Everything comes from one 5 s poll (`useHiveLive`).
import { useEffect, useState } from "react";

import { Chat } from "../../chat";
import type { Request } from "../../lib/api";
import { hiveStatus, setPaused, useHiveLive, type HiveCounts } from "../../lib/hive";
import { Link } from "../../lib/router";
import { Card, ConfirmButton, Button, HoneycombPattern, MascotEmptyState, roleMascot, StatusMessage } from "../../ui";
import { Activity } from "./activity";
import { FlowView } from "./flow";
import { HealthStrip } from "./health";
import { HiveStage } from "./stage";

export const askSuggestions = [
  "Create an automation",
  "What is everyone doing?",
  "Change my morning brief",
  "Pause everything tonight",
] as const;

/** A clock that ticks every 30 s, so relative times and the excited→happy fade move on their own. */
function useNow(): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), 30_000);
    return () => window.clearInterval(timer);
  }, []);
  return now;
}

const COUNTERS: { key: keyof HiveCounts; label: string; to: string }[] = [
  { key: "bees", label: "Active bees", to: "/hive/bees" },
  { key: "runs_today", label: "Runs today", to: "/hive/automations" },
  { key: "changes_today", label: "Changes today", to: "/hive/changes" },
  { key: "needs_you", label: "Needs you", to: "/hive/automations" },
];

type HiveView = "stage" | "flow";
const VIEW_KEY = "biflok.hive.view";

function useHiveView(): [HiveView, (view: HiveView) => void] {
  const [view, setView] = useState<HiveView>(() => {
    try { return window.localStorage.getItem(VIEW_KEY) === "flow" ? "flow" : "stage"; } catch { return "stage"; }
  });
  return [view, next => { setView(next); try { window.localStorage.setItem(VIEW_KEY, next); } catch { /* private mode */ } }];
}

export function HivePage({ request, errors }: { request: Request; errors: (error: unknown) => void }) {
  const live = useHiveLive(request, errors);
  const [view, setView] = useHiveView();
  const [tick, setTick] = useState(0);
  useEffect(() => {
    if (view !== "flow") return;
    const timer = window.setInterval(() => setTick(value => value + 1), 30_000);
    return () => window.clearInterval(timer);
  }, [view]);
  const now = useNow();
  const [pausing, setPausing] = useState(false);
  const data = live.data;
  const status = hiveStatus(data);

  async function togglePause(paused: boolean) {
    setPausing(true);
    try {
      await setPaused(request, paused);
      live.refresh();
    } catch (error) {
      errors(error);
    } finally {
      setPausing(false);
    }
  }

  if (live.denied) {
    return <article className="page hive"><StatusMessage tone="info">The Hive is for household administrators.</StatusMessage></article>;
  }

  return <article className="page hive">
    <header className="hive-head">
      <h1>Hive</h1>
      <span className={`hive-pill ${status.tone}`} role="status">{status.label}</span>
      {live.stale && data && <span className="hive-stale">Showing the last update – reconnecting…</span>}
      <div className="hive-head-actions">
        <div className="segmented hive-view-switch" role="group" aria-label="Hive view">
          <button type="button" aria-pressed={view === "stage"} onClick={() => setView("stage")}>Bees</button>
          <button type="button" aria-pressed={view === "flow"} onClick={() => setView("flow")}>Flow</button>
        </div>
        {data && (data.paused
          ? <Button variant="primary" busy={pausing} onClick={() => void togglePause(false)}>Resume all</Button>
          : <ConfirmButton variant="secondary" busy={pausing} onConfirm={() => void togglePause(true)}
            confirmLabel="Pause every automation?">Pause all</ConfirmButton>)}
      </div>
    </header>

    {data?.paused && <StatusMessage tone="warn">
      Everything is paused. Running jobs finish, but nothing new starts until you resume.
    </StatusMessage>}

    <div className={`hive-layout${view === "flow" ? " hive-layout-flow" : ""}`}>
      <div className="hive-main">
        <section className="hive-section" aria-labelledby="hive-bees">
          <h2 id="hive-bees" className="visually-hidden">Bees</h2>
          {!data && live.loading && <div className="hive-loading" aria-busy="true">
            <HoneycombPattern variant="empty" density="dense" /><p>Waking the hive…</p>
          </div>}
          {!data && !live.loading && <StatusMessage tone="warn">
            The Hive could not be reached. It will try again in a few seconds.
          </StatusMessage>}
          {data && data.bees.length === 0 && <MascotEmptyState mascotSrc={roleMascot("coordinator") ?? ""}
            role="Coordinator" alt="The Coordinator bee, waving"
            label="Your hive is quiet. Ask me to set something up."
            description="Bees are the helpers that run your automations. Start one from a role, or just describe what you want in the panel."
            action={<Link className="action" to="/hive/bees/new">Add a bee</Link>} />}
          {data && data.bees.length > 0 && <div className={`hive-views hive-view-${view}`}>
            <div className="hive-view-stage-pane"><HiveStage bees={data.bees.filter(bee => bee.kind !== "pet")} paused={data.paused} /></div>
            {view === "flow" && <div className="hive-view-flow-pane"><FlowView request={request} bees={data.bees.filter(bee => bee.kind !== "pet")} tick={tick} /></div>}
          </div>}
        </section>

        {data && <nav className="hive-counters" aria-label="Hive counts">
          {COUNTERS.map(counter => <Link key={counter.key} to={counter.to}
            className={`hive-counter${counter.key === "needs_you" && data.counts.needs_you ? " attention" : ""}`}>
            <strong>{data.counts[counter.key] ?? 0}</strong><span>{counter.label}</span>
          </Link>)}
        </nav>}

        <Card title="Recent activity" className="hive-section"
          actions={<Link to="/hive/changes">All changes →</Link>}>
          {data ? <Activity items={data.activity} bees={data.bees} now={now} request={request} errors={errors}
            onChanged={live.refresh} /> : <p className="hive-quiet">Loading…</p>}
        </Card>

        <HealthStrip request={request} errors={errors} />
      </div>

      <aside className="hive-ask" aria-labelledby="hive-ask-title">
        <Card as="div" className="hive-ask-card">
          <h2 id="hive-ask-title" className="hive-ask-title">Ask Biflok</h2>
          <Chat endpoint="/me/chat" promptId="hive-ask-prompt" placeholder="Ask about the hive, or ask for a change…"
            suggestions={askSuggestions} empty={<p className="hive-quiet">Ask what the bees are up to, or tell Biflok what to change.</p>}
            silentText="It stayed silent for that turn."
            onDone={() => live.refresh()}
            onError={error => { if ((error as { status?: number }).status === 401) errors(error); }} />
        </Card>
      </aside>
    </div>
  </article>;
}
