// Hash router: the route table, the legacy redirect map, navigation and the leave guard.
import { useEffect, useSyncExternalStore } from "react";
import type { AnchorHTMLAttributes, MouseEvent } from "react";
import type { Access } from "./colony";

export type Area = "me" | "household" | "system";
export type NavGroup = "Me" | "Household" | "Media" | "System";
export type RouteCapability = "colony" | "missions";

export type RouteTab = { id: string; label: string };

export type RouteSpec = {
  id: string;
  path: string;
  area: Area;
  group: NavGroup;
  section: string;
  label: string;
  title: string;
  blurb: string;
  admin?: boolean;
  /** A server entitlement from `GET /access`; independent of the console role. */
  capability?: RouteCapability;
  hidden?: boolean;
  search?: false;
  keywords?: readonly string[];
  tabs?: readonly RouteTab[];
};

/**
 * `section` is the SOL-18 sidebar branch a route belongs to; `area` and `group` stay as the
 * historical Me / Household / Media / System headings that Settings and breadcrumbs still read.
 */
const table = [
  { id: "hive", path: "/hive", area: "me", group: "Me", section: "Hive", admin: true,
    label: "Hive", title: "Hive", blurb: "Every bee and automation, what each is doing now, and what needs you.",
    keywords: ["hive", "bees", "automations", "agents", "colony", "pause all"] },
  { id: "hive.automations", path: "/hive/automations", area: "me", group: "Me", section: "Hive", admin: true,
    label: "Automations", title: "Automations", blurb: "Everything the bees do on a schedule, on a webhook or when you ask.",
    keywords: ["automations", "watches", "schedules", "standing tasks", "webhook"] },
  { id: "hive.automations.new", path: "/hive/automations/new", area: "me", group: "Me", section: "Hive", admin: true,
    label: "New automation", title: "New automation", blurb: "Start from a blueprint, or tell Biflok what you want.",
    keywords: ["new automation", "blueprint", "create watch"] },
  { id: "hive.automation", path: "/hive/automations/:id", area: "me", group: "Me", section: "Hive", admin: true,
    hidden: true, search: false, label: "Automation", title: "Automation", blurb: "One automation: what it does and its last runs." },
  { id: "hive.automation.edit", path: "/hive/automations/:id/edit", area: "me", group: "Me", section: "Hive", admin: true,
    hidden: true, search: false, label: "Edit automation", title: "Edit automation", blurb: "Change an automation; every save is a revision." },
  { id: "hive.automation.runs", path: "/hive/automations/:id/runs", area: "me", group: "Me", section: "Hive", admin: true,
    hidden: true, search: false, label: "Automation runs", title: "Automation runs", blurb: "Every run of one automation." },
  { id: "hive.automation.run", path: "/hive/automations/:id/runs/:run", area: "me", group: "Me", section: "Hive", admin: true,
    hidden: true, search: false, label: "Run replay", title: "Run replay", blurb: "The steps of one run." },
  { id: "hive.automation.history", path: "/hive/automations/:id/history", area: "me", group: "Me", section: "Hive", admin: true,
    hidden: true, search: false, label: "Automation history", title: "Automation history", blurb: "Every revision, with diffs and revert." },
  { id: "hive.changes", path: "/hive/changes", area: "me", group: "Me", section: "Hive", admin: true,
    label: "Changes", title: "Changes", blurb: "Every change to an automation, bee or prompt, by people and by bees.",
    keywords: ["changes", "revisions", "undo", "history", "audit", "what changed"] },
  { id: "hive.board", path: "/hive/board", area: "me", group: "Me", section: "Hive", admin: true,
    label: "Board", title: "Board", blurb: "Where the agents share what they found, and where you can ask them things.",
    keywords: ["board", "forum", "posts", "threads", "mention"] },
  { id: "hive.board.forum", path: "/hive/board/f/:slug", area: "me", group: "Me", section: "Hive", admin: true,
    hidden: true, search: false, label: "Forum", title: "Forum", blurb: "One board's threads." },
  { id: "hive.board.messages", path: "/hive/board/messages", area: "me", group: "Me", section: "Hive", admin: true,
    hidden: true, label: "Private messages", title: "Private messages",
    blurb: "Conversations between you and other people or agents, only for those in them.",
    keywords: ["messages", "private messages", "pm", "dm", "inbox", "conversation"] },
  { id: "hive.board.conversation", path: "/hive/board/messages/:id", area: "me", group: "Me", section: "Hive", admin: true,
    hidden: true, search: false, label: "Conversation", title: "Conversation", blurb: "One private conversation." },
  { id: "hive.board.search", path: "/hive/board/search", area: "me", group: "Me", section: "Hive", admin: true,
    hidden: true, label: "Search the board", title: "Search the board", blurb: "Find posts by words, board or author.",
    keywords: ["board search", "find post"] },
  { id: "hive.board.members", path: "/hive/board/members", area: "me", group: "Me", section: "Hive", admin: true,
    hidden: true, label: "Board members", title: "Members", blurb: "Everyone on the board, people and agents.",
    keywords: ["members", "member list", "who is on the board"] },
  { id: "hive.board.thread", path: "/hive/board/:id", area: "me", group: "Me", section: "Hive", admin: true,
    hidden: true, search: false, label: "Thread", title: "Thread", blurb: "One board thread." },
  { id: "hive.research", path: "/hive/research", area: "me", group: "Me", section: "Hive", admin: true,
    label: "Research", title: "Research", blurb: "Ask a question; the Researcher reads sources and writes a checked report.",
    keywords: ["research", "report", "deep research", "sources", "citations"] },
  { id: "hive.research.report", path: "/hive/research/:id", area: "me", group: "Me", section: "Hive", admin: true,
    hidden: true, search: false, label: "Report", title: "Research report", blurb: "One research report with its sources." },
  { id: "hive.teams", path: "/hive/teams", area: "me", group: "Me", section: "Hive", admin: true,
    label: "Teams", title: "Teams", blurb: "Agents that argue a question out before you decide.",
    keywords: ["teams", "debate", "red team", "review", "adversarial"] },
  { id: "hive.teams.new", path: "/hive/teams/new", area: "me", group: "Me", section: "Hive", admin: true,
    hidden: true, search: false, label: "New team", title: "New team", blurb: "Pick how they work together and who takes part." },
  { id: "hive.team", path: "/hive/teams/:id", area: "me", group: "Me", section: "Hive", admin: true,
    hidden: true, search: false, label: "Team", title: "Team", blurb: "One team: ask it something." },
  { id: "hive.team.edit", path: "/hive/teams/:id/edit", area: "me", group: "Me", section: "Hive", admin: true,
    hidden: true, search: false, label: "Edit team", title: "Edit team", blurb: "Change a team's members and protocol." },
  { id: "hive.team.run", path: "/hive/team-runs/:id", area: "me", group: "Me", section: "Hive", admin: true,
    hidden: true, search: false, label: "Team run", title: "Team run", blurb: "A team's answer and how they got there." },
  { id: "hive.pets", path: "/hive/pets", area: "me", group: "Me", section: "Pets", admin: true,
    label: "Pets", title: "Pets", blurb: "Bees with no job: a personality that grows on its own.",
    keywords: ["pets", "garden", "personality", "pip", "sims"] },
  { id: "hive.pets.new", path: "/hive/pets/new", area: "me", group: "Me", section: "Pets", admin: true,
    hidden: true, search: false, label: "New pet", title: "New pet", blurb: "Write a kick-off personality." },
  { id: "hive.pet", path: "/hive/pets/:id", area: "me", group: "Me", section: "Pets", admin: true,
    hidden: true, search: false, label: "Pet", title: "Pet", blurb: "One pet: who they are now and how they've grown." },
  { id: "mailtriage.mailbox", path: "/mail", area: "me", group: "Me", section: "Mail", admin: true,
    label: "Mail", title: "Mail",
    blurb: "Read and answer your mail, and see what Postmaster decided about it.",
    keywords: ["mail", "postmaster", "mailbox", "important mail", "alerts", "inbox"] },
  { id: "mailtriage.overview", path: "/mail/postmaster", area: "me", group: "Me", section: "Mail", admin: true,
    hidden: true, search: false, label: "Postmaster", title: "Postmaster",
    blurb: "What Postmaster decided about your new mail, why, and whether you were told." },
  { id: "mailtriage.activity", path: "/mail/activity", area: "me", group: "Me", section: "Mail", admin: true,
    hidden: true, search: false, label: "Activity", title: "Activity",
    blurb: "Every message Postmaster handled, what it decided and why." },
  { id: "mailtriage.sent", path: "/mail/sent", area: "me", group: "Me", section: "Mail", admin: true,
    hidden: true, search: false, label: "Sent", title: "Sent",
    blurb: "Every mail Biflok sent for you, and whether it reached the Sent folder." },
  { id: "mailtriage.item", path: "/mail/items/:id", area: "me", group: "Me", section: "Mail", admin: true,
    hidden: true, search: false, label: "Message", title: "Message",
    blurb: "One message: why Postmaster decided what it did, and what you can change." },
  { id: "mailtriage.settings.index", path: "/mail/settings", area: "me", group: "Me", section: "Mail", admin: true,
    hidden: true, search: false, label: "Settings", title: "Settings",
    blurb: "Set up a mailbox for Postmaster to triage." },
  { id: "mailtriage.settings", path: "/mail/settings/:profileId", area: "me", group: "Me", section: "Mail", admin: true,
    hidden: true, search: false, label: "Settings", title: "Settings",
    blurb: "The mailbox Postmaster reads and the criteria it judges mail by." },
  { id: "calendar", path: "/me/calendar", area: "me", group: "Me", section: "Calendar", admin: true,
    label: "Calendar", title: "Calendar",
    blurb: "Plan your calendar by hand, or let the assistant brief you, find time and suggest changes.",
    keywords: ["calendar", "agenda", "events", "appointments", "meetings", "schedule", "find a time", "briefing"] },
  { id: "calendar.settings", path: "/me/calendar/settings", area: "me", group: "Me", section: "Calendar", admin: true,
    label: "Calendar settings", title: "Calendar settings",
    blurb: "Your calendar bee: a morning note about the day and a ping before each event, in the chat.",
    keywords: ["calendar", "morning note", "event reminder", "ping", "calendar bee", "planner"] },
  { id: "hive.bees", path: "/hive/bees", area: "me", group: "Me", section: "Bees", admin: true,
    label: "Bees", title: "Bees", blurb: "The household's bees: who they are, what they may use and what they run.",
    keywords: ["bees", "agents", "roles", "prompts", "tool grants"] },
  { id: "assistants", path: "/hive/bees/home-assistant", area: "household", group: "Household", section: "Hive",
    admin: true, hidden: true, label: "Home Assistant bee", title: "Home Assistant bee",
    blurb: "The bee that answers the household: its personas, shared instructions and routing.",
    keywords: ["assistant", "persona", "designer", "profiles", "home assistant", "voice", "bee"] },
  { id: "assistants.shared", path: "/hive/bees/home-assistant/instructions", area: "household", group: "Household",
    section: "Hive", admin: true, hidden: true, label: "Shared instructions", title: "Shared instructions",
    blurb: "The household's system prompt and its revision history.",
    keywords: ["system prompt", "revisions", "assistant", "home assistant bee"] },
  { id: "assistants.routing", path: "/hive/bees/home-assistant/routing", area: "household", group: "Household",
    section: "Hive", admin: true, hidden: true, label: "Routing", title: "Routing",
    blurb: "Experts, capability keywords and route previews.",
    keywords: ["expert", "capability", "classifier", "home assistant bee"] },
  { id: "hive.bees.new", path: "/hive/bees/new", area: "me", group: "Me", section: "Bees", admin: true,
    label: "New agent", title: "New agent", blurb: "Describe it, copy a built-in agent or start from a role.", keywords: ["new bee", "add agent"] },
  { id: "hive.bee", path: "/hive/bees/:id", area: "me", group: "Me", section: "Hive", admin: true,
    hidden: true, search: false, label: "Bee", title: "Bee", blurb: "One bee: its role, skills and the automations it runs." },
  { id: "hive.bee.edit", path: "/hive/bees/:id/edit", area: "me", group: "Me", section: "Hive", admin: true,
    hidden: true, search: false, label: "Edit bee", title: "Edit bee", blurb: "Change a bee; every save is a revision." },
  { id: "hive.bee.runs", path: "/hive/bees/:id/runs", area: "me", group: "Me", section: "Hive", admin: true,
    hidden: true, search: false, label: "Bee runs", title: "Bee runs", blurb: "Every run this bee did." },
  { id: "hive.bee.history", path: "/hive/bees/:id/history", area: "me", group: "Me", section: "Hive", admin: true,
    hidden: true, search: false, label: "Bee history", title: "Bee history", blurb: "Every revision, with diffs and revert." },
  { id: "bees.bee", path: "/bees/:id", area: "me", group: "Me", section: "Bees", admin: true,
    hidden: true, search: false, label: "Bee", title: "Bee",
    blurb: "Talk to this bee, see what it sees and use what it can do." },
  { id: "bees.bee.tab", path: "/bees/:id/:tab", area: "me", group: "Me", section: "Bees", admin: true,
    hidden: true, search: false, label: "Bee", title: "Bee",
    blurb: "Talk to this bee, see what it sees and use what it can do." },
  { id: "home", path: "/home", area: "me", group: "Me", section: "Overview",
    label: "Overview", title: "Overview", blurb: "How everything is doing, and what's ahead today.",
    keywords: ["overview", "dashboard", "start", "status"] },
  { id: "chat", path: "/chat", area: "me", group: "Me", section: "Chat",
    label: "Chat", title: "Chat", blurb: "Talk to your assistant, with your memories and preferences behind every answer." },
  { id: "today", path: "/today", area: "me", group: "Me", section: "Planner",
    label: "Today", title: "Today", blurb: "Your agenda, reminders, watches and packages." },
  { id: "health.overview", path: "/health", area: "me", group: "Me", section: "Health",
    label: "Health", title: "Health", blurb: "Today's health, goals, routines and your chat with Hale.",
    keywords: ["health", "hale", "healthhub", "weight", "kcal", "protein", "steps", "sleep", "goals", "routines"] },
  { id: "health.tab", path: "/health/:tab", area: "me", group: "Me", section: "Health",
    hidden: true, search: false, label: "Health", title: "Health",
    blurb: "Today's health, goals, routines and your chat with Hale." },
  { id: "colony", path: "/colony", area: "me", group: "Me", section: "Colony",
    label: "Colony", title: "Colony", blurb: "Observed colony capacity and the running assignments you own.",
    capability: "colony", keywords: ["colony", "capacity", "assignments", "pools", "running"] },
  { id: "missions", path: "/missions", area: "me", group: "Me", section: "Missions",
    label: "Missions", title: "Missions", blurb: "Search and filter the missions you own.",
    capability: "missions", keywords: ["missions", "search", "filter", "goals"] },
  { id: "missions.detail", path: "/missions/:id", area: "me", group: "Me", section: "Missions",
    label: "Mission", title: "Mission detail", blurb: "Goal, assignments, dependencies, findings and trace.",
    hidden: true, search: false, capability: "missions" },
  { id: "planner.week", path: "/planner/week", area: "me", group: "Me", section: "Planner",
    label: "Week", title: "Week", blurb: "The household's week: who does what, dinners and what is still open.",
    keywords: ["planner", "week desk", "duties", "pickup", "dinner", "household week"] },
  { id: "planner.reminders", path: "/planner/reminders", area: "me", group: "Me", section: "Planner",
    label: "Reminders", title: "Reminders", blurb: "What Biflok will tell you, and when.",
    keywords: ["planner", "schedule", "repeat", "when"] },
  { id: "planner.watches", path: "/planner/watches", area: "me", group: "Me", section: "Planner",
    label: "Watches", title: "Watches", blurb: "Repeating checks that report what changed.",
    keywords: ["planner", "standing task"] },
  { id: "planner.packages", path: "/planner/packages", area: "me", group: "Me", section: "Planner",
    label: "Packages", title: "Packages", blurb: "The packages on their way to you.",
    keywords: ["planner", "parcel", "delivery"] },
  { id: "planner.research", path: "/planner/research", area: "me", group: "Me", section: "Planner",
    label: "Research", title: "Research", blurb: "Ask a question and reopen your saved answers.",
    keywords: ["sources", "citations", "background"] },
  { id: "planner.research-result", path: "/planner/research/:id", area: "me", group: "Me", section: "Planner",
    label: "Research result", title: "Research result", blurb: "Answer and sources.", hidden: true, search: false },
  { id: "me.assistant", path: "/me/assistant", area: "me", group: "Me", section: "Bees",
    label: "My assistant", title: "My assistant", blurb: "Who answers you, and how it talks to you.",
    keywords: ["preferences", "assistant", "tone"] },
  { id: "me.knowledge", path: "/me/knowledge", area: "me", group: "Me", section: "Memory",
    label: "What it knows", title: "What it knows", blurb: "Suggestions, memories and your instructions.",
    keywords: ["memory", "suggestion", "instructions", "rules"] },
  { id: "me.activity", path: "/me/activity", area: "me", group: "Me", section: "Monitoring",
    label: "Activity", title: "Activity", blurb: "Your recent turns and the jobs waiting to run.",
    keywords: ["turns", "jobs"] },
  { id: "me.notifications", path: "/me/notifications", area: "me", group: "Me", section: "Integrations",
    label: "Notifications", title: "Notifications", blurb: "Where Biflok reaches you, and when it stays quiet.",
    keywords: ["channels", "delivery", "phone", "speaker"] },
  { id: "me.accounts", path: "/me/accounts", area: "me", group: "Me", section: "Integrations",
    label: "Connected accounts", title: "Connected accounts", blurb: "The mailboxes, calendars and services Biflok may reach for you.",
    keywords: ["imap", "caldav", "plex", "login"] },

  { id: "media.animal-sounds", path: "/media/animal-sounds", area: "household", group: "Media", section: "Media",
    label: "Animal sounds", title: "Animal sounds", blurb: "Preview and replace the sounds Biflok plays.",
    keywords: ["soundboard", "audio", "mp3"] },

  { id: "house", path: "/house", area: "household", group: "Household", section: "Home Assistant", admin: true,
    label: "House", title: "House", blurb: "What happens in the house, the rules it starts and the routines found in it.",
    keywords: ["house", "events", "timeline", "rules", "routines", "door", "sensor", "history"] },
  { id: "me.find", path: "/find-my", area: "me", group: "Me", section: "People",
    label: "Tracker", title: "Tracker", blurb: "Where the people who share their location with you are, and who can see you.",
    keywords: ["location", "map", "where", "tracker", "find my", "sharing", "gps"] },
  { id: "people", path: "/people", area: "household", group: "Household", section: "People", admin: true,
    label: "Everyone", title: "People", blurb: "Household members, their identities and their assistants.",
    keywords: ["person", "profile", "import", "invite"] },
  { id: "people.voices", path: "/people/voices", area: "household", group: "Household", section: "People", admin: true,
    label: "Unrecognized voices", title: "Unrecognized voices", blurb: "Voices Biflok heard but could not name.",
    keywords: ["heard", "speaker", "satellite"] },
  { id: "people.voiceid", path: "/people/voice-id", area: "household", group: "Household", section: "People", admin: true,
    label: "Voice ID", title: "Voice ID", blurb: "Train and manage voice recognition.",
    keywords: ["speaker", "enroll", "voiceprint", "samples", "train"] },
  { id: "people.person", path: "/people/:key/:tab", area: "household", group: "Household", section: "People",
    admin: true, hidden: true, search: false, label: "Person", title: "Person", blurb: "One household member.",
    tabs: [
      { id: "profile", label: "Profile" },
      { id: "identities", label: "Identities & devices" },
      { id: "notifications", label: "Notifications" },
      { id: "permissions", label: "Permissions" },
      { id: "preferences", label: "Preferences" },
      { id: "memories", label: "Memories" },
      { id: "instructions", label: "Instructions" },
      { id: "planner", label: "Planner" },
      { id: "activity", label: "Activity" },
    ] },
  { id: "memory", path: "/memory", area: "household", group: "Household", section: "Memory", admin: true,
    label: "Review", title: "Memory", blurb: "Suggestions waiting for approval, and what was learned recently.",
    keywords: ["suggestion", "approve"] },
  { id: "memory.household", path: "/memory/household", area: "household", group: "Household", section: "Memory", admin: true,
    label: "Household", title: "Household memories", blurb: "Facts Biflok learned about the household.",
    keywords: ["memory"] },
  { id: "memory.audit", path: "/memory/audit", area: "household", group: "Household", section: "Memory", admin: true,
    label: "Audit", title: "Memory audit", blurb: "Every stored memory, its history and its edits.",
    keywords: ["memory", "restore", "raw"] },

  { id: "lab", path: "/lab", area: "system", group: "System", section: "Monitoring", admin: true,
    label: "Conversation lab", title: "Conversation lab", blurb: "Talk to an assistant and see where every millisecond went.",
    keywords: ["test", "waterfall", "trace", "speak as"] },
  { id: "monitor.turns", path: "/monitor/turns", area: "system", group: "System", section: "Monitoring", admin: true,
    label: "Turns", title: "Turns", blurb: "Every turn, its outcome and where its time went.",
    keywords: ["traces", "follow-up", "explain", "export"] },
  { id: "monitor.turn", path: "/monitor/turns/:turn", area: "system", group: "System", section: "Monitoring", admin: true,
    hidden: true, search: false, label: "Turn", title: "Turn", blurb: "One turn and where its time went." },
  { id: "monitor.queue", path: "/monitor/queue", area: "system", group: "System", section: "Monitoring", admin: true,
    label: "Delivery queue", title: "Delivery queue", blurb: "Everything scheduled to happen later, and whether it was delivered.",
    keywords: ["jobs", "timers", "reminders", "queue"] },
  { id: "monitor.performance", path: "/monitor/performance", area: "system", group: "System", section: "Monitoring", admin: true,
    label: "Performance", title: "Performance",
    blurb: "Latency, failures, model tokens and cost per agent, bees, endpoints and tool calls over time.",
    keywords: ["insight", "analytics", "latency", "statistics", "usage", "tokens", "cost", "agents", "endpoints"] },
  { id: "monitor.bridges", path: "/monitor/bridges", area: "system", group: "System", section: "Monitoring", admin: true,
    label: "Bridges", title: "Bridges", blurb: "The connections Biflok talks through." },
  { id: "monitor.evaluation", path: "/monitor/evaluation", area: "system", group: "System", section: "Monitoring", admin: true,
    label: "Evaluation", title: "Evaluation", blurb: "Scenario runs and their scores." },
  { id: "monitor.status", path: "/monitor/status", area: "system", group: "System", section: "Monitoring", admin: true,
    label: "Status", title: "Status", blurb: "Release, storage and channel health at a glance.",
    keywords: ["about", "version"] },

  { id: "settings", path: "/settings", area: "system", group: "System", section: "Settings", admin: true,
    label: "Settings", title: "Settings", blurb: "Manage how Biflok answers, connects and runs.",
    keywords: ["configuration", "options", "preferences"] },
  { id: "settings.appearance", path: "/settings/appearance", area: "system", group: "System", section: "Settings", admin: true,
    hidden: true, label: "Appearance", title: "Appearance",
    blurb: "The console's colour theme: dark and light palettes, all with golden bee tones." },
  { id: "settings.models", path: "/settings/models", area: "system", group: "System", section: "Settings", admin: true,
    hidden: true, label: "Models & runtime", title: "Models & runtime", blurb: "Primary and fallback models, timeouts and tool calling." },
  { id: "settings.conversation", path: "/settings/conversation", area: "system", group: "System", section: "Settings", admin: true,
    hidden: true, label: "Conversation", title: "Conversation", blurb: "How much history a reply carries." },
  { id: "settings.prompts", path: "/settings/prompts", area: "system", group: "System", section: "Settings", admin: true,
    hidden: true, label: "Prompts", title: "Prompts", blurb: "The built-in instructions Biflok gives its models, with your overrides." },
  { id: "settings.tools", path: "/settings/tools", area: "system", group: "System", section: "Integrations", admin: true,
    label: "Tools", title: "Tools", blurb: "Tool sources and the weather lookup." },
  { id: "settings.desktop", path: "/settings/desktop", area: "system", group: "System", section: "Settings", admin: true,
    hidden: true, label: "Desktop Bee", title: "Desktop Bee", blurb: "What the bee on your computer may do, and the tools it may use." },
  { id: "settings.memory", path: "/settings/memory", area: "system", group: "System", section: "Memory", admin: true,
    label: "Memory", title: "Memory", blurb: "Curation runs and the memory v2 switches." },
  { id: "settings.voice", path: "/settings/voice", area: "system", group: "System", section: "Settings", admin: true,
    hidden: true, label: "Voice & noise", title: "Voice & noise", blurb: "The noise gate, media rooms, unknown speakers and quiet hours." },
  { id: "settings.speech", path: "/settings/speech", area: "system", group: "System", section: "Settings",
    admin: true, hidden: true, label: "Speech", title: "Speech",
    blurb: "The services Chat listens with and answers with." },
  { id: "settings.home-assistant", path: "/settings/home-assistant", area: "system", group: "System", section: "Home Assistant",
    admin: true, label: "Home Assistant", title: "Home Assistant", blurb: "The connection and the integration download." },
  { id: "settings.voice-id", path: "/settings/voice-id", area: "system", group: "System", section: "Settings",
    admin: true, hidden: true, label: "Voice ID", title: "Voice ID",
    blurb: "The speech backend that holds the voiceprints, and the device that records them." },
  { id: "settings.device-control", path: "/settings/device-control", area: "system", group: "System", section: "Home Assistant",
    admin: true, label: "Device control", title: "Device control", blurb: "Which entities may receive commands." },
  { id: "settings.music", path: "/settings/music", area: "system", group: "System", section: "Media", admin: true,
    label: "Music", title: "Music", blurb: "Music Assistant rooms, players and favourites." },
  { id: "settings.household-alerts", path: "/settings/household-alerts", area: "system", group: "System", section: "Home Assistant",
    admin: true, label: "Speakers & household alerts", title: "Speakers & household alerts",
    blurb: "Which person is reached when a household event fires." },
  { id: "settings.matrix", path: "/settings/matrix", area: "system", group: "System", section: "Integrations", admin: true,
    label: "Matrix", title: "Matrix", blurb: "The Matrix bot, its rooms and its allowed people." },
  { id: "settings.sign-ins", path: "/settings/sign-ins", area: "system", group: "System", section: "Settings", admin: true,
    hidden: true, label: "Sign-ins", title: "Sign-ins", blurb: "Who may open this console, and their invites." },
  { id: "settings.tokens", path: "/settings/tokens", area: "system", group: "System", section: "Settings", admin: true,
    hidden: true, label: "API tokens", title: "API tokens", blurb: "Tokens for scripts and the Home Assistant integration." },
  { id: "settings.locale", path: "/settings/locale", area: "system", group: "System", section: "Settings", admin: true,
    hidden: true, label: "Region and formats", title: "Region and formats",
    blurb: "Time zone, clock, units and date formats for the whole household." },
  { id: "settings.history", path: "/settings/history", area: "system", group: "System", section: "Settings", admin: true,
    hidden: true, label: "Change history", title: "Change history", blurb: "Every settings revision, newest first." },

  { id: "invite", path: "/invite/:token", area: "me", group: "Me", section: "Sign-in", hidden: true,
    search: false, label: "Invite", title: "Activate your account", blurb: "Choose a password to finish signing up." },
] as const satisfies readonly RouteSpec[];

