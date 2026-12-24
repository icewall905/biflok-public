// Sidebar: Overview, Chat, Mail, Calendar, Health, the grouped branches, and the foot with theme and sign out.
import { useEffect, useState } from "react";
import { Link } from "../lib/router";
import { BrandMark } from "./brand";
import { Mascot } from "../ui";
import type { NavBranch, NavModel } from "./pages";
import { THEMES, type ThemeId } from "../lib/themes";

/** A branch id is a section name, so the panel id has to be URL- and token-safe. */
function panelId(branch: string): string {
  return `nav-${branch.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "")}`;
}

/** Consecutive branches under one heading, in nav order. */
function groupBranches(branches: NavBranch[]): [string, NavBranch[]][] {
  const groups: [string, NavBranch[]][] = [];
  for (const branch of branches) {
    const last = groups.at(-1);
    if (last && last[0] === branch.group) last[1].push(branch);
    else groups.push([branch.group, [branch]]);
  }
  return groups;
}

export function Sidebar({ nav, activeId, activeSection, theme, onTheme, onPalette, onSignOut, onNavigate,
  user }: {
  nav: NavModel;
  activeId?: string;
  activeSection?: string;
  theme: ThemeId;
  onTheme: (id: ThemeId) => void;
  onPalette: () => void;
  onSignOut: () => void;
  onNavigate: () => void;
  user: { username: string; role: "admin" | "viewer" };
}) {
  const [expanded, setExpanded] = useState<string>();
  useEffect(() => setExpanded(undefined), [activeId, activeSection]);
  const openSection = expanded ?? activeSection;
  const currentDef = THEMES.find(t => t.id === theme);
  const isDark = currentDef?.mode !== "light";
  const toggleTo: ThemeId = isDark ? "light" : "dark";
  return <aside className="sidebar" aria-label="Console">
    <div className="brand"><BrandMark /><span>Biflok</span></div>
    <button className="palette-trigger" onClick={onPalette}>
      <svg viewBox="0 0 20 20" aria-hidden="true"><path d="M9 4a5 5 0 1 0 0 10A5 5 0 0 0 9 4zm4 9 3.5 3.5" /></svg>
      <span>Go to…</span><kbd>{navigator.platform.includes("Mac") ? "⌘K" : "Ctrl K"}</kbd>
    </button>
    <nav>
      <div className="nav-group nav-top">
        {nav.home && <Link className="nav-chat" to={nav.home.to} onClick={onNavigate}
          aria-current={nav.home.id === activeId ? "page" : undefined}>
          {nav.home.icon}<span>{nav.home.label}</span>
        </Link>}
        {nav.chat && <Link className="nav-chat" to={nav.chat.to} onClick={onNavigate}
          aria-current={nav.chat.id === activeId ? "page" : undefined}>
          {nav.chat.icon}<span>{nav.chat.label}</span>
        </Link>}
        {nav.primary.map(item => <Link key={item.id} className="nav-chat" to={item.to} onClick={onNavigate}
          aria-current={item.id === activeId ? "page" : undefined}>
          {item.icon}<span>{item.label}</span>
        </Link>)}
      </div>
      {groupBranches(nav.branches).map(([group, branches]) => <div className="nav-group" key={group}
        role="group" aria-label={group}>
        <div className="nav-heading" aria-hidden="true">{group}</div>
        {branches.map(branch => branch.leaves.length === 1
          ? <Link key={branch.id} to={branch.leaves[0].to} onClick={onNavigate}
            aria-current={branch.leaves[0].id === activeId ? "page" : undefined}>
            {branch.icon}<span>{branch.leaves[0].label}</span>
          </Link>
          : <div className="nav-branch" key={branch.id}>
            <button type="button" className="nav-parent" aria-expanded={openSection === branch.id}
              aria-controls={panelId(branch.id)} onClick={() => setExpanded(openSection === branch.id ? "" : branch.id)}>
              {branch.icon}<span>{branch.label}</span>
              <svg className="chevron" viewBox="0 0 20 20" aria-hidden="true"><path d="M7 5l6 5-6 5" /></svg>
            </button>
            {openSection === branch.id && <div className="nav-children" id={panelId(branch.id)}>
              {branch.leaves.map(leaf => <Link key={leaf.id} to={leaf.to} onClick={onNavigate}
                className={leaf.bee ? "nav-bee" : undefined}
                aria-current={leaf.id === activeId ? "page" : undefined}>
                {leaf.bee && <Mascot role={leaf.bee.mascot} accent={leaf.bee.accent} size={18} bee={leaf.bee} />}
                {leaf.bee ? <span>{leaf.label}</span> : leaf.label}</Link>)}
            </div>}
          </div>)}
      </div>)}
    </nav>
    <div className="sidebar-foot">
      <div className="who"><span className="avatar" aria-hidden="true">{user.username.slice(0, 1).toUpperCase()}</span>
        <span><strong>{user.username}</strong><small>{user.role === "admin" ? "Administrator" : "Basic access"}</small></span></div>
      <div className="foot-actions">
        <button className="icon-button" onClick={() => onTheme(toggleTo)}
          aria-label={isDark ? "Switch to light theme" : "Switch to dark theme"}
          title={`${isDark ? "Light" : "Dark"} theme — more options in Settings → Appearance`}>
          {isDark
            ? <svg viewBox="0 0 20 20" aria-hidden="true"><path d="M10 6a4 4 0 1 0 0 8 4 4 0 0 0 0-8zM10 1.5v2M10 16.5v2M1.5 10h2M16.5 10h2M4 4l1.4 1.4M14.6 14.6 16 16M4 16l1.4-1.4M14.6 5.4 16 4" /></svg>
            : <svg viewBox="0 0 20 20" aria-hidden="true"><path d="M16 2.28A6.5 6.5 0 0 1 7.5 4a6.5 6.5 0 1 0 8.5 8.5z" /></svg>}
        </button>
        <button className="icon-button" onClick={onSignOut} aria-label="Sign out" title="Sign out">
          <svg viewBox="0 0 20 20" aria-hidden="true"><path d="M8 4H5a1 1 0 0 0-1 1v10a1 1 0 0 0 1 1h3M12 6l4 4-4 4M16 10H8" /></svg>
        </button>
      </div>
    </div>
  </aside>;
}
