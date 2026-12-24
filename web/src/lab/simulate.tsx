// Lab › Simulate a room: judge the next test turn as if it were heard at a satellite, with the
// television or music on and a speaker the room did or did not recognise. One turn only.
import { useState } from "react";
import { Badge, Button, Card, SelectField, TextField, Toggle } from "../ui";

export type Simulation = {
  satellite_id?: string;
  area_id?: string;
  media?: { kind: "tv" | "music" | "none"; title?: string };
  speaker_status?: "recognized" | "probable" | "unknown";
};

type Draft = {
  satellite: string;
  area: string;
  tv: boolean;
  music: boolean;
  title: string;
  speaker: "" | "recognized" | "probable" | "unknown";
};

const emptyDraft: Draft = { satellite: "assist_satellite.office", area: "office", tv: false, music: false, title: "",
  speaker: "" };

const speakers = [
  { value: "", label: "As the lab's own speaker" },
  { value: "recognized", label: "Recognised" },
  { value: "probable", label: "Probably recognised" },
  { value: "unknown", label: "Not recognised" },
];

/** The body the server takes, from what the form holds. */
export function simulationFrom(draft: Draft): Simulation {
  const kind = draft.tv ? "tv" : draft.music ? "music" : "none";
  return {
    satellite_id: draft.satellite.trim() || undefined,
    area_id: draft.area.trim() || undefined,
    media: { kind, title: kind !== "none" && draft.title.trim() ? draft.title.trim() : undefined },
    speaker_status: draft.speaker || undefined,
  };
}

/** One line that says what the room was told, for the turn's badge. */
export function describeSimulation(simulation: Simulation): string {
  const parts = [simulation.area_id || simulation.satellite_id || "a satellite"];
  if (simulation.media?.kind === "tv") parts.push(`TV playing${simulation.media.title ? ` “${simulation.media.title}”` : ""}`);
  if (simulation.media?.kind === "music") parts.push(`music playing${simulation.media.title ? ` “${simulation.media.title}”` : ""}`);
  if (simulation.speaker_status) parts.push(`speaker ${simulation.speaker_status === "recognized" ? "recognised"
    : simulation.speaker_status === "probable" ? "probably recognised" : "not recognised"}`);
  return parts.join(" · ");
}

export function SimulateRoom({ armed, onArm, disabled }: {
  armed: Simulation | null;
  onArm: (simulation: Simulation | null) => void;
  disabled?: boolean;
}) {
  const [open, setOpen] = useState(false);
  const [draft, setDraft] = useState(emptyDraft);
  const set = (change: Partial<Draft>) => setDraft(current => ({ ...current, ...change }));
  return <Card title="Simulate a room" description="Judge the next test turn as if a satellite heard it. The noise gate
    runs as it would in that room, and the simulation is used for that one turn only."
    actions={<>
      {armed && <Badge tone="accent">Next turn: {describeSimulation(armed)}</Badge>}
      <Button variant="secondary" aria-expanded={open} onClick={() => setOpen(!open)}>
        {open ? "Hide" : "Set up a room"}</Button>
    </>}>
    {open && <form onSubmit={event => { event.preventDefault(); onArm(simulationFrom(draft)); }}>
      <TextField label="Satellite" value={draft.satellite} maxLength={255} spellCheck={false}
        onChange={satellite => set({ satellite })} hint="The satellite entity the turn is heard at." />
      <TextField label="Area" value={draft.area} maxLength={128} spellCheck={false}
        onChange={area => set({ area })} hint="The Home Assistant area the satellite is in." />
      <Toggle label="TV is playing" checked={draft.tv} onChange={tv => set({ tv, music: tv ? false : draft.music })} />
      <Toggle label="Music is playing" checked={draft.music} onChange={music => set({ music, tv: music ? false : draft.tv })} />
      {(draft.tv || draft.music) && <TextField label="What is playing" value={draft.title} maxLength={200}
        onChange={title => set({ title })} hint="Optional. A title lets the gate match song words or a film." />}
      <SelectField label="Speaker" value={draft.speaker} options={speakers}
        onChange={speaker => set({ speaker: speaker as Draft["speaker"] })} />
      <div className="button-line">
        <Button variant="primary" type="submit" disabled={disabled}>Use for the next turn</Button>
        {armed && <Button variant="secondary" onClick={() => onArm(null)}>Cancel the simulation</Button>}
      </div>
    </form>}
  </Card>;
}