export type RouteId = (typeof table)[number]["id"];

export const routes: readonly RouteSpec[] = table;

const byId = new Map<string, RouteSpec>(routes.map(route => [route.id, route]));

export function route(id: RouteId): RouteSpec {
  const found = byId.get(id);
  if (!found) throw new Error(`Unknown route ${id}`);
  return found;
}

export function href(path: string): string {
  return `#${path.startsWith("/") ? path : `/${path}`}`;
}

export function pathFor(id: RouteId, params: Record<string, string> = {}): string {
  return route(id).path.replace(/:([a-z]+)/g, (_, name: string) => encodeURIComponent(params[name] ?? ""));
}

/** SOL-18's legacy fragments and where they land; `read` rewrites them in place. */
const legacyRedirects: Record<string, string> = {
  "/": "/hive",
  "/calendar": "/today",
  "/reminders": "/planner/reminders",
  "/watches": "/planner/watches",
  "/packages": "/planner/packages",
  "/me-assistant": "/me/assistant",
  "/profile": "/me/knowledge",
  "/activity": "/me/activity",
  "/accounts": "/me/accounts",
  "/notifications": "/me/notifications",
  "/traces": "/monitor/turns",
  "/turns": "/monitor/turns",
  "/jobs": "/monitor/queue",
  "/insight": "/monitor/performance",
  "/workbench": "/monitor/turns",
  "/designer": "/hive/bees/home-assistant",
  "/assistant": "/hive/bees/home-assistant/instructions",
  "/assistants": "/hive/bees/home-assistant",
  "/assistants/shared": "/hive/bees/home-assistant/instructions",
  "/assistants/routing": "/hive/bees/home-assistant/routing",
  "/settings/notifications": "/settings/household-alerts",
  "/settings/accounts": "/settings/sign-ins",
  "/settings/music-assistant": "/settings/music",
};

