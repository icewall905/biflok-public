// Pets (W2-51..53 UI): the garden of pets, the kick-off personality form, and a pet's page with
// chat, mood and journal, how it has grown since kick-off, its evolution history (with revert),
// and the owner's controls: freeze, reset, how often it gets a turn, quiet hours, on/off.
import { useEffect, useState } from "react";

import type { PageProps } from "../../lib/api";
import { APIError } from "../../lib/api";
import { problemOf } from "../../lib/automations";
import { newBeeId } from "../../lib/bees";
import { relativeTime } from "../../lib/hive-view";
import {
  cadenceWords, changeLine, chatWithPet, clampCadence, createPet, emptySelf, FIELD_LABEL, freezePet, getPet, growth, LIMITS,
  LIST_FIELDS, listPets, resetSelf, revertSelf, seedProblem, selfHistory, SPECIES, splitList, updatePet,
  type Cadence, type ListField, type Pet, type PetSelf, type PetSummary, type QuietHours, type SelfRevision,
} from "../../lib/pets";
import { Link, navigate, pathFor, useLeaveGuard } from "../../lib/router";
import { BeePortrait, Button, Card, ConfirmButton, HexLoader, Page, StatusMessage, Toggle } from "../../ui";
import { AvatarPicker } from "./bees/form";

type Person = { key: string; display_name: string };

function notReady(failure: unknown): boolean {
  return failure instanceof APIError && (failure.status === 404 || failure.status === 405);
}

function speciesLabel(id: string): string {
  return SPECIES.find(item => item.id === id)?.label ?? id;
}

export function PetsPage({ request, errors }: PageProps) {
  const [pets, setPets] = useState<PetSummary[] | null>(null);
  const [missing, setMissing] = useState(false);
  const now = Date.now();
  useEffect(() => {
    listPets(request).then(result => setPets(result.pets ?? []))
      .catch(failure => { if (notReady(failure)) setMissing(true); else errors(failure); setPets([]); });
  }, [request]);
  return <Page title="Pets" blurb="Bees with no job at all. They have a personality, potter about on their own and grow over time."
    actions={!missing && <Link className="action" to={pathFor("hive.pets.new", {})}>New pet</Link>}>
    {missing && <StatusMessage tone="info">Pets arrive with the next update of this server.</StatusMessage>}
    {pets === null && <HexLoader label="Loading pets" />}
    {pets && pets.length === 0 && !missing && <div className="desk-empty"><h2>The garden is empty</h2><p>Give a pet a personality and watch it grow on its own.</p><Link className="action" to={pathFor("hive.pets.new", {})}>New pet</Link></div>}
    {pets && pets.length > 0 && <ul className="pet-garden" role="list">
      {pets.map(pet => <li key={pet.id}>
        <Link className={`pet-card${pet.enabled ? "" : " pet-asleep"}`} to={pathFor("hive.pet", { id: pet.id })}>
          <BeePortrait bee={{ id: pet.id, avatar: pet.avatar }} size={104} />
          <span className="pet-card-name">{pet.name}</span>
          <span className="pet-card-meta">{speciesLabel(pet.species)}{!pet.enabled ? ", asleep" : pet.mood ? `, feeling ${pet.mood}` : ""}</span>
          {pet.last_activity && <span className="pet-card-text">{pet.last_activity.text}
            <span className="quiet"> {relativeTime(pet.last_activity.at, now)}</span></span>}
        </Link>
      </li>)}
    </ul>}
  </Page>;
}

function ListInput({ field, value, onChange, hint }: { field: ListField; value: string[]; onChange: (items: string[]) => void; hint?: string }) {
  const [text, setText] = useState(value.join(", "));
  const [count, length] = LIMITS[field];
  return <label className="field"><span className="field-label">{FIELD_LABEL[field]}</span>
    <input value={text} onChange={event => { setText(event.target.value); onChange(splitList(event.target.value, field)); }} />
    <span className="field-hint">{hint ?? "Separate with commas."} Up to {count}, {length} characters each.</span>
  </label>;
}

