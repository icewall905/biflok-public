import { useCallback, useEffect, useMemo, useState } from "react";
import { createRoot } from "react-dom/client";
import "@fontsource-variable/rethink-sans";
import "./style.css";
import { AssistantsPage } from "./assistants/index";
import { SharedInstructionsPage } from "./assistants/shared-instructions";
import { RoutingPage } from "./assistants/routing-preview";
import { InviteSignUp } from "./auth/invite-sign-up";
import { SignIn } from "./auth/sign-in";
import { Workspace } from "./lab/workspace";
import { APIError, api } from "./lib/api";
import { setLocale, type Locale } from "./lib/locale";
import { basicDefaultPath, defaultPath, hashParam, navigate, useRoute, type RouteState } from "./lib/router";
import { consoleUrl, isMailRoute, isMailWindow, watchInstallPrompt } from "./lib/mail-window";
import type { User } from "./lib/types";
import { BridgesPage } from "./monitor/bridges";
import { EvaluationPage } from "./monitor/evaluation";
import { PerformancePage } from "./monitor/performance";
import { QueuePage } from "./monitor/queue";
import { StatusPage } from "./monitor/status";
import { TurnDetail } from "./monitor/turn-detail";
import { TurnsPage } from "./monitor/turns";
import { AnimalSoundsPage } from "./pages/animal-sounds";
import { ChatPage } from "./pages/chat";
import { ColonyRoute } from "./pages/colony/route";
import { HivePage } from "./pages/hive";
import { HomePage } from "./pages/home";
import { MissionsPage } from "./pages/missions/index";
import { MailTriageActivityPage } from "./pages/mail-triage/activity";
import { MailTriageItemPage } from "./pages/mail-triage/item";
import { MailboxPage } from "./pages/mail-triage/mailbox";
import { CalendarPage } from "./pages/calendar/index";
import { CalendarSettingsPage } from "./pages/calendar/settings";
import { SentPage } from "./pages/mail-triage/sent";
import { MailTriageOverviewPage } from "./pages/mail-triage/overview";
import { MailTriageSettingsIndexPage, MailTriageSettingsPage } from "./pages/mail-triage/settings";
import { ChangesPage } from "./pages/hive/changes";
import { BoardForumPage, BoardPage, BoardThreadPage } from "./pages/hive/board";
import { BoardSearchPage, ConversationPage, MembersPage, MessagesPage } from "./pages/hive/board-messages";
import { ResearchPage, ResearchReportPage } from "./pages/hive/research";
import { TeamEditPage, TeamPage, TeamRunPage, TeamsPage } from "./pages/hive/teams";
import { NewPetPage, PetPage, PetsPage } from "./pages/hive/pets";
import { BeeOverviewPage } from "./pages/hive/bees/detail";
import { BeeEditPage } from "./pages/hive/bees/edit";
import { BeeHistoryPage } from "./pages/hive/bees/history";
import { BeesPage } from "./pages/hive/bees/list";
import { NewBeePage } from "./pages/hive/bees/new";
import { BeeRunsPage } from "./pages/hive/bees/runs";
import { BeePage } from "./pages/bees/page";
import { AutomationOverviewPage } from "./pages/hive/automations/detail";
import { AutomationEditPage } from "./pages/hive/automations/edit";
import { AutomationHistoryPage } from "./pages/hive/automations/history";
import { AutomationsPage } from "./pages/hive/automations/list";
import { NewAutomationPage } from "./pages/hive/automations/new";
import { AutomationRunsPage } from "./pages/hive/automations/runs";
import { MissionDetailPage } from "./pages/missions/detail";
import { MissionControls } from "./pages/missions/controls";
import { ConnectionsPage } from "./pages/connections";
import { MyAssistantPage } from "./pages/my-assistant";
import { HousePage } from "./pages/house";
import { FindMyPage } from "./pages/find-my";
import { PeoplePage } from "./pages/people/index";
import { PeopleVoicesPage } from "./pages/people/voices";
import { PeopleVoiceIdPage } from "./pages/people/voice-id";
import { PersonPage } from "./pages/people/person";
import { MemoryReviewPage } from "./pages/memory/index";
import { HouseholdMemoriesPage } from "./pages/memory/household";
import { MemoryAuditPage } from "./pages/memory/audit";
import { PlannerPage } from "./pages/planner";
import { TodayPage } from "./pages/today";
import { HealthPage } from "./pages/health/tabs";
import { Settings } from "./settings";
import { Mark } from "./shell/brand";
import { Breadcrumb } from "./shell/breadcrumb";
import { CommandPalette } from "./shell/palette";
import { resetColonyAccess, useColonyAccess, type ColonyAccessState } from "./lib/use-colony-poll";
import { STORAGE_KEYS, writeStorageValue } from "./lib/storage";
import { activeLeafId, buildNav, navBranchFor, paletteEntries, type NavBee } from "./shell/pages";
import { Sidebar } from "./shell/sidebar";
import { EmptyState, Page, setErrorHandler } from "./ui";
import { onThemeChange, storedTheme, type ThemeId } from "./lib/themes";