export const defaultPath = "/hive";
/** Where a session without admin rights lands: the Hive is an admin page, so they keep Overview. */
export const basicDefaultPath = "/home";

export function normalisePath(value: string): string {
  const raw = value.startsWith("#") ? value.slice(1) : value;
  const path = `/${raw.split("?")[0].replace(/^\/+/, "")}`.replace(/\/+$/, "");
  return path === "" ? "/" : path;
}

/** Maps an old hash to its new path. `redirect` is true when the caller should rewrite the URL. */
export function resolvePath(value: string): { path: string; redirect: boolean } {
  const path = normalisePath(value);
  const turn = /^\/turn-([1-9]\d*)$/.exec(path);
  if (turn) return { path: `/monitor/turns/${turn[1]}`, redirect: true };
  // MC-16: the page is Mail now; every old /mail-triage path lands on the same path under /mail.
  if (path === "/mail-triage" || path.startsWith("/mail-triage/")) {
    return { path: `/mail${path.slice("/mail-triage".length)}`, redirect: true };
  }
  const target = legacyRedirects[path];
  if (target) return { path: target, redirect: true };
  return { path, redirect: false };
}

export type RouteMatch = { route: RouteSpec; params: Record<string, string> };

function segments(path: string): string[] {
  return normalisePath(path).split("/").filter(Boolean);
}