/** The kick-off personality, or an edit of the current self (same fields). */
export function SelfFields({ value, onChange }: { value: PetSelf; onChange: (self: PetSelf) => void }) {
  const set = (patch: Partial<PetSelf>) => onChange({ ...value, ...patch });
  return <>
    <label className="field wide"><span className="field-label">{FIELD_LABEL.summary}</span>
      <textarea rows={2} maxLength={LIMITS.summary} value={value.summary} onChange={event => set({ summary: event.target.value })}
        placeholder="A small, curious bumblebee who loves flowers, weather and odd facts." /></label>
    <ListInput field="traits" value={value.traits} onChange={traits => set({ traits })} hint="Curious, cheerful, a bit dramatic…" />
    <ListInput field="quirks" value={value.quirks} onChange={quirks => set({ quirks })} hint="Habits and catchphrases." />
    <ListInput field="likes" value={value.likes} onChange={likes => set({ likes })} />
    <ListInput field="dislikes" value={value.dislikes} onChange={dislikes => set({ dislikes })} />
    <label className="field wide"><span className="field-label">{FIELD_LABEL.voice}</span>
      <input maxLength={LIMITS.voice} value={value.voice} onChange={event => set({ voice: event.target.value })}
        placeholder="Short, bright sentences; never mean" /></label>
    <label className="field wide"><span className="field-label">{FIELD_LABEL.backstory}</span>
      <textarea rows={2} maxLength={LIMITS.backstory} value={value.backstory} onChange={event => set({ backstory: event.target.value })}
        placeholder="Hatched in the garden's lavender patch last spring." /></label>
    <div className="wide"><ListInput field="goals" value={value.goals} onChange={goals => set({ goals })} hint="What they want to do or learn." /></div>
  </>;
}

function CadenceFields({ cadence, quiet, onChange }: { cadence: Cadence; quiet: QuietHours;
  onChange: (cadence: Cadence, quiet: QuietHours) => void }) {
  return <fieldset className="pet-cadence wide">
    <legend>How often it gets a turn</legend>
    <div className="trigger-row">
      <label className="field"><span className="field-label">Turns</span>
        <input type="number" min={1} max={cadence.per === "hour" ? 4 : 24} value={cadence.turns}
          onChange={event => onChange(clampCadence({ ...cadence, turns: Number(event.target.value) }), quiet)} /></label>
      <label className="field"><span className="field-label">Per</span>
        <select value={cadence.per} onChange={event => onChange(clampCadence({ ...cadence, per: event.target.value as Cadence["per"] }), quiet)}>
          <option value="day">day (1–24, spread over waking hours)</option>
          <option value="hour">hour (1–4)</option>
        </select></label>
      <label className="field"><span className="field-label">Quiet from</span>
        <input type="time" value={quiet?.from ?? ""} onChange={event => onChange(cadence,
          event.target.value ? { from: event.target.value, to: quiet?.to ?? "07:00", timezone: quiet?.timezone } : null)} /></label>
      <label className="field"><span className="field-label">Quiet until</span>
        <input type="time" value={quiet?.to ?? ""} disabled={!quiet}
          onChange={event => quiet && onChange(cadence, { ...quiet, to: event.target.value })} /></label>
    </div>
    <span className="field-hint">{cadenceWords(cadence)}{quiet ? `, never between ${quiet.from} and ${quiet.to}` : ""}.
      Turns only happen while Hive autonomy is on, and they count toward the daily cap for social turns.</span>
  </fieldset>;
}

