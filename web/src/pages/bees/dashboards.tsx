// The Home tab of each bee's page: what that bee knows at a glance and what it can do from a click.
// A built-in bee gets its own panels; any other bee gets panels from the read tools it holds.
import { useEffect, useState } from "react";
import type { ReactNode } from "react";

import type { Request } from "../../lib/api";
import type { Bee } from "../../lib/bees";
import {
  callBeeTool, decisionProblem, itemTitle, resultItems, runsWithoutInput, toolLabel, useToolRead,
  type BeeConsole,
} from "../../lib/bee-console";
import type { HealthOverview, HealthRoutine, RoutineRunResult } from "../../lib/health-types";
import { formatDateTime, formatNextDue, routineStatusLabel } from "../../lib/health-view";
import { locale } from "../../lib/locale";
import { Link } from "../../lib/router";
import { relativeTime } from "../../lib/hive-view";
import { Badge, Button, Card, StatusMessage } from "../../ui";
import { DESKS } from "./desks";
import { ItemList, ReadBody, ResultView } from "./results";

export type PanelProps = {
  request: Request;
  bee: Bee;
  console: BeeConsole;
  /** Send a question to this bee's chat beside the panels. */
  ask: (text: string) => void;
  reloadConsole: () => void;
};

type Item = Record<string, unknown>;

/** Question chips that go straight to the chat. */
export function AskChips({ asks, ask, label = "Ask" }: { asks: readonly string[]; ask: (text: string) => void; label?: string }) {
  if (!asks.length) return null;
  return <div className="bee-asks" role="group" aria-label={label}>
    {asks.map(text => <button type="button" key={text} onClick={() => ask(text)}>{text}</button>)}
  </div>;
}

function ToolCard({ request, bee, console, tool, args, title, description, empty, action, limit, actions, render }: {
  request: Request; bee: string; console: BeeConsole; tool: string; args?: Record<string, unknown>;
  title: ReactNode; description?: ReactNode; empty?: ReactNode; action?: (item: Item) => ReactNode; limit?: number;
  actions?: ReactNode; render?: (data: Record<string, unknown>) => ReactNode;
}) {
  const read = useToolRead(request, bee, console, tool, args);
  if (!read.available) return null;
  return <Card title={title} description={description} actions={<>
    {actions}
    <Button variant="link" onClick={read.reload} busy={read.loading} aria-label={`Refresh ${typeof title === "string" ? title : tool}`}>Refresh</Button>
  </>}>
    <ReadBody read={read} empty={empty} action={action} limit={limit} render={render} />
  </Card>;
}

// ── A service that isn't connected shows one card, not one per panel ────────────────────────

const CONNECT = /connect|sign in|account|no .* account|not set up/i;

/** Reads `probe` once; when the service says it isn't connected, shows how to connect instead of `children`. */
function ConnectionGate({ request, bee, console, probe, service, children }: {
  request: Request; bee: string; console: BeeConsole; probe: string; service: string; children: ReactNode;
}) {
  const read = useToolRead(request, bee, console, probe);
  if (read.available && !read.loading && read.problem && CONNECT.test(read.problem)) {
    return <Card title={`Connect ${service}`} className="bee-connect">
      <p>{read.problem}</p>
      <div className="button-line"><Link className="action" to="/me/accounts">Connected accounts</Link>
        <Button variant="link" onClick={read.reload}>Check again</Button></div>
    </Card>;
  }
  return <>{children}</>;
}

// ── The house: Home and the Home Assistant bee ──────────────────────────────────────────────

const HOUSE_ASKS = ["Who is home?", "Which lights are on?", "Is any door or window open?", "How warm is it inside?"];
const CONTROL_ASKS = ["Turn on the office lights", "Turn off the office lights", "What's playing?", "Pause the music in the office"];