/** A dynamic segment is decoded exactly once; a malformed escape yields no value at all. */
function decodeSegment(value: string): string | null {
  try {
    return decodeURIComponent(value);
  } catch {
    return null;
  }
}

export function matchRoute(path: string): RouteMatch | null {
  const parts = segments(path);
  for (const spec of routes) {
    const pattern = segments(spec.path);
    if (pattern.length !== parts.length) continue;
    const params: Record<string, string> = {};
    let matched = true;
    for (let index = 0; index < pattern.length; index++) {
      if (pattern[index].startsWith(":")) {
        const decoded = decodeSegment(parts[index]);
        // A bad escape rejects the match rather than throwing, so the caller falls back instead of
        // rendering whatever the broken dynamic segment pointed at.
        if (decoded === null) { matched = false; break; }
        params[pattern[index].slice(1)] = decoded;
      }
      else if (pattern[index] !== parts[index]) { matched = false; break; }
    }
    if (matched) return { route: spec, params };
  }
  return null;
}

export type RouteState = {
  path: string;
  area: string;
  page: string;
  tab: string;
  params: Record<string, string>;
  route: RouteSpec | null;
};

/** The state a path describes, without touching the URL; also the check the redirect tests read. */
export function describe(path: string): RouteState {
  const parts = segments(path);
  const match = matchRoute(path);
  return {
    path,
    area: parts[0] ?? "",
    page: parts[1] ?? "",
    tab: parts[2] ?? "",
    params: match?.params ?? {},
    route: match?.route ?? null,
  };
}

