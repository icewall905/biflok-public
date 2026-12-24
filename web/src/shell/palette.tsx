// CommandPalette: ⌘K over every page, tab and settings section.
import { useEffect, useState } from "react";
import type React from "react";
import { navigate } from "../lib/router";
import type { PaletteEntry } from "./pages";

export function CommandPalette({ entries, onClose }: { entries: readonly PaletteEntry[]; onClose: () => void }) {
  const [term, setTerm] = useState("");
  const [index, setIndex] = useState(0);
  const query = term.trim().toLowerCase();
  const matches = entries.filter(entry =>
    `${entry.label} ${entry.hint} ${entry.group}`.toLowerCase().includes(query));
  useEffect(() => setIndex(0), [term]);
  function keys(event: React.KeyboardEvent) {
    if (event.key === "Escape") onClose();
    else if (event.key === "ArrowDown") { event.preventDefault(); setIndex(i => Math.min(matches.length - 1, i + 1)); }
    else if (event.key === "ArrowUp") { event.preventDefault(); setIndex(i => Math.max(0, i - 1)); }
    else if (event.key === "Enter" && matches[index]) { onClose(); navigate(matches[index].to); }
  }
  function pick(entry: PaletteEntry) {
    onClose();
    navigate(entry.to);
  }
  return <div className="palette-scrim" onMouseDown={onClose}>
    <div className="palette" role="dialog" aria-modal="true" aria-label="Go to page" onMouseDown={event => event.stopPropagation()}>
      <input autoFocus placeholder="Go to…" value={term} onChange={event => setTerm(event.target.value)} onKeyDown={keys}
        aria-controls="palette-list" aria-activedescendant={matches[index] ? `palette-${index}` : undefined} />
      <ul id="palette-list" role="listbox">
        {matches.map((entry, position) => <li key={entry.id} id={`palette-${position}`} role="option"
          aria-selected={position === index} onMouseEnter={() => setIndex(position)} onClick={() => pick(entry)}>
          <span className="palette-icon">{entry.icon}</span>
          <span><strong>{entry.label}</strong><small>{entry.hint}</small></span>
          <kbd>{entry.group}</kbd>
        </li>)}
        {matches.length === 0 && <li className="palette-empty">No page matches “{term}”.</li>}
      </ul>
    </div>
  </div>;
}