function HousePanel({ console, reloadConsole, ask, control }: PanelProps & { control: boolean }) {
  const lines = console.house?.lines ?? [];
  useEffect(() => {
    const timer = window.setInterval(reloadConsole, 30_000);
    return () => window.clearInterval(timer);
  }, [reloadConsole]);
  return <Card title="The house right now" description="Read from Home Assistant every 20 seconds."
    actions={<Button variant="link" onClick={reloadConsole}>Refresh</Button>}>
    {lines.length
      ? <ul className="bee-house" role="list">{lines.map(line => <li key={line}>{line}</li>)}</ul>
      : <p className="quiet">No reading of the house yet. Check the Home Assistant connection under Setup.</p>}
    <AskChips asks={HOUSE_ASKS} ask={ask} label="Ask about the house" />
    {control && <>
      <h4>Control</h4>
      <p className="quiet fine">Changes go through Home Assistant with your permissions, like a voice request.</p>
      <AskChips asks={CONTROL_ASKS} ask={ask} label="Control the house" />
    </>}
  </Card>;
}

function HomeAssistantDashboard(props: PanelProps) {
  return <>
    <HousePanel {...props} control />
    <Card title="How it answers" description="The household's personas, shared instructions and routing are this bee's prompt.">
      <ul className="bee-links" role="list">
        <li><Link to="/hive/bees/home-assistant">Personas</Link><span className="quiet">Who answers, and in what voice.</span></li>
        <li><Link to="/hive/bees/home-assistant/instructions">Shared instructions</Link><span className="quiet">The household system prompt and its revisions.</span></li>
        <li><Link to="/hive/bees/home-assistant/routing">Routing</Link><span className="quiet">Experts, keywords and route previews.</span></li>
        <li><Link to="/settings/device-control">Device control</Link><span className="quiet">Which entities may receive commands.</span></li>
      </ul>
    </Card>
  </>;
}

function HomeDashboard(props: PanelProps) {
  return <>
    <HousePanel {...props} control={false} />
    <GlanceTools {...props} tools={["ha.find"]} />
  </>;
}

// ── Kitchen ─────────────────────────────────────────────────────────────────────────────────

function ShoppingCard({ request, bee, console }: PanelProps) {
  const pantry = console.tools.some(tool => tool.id === "pantry.shopping");
  const readTool = pantry ? "pantry.shopping" : "lists.show";
  const addTool = pantry ? "pantry.shopping_add" : "lists.add";
  const read = useToolRead(request, bee.id, console, readTool);
  const canAdd = console.tools.some(tool => tool.id === addTool);
  const [name, setName] = useState("");
  const [note, setNote] = useState<{ tone: "ok" | "warn"; text: string } | null>(null);
  const [busy, setBusy] = useState(false);
  if (!read.available) return null;

  async function add() {
    const item = name.trim();
    if (!item) return;
    setBusy(true);
    setNote(null);
    try {
      const decision = await callBeeTool(request, bee.id, addTool, pantry ? { name: item } : { item });
      const issue = decisionProblem(decision);
      setNote(issue ? { tone: "warn", text: issue } : { tone: "ok", text: `${item} is on the list.` });
      if (!issue) { setName(""); read.reload(); }
    } catch (error) {
      setNote({ tone: "warn", text: (error as Error).message });
    } finally {
      setBusy(false);
    }
  }

  return <Card title="Shopping list" description={pantry ? "From PantryNanny." : "The household shopping list."}
    actions={<Button variant="link" onClick={read.reload}>Refresh</Button>}>
    {canAdd && <form className="bee-search" onSubmit={event => { event.preventDefault(); void add(); }}>
      <input aria-label="Item" placeholder="Add an item…" value={name} maxLength={100} onChange={event => setName(event.target.value)} />
      <Button variant="primary" type="submit" busy={busy} disabled={!name.trim()}>Add</Button>
    </form>}
    <div aria-live="polite">{note && <StatusMessage tone={note.tone}>{note.text}</StatusMessage>}</div>
    <ReadBody read={read} empty="The list is empty." limit={10} />
  </Card>;
}