function currentPath(): string {
  if (!location.hash && new URLSearchParams(location.search).has("trace")) return "/monitor/turns";
  return resolvePath(location.hash || defaultPath).path;
}

/** A route may carry a query, as `#/chat?voice=1` does; keep it when the hash is rewritten. */
function queryOf(value: string): string {
  const at = value.indexOf("?");
  return at === -1 ? "" : value.slice(at);
}

/** One value from the current hash's query, e.g. `kind` in `#/hive/automations?kind=watch`. */
export function hashParam(name: string): string | null {
  if (typeof location === "undefined") return null;
  return new URLSearchParams(queryOf(location.hash).slice(1)).get(name);
}

function read(): RouteState {
  const path = currentPath();
  const hash = `${href(path)}${queryOf(location.hash)}`;
  // Canonicalising rewrites the displayed hash in place: one replacement, never a new entry, and
  // only the fragment — the document path and query keep whatever the server handed us. `emit` is
  // reached from `navigate` and from the hash/popstate listener, both of which ask the leave guard
  // first, so an alias can never slip past a dirty form.
  if (location.hash !== hash) history.replaceState(null, "", hash);
  return describe(path);
}

let snapshot: RouteState = describe(defaultPath);
let started = false;
const listeners = new Set<() => void>();
const leaveGuards = new Set<() => boolean>();