const accessResolved = (state: ColonyAccessState): boolean =>
  state.status === "ready" || state.status === "unauthorized";

/** A capability route while `/access` is unresolved: neutral, no protected page or fetch. */
function CheckingAccess({ current }: { current: RouteState }) {
  return <Page title={current.route?.title ?? "Checking access"}>
    <EmptyState title="Checking colony access">
      Checking whether this session can read this page.
    </EmptyState>
  </Page>;
}

/** A capability route the shell should not render; the router redirects denied sessions to Today. */
function AccessUnavailable({ current }: { current: RouteState }) {
  return <Page title={current.route?.title ?? "Unavailable"}>
    <EmptyState title="Not available">
      This account does not have access to this page.
    </EmptyState>
  </Page>;
}

/** Routes whose page still lives on the console it came from. */
function RoutedPage({ current, user, errors, access, theme, onTheme }: {
  current: RouteState; user: User; errors: (error: unknown) => void; access: ColonyAccessState;
  theme: ThemeId; onTheme: (id: ThemeId) => void;
}) {
  const capability = current.route?.capability;
  if (capability) {
    if (!accessResolved(access)) return <CheckingAccess current={current} />;
    if (access.access?.[capability] !== true) return <AccessUnavailable current={current} />;
  }
  switch (current.route?.id) {
    case "hive": return <HivePage request={api} errors={errors} />;
    case "hive.changes": return <ChangesPage request={api} errors={errors} />;
    case "mailtriage.mailbox": return <MailboxPage request={api} errors={errors} />;
    case "calendar": return <CalendarPage request={api} errors={errors} />;
    case "calendar.settings": return <CalendarSettingsPage request={api} errors={errors} />;
    case "mailtriage.overview": return <MailTriageOverviewPage request={api} errors={errors}
      range={hashParam("range") ?? undefined} query={mailTriageQuery()} />;
    case "mailtriage.activity": return <MailTriageActivityPage key={`activity:${mailTriageQuery()}`}
      request={api} errors={errors} query={mailTriageQuery()} />;
    case "mailtriage.sent": return <SentPage request={api} errors={errors} />;
    case "mailtriage.item": return <MailTriageItemPage key={current.params.id} request={api} errors={errors}
      id={current.params.id ?? ""} />;
    case "mailtriage.settings.index": return <MailTriageSettingsIndexPage request={api} errors={errors} />;
    case "mailtriage.settings": return <MailTriageSettingsPage key={current.params.profileId}
      request={api} errors={errors} profileId={current.params.profileId ?? ""} />;
    case "hive.pets": return <PetsPage request={api} errors={errors} />;
    case "hive.pets.new": return <NewPetPage request={api} errors={errors} />;
    case "hive.pet": return <PetPage key={current.params.id} request={api} errors={errors} id={current.params.id} />;
    case "hive.teams": return <TeamsPage request={api} errors={errors} />;
    case "hive.teams.new": return <TeamEditPage request={api} errors={errors} />;
    case "hive.team": return <TeamPage key={current.params.id} request={api} errors={errors} id={current.params.id} />;
    case "hive.team.edit": return <TeamEditPage key={current.params.id} request={api} errors={errors} id={current.params.id} />;
    case "hive.team.run": return <TeamRunPage key={current.params.id} request={api} errors={errors} id={current.params.id} />;
    case "hive.research": return <ResearchPage request={api} errors={errors} />;
    case "hive.research.report": return <ResearchReportPage key={current.params.id} request={api} errors={errors} id={current.params.id} />;
    case "hive.board": return <BoardPage request={api} errors={errors} admin={user.role === "admin"} />;
    case "hive.board.forum": return <BoardForumPage key={current.params.slug} request={api} errors={errors} slug={current.params.slug} />;
    case "hive.board.messages": return <MessagesPage request={api} errors={errors} admin={user.role === "admin"} />;
    case "hive.board.conversation": return <ConversationPage key={current.params.id} request={api} errors={errors} id={current.params.id} />;
    case "hive.board.search": return <BoardSearchPage request={api} errors={errors} />;
    case "hive.board.members": return <MembersPage request={api} errors={errors} />;
    case "hive.board.thread": return <BoardThreadPage key={current.params.id} request={api} errors={errors} id={current.params.id} admin={user.role === "admin"} />;
    case "bees.bee":
    case "bees.bee.tab": return <BeePage key={current.params.id} request={api} errors={errors} id={current.params.id}
      tab={current.params.tab} />;
    case "hive.bees": return <BeesPage request={api} errors={errors} />;
    case "hive.bees.new": return <NewBeePage request={api} errors={errors} />;
    case "hive.bee": return <BeeOverviewPage key={current.params.id} request={api} errors={errors} id={current.params.id} />;
    case "hive.bee.edit": return <BeeEditPage key={current.params.id} request={api} errors={errors} id={current.params.id} />;
    case "hive.bee.runs": return <BeeRunsPage key={current.params.id} request={api} errors={errors} id={current.params.id} />;
    case "hive.bee.history": return <BeeHistoryPage key={current.params.id} request={api} errors={errors} id={current.params.id} />;
    case "hive.automations": return <AutomationsPage request={api} errors={errors} />;
    case "hive.automations.new": return <NewAutomationPage request={api} errors={errors} />;
    case "hive.automation": return <AutomationOverviewPage key={current.params.id} request={api} errors={errors} id={current.params.id} />;
    case "hive.automation.edit": return <AutomationEditPage key={current.params.id} request={api} errors={errors} id={current.params.id} />;
    case "hive.automation.runs":
    case "hive.automation.run": return <AutomationRunsPage key={current.params.id} request={api} errors={errors}
      id={current.params.id} run={current.params.run} />;
    case "hive.automation.history": return <AutomationHistoryPage key={current.params.id} request={api} errors={errors} id={current.params.id} />;
    case "colony": return <ColonyRoute request={api} errors={errors} />;
    case "missions": return <MissionsPage request={api} errors={errors} />;
    case "missions.detail": return <MissionDetailPage request={api} errors={errors} id={current.params.id}
      renderControls={(detail, refresh) => <MissionControls request={api} errors={errors} detail={detail}
        onRefresh={refresh} />} />;
    case "home": return <HomePage request={api} errors={errors} admin={user.role === "admin"} />;
    case "media.animal-sounds": return <AnimalSoundsPage admin={user.role === "admin"} />;
    case "chat": return <ChatPage request={api} errors={errors} />;
    case "today": return <TodayPage request={api} errors={errors} />;
    case "health.overview":
    case "health.tab": return <HealthPage request={api} errors={errors} admin={user.role === "admin"} />;
    case "planner.week":
    case "planner.reminders":
    case "planner.watches":
    case "planner.packages":
    case "planner.research":
    case "planner.research-result": return <PlannerPage request={api} errors={errors} admin={user.role === "admin"} />;
    case "me.assistant":
    case "me.knowledge":
    case "me.activity":
      return <MyAssistantPage request={api} errors={errors} admin={user.role === "admin"} />;
    case "me.notifications":
    case "me.accounts":
      return <ConnectionsPage request={api} errors={errors} admin={user.role === "admin"} />;
    case "house": return <HousePage request={api} errors={errors} />;
    case "me.find": return <FindMyPage request={api} errors={errors} />;
    case "people": return <PeoplePage request={api} errors={errors} />;
    case "people.voices": return <PeopleVoicesPage request={api} errors={errors} />;
    case "people.voiceid": return <PeopleVoiceIdPage request={api} errors={errors} />;
    case "people.person": return <PersonPage request={api} errors={errors} />;
    case "assistants": return <AssistantsPage request={api} errors={errors} />;
    case "assistants.shared": return <SharedInstructionsPage user={user} errors={errors} />;
    case "assistants.routing": return <RoutingPage errors={errors} />;
    case "memory": return <MemoryReviewPage request={api} errors={errors} />;
    case "memory.household": return <HouseholdMemoriesPage request={api} errors={errors} />;
    case "memory.audit": return <MemoryAuditPage request={api} errors={errors} />;
    case "lab": return <Workspace user={user} errors={errors} />;
    case "monitor.queue": return <QueuePage username={user.username} errors={errors} />;
    case "monitor.performance": return <PerformancePage errors={errors} />;
    case "monitor.turn": return <TurnDetail id={current.params.turn} errors={errors} />;
    case "monitor.turns": return <TurnsPage errors={errors} />;
    case "monitor.bridges": return <BridgesPage errors={errors} />;
    case "monitor.evaluation": return <EvaluationPage errors={errors} />;
    case "monitor.status": return <StatusPage errors={errors} />;
    case undefined: return null;
    default:
      if (current.route?.id === "settings" || current.route?.id.startsWith("settings.")) {
        return <Settings errors={errors} user={user} theme={theme} onTheme={onTheme} />;
      }
      return pending(current);
  }
}

