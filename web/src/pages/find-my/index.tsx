// Tracker: where the people who share with you are, on a map, and who you share your own
// location with. The location itself comes from the Biflok Android app; the browser never reports it.
import { useCallback, useEffect, useRef, useState } from "react";
import type * as Leaflet from "leaflet";
import "leaflet/dist/leaflet.css";
import { APIError, type PageProps } from "../../lib/api";
import {
  ageLabel, initial, isStale, mapPoints, orderPeople, personSummary, toggleViewer,
  type FindPerson, type FindResponse, type HomeZone, type LocationResponse, type LocationSettings,
} from "../../lib/find-my-view";
import { Badge, Button, Card, Checkbox, EmptyState, Page, SaveBar, StatusMessage, Toggle, useSettingsForm } from "../../ui";

const REFRESH_MS = 60_000;
const TILES = "https://tile.openstreetmap.org/{z}/{x}/{y}.png";
const ATTRIBUTION = '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap contributors</a>';
const NOT_LINKED = "Your sign-in is not linked to a household person, so there is no location to share or see. " +
  "Ask an administrator to link it under People.";

type Focus = { key: string; seq: number } | null;
type Drawn = { marker: Leaflet.Marker; accuracy: Leaflet.Circle | null; iconKey: string };

const escapeHtml = (value: string) => value.replace(/[&<>"']/g, char =>
  ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[char] ?? char);

/** Leaflet's code loads on first use, so it stays out of the console's main bundle. */
let leafletModule: Promise<typeof Leaflet> | undefined;
function loadLeaflet(): Promise<typeof Leaflet> {
  leafletModule ??= import("leaflet")
    .then(module => (module as unknown as { default?: typeof Leaflet }).default ?? module);
  return leafletModule;
}

function FindMap({ people, home, focus, now }: {
  people: FindPerson[];
  home: HomeZone | null;
  focus: Focus;
  now: number;
}) {
  const element = useRef<HTMLDivElement>(null);
  const map = useRef<Leaflet.Map>(null);
  const layer = useRef<Leaflet.LayerGroup>(null);
  const leaflet = useRef<typeof Leaflet>(null);
  const fitted = useRef("");
  const drawn = useRef(new Map<string, Drawn>());
  const homeZone = useRef<Leaflet.Circle>(null);
  const [ready, setReady] = useState(false);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    let active = true;
    loadLeaflet().then(L => {
      if (!active || !element.current) return;
      leaflet.current = L;
      const created = L.map(element.current, { zoomControl: true, worldCopyJump: true }).setView([20, 0], 2);
      L.tileLayer(TILES, { maxZoom: 19, attribution: ATTRIBUTION }).addTo(created);
      layer.current = L.layerGroup().addTo(created);
      map.current = created;
      setReady(true);
    }).catch(() => { if (active) setFailed(true); });
    return () => {
      active = false;
      map.current?.remove();
      map.current = null;
      layer.current = null;
      drawn.current.clear();
      homeZone.current = null;
      fitted.current = "";
    };
  }, []);

  // Layers stay keyed by person and are updated in place, so a refresh keeps an open popup open.
  useEffect(() => {
    const L = leaflet.current;
    const target = map.current;
    const group = layer.current;
    if (!ready || !L || !target || !group) return;
    if (home) {
      if (homeZone.current) homeZone.current.setLatLng([home.lat, home.lon]).setRadius(home.radius_m);
      else homeZone.current = L.circle([home.lat, home.lon], { radius: home.radius_m, className: "find-my-home-zone",
        interactive: false }).addTo(group);
    } else if (homeZone.current) {
      group.removeLayer(homeZone.current);
      homeZone.current = null;
    }
    const seen = new Set<string>();
    for (const person of people) {
      seen.add(person.key);
      const at: [number, number] = [person.lat, person.lon];
      const className = `find-my-marker${person.self ? " self" : ""}${isStale(person.recorded_at, now) ? " stale" : ""}`;
      const iconKey = `${className}|${initial(person.name)}`;
      const popup = `<strong>${escapeHtml(person.name)}</strong><br>${escapeHtml(personSummary(person, now))}`;
      const icon = () => L.divIcon({
        className, html: `<span aria-hidden="true">${escapeHtml(initial(person.name))}</span>`,
        iconSize: [34, 38], iconAnchor: [17, 19], popupAnchor: [0, -18],
      });
      let entry = drawn.current.get(person.key);
      if (!entry) {
        entry = {
          marker: L.marker(at, { icon: icon(), title: person.name, alt: person.name, keyboard: true })
            .bindPopup(popup).addTo(group),
          accuracy: null, iconKey,
        };
        drawn.current.set(person.key, entry);
      } else {
        entry.marker.setLatLng(at);
        if (entry.iconKey !== iconKey) { entry.marker.setIcon(icon()); entry.iconKey = iconKey; }
        entry.marker.setPopupContent(popup);
      }
      if (person.accuracy_m) {
        if (entry.accuracy) entry.accuracy.setLatLng(at).setRadius(person.accuracy_m);
        else entry.accuracy = L.circle(at, { radius: person.accuracy_m, className: "find-my-accuracy",
          interactive: false }).addTo(group);
      } else if (entry.accuracy) {
        group.removeLayer(entry.accuracy);
        entry.accuracy = null;
      }
    }
    for (const [key, entry] of drawn.current) {
      if (seen.has(key)) continue;
      group.removeLayer(entry.marker);
      if (entry.accuracy) group.removeLayer(entry.accuracy);
      drawn.current.delete(key);
    }
    // Fit when who is on the map changes, not on every refresh: a refresh keeps the view you panned to.
    const signature = people.map(person => person.key).sort().join(",") + (home ? "|home" : "");
    if (signature === fitted.current) return;
    fitted.current = signature;
    const points = mapPoints(people, home);
    if (points.length === 1) target.setView(points[0], 15);
    else if (points.length > 1) target.fitBounds(L.latLngBounds(points), { padding: [40, 40], maxZoom: 16 });
  }, [ready, people, home, now]);

  // Pan only when a person is picked: a refresh must not pull the view back to the last pick.
  const latest = useRef(people);
  latest.current = people;
  useEffect(() => {
    const person = focus && latest.current.find(candidate => candidate.key === focus.key);
    if (!person || !map.current) return;
    map.current.setView([person.lat, person.lon], Math.max(map.current.getZoom(), 15));
    drawn.current.get(person.key)?.marker.openPopup();
  }, [focus, ready]);

  return <div className="find-my-map-frame">
    <div ref={element} className="find-my-map" role="region" aria-label="Map of the people sharing their location" />
    {failed && <StatusMessage tone="error">The map could not load. The list still shows where everyone is.</StatusMessage>}
  </div>;
}