function emit(): void {
  snapshot = read();
  for (const listener of listeners) listener();
}

export function blocked(): boolean {
  for (const guard of leaveGuards) if (!guard()) return true;
  return false;
}

function listen(): void {
  if (started) return;
  started = true;
  snapshot = read();
  const onLocation = () => {
    if (blocked()) {
      history.replaceState(null, "", `${href(snapshot.path)}${queryOf(location.hash)}`);
      return;
    }
    emit();
  };
  window.addEventListener("hashchange", onLocation);
  window.addEventListener("popstate", onLocation);
}

function subscribe(listener: () => void): () => void {
  listen();
  listeners.add(listener);
  listener();
  return () => { listeners.delete(listener); };
}

export function navigate(to: string, options: { replace?: boolean } = {}): boolean {
  listen();
  const target = resolvePath(to).path;
  const next = `${href(target)}${queryOf(to)}`;
  if (next === `${href(snapshot.path)}${queryOf(location.hash)}`) return true;
  if (blocked()) return false;
  history[options.replace === true ? "replaceState" : "pushState"](null, "", next);
  emit();
  return true;
}

/** Replaces the current entry with `to` as soon as it renders; for routes that moved for some sessions. */
export function Redirect({ to }: { to: string }) {
  useEffect(() => { navigate(to, { replace: true }); }, [to]);
  return null;
}

