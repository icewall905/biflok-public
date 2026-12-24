// The gate word lists and name fixes a routing draft carries (plan P30, server N17).
// Each list extends the built-in words rather than replacing them, and the draft sends them
// through the same compare and publish flow as the experts and capabilities beside them.
import { useState } from "react";
import type { RoutingCapability, RoutingExpert } from "../lib/types";
import { Field, StatusMessage } from "../ui";

export type NameAlias = { heard: string; spoken: string };
export type GateWords = {
  standalone: string[];
  reactions: string[];
  not_for_me: string[];
  catchphrases: string[];
  aliases: NameAlias[];
};

export type Definition = {
  experts: Record<string, RoutingExpert>;
  capabilities: Record<string, RoutingCapability>;
  words?: GateWords;
};

export type Snapshot = { id: number; definition: Definition };

export const emptyWords = (): GateWords => ({
  standalone: [], reactions: [], not_for_me: [], catchphrases: [], aliases: [],
});

/** Whatever the draft or an imported file holds, as the editor can render it. */
export function wordsOf(definition: Definition): GateWords {
  const words = definition.words ?? emptyWords();
  return {
    standalone: words.standalone ?? [],
    reactions: words.reactions ?? [],
    not_for_me: words.not_for_me ?? [],
    catchphrases: words.catchphrases ?? [],
    aliases: words.aliases ?? [],
  };
}

export function withWords(definition: Definition): Definition {
  return { ...definition, words: wordsOf(definition) };
}

const lists = [
  { key: "standalone", label: "Standalone words",
    hint: "Words that are never a request, even alone." },
  { key: "reactions", label: "Reactions",
    hint: "Reactions and exclamations that are not for the assistant." },
  { key: "not_for_me", label: "Not for the assistant",
    hint: "Ways a person takes the turn back." },
  { key: "catchphrases", label: "TV catch-phrases",
    hint: "Phrases that only a TV or radio says." },
] as const;

const aliasHint = "Names the transcription mangles → how the household says them.";

export const listLabels: Record<string, string> = Object.fromEntries(
  lists.map(list => [list.key, list.label]));

/** The four word lists and the name fixes, as one entry per line. */
export function WordLists({ words, onChange }: {
  words: GateWords;
  onChange: (words: GateWords) => void;
}) {
  // The name fixes keep their own text, so a line being typed stays half-written.
  const [aliases, setAliases] = useState(() => words.aliases.map(alias =>
    `${alias.heard} → ${alias.spoken}`).join("\n"));
  const [unreadable, setUnreadable] = useState("");

  function readAliases(text: string) {
    setAliases(text);
    const pairs: NameAlias[] = [];
    let problem = "";
    for (const line of text.split("\n")) {
      if (!line.trim()) continue;
      const parts = line.split(/→|->|=>|=/).map(part => part.trim());
      if (parts.length !== 2 || !parts[0] || !parts[1]) {
        problem = "Write each name as heard → spoken, on one line.";
        continue;
      }
      pairs.push({ heard: parts[0], spoken: parts[1] });
    }
    setUnreadable(problem);
    // The pairs that did read stay in the draft; the line that did not stays on screen.
    onChange({ ...words, aliases: pairs });
  }

  return <>
    <div className="routing-draft-fields">
      {lists.map(list => <Field key={list.key} label={list.label} hint={list.hint}>
        <textarea rows={3} value={words[list.key].join("\n")}
          onChange={event => onChange({ ...words, [list.key]: event.target.value.split("\n") })} />
      </Field>)}
      <Field label="Name fixes" className="routing-prompt" hint={aliasHint}>
        <textarea rows={3} value={aliases} placeholder="lord hugo → hugo"
          onChange={event => readAliases(event.target.value)} />
      </Field>
    </div>
    {unreadable && <StatusMessage tone="error">{unreadable}</StatusMessage>}
  </>;
}
