// Assistants › Profiles: an evolving assistant's self — what it is made of, and every
// change to it.
//
// The designer page keeps one piece of this: the switch beside a profile's name that
// decides whether that profile is its written instructions or a self it rewrites. All the
// rest is here. The console reads and writes the same admin routes the assistant's own
// tools write through, so an operator sees the self the assistant is living with rather
// than a copy of it, and every change can be taken back.
import { useCallback, useEffect, useState } from "react";
import type { Request } from "../lib/api";
import { date } from "../lib/format";
import { Button, Card, ConfirmButton, EmptyState, Field, NumberField, SelectField, StatusMessage,
  TextField, Toggle, useAction } from "../ui";

export type Mode = "static" | "evolving";

/** One line of a self, as `/assistant-designer/{id}/self` hands it out (persona_self.Trait). */
export type Trait = {
  id: number;
  assistant_id: string;
  section: string;
  text: string;
  about_person: string | null;
  weight: number;
  source: string;
  valid_until: string | null;
};

/** One remembered change. A row change keeps the row on one side, a rewrite keeps a section. */
export type SelfEvent = {
  id: number;
  assistant_id: string;
  trait_id: number | null;
  action: "add" | "edit" | "retire" | "rewrite" | "revert";
  before: Record<string, unknown> | null;
  after: Record<string, unknown> | null;
  actor: string;
  reason: string | null;
  turn_id: number | null;
  at: string;
};

export type SelfView = { mode: Mode; traits: Trait[]; events: SelfEvent[] };

/** Somebody the house knows, as the console names them in a sentence. */
type Person = { key: string; display_name: string };

/** The ten sections in the order the prompt reads them, in the console's words. */
const sections = [
  ["identity", "Who it is"],
  ["voice", "How it speaks"],
  ["quirk", "Quirks"],
  ["like", "Things it likes"],
  ["dislike", "Things it dislikes"],
  ["opinion", "Opinions"],
  ["habit", "Habits"],
  ["backstory", "Its story so far"],
  ["relationship", "How it feels about people"],
  ["mood", "Lately"],
] as const;

const sectionLabel = (id: string) => sections.find(([value]) => value === id)?.[1] ?? id;

// The store's ceilings, from persona_vocab.SECTION_LIMITS. They are repeated so the console
// can say how full a section is before the server refuses the next trait, and they are small
// numbers that only ever grow with the store's own.
const perSection = 6;
const perAssistant = 40;
const perText = 300;

/** Where a trait came from, since an operator reads a seeded row differently from a told one. */
const sourceLabels: Record<string, string> = {
  seed: "From its old instructions",
  self: "It chose this",
  told: "Someone told it",
  reflection: "From a night's reflection",
  admin: "Written in the console",
};

/** The value an event kept about a row: a row change writes one, a rewrite writes a section. */
const wordsOf = (value: Record<string, unknown> | null | undefined): string =>
  typeof value?.text === "string" ? value.text : "";

/** Every line an event kept, for the section a rewrite replaced at once. */
const linesOf = (value: Record<string, unknown> | null | undefined): string => {
  const kept = value?.traits;
  if (!Array.isArray(kept)) return wordsOf(value);
  // Trait texts are sentences already, so they read on after each other with no joining mark.
  return kept.map(row => wordsOf(row as Record<string, unknown>)).filter(Boolean).join(" ");
};

/** Which part of the self an event was about. */
const sectionOf = (event: SelfEvent): string => {
  const kept = event.after ?? event.before;
  return typeof kept?.section === "string" ? sectionLabel(kept.section) : "";
};

/** Where the trait an event kept says it came from. */
const sourceOf = (event: SelfEvent): string => {
  const kept = event.after ?? event.before;
  if (!kept) return "";
  if (typeof kept.source === "string") return kept.source;
  const first = Array.isArray(kept.traits) ? (kept.traits[0] as Record<string, unknown>) : undefined;
  return typeof first?.source === "string" ? first.source : "";
};

/** Who made a change, in the words the timeline puts before it. */
function named(actor: string, naming: (key: string) => string): string {
  if (actor === "reflection") return "Reflection";
  if (actor === "seed") return "Seeding";
  if (actor.startsWith("admin:")) return `${naming(actor.slice(6))} in the console`;
  return naming(actor);
}

