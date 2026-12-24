// The nav model, built from the route table so labels live in one place.
import type { ReactNode } from "react";
import type { Access } from "../lib/colony";
import { routes, type RouteId, type RouteSpec, type RouteState } from "../lib/router";

export const glyph = (d: string) => <svg viewBox="0 0 20 20" aria-hidden="true"><path d={d} /></svg>;

/** One glyph per sidebar entry and palette group. */
const sectionGlyphs: Record<string, string> = {
  Overview: "M3.5 9.3 10 3.6l6.5 5.7V16a1 1 0 0 1-1 1h-11a1 1 0 0 1-1-1zM8.2 17v-4.4h3.6V17",
  Chat: "M3 5.5A2.5 2.5 0 0 1 5.5 3h9A2.5 2.5 0 0 1 17 5.5v6a2.5 2.5 0 0 1-2.5 2.5H9l-4 3v-3h0A2 2 0 0 1 3 12z",
  Mail: "M3 5.5A1.5 1.5 0 0 1 4.5 4h11A1.5 1.5 0 0 1 17 5.5v9a1.5 1.5 0 0 1-1.5 1.5h-11A1.5 1.5 0 0 1 3 14.5zM3.4 5.3 10 10.5l6.6-5.2",
  Calendar: "M4.5 5h11A1.5 1.5 0 0 1 17 6.5v8a1.5 1.5 0 0 1-1.5 1.5h-11A1.5 1.5 0 0 1 3 14.5v-8A1.5 1.5 0 0 1 4.5 5zM3 8.5h14M7 3.5v3M13 3.5v3M6.5 11.5h2M11.5 11.5h2",
  Health: "M10 16.5S3.5 12.7 3.5 8.1A3.6 3.6 0 0 1 10 5.8a3.6 3.6 0 0 1 6.5 2.3c0 4.6-6.5 8.4-6.5 8.4z",
  Planner: "M10 3a7 7 0 1 0 0 14 7 7 0 0 0 0-14zm0 3v4l2.5 2",
  "Home Assistant": "M10 2.5a5 5 0 0 0-3 9v1.8h6v-1.8a5 5 0 0 0-3-9zM7.5 15.5h5M8.5 17.8h3",
  Media: "M8 15.5a2 2 0 1 1-4 0 2 2 0 0 1 4 0zM16 13.5a2 2 0 1 1-4 0 2 2 0 0 1 4 0zM8 15.5V5l8-2v10.5",
  People: "M10 3.5a3 3 0 1 1 0 6 3 3 0 0 1 0-6zM4 16.5c.6-2.9 3-4.5 6-4.5s5.4 1.6 6 4.5",
  Memory: "M6 4h8a2 2 0 0 1 2 2v9l-3-2-3 2-3-2-3 2V6a2 2 0 0 1 2-2z",
  Bees: "M10 3.2c1.9 0 3.3 1.5 3.3 3.3v.6H6.7v-.6c0-1.8 1.4-3.3 3.3-3.3zM6.7 7.1h6.6v4.4a3.3 3.3 0 0 1-6.6 0zM6.7 9.3H3.5M13.3 9.3h3.2M8.6 14.6 7.8 17M11.4 14.6l.8 2.4M8.4 3.6 7 2M11.6 3.6 13 2",
  Hive: "M10 2.5l3.2 1.85v3.7L10 9.9 6.8 8.05v-3.7zM5.6 10.1l3.2 1.85v3.7l-3.2 1.85-3.2-1.85v-3.7zM14.4 10.1l3.2 1.85v3.7l-3.2 1.85-3.2-1.85v-3.7z",
  Pets: "M10 10.2c2 0 4 2 4 4 0 1.5-1.1 2.3-2.4 2.3-.7 0-1-.3-1.6-.3s-.9.3-1.6.3C7.1 16.5 6 15.7 6 14.2c0-2 2-4 4-4zM4.6 8.2v1.6M8 4.2V6M12 4.2V6M15.4 8.2v1.6",
  Colony: "M10 3l6 3.5v7L10 17l-6-3.5v-7zM10 7v6M7 8.5l6 3M13 8.5l-6 3",
  Missions: "M4 5h12M4 10h12M4 15h7M15 14l2 2-2 2",
  Integrations: "M7 3v4M13 3v4M5 7h10v3a5 5 0 0 1-10 0zM10 15v3",
  Monitoring: "M3 16h14M5 13V9M9 13V5M13 13v-3M17 13V7",
  Settings: "M10 7a3 3 0 1 0 0 6 3 3 0 0 0 0-6zM10 2v2M10 16v2M2 10h2M16 10h2M4.3 4.3l1.4 1.4M14.3 14.3l1.4 1.4M4.3 15.7l1.4-1.4M14.3 5.7l1.4-1.4",
  "Sign-in": "M8 4H5a1 1 0 0 0-1 1v10a1 1 0 0 0 1 1h3M12 6l4 4-4 4M16 10H8",
};

export function sectionIcon(section: string): ReactNode {
  const path = sectionGlyphs[section];
  return path ? glyph(path) : null;
}

