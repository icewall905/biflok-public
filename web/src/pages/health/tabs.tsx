// The Health page shell (08 §8.2–8.3): route-driven tabs at /health and /health/:tab, the tab
// content container and the Hale chat panel toggle. HB-34/35 fill the remaining tab panels.
import { useEffect, useState } from "react";

import { APIError, type PageProps } from "../../lib/api";
import { hashParam, navigate, useRoute } from "../../lib/router";
import { Button, Card, EmptyState, Page, Tabs, type TabItem } from "../../ui";
import { HealthChatPanel, HEALTH_CHAT_ENDPOINT } from "./chat";
import { HealthDataTab } from "./data";
import { healthPath, HealthOverviewTab } from "./overview";
import { HealthPrinciplesTab } from "./principles";
import { HealthProfileTab } from "./profile";
import { HealthConnectionsTab } from "./connections";
import { HealthRoutinesTab } from "./routines";
import { HealthMemoryTab } from "./memory";
import { HealthActivityTab } from "./activity";
import { HealthJournalTab } from "./journal";

export type HealthTabId = "overview" | "profile" | "principles" | "data" | "routines" | "connections"
  | "memory" | "activity" | "journal";
export type HealthTab = { id: HealthTabId; label: string };

export const HEALTH_TABS: readonly HealthTab[] = [
  { id: "overview", label: "Overview" },
  { id: "profile", label: "Profile & targets" },
  { id: "principles", label: "Principles" },
  { id: "data", label: "My data" },
  { id: "routines", label: "Routines" },
  { id: "connections", label: "Connections" },
  { id: "memory", label: "Memory" },
  { id: "activity", label: "Activity" },
  { id: "journal", label: "Journal" },
];

export function healthTabPath(id: HealthTabId): string {
  return id === "overview" ? "/health" : `/health/${id}`;
}

export function healthTabItems(person?: string): TabItem[] {
  const query = person ? `?person=${encodeURIComponent(person)}` : "";
  return HEALTH_TABS.map(tab => ({ id: tab.id, label: tab.label, to: `${healthTabPath(tab.id)}${query}` }));
}

export type HealthPersonOption = { key: string; display_name: string };

export function HealthPersonPicker({ people, person, onChange }: {
  people: readonly HealthPersonOption[]; person: string; onChange: (value: string) => void;
}) {
  return <label className="field inline"><span className="field-label">Viewing person</span>
    <select aria-label="Viewing person" value={person} onChange={event => onChange(event.target.value)}>
      <option value="">Select a person…</option>{people.map(item => <option key={item.key} value={item.key}>{item.display_name}</option>)}
    </select></label>; }

export function healthTabFromRoute(routeId: string | undefined, param: string | undefined): HealthTabId {
  if (routeId === "health.overview") return "overview";
  return HEALTH_TABS.some(tab => tab.id === param) ? param as HealthTabId : "overview";
}

export function HealthPlaceholder({ tab }: { tab: HealthTab }) {
  return <Card title={tab.label}>
    <EmptyState title={`${tab.label} is not built yet`}>
      This health section arrives with the next update. Overview, Profile and chat are ready now.
    </EmptyState>
  </Card>;
}

function HealthTabContent({ tab, request, errors, person, admin }: { tab: HealthTabId } & PageProps & { person?: string; admin?: boolean }) {
  switch (tab) {
    case "overview": return <HealthOverviewTab request={request} errors={errors} person={person} />;
    case "profile": return <HealthProfileTab request={request} errors={errors} person={person} />;
    case "principles": return <HealthPrinciplesTab request={request} errors={errors} person={person} />;
    case "data": return <HealthDataTab request={request} errors={errors} person={person} />;
    case "routines": return <HealthRoutinesTab request={request} errors={errors} person={person} />;
    case "connections": return <HealthConnectionsTab request={request} errors={errors} person={person} admin={admin} />;
    case "memory": return <HealthMemoryTab request={request} errors={errors} person={person} />;
    case "activity": return <HealthActivityTab request={request} errors={errors} person={person} admin={admin} />;
    case "journal": return <HealthJournalTab request={request} errors={errors} person={person} />;
    default:
      // All health tabs are built.
      return <HealthPlaceholder tab={HEALTH_TABS.find(item => item.id === tab) ?? HEALTH_TABS[0]} />;
  }
}

export function HealthPage({ request, errors, admin = false }: PageProps & { admin?: boolean }) {
  const current = useRoute(), tab = healthTabFromRoute(current.route?.id, current.params.tab);
  const [chatChoice, setChatChoice] = useState<boolean | null>(null);
  const [chosen, setChosen] = useState(() => typeof location === "undefined" ? "" : hashParam("person") ?? "");
  const [own, setOwn] = useState(""), [people, setPeople] = useState<HealthPersonOption[]>([]);
  useEffect(() => {
    if (!admin) return;
    let active = true;
    const unauth = (error: unknown) => { if (active && error instanceof APIError && error.status === 401) errors(error); };
    void Promise.allSettled([request<{ person_key: string | null }>("/me"), request<HealthPersonOption[]>("/people")])
      .then(([me, list]) => { if (!active) return;
        if (me.status === "fulfilled") setOwn(me.value.person_key ?? ""); else unauth(me.reason);
        if (list.status === "fulfilled") setPeople(Array.isArray(list.value) ? list.value : []); else unauth(list.reason); });
    return () => { active = false; };
  }, [admin, request, errors]);
  const person = admin ? chosen || own : "", chatOpen = chatChoice ?? tab === "overview";
  const choose = (value: string) => { setChosen(value);
    navigate(`${healthTabPath(tab)}${value ? `?person=${encodeURIComponent(value)}` : ""}`, { replace: true }); };
  return <Page title="Health" blurb="Today's health, goals, routines and your chat with Hale."
    actions={<>{admin && <HealthPersonPicker people={people} person={person} onChange={choose} />}
      <Button variant="secondary" aria-expanded={chatOpen} aria-controls="health-chat-panel"
        onClick={() => setChatChoice(!chatOpen)}>{chatOpen ? "Hide chat" : "Chat with Hale"}</Button></>}>
    <Tabs tabs={healthTabItems(person)} active={tab} label="Health sections" />
    {chatOpen && <div id="health-chat-panel"><HealthChatPanel key={person} errors={errors}
      endpoint={healthPath(person, HEALTH_CHAT_ENDPOINT)} /></div>}
    <div id="health-tab-content"><HealthTabContent key={person} tab={tab} request={request} errors={errors} person={person} admin={admin} /></div>
  </Page>; }
