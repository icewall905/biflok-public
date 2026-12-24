// Music Assistant: the player, the rooms music plays in, and the favourites the assistant offers.
import { useRef, useState } from "react";
import { api, query } from "../lib/api";
import { capitalised } from "../lib/format";
import type { MusicAssistantSettings, MusicFavorite, MusicFavoriteKind } from "../lib/types";
import { type Action, Button, Card, NumberField, SaveBar, SelectField, StatusMessage, TextField, Toggle,
  useAction, useSettingsForm } from "../ui";
import { LoadPanel, useLoaded } from "./loaded";

/** What the settings search matches, beyond the section title. */
export const keywords = ["music assistant", "player", "rooms", "favourites", "favorites", "volume",
  "endless mix", "library", "radio"];

export type MusicPlayer = {
  entity_id: string; name: string; state: string; group_members: string[]; volume_level: number | null;
};

export type MusicItem = { name: string; uri: string; kind: string };

export type MusicRoomRow = { key: number; room: string; player: string };

export const musicFavoriteKinds: MusicFavoriteKind[] = ["playlist", "radio", "artist", "album", "track"];

export const musicFavoriteKind = (item: MusicItem): MusicFavoriteKind => {
  const found = musicFavoriteKinds.find(candidate => candidate === item.kind);
  if (found) return found;
  const named = /^[a-z0-9_.:-]+:\/\/([a-z]+)\//.exec(item.uri)?.[1];
  return musicFavoriteKinds.find(candidate => candidate === named) ?? "playlist";
};

export const musicLibraryKinds = [
  { value: "playlists", label: "Playlists" },
  { value: "artists", label: "Artists" },
  { value: "radio", label: "Radio stations" },
] as const;

export type MusicLibraryKind = typeof musicLibraryKinds[number]["value"];

let musicRoomKey = 0;

export const musicRoomRow = (room = "", player = ""): MusicRoomRow => ({ key: ++musicRoomKey, room, player });

type MusicDraft = {
  saved: MusicAssistantSettings;
  enabled: boolean;
  player: string;
  radio: boolean;
  volume: string;
  rooms: MusicRoomRow[];
  favorites: MusicFavorite[];
};

type Overview = { music_assistant: MusicAssistantSettings };

function draftFrom(saved: MusicAssistantSettings): MusicDraft {
  return {
    saved,
    enabled: saved.enabled,
    player: saved.player ?? "",
    radio: saved.radio,
    volume: saved.volume === null ? "" : String(Math.round(saved.volume * 100)),
    rooms: Object.entries(saved.rooms).map(([room, player]) => musicRoomRow(room, player)),
    favorites: saved.favorites,
  };
}

export function MusicSettings() {
  const overview = useLoaded(async () => await api<Overview>("/settings"));
  const players = useAction(async () => (await api<{ players: MusicPlayer[] }>("/music/players")).players);
  if (overview.problem || !overview.value) {
    return <LoadPanel title="Music Assistant" problem={overview.problem} onRetry={overview.reload}
      description="The player music starts on, the rooms it plays in, and the favourites on offer." />;
  }
  return <MusicCard settings={overview.value.music_assistant} players={players} />;
}