/** One change, as a person reading the timeline back would say it. */
function sentence(event: SelfEvent, naming: (key: string) => string): string {
  const name = named(event.actor, naming);
  const told = sourceOf(event) === "told";
  switch (event.action) {
    case "add":
      if (event.actor.startsWith("admin:") || event.actor === "seed" || event.actor === "reflection") {
        return `${name}: ${wordsOf(event.after)}`;
      }
      // Only a person's own words make a told change; anything else they were there for is
      // the assistant noticing something about itself.
      return told ? `${name} told it: ${wordsOf(event.after)}`
        : `${name} heard it: ${wordsOf(event.after)}`;
    case "edit":
      return `${name} changed it to: ${wordsOf(event.after)}`;
    case "retire":
      return `${name} dropped: ${wordsOf(event.before)}`;
    case "rewrite":
      return `${name} rewrote ${sectionOf(event).toLowerCase()}: ${linesOf(event.after)}`;
    default:
      return `${name} took a change back`;
  }
}

/** A trait's weight as a small bar, because the number alone says very little. */
function WeightBar({ weight }: { weight: number }) {
  const share = Math.round(Math.min(Math.max(weight, 0), 1) * 100);
  // The kit has no meter of its own; the voice page draws its share bars the same way.
  return <span role="progressbar" aria-label={`Weight ${share}%`} aria-valuemin={0} aria-valuemax={100}
    aria-valuenow={share} aria-valuetext={`${share}%`}
    style={{ display: "inline-block", width: 56, height: 6, borderRadius: 999, overflow: "hidden",
      background: "var(--line)", verticalAlign: "middle" }}>
    <span style={{ display: "block", width: `${share}%`, height: "100%", background: "var(--accent)" }} />
  </span>;
}

/** One read of an assistant's self, shared by the switch and the panel below it. */
export function useSelf(assistantId: string | undefined, request: Request,
  errors: (error: unknown) => void): {
  view?: SelfView;
  problem: string;
  reload: () => Promise<void>;
} {
  const [view, setView] = useState<SelfView>();
  const [problem, setProblem] = useState("");

  const load = useCallback(async () => {
    // A profile that is not saved yet has no self to read; the panel waits for it.
    if (!assistantId) { setView(undefined); setProblem(""); return; }
    try {
      setView(await request<SelfView>(`/assistant-designer/${encodeURIComponent(assistantId)}/self`));
      setProblem("");
    } catch (error) {
      if ((error as { status?: number }).status === 401) errors(error);
      else setProblem((error as Error).message);
    }
  }, [assistantId, request, errors]);

  useEffect(() => { void load(); }, [load]);
  return { view, problem, reload: load };
}

/** The switch beside a profile's name: a character written once, or one that grows.
 *
 * Evolving replaces the instructions in the prompt with a self the assistant rewrites, and
 * a self that is still empty is seeded once from those instructions — so the confirmation
 * says where the first traits come from before anything is written. Switching back to static
 * keeps the self for whenever it is switched on again.
 */
export function SelfModeSwitch({ assistantId, mode, problem, request, errors, onSwitched }: {
  assistantId: string;
  mode: Mode;
  problem?: string;
  request: Request;
  errors: (error: unknown) => void;
  onSwitched: () => void | Promise<void>;
}) {
  const [asking, setAsking] = useState(false);
  const [busy, setBusy] = useState(false);
  const [refused, setRefused] = useState("");

  async function switchTo(next: Mode) {
    setBusy(true);
    setRefused("");
    try {
      await request(`/assistant-designer/${encodeURIComponent(assistantId)}/self/mode`, { mode: next }, "PUT");
      setAsking(false);
      await onSwitched();
    } catch (error) {
      if ((error as { status?: number }).status === 401) errors(error);
      else setRefused((error as Error).message);
    } finally { setBusy(false); }
  }

  const shown = refused || problem;
  // The header holds the switch and, while it is asking, the sentence about seeding; the
  // grid keeps the question under the switch instead of stretching the profile's name.
  return <div style={{ display: "grid", gap: ".4rem", justifyItems: "end", maxWidth: "22rem" }}>
    <Toggle label="Evolving" checked={mode === "evolving"} disabled={busy}
      hint="Off keeps these instructions. On gives it a self it rewrites from what happens."
      onChange={evolving => evolving ? setAsking(true) : void switchTo("static")} />
    {asking && <div className="button-line" role="group">
      <span className="helper">It has nothing to be yet, so its self is seeded once from the
        instructions it answers with now.</span>
      <Button variant="primary" busy={busy} onClick={() => void switchTo("evolving")}>
        Seed it and turn evolving on</Button>
      <Button variant="link" disabled={busy} onClick={() => setAsking(false)}>Cancel</Button>
    </div>}
    {shown && <StatusMessage tone="error">{shown}</StatusMessage>}
  </div>;
}

