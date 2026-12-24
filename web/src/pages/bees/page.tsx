// One bee's own page under Bees. Most open on Home, their panels beside a chat; Media and the news bees
// bring their own tabs and keep the chat on Talk. Every bee has Tools (one form each) and Setup.
import { useCallback, useEffect, useState } from "react";
import type { ReactNode } from "react";

import { Chat } from "../../chat";
import { APIError, type PageProps, type Request } from "../../lib/api";
import { conflictOf, listAutomations, problemOf, statusBadge, triggerWords, type ListedAutomation } from "../../lib/automations";
import { getBeeConsole, type BeeConsole } from "../../lib/bee-console";
import { updateBee, type Bee } from "../../lib/bees";
import { useHiveLive } from "../../lib/hive";
import { jobIcon } from "../../lib/hive-stage";
import { roleName } from "../../lib/hive-view";
import { NEWS_BEES } from "../../lib/news-desk";
import { Link, navigate, pathFor } from "../../lib/router";
import { Badge, Button, Card, JobIcon, Mascot, moodFor, Page, StatusMessage, Tabs } from "../../ui";
import { useBee } from "../hive/bees/shared";
import { BeeNow } from "../hive/stage";
import { BeeDashboard, chatAsks } from "./dashboards";
import { MediaDiscover, MediaLibrary, MediaRequests } from "./media";
import { NewsFront, NewsSources } from "./news";
import { ToolsTab } from "./tool-runner";

type TabItem = { id: string; label: string };
const SHARED: TabItem[] = [{ id: "tools", label: "Tools" }, { id: "setup", label: "Setup" }];

/** A bee's tabs; the first is the page's own address. */
export function beeTabs(bee: Pick<Bee, "id" | "tool_pack">): TabItem[] {
  if (bee.id === "media") return [{ id: "home", label: "Discover" }, { id: "library", label: "Library" },
    { id: "requests", label: "Requests" }, { id: "talk", label: "Talk" }, ...SHARED];
  if (NEWS_BEES.has(bee.id)) return [{ id: "home", label: "News" }, { id: "sources", label: "Sources" }, { id: "talk", label: "Talk" }, ...SHARED];
  return [{ id: "home", label: "Home" }, ...SHARED];
}

const tabPath = (id: string, tab: string) => `/bees/${encodeURIComponent(id)}${tab === "home" ? "" : `/${tab}`}`;

function useConsole(request: Request, id: string) {
  const [console, setConsole] = useState<BeeConsole | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const reload = useCallback(() => {
    getBeeConsole(request, id).then(value => { setConsole(value); setProblem(null); }).catch(error => {
      setProblem(error instanceof APIError && error.status === 404 && !String(error.message).includes("Bee")
        ? "This Biflok server doesn't offer bee pages yet. Update it to talk to bees here."
        : (error as Error).message);
    });
  }, [request, id]);
  useEffect(reload, [reload]);
  return { console, problem, reload };
}