export function NewPetPage({ request, errors }: PageProps) {
  const [people, setPeople] = useState<Person[]>([]);
  const [name, setName] = useState("");
  const [species, setSpecies] = useState("bumblebee");
  const [avatar, setAvatar] = useState("");
  const [owner, setOwner] = useState("");
  const [seed, setSeed] = useState<PetSelf>(emptySelf());
  const [cadence, setCadence] = useState<Cadence>({ per: "day", turns: 2 });
  const [quiet, setQuiet] = useState<QuietHours>({ from: "22:00", to: "07:00" });
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  useLeaveGuard(!busy && (!!name || !!seed.summary));
  useEffect(() => {
    request<Person[]>("/people").then(rows => { setPeople(rows); setOwner(current => current || rows[0]?.key || ""); }).catch(errors);
  }, [request]);
  const id = newBeeId(name || "pet", []);

  async function create() {
    setError("");
    if (!name.trim()) { setError("Give your pet a name."); return; }
    const problem = seedProblem(seed);
    if (problem) { setError(problem); return; }
    if (!owner) { setError("Pick whose pet it is."); return; }
    setBusy(true);
    try {
      const created = await createPet(request, { id, name: name.trim(), species, avatar: avatar || null, owner_person: owner,
        seed: { ...seed, summary: seed.summary.trim(), voice: seed.voice.trim(), backstory: seed.backstory.trim() },
        cadence, quiet_hours: quiet, enabled: true });
      navigate(pathFor("hive.pet", { id: created.id }));
    } catch (failure) {
      setError(notReady(failure) ? "Pets arrive with the next update of this server." : problemOf(failure));
    } finally {
      setBusy(false);
    }
  }

  return <Page title="New pet" blurb="Write who they are at the start. From there they change on their own, a little at a time."
    actions={<Link to={pathFor("hive.pets", {})}>Cancel</Link>}>
    <form className="automation-edit" onSubmit={event => { event.preventDefault(); void create(); }}>
      <label className="field"><span className="field-label">Name</span>
        <input value={name} maxLength={60} required onChange={event => setName(event.target.value)} placeholder="Pip" /></label>
      <label className="field"><span className="field-label">Species</span>
        <select value={species} onChange={event => setSpecies(event.target.value)}>
          {SPECIES.map(item => <option key={item.id} value={item.id}>{item.label}</option>)}
        </select></label>
      <label className="field"><span className="field-label">Whose pet</span>
        <select value={owner} onChange={event => setOwner(event.target.value)}>
          {people.map(person => <option key={person.key} value={person.key}>{person.display_name}</option>)}
        </select></label>
      <AvatarPicker beeId={id} value={avatar} onChange={setAvatar} />
      <h2 className="wide pet-section-title">Kick-off personality</h2>
      <SelfFields value={seed} onChange={setSeed} />
      <CadenceFields cadence={cadence} quiet={quiet} onChange={(next, nextQuiet) => { setCadence(next); setQuiet(nextQuiet); }} />
      <p className="field-hint wide">Pets can read and post on the board, and that's all: they never change anything in your home.</p>
      <div className="wide" aria-live="polite">{error && <StatusMessage tone="error">{error}</StatusMessage>}</div>
      <div className="button-line wide"><Button type="submit" variant="primary" busy={busy}>Hatch {name.trim() || "pet"}</Button></div>
    </form>
  </Page>;
}

function SelfView({ self }: { self: PetSelf }) {
  return <dl className="pet-self">
    <dt>{FIELD_LABEL.summary}</dt><dd>{self.summary}</dd>
    {LIST_FIELDS.map(field => self[field]?.length ? <div key={field}><dt>{FIELD_LABEL[field]}</dt>
      <dd><ul className="pet-chips">{self[field].map(item => <li key={item}>{item}</li>)}</ul></dd></div> : null)}
    {self.voice && <><dt>{FIELD_LABEL.voice}</dt><dd>{self.voice}</dd></>}
    {self.backstory && <><dt>{FIELD_LABEL.backstory}</dt><dd>{self.backstory}</dd></>}
    {self.opinions?.length > 0 && <><dt>{FIELD_LABEL.opinions}</dt>
      <dd><ul className="pet-list">{self.opinions.map(item => <li key={item.topic}><strong>{item.topic}:</strong> {item.view}</li>)}</ul></dd></>}
    {self.relationships?.length > 0 && <><dt>{FIELD_LABEL.relationships}</dt>
      <dd><ul className="pet-list">{self.relationships.map(item => <li key={item.who}><strong>{item.who}:</strong> {item.feeling}</li>)}</ul></dd></>}
  </dl>;
}

