// Readable tool results for the bee pages: lists of items with their facts, whatever the tool returned.
import { useState } from "react";
import type { ReactNode } from "react";

import { itemFacts, itemTitle, resultView, type ToolRead } from "../../lib/bee-console";
import { Button, StatusMessage } from "../../ui";

type Item = Record<string, unknown>;

export function ItemRow({ item, action, compact = false }: { item: Item; action?: ReactNode; compact?: boolean }) {
  const facts = itemFacts(item, compact ? 3 : 6);
  const link = typeof item.url === "string" && /^https?:\/\//.test(item.url) ? item.url : null;
  return <li className="bee-item">
    <div className="bee-item-body">
      <p className="bee-item-title">{link ? <a href={link} target="_blank" rel="noreferrer noopener">{itemTitle(item)}</a>
        : itemTitle(item)}</p>
      {facts.length > 0 && <p className="bee-item-facts">{facts.map(([name, text]) =>
        <span key={name}><span className="quiet">{name}</span> {text}</span>)}</p>}
    </div>
    {action && <div className="bee-item-action">{action}</div>}
  </li>;
}

export function ItemList({ items, limit = 8, empty = "Nothing here.", action, compact }: {
  items: Item[];
  limit?: number;
  empty?: ReactNode;
  action?: (item: Item) => ReactNode;
  compact?: boolean;
}) {
  const [all, setAll] = useState(false);
  if (!items.length) return <p className="quiet">{empty}</p>;
  const shown = all ? items : items.slice(0, limit);
  return <>
    <ul className="bee-items" role="list">{shown.map((item, index) =>
      <ItemRow key={index} item={item} action={action?.(item)} compact={compact} />)}</ul>
    {items.length > limit && <button type="button" className="link" onClick={() => setAll(!all)}>
      {all ? "Show fewer" : `Show all ${items.length}`}</button>}
  </>;
}

/** Any tool result: its lists, its loose facts and its note. */
export function ResultView({ data, empty, action, limit }: {
  data: Record<string, unknown> | null | undefined;
  empty?: ReactNode;
  action?: (item: Item) => ReactNode;
  limit?: number;
}) {
  const view = resultView(data ?? undefined);
  if (!view.sections.length && !view.facts.length) {
    return <p className="quiet">{view.note ?? empty ?? "Nothing to show."}</p>;
  }
  return <div className="bee-result">
    {view.facts.length > 0 && <dl className="facts">{view.facts.map(([name, text]) =>
      <div key={name}><dt>{name}</dt><dd>{text}</dd></div>)}</dl>}
    {view.sections.map(section => <div key={section.label} className="bee-result-section">
      {view.sections.length > 1 && <h4>{section.label}</h4>}
      <ItemList items={section.items} action={action} limit={limit} />
    </div>)}
    {view.note && <p className="quiet fine">{view.note}</p>}
  </div>;
}

/** A panel body for one tool read: loading, a problem with retry, or the result. */
export function ReadBody({ read, empty, action, limit, render }: {
  read: ToolRead;
  empty?: ReactNode;
  action?: (item: Item) => ReactNode;
  limit?: number;
  render?: (data: Record<string, unknown>) => ReactNode;
}) {
  if (read.loading && !read.data) return <p className="quiet" role="status">Loading…</p>;
  if (read.problem) return <div className="bee-problem"><StatusMessage tone="warn">{read.problem}</StatusMessage>
    <Button variant="link" onClick={read.reload}>Try again</Button></div>;
  if (!read.data) return <p className="quiet">{empty ?? "Nothing to show."}</p>;
  return render ? <>{render(read.data)}</> : <ResultView data={read.data} empty={empty} action={action} limit={limit} />;
}