export function BeePage({ request, errors, id, tab: rawTab }: PageProps & { id: string; tab?: string }) {
  const { bee, missing, reload } = useBee(request, errors, id);
  const { console, problem, reload: reloadConsole } = useConsole(request, id);
  const { data: live } = useHiveLive(request);
  const [outgoing, setOutgoing] = useState<{ text: string; nonce: number } | null>(null);
  const ask = useCallback((text: string) => setOutgoing(current => ({ text, nonce: (current?.nonce ?? 0) + 1 })), []);
  const pet = bee?.kind === "pet";
  useEffect(() => { if (pet) navigate(pathFor("hive.pet", { id }), { replace: true }); }, [pet, id]);

  if (missing) {
    return <Page title="Bee not found">
      <StatusMessage tone="warn">It may have been removed. <Link to="/hive/bees">All bees</Link></StatusMessage>
    </Page>;
  }
  if (!bee || pet) return <Page title="Loading…"><p className="quiet" role="status">Loading…</p></Page>;

  const tabs = beeTabs(bee);
  const tab = tabs.find(item => item.id === rawTab)?.id ?? "home";
  const talk = tabs.some(item => item.id === "talk");
  // A question asked from a full-width desk is answered on Talk.
  const askOnTalk = (text: string) => { ask(text); navigate(tabPath(id, "talk")); };
  const media = { request, bee: id, console, ask: askOnTalk };
  const now = Date.now();
  const state = live?.bees.find(item => item.id === id);
  const mood = state ? moodFor(state.state, state.updated_at, now) : "happy";
  return <Page className={`bee-home-page bee-accent-${bee.accent}`}
    title={<span className="bee-title"><Mascot role={bee.mascot} accent={bee.accent} mood={mood} size={72} bee={bee} />
      {bee.name}{!bee.enabled && <Badge>Off</Badge>}</span>}
    blurb={<span className="bee-subtitle"><JobIcon name={jobIcon(bee)} size={18} />{bee.tagline || bee.description}</span>}>
    {bee.enabled && state && <BeeNow bee={state} now={now} />}
    <Tabs label={`${bee.name} bee`} active={tab} tabs={tabs.map(item => ({ id: item.id, label: item.label, to: tabPath(id, item.id) }))} />
    {problem && <StatusMessage tone="warn">{problem}</StatusMessage>}
    {tab === "home" && (id === "media" ? <MediaDiscover {...media} />
      : NEWS_BEES.has(id) ? <NewsFront request={request} bee={bee} ask={askOnTalk} />
        : <BeeHome request={request} bee={bee} console={console} ask={ask} outgoing={outgoing} reloadConsole={reloadConsole} />)}
    {id === "media" && tab === "library" && <MediaLibrary {...media} />}
    {id === "media" && tab === "requests" && <MediaRequests {...media} />}
    {NEWS_BEES.has(id) && tab === "sources" && <NewsSources request={request} bee={bee} />}
    {/* Kept mounted, so a question asked on another tab is sent and the conversation survives a look elsewhere. */}
    {talk && <div className="bee-talk" hidden={tab !== "talk"}><BeeChat bee={bee} console={console} ask={ask} outgoing={outgoing} /></div>}
    {tab === "tools" && (console ? <ToolsTab request={request} bee={id} console={console} />
      : !problem && <p className="quiet" role="status">Loading…</p>)}
    {tab === "setup" && <BeeSetup request={request} errors={errors} bee={bee} console={console} reload={reload} />}
  </Page>;
}

type Outgoing = { text: string; nonce: number } | null;

