// Breadcrumbs connect contextual routes to their owning page.
import { capitalised } from "../lib/format";
import { Link, route, type RouteSpec, type RouteState } from "../lib/router";

function parentOf(spec?: RouteSpec | null): RouteSpec | undefined {
  switch (spec?.id) {
    case "people.person": return route("people");
    case "monitor.turn": return route("monitor.turns");
    case "planner.research-result": return route("planner.research");
    case "missions.detail": return route("missions");
    case "hive.board.forum": case "hive.board.thread": return route("hive.board");
    case "assistants.shared": case "assistants.routing": return route("assistants");
    default: return spec?.hidden && spec.id.startsWith("settings.") ? route("settings") : undefined;
  }
}

function parentLabel(parent: RouteSpec): string {
  return parent.id === "people" ? parent.title : parent.label;
}

export function crumbs(current: RouteState): string[] {
  const spec = current.route;
  if (!spec) return [];
  const trail = [spec.section];
  const parent = parentOf(spec);
  if (parent) {
    const label = parentLabel(parent);
    if (label !== spec.section) trail.push(label);
  }
  if (spec.tabs) {
    const label = current.params.key;
    if (label) trail.push(capitalised(label));
    const tab = spec.tabs.find(item => item.id === current.params.tab);
    trail.push(tab?.label ?? capitalised(current.params.tab ?? spec.label));
  } else {
    const leaf = spec.label === "Turn" && current.params.turn ? `Turn ${current.params.turn}` : spec.label;
    if (leaf !== spec.section) trail.push(leaf);
  }
  return trail.filter((label, index) => index === 0 || label !== trail[index - 1]);
}

export function Breadcrumb({ current }: { current: RouteState }) {
  const spec = current.route;
  const trail = crumbs(current);
  const parent = parentOf(spec);
  return <nav className="breadcrumb" aria-label="Breadcrumb">
    <ol>{trail.map((label, position) => {
      const last = position === trail.length - 1;
      return <li key={`${label}-${position}`}>
        {last ? <span aria-current="page">{label}</span>
          : parent && label === parentLabel(parent) ? <Link to={parent.path}>{label}</Link>
            : <span>{label}</span>}
      </li>;
    })}</ol>
  </nav>;
}