function RecipeCard({ request, bee, console, ask }: PanelProps) {
  const [q, setQ] = useState("");
  const [results, setResults] = useState<Item[] | null>(null);
  const [recipe, setRecipe] = useState<Record<string, unknown> | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  if (!console.tools.some(tool => tool.id === "pantry.recipes")) return null;

  async function run(tool: string, args: Record<string, unknown>, done: (data: Record<string, unknown>) => void) {
    setBusy(true);
    setProblem(null);
    try {
      const decision = await callBeeTool(request, bee.id, tool, args);
      const issue = decisionProblem(decision);
      setProblem(issue);
      if (!issue && decision.data) done(decision.data);
    } catch (error) {
      setProblem((error as Error).message);
    } finally {
      setBusy(false);
    }
  }

  const canOpen = console.tools.some(tool => tool.id === "pantry.recipe");
  return <Card title="Recipes" description="Search the household's saved recipes.">
    <form className="bee-search" role="search" onSubmit={event => {
      event.preventDefault();
      setRecipe(null);
      void run("pantry.recipes", q.trim() ? { query: q.trim() } : {}, data => setResults(resultItems(data)));
    }}>
      <input type="search" aria-label="Recipe" placeholder="Lasagne, soup, chicken…" value={q} onChange={event => setQ(event.target.value)} />
      <Button variant="primary" type="submit" busy={busy}>{q.trim() ? "Search" : "Show all"}</Button>
    </form>
    <div aria-live="polite">
      {problem && <StatusMessage tone="warn">{problem}</StatusMessage>}
      {recipe ? <div className="bee-recipe">
        <div className="button-line"><Button variant="link" onClick={() => setRecipe(null)}>← Back to results</Button>
          <Button variant="link" onClick={() => ask(`Walk me through cooking ${itemTitle(recipe)}.`)}>Ask Kitchen to guide me</Button></div>
        <ResultView data={recipe} limit={40} />
      </div> : results && <ItemList items={results} empty="No recipes matched." action={item => <span className="button-line">
        {canOpen && typeof item.id === "string" && <Button variant="link" onClick={() =>
          void run("pantry.recipe", { recipe_id: item.id }, setRecipe)}>Open</Button>}
        <Button variant="link" onClick={() => ask(`Can we make ${itemTitle(item)} with what we have?`)}>Ask</Button>
      </span>} />}
    </div>
  </Card>;
}

function KitchenDashboard(props: PanelProps) {
  const { request, bee, console, ask } = props;
  return <ConnectionGate request={request} bee={bee.id} console={console} probe="pantry.low_stock" service="PantryNanny">
    <ToolCard request={request} bee={bee.id} console={console} tool="pantry.expiring" args={{ days: 3 }}
      title="Use up soon" description="Expiring in the next three days." empty="Nothing is about to expire." limit={6}
      action={item => <Button variant="link" onClick={() => ask(`What can I cook with ${itemTitle(item)}?`)}>Ideas</Button>} />
    <ToolCard request={request} bee={bee.id} console={console} tool="pantry.cook" title="What we can cook"
      description="Saved recipes that match the pantry." empty="No saved recipe matches what's in stock." limit={5}
      action={item => <Button variant="link" onClick={() => ask(`Walk me through cooking ${itemTitle(item)}.`)}>Cook</Button>} />
    <ToolCard request={request} bee={bee.id} console={console} tool="pantry.meal_plan" args={{ days: 7 }}
      title="Meal plan" description="The next seven days." empty="Nothing planned." limit={7} />
    <ShoppingCard {...props} />
    <ToolCard request={request} bee={bee.id} console={console} tool="pantry.low_stock" title="Running low"
      empty="Nothing is below its threshold." limit={8} />
    <RecipeCard {...props} />
    <Card title="Ask Kitchen"><AskChips ask={ask} asks={["What should we have for dinner tonight?",
      "Plan three dinners from what we have", "What's in the freezer?", "Make a shopping list for lasagne"]} /></Card>
  </ConnectionGate>;
}