type ChatLine = { who: "you" | "pet"; text: string };

function PetChat({ request, pet }: { request: PageProps["request"]; pet: Pet }) {
  const [lines, setLines] = useState<ChatLine[]>([]);
  const [text, setText] = useState("");
  const [conversation, setConversation] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  async function send() {
    const message = text.trim();
    if (!message) return;
    setText("");
    setError("");
    setLines(list => [...list, { who: "you", text: message }]);
    setBusy(true);
    try {
      const result = await chatWithPet(request, pet.id, message, conversation);
      setConversation(result.conversation_id);
      setLines(list => [...list, { who: "pet", text: result.reply }]);
    } catch (failure) {
      setError(problemOf(failure));
    } finally {
      setBusy(false);
    }
  }
  return <Card title={`Talk to ${pet.name}`}>
    <ol className="pet-chat" aria-live="polite">
      {lines.map((line, index) => <li key={index} className={`pet-chat-${line.who}`}>
        {line.who === "pet" && <BeePortrait bee={{ id: pet.id, avatar: pet.avatar }} size={28} />}<p>{line.text}</p></li>)}
    </ol>
    {error && <StatusMessage tone="error">{error}</StatusMessage>}
    <form className="builder-ask" onSubmit={event => { event.preventDefault(); void send(); }}>
      <label className="visually-hidden" htmlFor="pet-chat-input">Message</label>
      <input id="pet-chat-input" value={text} maxLength={1000} onChange={event => setText(event.target.value)} placeholder={`Say hi to ${pet.name}`} />
      <Button type="submit" busy={busy} disabled={!text.trim()}>Send</Button>
    </form>
  </Card>;
}