/** One trait's own words and weight, edited where it is listed. */
function TraitEdit({ trait, path, request, onSaved, onCancel }: {
  trait: Trait;
  path: string;
  request: Request;
  onSaved: () => void;
  onCancel: () => void;
}) {
  const [text, setText] = useState(trait.text);
  const [weight, setWeight] = useState<number | null>(trait.weight);
  const save = useAction(() => {
    // Only what changed is sent: the store records an edit for every field it is given, and
    // a re-sent weight would fill the timeline with changes nobody made.
    const change: { text?: string; weight?: number } = {};
    if (text.trim() !== trait.text) change.text = text.trim();
    if (weight !== null && weight !== trait.weight) change.weight = weight;
    return request<Trait>(`${path}/traits/${trait.id}`, change, "PUT");
  });
  return <form className="me-rule-edit" onSubmit={event => {
    event.preventDefault();
    if (!text.trim()) return;
    void save.run().then(saved => { if (saved) onSaved(); });
  }}>
    <Field label="In its own words" hint={`${text.length} of ${perText} characters.`}>
      <textarea rows={2} required maxLength={perText} value={text} disabled={save.busy}
        onChange={event => setText(event.target.value)} />
    </Field>
    <NumberField label="Weight" value={weight} min={0} max={1} step={0.1} disabled={save.busy}
      hint="How much this matters to it, from 0 to 1." onChange={setWeight} />
    <div className="row-actions">
      <Button variant="primary" type="submit" busy={save.busy} disabled={!text.trim()}>Save</Button>
      <Button variant="secondary" disabled={save.busy} onClick={onCancel}>Cancel</Button>
    </div>
    {save.error && <StatusMessage tone="error">{save.error}</StatusMessage>}
  </form>;
}

