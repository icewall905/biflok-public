// Tabs follow the route: the active tab is the one whose path is open.
import { useState } from "react";
import type { ReactNode } from "react";
import { Link, navigate, useRoute } from "../lib/router";

export type TabItem = { id: string; label: ReactNode; to: string };

export function Tabs({ tabs, active, label = "Sections" }: {
  tabs: readonly TabItem[];
  active?: string;
  label?: string;
}) {
  const route = useRoute();
  const current = active ?? tabs.find(tab => tab.to === route.path)?.id ??
    tabs.find(tab => tab.id === route.tab)?.id ?? tabs.find(tab => tab.id === route.page)?.id;
  return <nav className="tabs" aria-label={label}>
    {tabs.map(tab => <Link key={tab.id} to={tab.to} className="tab"
      aria-current={tab.id === current ? "page" : undefined}>{tab.label}</Link>)}
  </nav>;
}

export type NavSection = { id: string; label: string; to: string; keywords?: readonly string[] };
export type NavGroup = { title: string; sections: readonly NavSection[] };

/** Grouped side navigation with a search box and a small-screen picker.
    Render it beside the content: it is a nav plus its own select fallback. */
export function SectionNav({ groups, active, label = "Sections", searchLabel = "Find a section" }: {
  groups: readonly NavGroup[];
  active?: string;
  label?: string;
  searchLabel?: string;
}) {
  const [term, setTerm] = useState("");
  const query = term.trim().toLowerCase();
  const matches = (section: NavSection) =>
    !query || `${section.label} ${(section.keywords ?? []).join(" ")}`.toLowerCase().includes(query);
  const shown = groups
    .map(group => ({ title: group.title, sections: group.sections.filter(matches) }))
    .filter(group => group.sections.length > 0);
  const current = active ?? groups.flatMap(group => group.sections)[0]?.id;
  const currentPath = groups.flatMap(group => group.sections).find(section => section.id === current)?.to;
  return <>
    <nav className="settings-nav section-nav" aria-label={label}>
      <label className="section-search">{searchLabel}
        <input type="search" value={term} onChange={event => setTerm(event.target.value)} />
      </label>
      {shown.map(group => <div key={group.title}>
        <h2>{group.title}</h2>
        <ul>{group.sections.map(section => <li key={section.id}>
          <Link to={section.to} aria-current={section.id === current ? "page" : undefined}>{section.label}</Link>
        </li>)}</ul>
      </div>)}
      {!shown.length && <p className="helper">No section matches “{term}”.</p>}
    </nav>
    <label className="settings-picker section-picker">{label}
      <select value={currentPath ?? ""} onChange={event => navigate(event.target.value)}>
        {groups.map(group => <optgroup key={group.title} label={group.title}>
          {group.sections.map(section => <option key={section.id} value={section.to}>{section.label}</option>)}
        </optgroup>)}
      </select>
    </label>
  </>;
}