// ── Health: Hale's connection, routines and the Health page links ───────────────────────────

const HEALTH_ASKS = {
  en: ["How am I doing this week?", "Log breakfast: …", "Plan dinners for next week", "What should I train today?"],
  da: ["Hvordan har jeg det denne uge?", "Log morgenmad: …", "Planlæg aftensmad til næste uge", "Hvad skal jeg træne i dag?"],
} as const;

const healthAsks = (): string[] => {
  const region = locale().region.toLowerCase();
  return [...(region.startsWith("da") ? HEALTH_ASKS.da : HEALTH_ASKS.en)];
};

const HEALTH_CONNECTIONS: Array<[keyof HealthOverview["connection"], string]> = [
  ["healthhub", "HealthHub"], ["lifehub_mcp", "Life Hub"], ["home_assistant", "Home Assistant"],
  ["pantry", "PantryNanny"], ["recipes", "Recipes"], ["calendar", "Calendar"],
  ["weather", "Weather"], ["matrix_room", "Matrix health room"],
];

function todayKey(): string {
  const parts = new Intl.DateTimeFormat("en-CA", {
    year: "numeric", month: "2-digit", day: "2-digit", timeZone: locale().timezone,
  }).formatToParts(new Date());
  const part = (type: string) => parts.find(item => item.type === type)?.value ?? "";
  return `${part("year")}-${part("month")}-${part("day")}`;
}

function HealthOverviewCard({ request }: { request: Request }) {
  const [overview, setOverview] = useState<HealthOverview | null>(null);
  const [routines, setRoutines] = useState<HealthRoutine[]>([]);
  const [problem, setProblem] = useState<string | null>(null);
  const [reload, setReload] = useState(0);
  const [busy, setBusy] = useState("");
  const [preview, setPreview] = useState<{ routine: string; text: string } | null>(null);

  useEffect(() => {
    let active = true;
    setProblem(null);
    Promise.all([
      request<HealthOverview>("/health/overview"),
      request<HealthRoutine[]>("/health/routines"),
    ]).then(([nextOverview, nextRoutines]) => {
      if (!active) return;
      setOverview(nextOverview);
      setRoutines(nextRoutines);
    }).catch(error => {
      if (!active) return;
      setOverview(null);
      setRoutines([]);
      setProblem((error as Error).message || "Health could not be loaded.");
    });
    return () => { active = false; };
  }, [request, reload]);

  async function dryRun(routine: string) {
    setBusy(routine);
    setPreview(null);
    setProblem(null);
    try {
      const result = await request<RoutineRunResult>(`/health/routines/${encodeURIComponent(routine)}/run`, { dry_run: true });
      setPreview({ routine, text: result.preview_md || `Dry run ${result.status}.` });
    } catch (error) {
      setProblem((error as Error).message || "The dry run did not answer.");
    } finally {
      setBusy("");
    }
  }

  return <Card title="Health at a glance" description="Your health profile, connections and routines."
    actions={<Button variant="link" onClick={() => setReload(value => value + 1)}>Refresh</Button>}>
    {problem && <StatusMessage tone="warn">{problem}</StatusMessage>}
    {!overview ? !problem && <p className="quiet" role="status">Loading…</p> : <>
      <p className="quiet fine">Connection status</p>
      <div className="button-line">{HEALTH_CONNECTIONS.map(([key, label]) =>
        <Badge key={key} tone={overview.connection[key] ? "ok" : "muted"}>
          {label}: {overview.connection[key] ? "Connected" : "Not connected"}</Badge>)}</div>
      <dl className="facts">
        <div><dt>HealthHub subject</dt><dd>{overview.profile.healthhub_subject || "Not linked"}</dd></div>
        <div><dt>Partner</dt><dd>{overview.profile.partner_person_key || "Not linked"}</dd></div>
        <div><dt>Health room</dt><dd>{overview.profile.matrix_room || "Not set"}</dd></div>
      </dl>
      <h4>Routines</h4>
      {overview.routines.length === 0 ? <p className="quiet">No routines yet.</p>
        : <ul className="run-list" role="list">{overview.routines.map(item => {
          const row = routines.find(routine => routine.routine === item.routine);
          const status = routineStatusLabel(item.last_status);
          const tone = item.last_status === "failed" ? "bad" : item.last_status === "ok" ? "ok" : "muted";
          return <li key={item.routine}>
            <div className="button-line">
              <strong>{item.routine.replace(/_/g, " ")}</strong>
              <Badge tone={tone}>{status || "Not run yet"}</Badge>
              {!item.enabled && <Badge>Off</Badge>}
              <Button variant="link" disabled={!!busy && busy !== item.routine}
                busy={busy === item.routine} onClick={() => void dryRun(item.routine)}>Dry run</Button>
            </div>
            <p className="quiet fine">Last run {row?.last_run_at ? formatDateTime(row.last_run_at) : "never"} · Next due {formatNextDue({ next_due: item.next_due, enabled: item.enabled })}</p>
            {preview?.routine === item.routine && <pre className="mail-text" style={{ whiteSpace: "pre-wrap", wordBreak: "break-word", margin: 0 }}>{preview.text}</pre>}
          </li>;
        })}</ul>}
    </>}
  </Card>;
}