/** An evolving assistant's self: its traits by section, and the timeline of what changed it. */
export function SelfPanel({ assistantId, view, request, errors, reload }: {
  assistantId: string;
  view: SelfView;
  request: Request;
  errors: (error: unknown) => void;
  reload: () => Promise<void>;
}) {
  const path = `/assistant-designer/${encodeURIComponent(assistantId)}/self`;
  const [people, setPeople] = useState<Person[]>([]);
  const [section, setSection] = useState<string>(sections[0][0]);
  const [about, setAbout] = useState("");
  const [text, setText] = useState("");
  const [weight, setWeight] = useState<number | null>(0.5);
  const [editing, setEditing] = useState<number>();
  const [busy, setBusy] = useState("");
  const [notice, setNotice] = useState("");
  // One answer per card: an operator who retires a trait, or takes a change back, reads what
  // happened beside the thing it happened to rather than at the top of the page.
  const [problem, setProblem] = useState("");
  const [timelineNotice, setTimelineNotice] = useState("");
  const [timelineProblem, setTimelineProblem] = useState("");

  useEffect(() => {
    // The self's actors and its relationships are person keys; the roster turns them into
    // names, and it is the same list the relationship picker offers.
    void request<Person[]>("/people").then(setPeople).catch(errors);
  }, [request, errors]);

  const naming = (key: string) => people.find(person => person.key === key)?.display_name
    ?? key.replace(/[-_]/g, " ").replace(/^./, first => first.toUpperCase());
  const locked = !!busy;
  const relationship = section === "relationship";
  const room = view.traits.filter(trait => trait.section === section).length;
  const canAdd = !!text.trim() && (!relationship || !!about);

  async function add() {
    if (!canAdd) return;
    setBusy("add");
    setNotice("");
    setProblem("");
    try {
      await request(`${path}/traits`, {
        section, text: text.trim(), about_person: relationship ? about : null, weight: weight ?? 0.5,
      });
      setText("");
      setNotice(`Kept under ${sectionLabel(section)}.`);
      await reload();
    } catch (error) {
      if ((error as { status?: number }).status === 401) errors(error);
      else setProblem((error as Error).message);
    } finally { setBusy(""); }
  }

  async function retire(trait: Trait) {
    setBusy(`retire-${trait.id}`);
    setNotice("");
    setProblem("");
    try {
      await request(`${path}/traits/${trait.id}`, {}, "DELETE");
      setNotice("Retired. It stays in the timeline, where it can be put back.");
      await reload();
    } catch (error) {
      if ((error as { status?: number }).status === 401) errors(error);
      else setProblem((error as Error).message);
    } finally { setBusy(""); }
  }

  async function revert(event: SelfEvent) {
    setBusy(`revert-${event.id}`);
    setTimelineNotice("");
    setTimelineProblem("");
    try {
      await request(`${path}/events/${event.id}/revert`, {}, "POST");
      setTimelineNotice("Taken back. The taking back is a change of its own, so it can be undone too.");
      await reload();
    } catch (error) {
      if ((error as { status?: number }).status === 401) errors(error);
      else setTimelineProblem((error as Error).message);
    } finally { setBusy(""); }
  }

  const row = (trait: Trait) => <li key={trait.id}>
    {editing === trait.id
      ? <TraitEdit trait={trait} path={path} request={request}
        onSaved={() => { setEditing(undefined); setNotice("Saved."); void reload(); }}
        onCancel={() => setEditing(undefined)} />
      : <>
        <p className="me-rule-text">{trait.text}</p>
        <p className="me-rule-meta">
          <span>{sourceLabels[trait.source] ?? trait.source}</span>
          {trait.about_person && <span>About {naming(trait.about_person)}</span>}
          <span><WeightBar weight={trait.weight} /> {Math.round(trait.weight * 100)}%</span>
          {trait.valid_until && <span>Until {date.format(new Date(trait.valid_until))}</span>}
        </p>
        <div className="row-actions">
          <Button variant="link" disabled={locked}
            onClick={() => { setNotice(""); setProblem(""); setEditing(trait.id); }}>Edit</Button>
          <ConfirmButton confirmLabel="Retire it" busy={busy === `retire-${trait.id}`} disabled={locked}
            onConfirm={() => void retire(trait)}>Retire</ConfirmButton>
        </div>
      </>}
  </li>;

  return <>
    <Card title="Self" appliesTo="Whole household"
      description="What this profile is made of now, by section, with how much each trait matters to it. Its own tools and each night's reflection change these lines; nothing here can change what it may do.">
      {notice && <StatusMessage tone="ok">{notice}</StatusMessage>}
      {problem && <StatusMessage tone="error">{problem}</StatusMessage>}
      <form className="people-fields" onSubmit={event => { event.preventDefault(); void add(); }}>
        <SelectField label="Which part of it" value={section} disabled={locked}
          options={sections.map(([value, label]) => ({ value, label }))}
          hint={`${room} of ${perSection} traits here.`}
          onChange={value => { setAbout(""); setSection(value); }} />
        {relationship && <SelectField label="About whom" value={about} disabled={locked}
          options={[{ value: "", label: "Someone in the house" },
            ...people.map(person => ({ value: person.key, label: person.display_name }))]}
          hint="A relationship names one person, and only that person hears it."
          onChange={setAbout} />}
        <TextField label="In its own words" value={text} maxLength={perText} disabled={locked}
          placeholder="You hate Mondays" hint="One short sentence, the way it would say it itself."
          onChange={setText} />
        <NumberField label="Weight" value={weight} min={0} max={1} step={0.1} disabled={locked}
          hint="0 barely colours a reply; 1 comes up often." onChange={setWeight} />
        <div className="button-line">
          <Button variant="primary" type="submit" busy={busy === "add"} disabled={locked || !canAdd}>
            Add trait</Button>
        </div>
      </form>
      <p className="helper">{view.traits.length} of {perAssistant} traits in all.</p>
      {!view.traits.length && <EmptyState title="Its self is empty">
        Switching it to evolving seeds its self from the instructions it used to answer with.
      </EmptyState>}
      {sections.map(([value, label]) => {
        const traits = view.traits.filter(trait => trait.section === value);
        if (!traits.length) return null;
        return <div key={value}>
          <h3 className="subheading">{label}</h3>
          <ul className="me-rule-list">{traits.map(row)}</ul>
        </div>;
      })}
    </Card>

    <Card title="What changed it" appliesTo="Whole household"
      description="Every change to its self, newest first. A change can be taken back, and the taking back is kept as a change of its own.">
      {!view.events.length && <EmptyState title="Nothing has changed it yet">
        A told trait, its own decision or a night's reflection appears here.
      </EmptyState>}
      {timelineNotice && <StatusMessage tone="ok">{timelineNotice}</StatusMessage>}
      {timelineProblem && <StatusMessage tone="error">{timelineProblem}</StatusMessage>}
      {!!view.events.length && <ul className="me-rule-list">{view.events.map(event => <li key={event.id}>
        <p className="me-rule-text">{sentence(event, naming)}</p>
        <p className="me-rule-meta">
          {sectionOf(event) && <span>{sectionOf(event)}</span>}
          <span>{date.format(new Date(event.at))}</span>
          {event.reason && event.action !== "revert" && <span>{event.reason}</span>}
        </p>
        <div className="row-actions">
          <ConfirmButton confirmLabel="Take it back" busy={busy === `revert-${event.id}`} disabled={locked}
            onConfirm={() => void revert(event)}>Revert</ConfirmButton>
        </div>
      </li>)}</ul>}
    </Card>
  </>;
}