/** Overview leads the sidebar: the landing page, unfolded above Chat rather than in a branch. */
const leadingRoute = "home" as const;

/** The everyday apps, always unfolded under Chat, in this order. */
const primaryRoutes = ["mailtriage.mailbox", "calendar", "health.overview"] as const;

/** Sections whose pages are unfolded entries, never a branch. */
const unfoldedSections = new Set(["Overview", "Chat", "Mail", "Calendar", "Health"]);

/**
 * The sidebar branches, in order: household things first, then the agents, then the system.
 * Colony and Missions appear only when access grants them.
 */
export const navSections = [
  "Planner",
  "Home Assistant",
  "Media",
  "People",
  "Memory",
  "Bees",
  "Hive",
  "Pets",
  "Colony",
  "Missions",
  "Integrations",
  "Monitoring",
  "Settings",
] as const;

export type NavSection = (typeof navSections)[number];

/** The heading each branch sits under in the sidebar. */
export const navGroups: readonly { label: string; sections: readonly NavSection[] }[] = [
  { label: "Home", sections: ["Planner", "Home Assistant", "Media", "People", "Memory"] },
  { label: "Agents", sections: ["Bees", "Hive", "Pets", "Colony", "Missions"] },
  { label: "System", sections: ["Integrations", "Monitoring", "Settings"] },
];

/**
 * The leaf order inside each branch. Contextual routes stay listed so the branch they open from
 * is recorded here; `inSidebar` keeps them out of the rendered nav.
 */
const sectionRoutes: Record<NavSection, readonly RouteId[]> = {
  Planner: ["today", "planner.week", "planner.reminders", "planner.watches", "planner.packages", "planner.research",
    "planner.research-result"],
  "Home Assistant": ["house", "settings.home-assistant", "settings.device-control", "settings.household-alerts"],
  Media: ["settings.music", "media.animal-sounds"],
  People: ["people", "me.find", "people.voices", "people.voiceid", "people.person"],
  Memory: ["me.knowledge", "memory", "memory.household", "memory.audit", "settings.memory"],
  Bees: ["hive.bees", "hive.bees.new", "me.assistant", "bees.bee", "bees.bee.tab", "assistants",
    "assistants.shared", "assistants.routing"],
  Hive: ["hive", "hive.board", "hive.research", "hive.teams", "hive.automations", "hive.changes"],
  Pets: ["hive.pets", "hive.pets.new", "hive.pet"],
  Colony: ["colony"],
  Missions: ["missions", "missions.detail"],
  Integrations: ["me.accounts", "me.notifications", "settings.tools", "settings.matrix"],
  Monitoring: ["monitor.status", "monitor.turns", "monitor.turn", "monitor.performance", "monitor.bridges",
    "monitor.evaluation", "monitor.queue", "lab", "me.activity"],
  Settings: ["settings", "settings.models", "settings.conversation", "settings.prompts", "settings.voice",
    "settings.speech", "settings.voice-id", "settings.sign-ins", "settings.tokens", "settings.history", "settings.locale"],
};

/** Labels the sidebar shows instead of the route label; the Settings picker keeps its own. */
const sidebarLabels: Record<string, string> = {
  "settings.memory": "Memory settings",
  "settings.home-assistant": "Connection",
  "settings.device-control": "Device control",
  "settings.household-alerts": "Speakers & alerts",
  "hive": "Hive overview",
  "me.activity": "My activity",
};

export function sidebarLabel(spec: RouteSpec): string {
  return sidebarLabels[spec.id] ?? spec.label;
}

/** The branch a route's page sits under, so the sidebar can open it; undefined for unfolded pages. */
export function navBranchFor(spec?: RouteSpec | null): string | undefined {
  if (!spec) return undefined;
  if (spec.id === leadingRoute || unfoldedSections.has(spec.section)) return undefined;
  const listed = navSections.find(section => sectionRoutes[section].includes(spec.id as RouteId));
  if (listed) return listed;
  if (/^hive\.bee/.test(spec.id)) return "Bees";
  return (navSections as readonly string[]).includes(spec.section) ? spec.section : undefined;
}

export type NavLeaf = { id: string; label: string; to: string; icon: ReactNode; section: string; bee?: NavBee };
export type NavBranch = {
  id: NavSection;
  label: string;
  /** The heading the branch sits under. */
  group: string;
  to: string;
  icon: ReactNode;
  leaves: NavLeaf[];
};
export type NavModel = { home: NavLeaf | null; chat: NavLeaf | null; primary: NavLeaf[]; branches: NavBranch[] };

/** A bee as the sidebar lists it: one leaf each under Bees, opening its own page. */
export type NavBee = { id: string; name: string; mascot?: string | null; accent?: string | null;
  avatar?: string | null; enabled?: boolean; kind?: string | null };

export type Visibility = { admin?: boolean; access?: Partial<Access> | null; bees?: readonly NavBee[] | null };

/** The sidebar leaf id of one bee's page. */
export const beeLeafId = (id: string) => `bee:${id}`;