function BeeChat({ bee, console, ask, outgoing }: {
  bee: Bee; console: BeeConsole | null; ask: (text: string) => void; outgoing: Outgoing;
}) {
  const homeAssistant = bee.id === "home-assistant";
  const endpoint = console?.chat ?? (homeAssistant ? "/me/chat" : null);
  return <section className="bee-home-chat" aria-label={`Talk to ${bee.name}`}>
    <Card as="div" className="chat">
      <header className="chat-head bee-chat-head">
        <Mascot role={bee.mascot} accent={bee.accent} size={26} bee={bee} />
        <strong>Talk to {bee.name}</strong>
        {!homeAssistant && <span className="quiet fine">Uses {bee.name}'s tools with your permissions</span>}
      </header>
      {!bee.enabled && !homeAssistant
        ? <div className="chat-log"><p className="quiet">{bee.name} is switched off. Switch it on under Setup to talk to it.</p></div>
        : endpoint
          ? <Chat key={endpoint} endpoint={endpoint} historyEndpoint={homeAssistant ? "/me/chat/history" : undefined} placeholder={`Message ${bee.name}…`} suggestions={chatAsks(bee)}
            outgoing={outgoing} allowPictures={homeAssistant} promptId={`bee-${bee.id}-prompt`}
            silentText={`${bee.name} had nothing to say.`}
            empty={<div className="chat-empty"><p>{homeAssistant
              ? "Talk to it the way you would to a speaker in the room."
              : `Ask ${bee.name} anything it can help with.`}</p>
              <div className="chat-suggestions">{chatAsks(bee).map(text =>
                <button type="button" key={text} onClick={() => ask(text)}>{text}</button>)}</div></div>} />
          : <div className="chat-log"><p className="quiet" role="status">Loading…</p></div>}
    </Card>
  </section>;
}

function BeeHome({ request, bee, console, ask, outgoing, reloadConsole }: {
  request: Request; bee: Bee; console: BeeConsole | null; ask: (text: string) => void;
  outgoing: Outgoing; reloadConsole: () => void;
}) {
  return <div className="bee-home">
    <BeeChat bee={bee} console={console} ask={ask} outgoing={outgoing} />
    <div className="bee-home-panels">
      {console ? <BeeDashboard request={request} bee={bee} console={console} ask={ask} reloadConsole={reloadConsole} />
        : <p className="quiet" role="status">Loading…</p>}
    </div>
  </div>;
}

/** Where a built-in bee's services are connected and tuned. */
const CONNECTIONS: Record<string, Array<[string, string, string]>> = {
  "home-assistant": [
    ["/settings/home-assistant", "Home Assistant", "The connection and the integration download."],
    ["/settings/device-control", "Device control", "Which entities may receive commands."],
    ["/settings/voice", "Voice & noise", "The noise gate, media rooms and quiet hours."],
    ["/settings/speech", "Speech", "What Chat listens and answers with."],
    ["/me/assistant", "My assistant", "Which persona answers you."],
  ],
  home: [["/settings/home-assistant", "Home Assistant", "The connection it reads the house through."]],
  media: [
    ["/me/accounts", "Connected accounts", "Jellyfin and Jellyseerr sign-ins."],
    ["/settings/music", "Music", "Music Assistant rooms, players and favourites."],
  ],
  kitchen: [["/me/accounts", "Connected accounts", "The PantryNanny account it reads the pantry from."]],
  health: [
    ["/me/accounts", "HealthHub", "Your HealthHub agent account, where Hale reads and logs."],
    ["/me/accounts", "Life Hub", "Your Life Hub read-only MCP account."],
    ["/health", "Health page", "Your health overview, routines and chat with Hale."],
  ],
  homelab: [["/me/accounts", "Connected accounts", "The Syndex account it reads the lab from."]],
  sentinel: [
    ["/me/accounts", "Connected accounts", "Mail and Syndex sign-ins."],
    ["/planner/watches", "Watches", "Repeating checks that report what changed."],
  ],
  planner: [
    ["/me/accounts", "Connected accounts", "Your calendars."],
    ["/planner/reminders", "Reminders", "What Biflok will tell you, and when."],
  ],
  archivist: [
    ["/memory", "Memory review", "Suggestions waiting for approval."],
    ["/me/knowledge", "What it knows", "Your memories and instructions."],
  ],
  scout: [["/hive/research", "Research", "Reports and the search engines it uses."]],
  desktop: [["/settings/desktop", "Desktop Bee", "What it may do on your computer."]],
  coordinator: [["/hive", "Hive", "Every bee and automation."]],
};

function BeeSetup({ request, errors, bee, console, reload }: {
  request: Request; errors: (error: unknown) => void; bee: Bee; console: BeeConsole | null; reload: () => Promise<Bee | null>;
}) {
  const [automations, setAutomations] = useState<ListedAutomation[] | null>(null);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<{ tone: "ok" | "error" | "warn"; text: string } | null>(null);
  useEffect(() => {
    void listAutomations(request, { bee: bee.id }).then(result => setAutomations(result.automations ?? [])).catch(errors);
  }, [request, bee.id]);

  async function toggle() {
    setBusy(true);
    setNotice(null);
    try {
      await updateBee(request, bee.id, bee.rev, { enabled: !bee.enabled });
      setNotice({ tone: "ok", text: bee.enabled ? `${bee.name} is off. Its automations won't run.` : `${bee.name} is back on.` });
    } catch (error) {
      setNotice(conflictOf(error) ? { tone: "warn", text: "Someone changed this bee just now. Reloaded; try again." }
        : { tone: "error", text: problemOf(error) });
    } finally {
      setBusy(false);
      await reload();
    }
  }

  const links = CONNECTIONS[bee.id] ?? CONNECTIONS[bee.tool_pack ?? ""] ?? [];
  const budget = bee.budget ?? {};
  const facts: Array<[string, ReactNode]> = [
    ["Role", `${roleName(bee.role)}${bee.seeded_from ? " · built in" : ""}`],
    ["Model", bee.model_role],
    ["Tool pack", bee.tool_pack || "None"],
    ["Grants", console?.grants.length ? console.grants.join(", ") : bee.tool_grants.join(", ") || "None"],
    ["Tools for you", console ? `${console.tools.length} available` : "…"],
    ["Budget", [budget.max_tool_calls != null && `${budget.max_tool_calls} tool calls`,
      budget.max_seconds != null && `${budget.max_seconds} s`].filter(Boolean).join(" · ") || "Household default"],
    ["Revision", bee.rev],
  ];
  return <div className="bee-setup">
    <div aria-live="polite">{notice && <StatusMessage tone={notice.tone}>{notice.text}</StatusMessage>}</div>
    <Card title="Definition" description={bee.description} actions={<>
      <Link className="secondary" to={pathFor("hive.bee.edit", { id: bee.id })}>Edit</Link>
      <Button busy={busy} onClick={() => void toggle()}>{bee.enabled ? "Switch off" : "Switch on"}</Button>
    </>}>
      {bee.skills.length > 0 && <ul className="bee-skills" aria-label="Skills">{bee.skills.map(skill => <li key={skill}>{skill}</li>)}</ul>}
      <dl className="facts">{facts.map(([name, value]) => <div key={name}><dt>{name}</dt><dd>{value}</dd></div>)}</dl>
      <div className="button-line">
        <Link to={pathFor("hive.bee", { id: bee.id })}>Life & journal</Link>
        <Link to={pathFor("hive.bee.runs", { id: bee.id })}>Runs</Link>
        <Link to={pathFor("hive.bee.history", { id: bee.id })}>Revision history</Link>
      </div>
    </Card>
    {links.length > 0 && <Card title="Connections & settings" description="Where the services this bee uses are set up.">
      <ul className="bee-links" role="list">{links.map(([to, label, hint]) =>
        <li key={`${to}-${label}`}><Link to={to}>{label}</Link><span className="quiet">{hint}</span></li>)}</ul>
    </Card>}
    {bee.id === "home-assistant" && <Card title="Personas, instructions and routing">
      <ul className="bee-links" role="list">
        <li><Link to="/hive/bees/home-assistant">Personas</Link><span className="quiet">Who answers, and how.</span></li>
        <li><Link to="/hive/bees/home-assistant/instructions">Shared instructions</Link><span className="quiet">The household system prompt.</span></li>
        <li><Link to="/hive/bees/home-assistant/routing">Routing</Link><span className="quiet">Experts and capability keywords.</span></li>
      </ul>
    </Card>}
    <Card title="Automations it runs" actions={<Link to="/hive/automations/new">New automation</Link>}>
      {automations === null ? <p className="quiet" role="status">Loading…</p>
        : automations.length === 0 ? <p className="quiet">None yet.</p>
          : <ul className="run-list" role="list">{automations.map(item => {
            const badge = statusBadge(item.status);
            return <li key={item.id}>
              <Link to={pathFor("hive.automation", { id: String(item.id) })} className="run-row">
                <Badge tone={badge.tone}>{badge.label}</Badge>
                <span className="run-summary">{item.title}</span>
                <span className="quiet run-meta">{triggerWords(item.trigger)}</span>
              </Link>
            </li>;
          })}</ul>}
    </Card>
  </div>;
}