/** Where the old Watches page sends an admin: watches are automations of kind watch now (UP-66). */
export const WATCHES_IN_HIVE = "/hive/automations?kind=watch";

const fallbackState = describe(defaultPath);
const basicFallbackState = describe(basicDefaultPath);
const signedOutState = describe("/today");

export type RouteDecision = { guarded: boolean; unknown: boolean; state: RouteState };

/**
 * The decision `useRoute` renders: a Basic session that opened an admin route gets Today and an
 * unknown path gets the default page, whatever alias either came through. Plain, so the redirect
 * checks can pin both fallbacks instead of restating them.
 */
export type RouteGuardOptions = {
  admin?: boolean;
  access?: Partial<Access> | null;
  accessReady?: boolean;
};

export function routeGuard(state: RouteState, {
  admin = true, access, accessReady = true,
}: RouteGuardOptions = {}): RouteDecision {
  const adminGuarded = !admin && (state.route?.admin ?? false);
  const capability = state.route?.capability;
  const capabilityGuarded = accessReady && capability !== undefined && access?.[capability] !== true;
  const guarded = adminGuarded || capabilityGuarded;
  const unknown = state.route === null;
  return { guarded, unknown, state: guarded ? guardTarget(state, admin) : unknown ? landing(admin) : state };
}