/** The leaf a route lights up: a bee's page, its definition pages and the Home Assistant bee's own pages
 *  all belong to that bee's leaf. */
export function activeLeafId(spec: RouteSpec | null | undefined, params: Record<string, string>): string | undefined {
  if (!spec) return undefined;
  if (/^(bees\.bee|hive\.bee\.|hive\.bee$)/.test(spec.id) && params.id) return beeLeafId(params.id);
  if (spec.id.startsWith("hive.pet")) return "hive.pets";
  if (spec.id.startsWith("assistants")) return beeLeafId("home-assistant");
  if (spec.id.startsWith("health.")) return "health.overview";
  return spec.id;
}

function beeLeaves(bees: readonly NavBee[]): NavLeaf[] {
  return [...bees].filter(bee => bee.enabled !== false && bee.kind !== "pet")
    .sort((a, b) => a.name.localeCompare(b.name))
    .map(bee => ({ id: beeLeafId(bee.id), label: bee.name, to: `/bees/${encodeURIComponent(bee.id)}`,
      icon: null, section: "Bees", bee }));
}

/** The one authority predicate the sidebar and the palette share. */
export function maySee(spec: RouteSpec, { admin = true, access }: Visibility = {}): boolean {
  if (!admin && spec.admin) return false;
  if (spec.capability && access?.[spec.capability] !== true) return false;
  return true;
}

/** A sidebar leaf: authorized, and not contextual. */
export function inSidebar(spec: RouteSpec, options: Visibility = {}): boolean {
  return maySee(spec, options) && !spec.hidden;
}

/** A palette hit: authorized, and not opted out of search. Contextual sections stay searchable. */
export function inPalette(spec: RouteSpec, options: Visibility = {}): boolean {
  return maySee(spec, options) && spec.search !== false;
}

const byId = new Map<string, RouteSpec>(routes.map(spec => [spec.id, spec]));

function specFor(id: RouteId): RouteSpec {
  const spec = byId.get(id);
  if (!spec) throw new Error(`Unknown route ${id}`);
  return spec;
}

function leaf(spec: RouteSpec): NavLeaf {
  return { id: spec.id, label: sidebarLabel(spec), to: spec.path, icon: sectionIcon(spec.section),
    section: spec.section };
}

/** Sidebar: Overview, Chat, Mail, Calendar and Health unfolded, then the grouped branches. */
export function buildNav(options: Visibility = {}): NavModel {
  const home = specFor(leadingRoute);
  const chat = specFor("chat");
  const primary = primaryRoutes.map(specFor).filter(spec => inSidebar(spec, options)).map(leaf);
  const branches = navSections.flatMap((section): NavBranch[] => {
    let leaves = sectionRoutes[section].map(specFor)
      .filter(spec => inSidebar(spec, options)).map(leaf);
    if (section === "Bees" && leaves.some(item => item.id === "hive.bees") && options.bees?.length) {
      leaves = [...beeLeaves(options.bees), ...leaves.map(item => item.id === "hive.bees" ? { ...item, label: "All bees" } : item)];
    }
    const group = navGroups.find(item => item.sections.includes(section))?.label ?? "";
    return leaves.length ? [{ id: section, label: section, group, to: leaves[0].to,
      icon: sectionIcon(section), leaves }] : [];
  });
  return { home: inSidebar(home, options) ? leaf(home) : null,
    chat: inSidebar(chat, options) ? leaf(chat) : null, primary, branches };
}

export type PaletteEntry = {
  id: string;
  label: string;
  hint: string;
  group: string;
  to: string;
  icon: ReactNode;
};

function entry(spec: RouteSpec, label: string, to: string, hint: string): PaletteEntry {
  return { id: `${spec.id}:${label}`, label, hint, group: spec.section, to, icon: sectionIcon(spec.section) };
}

/** Everything the palette can jump to: pages, the open page's tabs and settings sections. */
export function paletteEntries(current?: RouteState, options: Visibility = {}): PaletteEntry[] {
  const entries: PaletteEntry[] = [];
  if (options.bees && maySee(specFor("bees.bee"), options)) {
    for (const bee of options.bees) {
      const pet = bee.kind === "pet";
      entries.push({ id: `bee:${bee.id}`, label: pet ? bee.name : `${bee.name} bee`,
        hint: pet ? "Visit this pet." : "Talk to it, use its tools and set it up.", group: pet ? "Pets" : "Bees",
        to: `${pet ? "/hive/pets" : "/bees"}/${encodeURIComponent(bee.id)}`, icon: sectionIcon(pet ? "Pets" : "Bees") });
    }
  }
  for (const route of routes) {
    if (!maySee(route, options)) continue;
    if (inPalette(route, options)) entries.push(entry(route, route.label, route.path, route.blurb));
    // An authorized detail contributes its tabs while it is open, even when its own route
    // stays out of search.
    if (current?.route?.id !== route.id || !route.tabs) continue;
    for (const tab of route.tabs) {
      const to = current.path.replace(/[^/]+$/, tab.id);
      entries.push(entry(route, `${route.label} › ${tab.label}`, to, route.blurb));
    }
  }
  return entries;
}