function pending(current: RouteState) {
  return <Page title={current.route?.title ?? "Not built yet"}>
    <EmptyState title="Not built yet">
      This page arrives with the next console wave. Until then it stays out of the sidebar.
    </EmptyState>
  </Page>;
}

/** The Mail triage hash query, "?" included, so Activity filters survive a tab round-trip. */
function mailTriageQuery(): string {
  const hash = location.hash;
  const at = hash.indexOf("?");
  return at === -1 ? "" : hash.slice(at);
}

/** The household's bees for the sidebar's Bees menu; read again when a bee page is left, so a new or renamed bee shows. */
function useSidebarBees(enabled: boolean, path: string): NavBee[] | null {
  const [bees, setBees] = useState<NavBee[] | null>(null);
  const inBees = path.startsWith("/bees") || path.startsWith("/hive/bees");
  useEffect(() => {
    if (!enabled) { setBees(null); return; }
    void api<{ bees: NavBee[] }>("/hive/bees?include_disabled=true").then(value => setBees(value.bees ?? [])).catch(() => undefined);
  }, [enabled, inBees]);
  return bees;
}

function App() {
  const [activated, setActivated] = useState<string>();
  const [user, setUser] = useState<User>();
  const [loading, setLoading] = useState(true);
  const [problem, setProblem] = useState("");
  const [theme, setTheme] = useState<ThemeId>(storedTheme);
  const [palette, setPalette] = useState(false);
  const [drawer, setDrawer] = useState(false);
  const errors = useCallback((error: unknown) => {
    if (error instanceof APIError && error.status === 401) setUser(undefined);
    // A request cancelled because its page went away is not a problem to show.
    else if ((error as Error)?.name === "AbortError") return;
    else setProblem((error as Error).message);
  }, []);
  const viewer = user?.role === "viewer";
  useEffect(() => {
    resetColonyAccess();
    return resetColonyAccess;
  }, [user]);
  const accessState = useColonyAccess(api, user !== undefined);
  const current = useRoute({
    admin: !viewer, access: accessState.access, accessReady: accessResolved(accessState),
  });
  const bees = useSidebarBees(user !== undefined && !viewer, current.path);
  const nav = useMemo(() => buildNav({ admin: !viewer, access: accessState.access, bees }),
    [viewer, accessState.access, bees]);
  const entries = useMemo(() => paletteEntries(current, { admin: !viewer, access: accessState.access, bees }),
    [current, viewer, accessState.access, bees]);
  const inviteToken = current.route?.id === "invite" ? current.params.token : undefined;
  useEffect(() => setErrorHandler(errors), [errors]);
  const [, setLocaleRead] = useState(0);
  useEffect(() => {
    if (!user) return;
    // The last-known locale formats the first paint; a changed one re-renders every page.
    void api<Locale>("/locale").then(value => { if (setLocale(value)) setLocaleRead(n => n + 1); }).catch(() => {});
  }, [user]);
  useEffect(() => {
    void api<User>("/session").then(setUser).catch(errors).finally(() => setLoading(false));
    const onKey = (event: KeyboardEvent) => {
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "k") { event.preventDefault(); setPalette(open => !open); }
      else if (event.key === "Escape") { setDrawer(false); setPalette(false); }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [errors]);
  useEffect(() => {
    const root = document.documentElement;
    root.dataset.theme = theme;
    writeStorageValue(localStorage, STORAGE_KEYS.theme, theme);
    const background = getComputedStyle(root).getPropertyValue("--bg").trim();
    if (background) document.querySelector('meta[name="theme-color"]')?.setAttribute("content", background);
  }, [theme]);
  useEffect(() => onThemeChange(setTheme), []);
  useEffect(() => {
    setDrawer(false);
    setPalette(false);
    setProblem("");
  }, [current.path]);
  // The Mail window (/mail-app/) shows only the Mail pages: any other route opens in the main
  // console and the window goes back to the Mailbox.
  const mailWindow = isMailWindow();
  useEffect(() => {
    if (!mailWindow) return;
    document.title = "Biflok Mail";
    if (!user || isMailRoute(current.path)) return;
    // Only a route someone asked for opens the console; a landing page (what an empty address
    // resolves to) just shows the Mailbox.
    const landing = [defaultPath, basicDefaultPath, "/today"].includes(current.path);
    if (current.route && !landing) window.open(consoleUrl(current.path), "_blank", "noopener");
    navigate("/mail", { replace: true });
  }, [mailWindow, user, current.path, current.route]);

  if (loading) return <p className="loading" role="status"><Mark />Connecting to Biflok…</p>;
  if (inviteToken) return <InviteSignUp key={inviteToken} token={inviteToken} onFinish={username => {
    navigate("/home", { replace: true });
    if (username) {
      setActivated(username);
      setUser(undefined);
    }
  }} />;
  if (!user) return <><SignIn activated={activated} onSignIn={next => {
    setActivated(undefined);
    setProblem("");
    setUser(next);
  }} />
    {problem && <p className="global-error error" role="alert">{problem}</p>}</>;
  if (mailWindow) return <MailWindow current={current} user={user} errors={errors} access={accessState}
    theme={theme} onTheme={setTheme} problem={problem} onDismiss={() => setProblem("")} />;
  return <div className={`shell ${drawer ? "drawer-open" : ""}`}>
    <Sidebar nav={nav} activeId={activeLeafId(current.route, current.params)} activeSection={navBranchFor(current.route)} user={user} theme={theme}
      onTheme={setTheme} onPalette={() => setPalette(true)}
      onNavigate={() => setDrawer(false)} onSignOut={() => void api("/logout", {}).then(() => setUser(undefined)).catch(errors)} />
    <div className="scrim" onClick={() => setDrawer(false)} aria-hidden="true" />
    <div className="main-column">
      <header className="topbar">
        <button className="icon-button menu-button" aria-label="Open navigation" aria-expanded={drawer}
          onClick={() => setDrawer(true)}>
          <svg viewBox="0 0 20 20" aria-hidden="true"><path d="M3 6h14M3 10h14M3 14h14" /></svg>
        </button>
        <div className="page-heading">
          <Breadcrumb current={current} />
          {current.route?.blurb && <p>{current.route.blurb}</p>}
        </div>
      </header>
      <main className="console">
        {problem && <div className="banner error" role="alert"><span>{problem}</span>
          <button className="icon-button" aria-label="Dismiss" onClick={() => setProblem("")}>×</button></div>}
        <RoutedPage current={current} user={user} errors={errors} access={accessState}
          theme={theme} onTheme={setTheme} />
      </main>
    </div>
    {palette && <CommandPalette entries={entries} onClose={() => setPalette(false)} />}
  </div>;
}

/** The Mail window (/mail-app/): the Mail pages alone, without the sidebar or the top bar. */
function MailWindow({ problem, onDismiss, current, ...page }: Parameters<typeof RoutedPage>[0]
  & { problem: string; onDismiss: () => void }) {
  return <div className="shell mail-window">
    <div className="main-column">
      <main className="console">
        {problem && <div className="banner error" role="alert"><span>{problem}</span>
          <button className="icon-button" aria-label="Dismiss" onClick={onDismiss}>×</button></div>}
        {isMailRoute(current.path) && <RoutedPage current={current} {...page} />}
      </main>
    </div>
  </div>;
}

watchInstallPrompt();
const root = document.getElementById("root");
if (root) createRoot(root).render(<App />);

if ("serviceWorker" in navigator && location.protocol === "https:") {
  window.addEventListener("load", () => { navigator.serviceWorker.register("/sw.js").catch(() => undefined); });
}