function MusicCard({ settings, players }: { settings: MusicAssistantSettings; players: Action<MusicPlayer[]> }) {
  const form = useSettingsForm<MusicDraft>({
    load: async () => draftFrom((await api<Overview>("/settings")).music_assistant),
    save: async draft => {
      const mapped: Record<string, string> = {};
      for (const row of draft.rooms) {
        const room = row.room.trim();
        if (!room && !row.player) continue;
        if (!room) throw new Error("Every room needs a name.");
        if (!row.player) throw new Error(`Choose a player for “${room}”.`);
        if (mapped[room.toLowerCase()]) throw new Error(`“${room}” is mapped more than once. Remove the duplicate row.`);
        mapped[room.toLowerCase()] = row.player;
      }
      let volume: number | null = null;
      const percentage = draft.volume.trim();
      if (percentage) {
        const amount = Number(percentage);
        if (!Number.isInteger(amount) || amount < 0 || amount > 100) {
          throw new Error("The default volume must be a whole percentage between 0 and 100, or empty.");
        }
        volume = amount / 100;
      }
      return draftFrom(await api<MusicAssistantSettings>("/settings/music-assistant", {
        enabled: draft.enabled, player: draft.player || null, rooms: mapped, favorites: draft.favorites,
        radio: draft.radio, volume,
      }, "PUT"));
    },
    initial: draftFrom(settings),
    leaveMessage: "You have unsaved music settings. Leave them?",
  });
  const draft = form.draft;
  const options = [{ value: "", label: "No player" },
    ...(players.result ?? []).map(player => ({ value: player.entity_id, label: player.name }))];
  const [term, setTerm] = useState("");
  const search = useAction(async () => (await api<{ items: MusicItem[] }>(`/music/search${query({ q: term.trim() })}`)).items);
  const [libraryKind, setLibraryKind] = useState<MusicLibraryKind | "">("");
  const wanted = useRef<MusicLibraryKind | "">("");
  const library = useAction(async () => (await api<{ items: MusicItem[] }>(
    `/music/library${query({ kind: wanted.current })}`)).items);

  const editRoom = (key: number, patch: Partial<MusicRoomRow>) =>
    form.set(current => ({ ...current, rooms: current.rooms.map(row => row.key === key ? { ...row, ...patch } : row) }));

  function addRoom() {
    const used = new Set(draft.rooms.map(row => row.player));
    const free = players.result?.find(candidate => !used.has(candidate.entity_id))?.entity_id ?? "";
    form.set(current => ({ ...current, rooms: [...current.rooms, musicRoomRow("", free)] }));
  }

  function add(item: MusicItem) {
    if (draft.favorites.some(favorite => favorite.uri === item.uri)) return;
    const favorite = { name: item.name.trim().slice(0, 128), uri: item.uri, kind: musicFavoriteKind(item) };
    form.set(current => ({ ...current, favorites: [...current.favorites, favorite] }));
  }

  function choices(items: MusicItem[], empty: string) {
    if (!items.length) return <p className="helper">{empty}</p>;
    return <ul className="revision-list">
      {items.map(item => <li key={item.uri}>
        <span>{item.name}</span>
        <span className="revision-meta">{capitalised(item.kind)}</span>
        <Button variant="secondary" disabled={form.saving} onClick={() => add(item)}>
          {`Add ${item.name}`}
        </Button>
      </li>)}
    </ul>;
  }

  return <Card title="Music Assistant" appliesTo="Whole household"
    description="How music plays through Music Assistant: the player, the rooms, and what the assistant offers.">
    <form onSubmit={event => { event.preventDefault(); void form.save(); }}>
      <Toggle label="Play music through Music Assistant" checked={draft.enabled}
        onChange={enabled => form.set({ enabled })} hint="Off, a music request is answered without a player." />
      <div className="button-line">
        <Button variant="secondary" busy={players.busy} onClick={() => void players.run()}>
          {players.result ? "Reload the players" : "Load the players"}
        </Button>
        <SelectField label="Whole-house player" value={draft.player} options={options}
          onChange={player => form.set({ player })}
          hint={players.result
            ? `${players.result.length} ${players.result.length === 1 ? "player" : "players"} reported by Home Assistant.`
            : "Load the players Home Assistant reports."} />
      </div>
      {players.error && <StatusMessage tone="error">{players.error}</StatusMessage>}
      <Toggle label="Endless mix" checked={draft.radio} onChange={radio => form.set({ radio })}
        hint="An endless mix carries on with similar music when the queue runs dry." />
      <NumberField label="Default volume in percent" min={0} max={100} step={1}
        value={draft.volume === "" ? null : Number(draft.volume)}
        onChange={volume => form.set({ volume: volume === null ? "" : String(volume) })}
        hint="Empty keeps whatever the player is set to." />
      <h3 className="subheading">Rooms</h3>
      <p className="helper">
        A room name is what the assistant hears, such as “kitchen”. Each room plays on one Home Assistant
        media player.
      </p>
      {draft.rooms.length ? <div className="table-wrap">
        <table className="target-table">
          <thead><tr>
            <th scope="col">Room</th>
            <th scope="col">Player</th>
            <th scope="col" className="target-action">Remove</th>
          </tr></thead>
          <tbody>
            {draft.rooms.map((row, index) => <tr key={row.key}>
              <td data-label="Room"><input value={row.room} maxLength={40} aria-label={`Name of room ${index + 1}`}
                onChange={event => editRoom(row.key, { room: event.target.value })} /></td>
              <td data-label="Player"><SelectField label={<span className="visually-hidden">Player</span>}
                value={row.player} options={[{ value: "", label: "Choose a player" }, ...options.slice(1)]}
                onChange={player => editRoom(row.key, { player })} /></td>
              <td><Button variant="secondary" onClick={() =>
                form.set(current => ({ ...current, rooms: current.rooms.filter(other => other.key !== row.key) }))}>
                {`Remove the room ${row.room.trim() || `row ${index + 1}`}`}
              </Button></td>
            </tr>)}
          </tbody>
        </table>
      </div> : <p className="helper">No rooms are mapped yet.</p>}
      <div className="button-line">
        <Button variant="secondary" disabled={draft.rooms.length >= 32} onClick={addRoom}>Add a room</Button>
      </div>
      <h3 className="subheading">Favourites</h3>
      <p className="helper">Favourites are what the assistant offers when someone asks for music.</p>
      {draft.favorites.length ? <ul className="revision-list">
        {draft.favorites.map(favorite => <li key={favorite.uri}>
          <span>{favorite.name}</span>
          <span className="revision-meta">{capitalised(favorite.kind)}</span>
          <Button variant="secondary" onClick={() => form.set(current => ({
            ...current, favorites: current.favorites.filter(other => other.uri !== favorite.uri),
          }))}>{`Remove ${favorite.name}`}</Button>
        </li>)}
      </ul> : <p className="helper">No favourites are saved yet.</p>}
      <TextField label="Search the music library" value={term} maxLength={120}
        placeholder="At least two characters" onChange={setTerm} />
      <div className="button-line">
        <Button variant="secondary" busy={search.busy} disabled={term.trim().length < 2}
          onClick={() => void search.run()}>Search</Button>
      </div>
      {search.error && <StatusMessage tone="error">{search.error}</StatusMessage>}
      {search.result && choices(search.result, `Nothing matched “${term.trim()}”.`)}
      <SelectField label="Browse the library" value={libraryKind}
        options={[{ value: "", label: "Choose a collection" }, ...musicLibraryKinds]}
        onChange={kind => {
          setLibraryKind(kind as MusicLibraryKind | "");
          wanted.current = kind as MusicLibraryKind | "";
          if (kind) void library.run();
        }}
        hint="Playlists, artists and radio stations your Music Assistant server holds." />
      {library.busy && <p className="helper" role="status">Loading the library…</p>}
      {library.error && <StatusMessage tone="error">{library.error}</StatusMessage>}
      {library.result && choices(library.result, "That collection is empty.")}
      <SaveBar saving={form.saving} dirty={form.dirty} onSave={() => void form.save()} onDiscard={form.discard}
        status={form.status} error={form.error} at={draft.saved.updated_at} by={draft.saved.updated_by} />
    </form>
  </Card>;
}