function HealthDashboard(props: PanelProps) {
  const { request, bee, console, ask } = props;
  return <ConnectionGate request={request} bee={bee.id} console={console} probe="health.profile_get" service="HealthHub">
    <HealthOverviewCard request={request} />
    <ToolCard request={request} bee={bee.id} console={console} tool="health.day_log" args={{ day: todayKey() }}
      title="Today" description="Today's food log, plan and totals." empty="Nothing logged today." />
    <ToolCard request={request} bee={bee.id} console={console} tool="health.weight_trend" args={{ days: 28 }}
      title="Weight trend" description="The last four weeks of weigh-ins." empty="No weigh-ins yet." limit={6} />
    <ToolCard request={request} bee={bee.id} console={console} tool="health.training_load"
      title="Training load" description="Recent sessions and this week's load." empty="No training logged yet." limit={6} />
    <ToolCard request={request} bee={bee.id} console={console} tool="health.board" args={{ days: 14 }}
      title="Week board" description="The board and plan for the next two weeks." empty="Nothing on the board." limit={6} />
    <Card title="Health page" description="Your overview, profile, routines and chat with Hale live on the Health page.">
      <ul className="bee-links" role="list">
        <li><Link to="/health">Health overview &amp; chat</Link><span className="quiet">Today's numbers, routines and a chat with Hale.</span></li>
        <li><Link to="/me/accounts">Connected accounts</Link><span className="quiet">HealthHub and Life Hub sign-ins.</span></li>
      </ul>
    </Card>
    <Card title="Ask Hale"><AskChips ask={ask} asks={healthAsks()} /></Card>
  </ConnectionGate>;
}

// ── Research: the reports it already wrote ──────────────────────────────────────────────────

type Report = { id: string | number; question?: string; title?: string; status?: string; created_at?: string };