function PeopleList({ people, now, onPick }: { people: FindPerson[]; now: number; onPick: (key: string) => void }) {
  return <ul className="find-my-list">
    {people.map(person => <li key={person.key}>
      <button type="button" className="find-my-person" onClick={() => onPick(person.key)}
        aria-label={`Show ${person.name} on the map`}>
        <span className={`find-my-hex${person.self ? " self" : ""}`} aria-hidden="true">{initial(person.name)}</span>
        <span className="find-my-person-text">
          <strong>{person.name}{person.self && <> <Badge tone="accent">You</Badge></>}</strong>
          <span className="helper">{personSummary(person, now) || ageLabel(person.recorded_at, now)}</span>
        </span>
      </button>
    </li>)}
  </ul>;
}

function SharingCard({ request, initialValue, onSaved, now }: {
  request: PageProps["request"];
  initialValue: LocationResponse;
  onSaved: (next: LocationResponse) => void;
  now: number;
}) {
  const [response, setResponse] = useState(initialValue);
  const form = useSettingsForm<LocationSettings>({
    load: async () => initialValue.settings,
    save: async draft => {
      const next = await request<LocationResponse>("/me/location/settings", draft, "PUT");
      setResponse(next);
      onSaved(next);
      return next.settings;
    },
    initial: initialValue.settings,
    leaveMessage: "Your location sharing changes are not saved. Leave anyway?",
  });
  const { draft, set } = form;
  const last = response.last;
  return <Card title="Sharing" appliesTo="You"
    description="Who may know where you are. Each use is a separate choice, and nothing is stored until sharing is on.">
    <StatusMessage tone="info">Your location comes from the Biflok app on your Android phone, which reports it
      at the interval you pick there. This browser never reports where you are.</StatusMessage>
    <div className="find-my-switches">
      <Toggle label="Share my location" checked={draft.sharing} onChange={sharing => set({ sharing })}
        hint="Turning this off stops the phone and deletes the stored location. Biflok keeps only the newest point, no history." />
      <Toggle label="Let my assistants know where I am" checked={draft.share_assistant} disabled={!draft.sharing}
        onChange={share_assistant => set({ share_assistant })}
        hint="Only in your own conversations on a trusted, personal channel; never on a shared speaker." />
      <Toggle label="Share with Home Assistant" checked={draft.share_ha} disabled={!draft.sharing}
        onChange={share_ha => set({ share_ha })}
        hint="Appears in Home Assistant as a device tracker from the Biflok integration." />
    </div>
    <fieldset className="find-my-viewers" disabled={!draft.sharing}>
      <legend>Show me on their Tracker page</legend>
      {response.people.length
        ? response.people.map(person => <Checkbox key={person.key} label={person.name}
          checked={draft.viewers.includes(person.key)}
          onChange={on => set(current => ({ ...current,
            viewers: toggleViewer(current.viewers, person.key, on, response.people) }))} />)
        : <p className="helper">There is nobody else in the household to share with yet.</p>}
    </fieldset>
    <p className="helper">
      {last
        ? <>Last location from your phone: <time dateTime={last.recorded_at}>{ageLabel(last.recorded_at, now)}</time>.</>
        : draft.sharing || response.settings.sharing
          ? "Your phone has not reported a location yet. Open the Biflok app and turn on location sharing there."
          : "No location is stored for you."}
    </p>
    <SaveBar saving={form.saving} dirty={form.dirty} onSave={() => void form.save()} onDiscard={form.discard}
      status={form.status} error={form.error} />
  </Card>;
}