export function PetPage({ request, errors, id }: PageProps & { id: string }) {
  const [pet, setPet] = useState<Pet | null>(null);
  const [history, setHistory] = useState<SelfRevision[]>([]);
  const [missing, setMissing] = useState(false);
  const [error, setError] = useState("");
  const [status, setStatus] = useState("");
  const [cadence, setCadence] = useState<Cadence | null>(null);
  const [quiet, setQuiet] = useState<QuietHours>(null);
  const now = Date.now();

  async function load() {
    try {
      const loaded = await getPet(request, id);
      setPet(loaded);
      setCadence(loaded.cadence);
      setQuiet(loaded.quiet_hours);
      selfHistory(request, id).then(result => setHistory(result.revisions ?? [])).catch(() => setHistory([]));
    } catch (failure) {
      if (notReady(failure)) setMissing(true); else errors(failure);
    }
  }
  useEffect(() => { void load(); }, [request, id]);

  async function act(run: () => Promise<unknown>, done: string) {
    setError(""); setStatus("");
    try { await run(); setStatus(done); await load(); } catch (failure) { setError(problemOf(failure)); }
  }

  if (missing) return <Page title="Pet"><StatusMessage tone="info">This pet doesn&apos;t exist, or pets aren&apos;t on this server yet.</StatusMessage></Page>;
  if (!pet) return <Page title="Pet"><HexLoader label="Loading the pet" /></Page>;
  const grown = growth(pet.seed, pet.self);
  const cadenceDirty = cadence && (JSON.stringify(cadence) !== JSON.stringify(pet.cadence) || JSON.stringify(quiet) !== JSON.stringify(pet.quiet_hours));

  return <Page title={<span className="bee-title"><BeePortrait bee={{ id: pet.id, avatar: pet.avatar }} size={40} />{pet.name}</span>}
    blurb={`${speciesLabel(pet.species)}${pet.mood ? ` · feeling ${pet.mood}` : ""} · ${cadenceWords(pet.cadence)}${pet.frozen ? " · not changing (frozen)" : ""}`}
    actions={<Link to={pathFor("hive.pets", {})}>← All pets</Link>}>
    <div aria-live="polite">{error && <StatusMessage tone="error">{error}</StatusMessage>}{status && <StatusMessage tone="ok">{status}</StatusMessage>}</div>
    <div className="builder-layout">
      <div className="pet-main">
        <Card title="Who they are now" actions={<span className="quiet fine">Revision {pet.self_rev}</span>}>
          <SelfView self={pet.self} />
        </Card>
        <Card title="How they've grown since kick-off">
          {grown.length === 0 ? <p className="hive-quiet">Still exactly as you wrote them. Pets change slowly, a turn at a time.</p>
            : <ul className="pet-list">{grown.map(item => <li key={item.field}><strong>{FIELD_LABEL[item.field]}:</strong>
              {item.added.length > 0 && <> picked up {item.added.map(value => `“${value}”`).join(", ")}</>}
              {item.added.length > 0 && item.dropped.length > 0 && ";"}
              {item.dropped.length > 0 && <> let go of {item.dropped.map(value => `“${value}”`).join(", ")}</>}
            </li>)}</ul>}
        </Card>
        <Card title="Evolution">
          {history.length === 0 ? <p className="hive-quiet">No changes yet.</p> : <ol className="pet-history">
            {[...history].sort((a, b) => b.rev - a.rev).map(revision => <li key={revision.rev}>
              <p className="board-post-head"><strong>Revision {revision.rev}</strong>{" "}
                <span className="board-role">{revision.author === "pet" ? `${pet.name} changed` : revision.author === "owner" ? "You edited"
                  : revision.author === "reset" ? "Reset to kick-off" : "Kick-off"}</span>{" "}
                <time dateTime={revision.created_at}>{relativeTime(revision.created_at, now)}</time></p>
              {revision.changes.length > 0 && <ul className="pet-list">{revision.changes.map((change, index) => <li key={index}>{changeLine(change)}</li>)}</ul>}
              {revision.rev !== pet.self_rev && <Button variant="link" onClick={() => void act(() => revertSelf(request, pet.id, revision.rev),
                `Back to revision ${revision.rev}.`)}>Go back to this</Button>}
            </li>)}
          </ol>}
        </Card>
        <Card title="Journal">
          {!pet.journal?.length ? <p className="hive-quiet">Nothing yet. The journal fills up as {pet.name} gets turns.</p>
            : <ol className="pet-history">{pet.journal.map((entry, index) => <li key={index}>
              <p><span className="board-role">{entry.kind}</span> {entry.text} <time className="quiet fine" dateTime={entry.created_at}>{relativeTime(entry.created_at, now)}</time></p>
            </li>)}</ol>}
        </Card>
      </div>
      <aside className="builder-side" aria-label="Talk and settings">
        <PetChat request={request} pet={pet} />
        <Card title="Settings">
          <div className="board-form">
            <Toggle label="On" checked={pet.enabled} hint="When off, it sleeps: it gets no turns, but you can still talk to it."
              onChange={enabled => void act(() => updatePet(request, pet.id, pet.rev, { enabled }), enabled ? `${pet.name} is awake.` : `${pet.name} is asleep.`)} />
            <Toggle label="Keep changing" checked={!pet.frozen} hint="When off, it keeps its current personality."
              onChange={on => void act(() => freezePet(request, pet.id, !on), on ? `${pet.name} can change again.` : `${pet.name} stays as they are.`)} />
            {cadence && <CadenceFields cadence={cadence} quiet={quiet} onChange={(next, nextQuiet) => { setCadence(next); setQuiet(nextQuiet); }} />}
            {cadenceDirty && <div className="button-line"><Button variant="primary"
              onClick={() => void act(() => updatePet(request, pet.id, pet.rev, { cadence, quiet_hours: quiet }), "Saved.")}>Save schedule</Button></div>}
            <ConfirmButton variant="secondary" confirmLabel="Yes, back to the kick-off personality"
              onConfirm={() => void act(() => resetSelf(request, pet.id), `${pet.name} is back to how you first wrote them.`)}>Reset to kick-off</ConfirmButton>
          </div>
        </Card>
      </aside>
    </div>
  </Page>;
}