function ResearchDashboard(props: PanelProps) {
  const { request, ask } = props;
  const [reports, setReports] = useState<Report[] | null>(null);
  useEffect(() => {
    request<{ reports?: Report[] } | Report[]>("/hive/research")
      .then(value => setReports(Array.isArray(value) ? value : value.reports ?? []))
      .catch(() => setReports([]));
  }, [request]);
  const now = Date.now();
  return <>
    <Card title="Recent reports" actions={<Link to="/hive/research">All research</Link>}>
      {reports === null ? <p className="quiet" role="status">Loading…</p>
        : reports.length === 0 ? <p className="quiet">No reports yet.</p>
          : <ul className="bee-items" role="list">{reports.slice(0, 6).map(report => <li key={report.id} className="bee-item">
            <div className="bee-item-body">
              <p className="bee-item-title"><Link to={`/hive/research/${encodeURIComponent(String(report.id))}`}>
                {report.title || report.question || `Report ${report.id}`}</Link></p>
              <p className="bee-item-facts">{report.status && <span>{report.status}</span>}
                {report.created_at && <span className="quiet">{relativeTime(report.created_at, now)}</span>}</p>
            </div>
          </li>)}</ul>}
    </Card>
    <GlanceTools {...props} />
    <Card title="Ask the Researcher"><AskChips ask={ask} asks={["What's new in home automation this week?",
      "Compare two robot vacuums for a small flat", "Find the opening hours of the nearest library"]} /></Card>
  </>;
}

// ── The coordinator and the Desktop bee point at where their work lives ─────────────────────

function CoordinatorDashboard(props: PanelProps) {
  return <>
    <Card title="The hive" description="Biflok keeps the other bees running and builds what you ask for.">
      <ul className="bee-links" role="list">
        <li><Link to="/hive">Hive</Link><span className="quiet">Every bee and what needs you.</span></li>
        <li><Link to="/hive/automations">Automations</Link><span className="quiet">What runs on a schedule.</span></li>
        <li><Link to="/hive/board">Board</Link><span className="quiet">What the bees shared.</span></li>
        <li><Link to="/hive/changes">Changes</Link><span className="quiet">Every change, with undo.</span></li>
      </ul>
      <AskChips ask={props.ask} asks={["What did the bees do today?", "Which automations failed this week?",
        "Make a watch that tells me when the bins go out", "Pause anything noisy tonight"]} />
    </Card>
    <GlanceTools {...props} />
  </>;
}

function DesktopDashboard(props: PanelProps) {
  return <>
    <Card title="On your computer" description="The Desktop bee runs in the Biflok desktop app, where it can see your screen.">
      <ul className="bee-links" role="list">
        <li><Link to="/settings/desktop">Desktop Bee settings</Link><span className="quiet">What it may do and the tools it may use.</span></li>
      </ul>
      <p className="quiet fine">Here it can answer from its notes and the web; screen and input tools only work in the desktop app.</p>
    </Card>
    <GlanceTools {...props} />
  </>;
}

// ── Any other bee: panels from the read tools it holds ──────────────────────────────────────

const ASKS: Record<string, readonly string[]> = {
  planner: ["What's on today?", "What's on this week?", "Remind me to water the plants at six", "Plan my Saturday"],
  sentinel: ["Did anything change that I should know about?", "Where are my parcels?", "Is the homelab healthy?"],
  homelab: ["Is everything running?", "What broke this week?", "What needs me right now?", "Any pending patches?"],
  archivist: ["What do you remember about me?", "Tidy the shopping list", "What did we talk about yesterday?"],
  health: HEALTH_ASKS.en,
};

function GlanceTools({ request, bee, console, tools }: PanelProps & { tools?: readonly string[] }) {
  const wanted = tools ?? [];
  const chosen = (wanted.length ? wanted.map(id => console.tools.find(tool => tool.id === id))
    : console.tools.filter(tool => tool.access === "read" && !tool.page_action).slice(0, 4))
    .filter((tool): tool is NonNullable<typeof tool> => Boolean(tool) && runsWithoutInput(tool!));
  return <>{chosen.map(tool => <ToolCard key={tool.id} request={request} bee={bee.id} console={console} tool={tool.id}
    title={toolLabel(tool.id)} limit={6} />)}</>;
}