export function FindMyPage({ request, errors }: PageProps) {
  const [find, setFind] = useState<FindResponse>();
  const [location, setLocation] = useState<LocationResponse>();
  const [notLinked, setNotLinked] = useState(false);
  const [problem, setProblem] = useState("");
  const [loading, setLoading] = useState(false);
  const [now, setNow] = useState(() => Date.now());
  const [focus, setFocus] = useState<Focus>(null);
  const inFlight = useRef<AbortController>(null);

  const handle = useCallback((error: unknown) => {
    if ((error as Error)?.name === "AbortError") return;
    if (error instanceof APIError && error.status === 404) setNotLinked(true);
    else if (error instanceof APIError && error.status === 401) errors(error);
    else setProblem((error as Error).message);
  }, [errors]);

  const refresh = useCallback(async () => {
    inFlight.current?.abort();
    const controller = new AbortController();
    inFlight.current = controller;
    setLoading(true);
    try {
      const next = await request<FindResponse>("/me/find", undefined, undefined, { signal: controller.signal });
      setFind({ people: orderPeople(next.people ?? []), home: next.home ?? null });
      setProblem("");
      setNow(Date.now());
    } catch (error) {
      handle(error);
    } finally {
      if (inFlight.current === controller) setLoading(false);
    }
  }, [request, handle]);

  useEffect(() => {
    const controller = new AbortController();
    request<LocationResponse>("/me/location", undefined, undefined, { signal: controller.signal })
      .then(setLocation).catch(handle);
    return () => controller.abort();
  }, [request, handle]);

  useEffect(() => {
    void refresh();
    const tick = () => { if (document.visibilityState === "visible") void refresh(); };
    const timer = window.setInterval(tick, REFRESH_MS);
    document.addEventListener("visibilitychange", tick);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", tick);
      inFlight.current?.abort();
    };
  }, [refresh]);

  const pick = useCallback((key: string) => setFocus(current => ({ key, seq: (current?.seq ?? 0) + 1 })), []);
  const people = find?.people ?? [];

  return <Page title="Tracker" className="find-my-page"
    blurb="Where the people who share their location with you are, and who can see you."
    actions={!notLinked && <Button busy={loading} onClick={() => void refresh()}>{loading ? "Refreshing…" : "Refresh"}</Button>}>
    {notLinked
      ? <EmptyState title="No person linked to this sign-in">{NOT_LINKED}</EmptyState>
      : <>
        {problem && <StatusMessage tone="error">{problem}</StatusMessage>}
        <Card title="People" description="Updated every minute while this page is open. Select a person to show them on the map.">
          {!find
            ? <p className="helper">Loading…</p>
            : people.length
              ? <div className="find-my-layout">
                <FindMap people={people} home={find.home} focus={focus} now={now} />
                <PeopleList people={people} now={now} onPick={pick} />
              </div>
              : <EmptyState title="Nobody is sharing their location with you">
                When someone turns on location sharing in the Biflok app and picks you, they appear here.
                Turn on your own sharing below to see yourself on the map.
              </EmptyState>}
        </Card>
        {location && <SharingCard request={request} initialValue={location} now={now}
          onSaved={next => { setLocation(next); void refresh(); }} />}
      </>}
  </Page>;
}