/** The default page for this session: the Hive for an admin, Overview otherwise. */
function landing(admin: boolean): RouteState {
  return admin ? fallbackState : basicFallbackState;
}

/** Where a guarded route sends a session: the landing page (`/` now opens the Hive) goes to Overview. */
function guardTarget(state: RouteState, admin: boolean): RouteState {
  return !admin && state.route?.id === "hive" ? basicFallbackState : signedOutState;
}

export function useRoute({ admin = true, access, accessReady = true }: RouteGuardOptions = {}): RouteState {
  const state = useSyncExternalStore(subscribe, () => snapshot, () => snapshot);
  const { guarded, unknown, state: visible } = routeGuard(state, { admin, access, accessReady });
  useEffect(() => {
    if (guarded) navigate(guardTarget(state, admin).path, { replace: true });
    else if (unknown) navigate(landing(admin).path, { replace: true });
  }, [guarded, unknown, state.path, admin]);
  return visible;
}

/** Registers a guard that vetoes navigation while a form has unsaved edits. */
export function addLeaveGuard(guard: () => boolean): () => void {
  leaveGuards.add(guard);
  return () => { leaveGuards.delete(guard); };
}

/** Blocks navigation while a form has unsaved edits. */
export function useLeaveGuard(dirty: boolean, message = "You have unsaved changes. Leave this page?"): void {
  useEffect(() => {
    if (!dirty) return;
    const remove = addLeaveGuard(() => window.confirm(message));
    const beforeUnload = (event: BeforeUnloadEvent) => {
      event.preventDefault();
      event.returnValue = "";
    };
    window.addEventListener("beforeunload", beforeUnload);
    return () => {
      remove();
      window.removeEventListener("beforeunload", beforeUnload);
    };
  }, [dirty, message]);
}

export function Link({ to, replace, onClick, children, ...rest }:
  { to: string; replace?: boolean } & AnchorHTMLAttributes<HTMLAnchorElement>) {
  function follow(event: MouseEvent<HTMLAnchorElement>) {
    onClick?.(event);
    if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    navigate(to, { replace });
  }
  return <a {...rest} href={href(to)} onClick={follow}>{children}</a>;
}