function GenericDashboard(props: PanelProps) {
  const { bee, ask, console } = props;
  const asks = bee.id === "health" || bee.tool_pack === "health" ? healthAsks()
    : ASKS[bee.id] ?? ASKS[bee.tool_pack ?? ""] ?? bee.skills.map(skill => `What can you tell me about ${skill.toLowerCase()}?`);
  return <>
    <MemorySearch {...props} />
    <GlanceTools {...props} />
    {console.tools.length === 0 && <Card><p className="quiet">This bee holds no tools it can use for you, so it answers
      from what it knows. Give it a tool pack under Setup.</p></Card>}
    <Card title={`Ask ${bee.name}`}><AskChips ask={ask} asks={asks} /></Card>
  </>;
}

function MemorySearch({ request, bee, console }: PanelProps) {
  const [q, setQ] = useState("");
  const [data, setData] = useState<Record<string, unknown> | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const tool = console.tools.find(item => item.id === "memory.recall");
  if (!tool) return null;
  const field = Object.keys(tool.parameters.properties ?? {})[0] ?? "query";
  return <Card title="Memories" description="What Biflok remembers about you and the household.">
    <form className="bee-search" role="search" onSubmit={async event => {
      event.preventDefault();
      if (!q.trim()) return;
      setBusy(true);
      try {
        const decision = await callBeeTool(request, bee.id, "memory.recall", { [field]: q.trim() });
        setProblem(decisionProblem(decision));
        setData(decision.data ?? null);
      } catch (error) {
        setProblem((error as Error).message);
      } finally {
        setBusy(false);
      }
    }}>
      <input type="search" aria-label="Search memories" placeholder="Birthdays, allergies, the car…" value={q} onChange={event => setQ(event.target.value)} />
      <Button variant="primary" type="submit" busy={busy} disabled={!q.trim()}>Search</Button>
    </form>
    {problem && <StatusMessage tone="warn">{problem}</StatusMessage>}
    {data && <ResultView data={data} empty="Nothing remembered about that." />}
  </Card>;
}

const BY_ID: Record<string, (props: PanelProps) => ReactNode> = {
  ...DESKS,
  "home-assistant": HomeAssistantDashboard,
  home: HomeDashboard,
  kitchen: KitchenDashboard,
  health: HealthDashboard,
  scout: ResearchDashboard,
  coordinator: CoordinatorDashboard,
  desktop: DesktopDashboard,
};

const BY_PACK: Record<string, (props: PanelProps) => ReactNode> = {
  home_read: HomeDashboard,
  kitchen: KitchenDashboard,
  health: HealthDashboard,
  research: ResearchDashboard,
  orchestrator: CoordinatorDashboard,
  desktop: DesktopDashboard,
  homelab: DESKS.homelab,
};

/** The suggestions a bee's chat opens with. */
export function chatAsks(bee: Bee): string[] {
  if (bee.id === "health" || bee.tool_pack === "health") return healthAsks().slice(0, 4);
  const fixed: Record<string, readonly string[]> = {
    "home-assistant": [...HOUSE_ASKS.slice(0, 2), CONTROL_ASKS[0]],
    home: HOUSE_ASKS.slice(0, 3),
    media: ["What's new in the library?", "Request Dune: Part Two", "What's playing?"],
    kitchen: ["What's for dinner?", "What expires soon?", "Add milk to the shopping list"],
    scout: ["Look something up for me", "Summarise today's tech news"],
    coordinator: ["What did the bees do today?", "Make a new automation"],
  };
  const list = fixed[bee.id] ?? ASKS[bee.id] ?? ASKS[bee.tool_pack ?? ""] ?? [];
  return [...list].slice(0, 4);
}

export function BeeDashboard(props: PanelProps) {
  const Panels = BY_ID[props.bee.id] ?? BY_PACK[props.bee.tool_pack ?? ""] ?? GenericDashboard;
  return <div className="bee-panels"><Panels {...props} /></div>;
}
