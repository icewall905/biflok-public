// The settings shell: four groups of sections, one search over section titles and field
// labels, and only the open section mounted.
import { routes, useRoute, type RouteSpec } from "../lib/router";
import type { User } from "../lib/types";
import type { ThemeId } from "../lib/themes";
import { Page, SectionNav, type NavGroup } from "../ui";
import { AppearanceSettings, keywords as appearanceKeywords } from "./appearance";
import { ConversationSettings, keywords as conversationKeywords } from "./conversation";
import { MemorySettings, keywords as memoryKeywords } from "./memory";
import { DesktopSettings, keywords as desktopKeywords } from "./desktop";
import { DeviceControlSettings, keywords as deviceKeywords } from "./device-control";
import { HistorySettings, keywords as historyKeywords } from "./history";
import { LocaleSettings, keywords as localeKeywords } from "./locale";
import { HomeAssistantSection, keywords as homeAssistantKeywords } from "./home-assistant";
import { AlertsSettings, keywords as alertKeywords } from "./household-alerts";
import { MatrixSettings, keywords as matrixKeywords } from "./matrix";
import { ModelsSettings, keywords as modelsKeywords } from "./models";
import { MusicSettings, keywords as musicKeywords } from "./music";
import { PromptsSettings, keywords as promptKeywords } from "./prompts";
import { SignInsSettings, keywords as signInKeywords } from "./sign-ins";
import { SpeechSettings, keywords as speechKeywords } from "./speech";
import { TokensSettings, keywords as tokenKeywords } from "./tokens";
import { ToolsSettings, keywords as toolKeywords } from "./tools";
import { VoiceSettings, keywords as voiceKeywords } from "./voice";
import { VoiceIdSettings, keywords as voiceIdKeywords } from "./voice-id";

/** The four groups of §2.4.3, each section named by the route it opens. */
export const settingsGroups: readonly { title: string; sections: readonly SettingsSection[] }[] = [
  { title: "AI", sections: [
    { id: "models", keywords: modelsKeywords },
    { id: "conversation", keywords: conversationKeywords },
    { id: "tools", keywords: toolKeywords },
    { id: "desktop", keywords: desktopKeywords },
    { id: "memory", keywords: memoryKeywords },
    { id: "prompts", keywords: promptKeywords },
    { id: "voice", keywords: voiceKeywords },
    { id: "speech", keywords: speechKeywords },
  ] },
  { title: "Home", sections: [
    { id: "appearance", keywords: appearanceKeywords },
    { id: "locale", keywords: localeKeywords },
    { id: "home-assistant", keywords: homeAssistantKeywords },
    { id: "voice-id", keywords: voiceIdKeywords },
    { id: "device-control", keywords: deviceKeywords },
    { id: "music", keywords: musicKeywords },
    { id: "household-alerts", keywords: alertKeywords },
  ] },
  { title: "Messaging", sections: [
    { id: "matrix", keywords: matrixKeywords },
  ] },
  { title: "Access", sections: [
    { id: "sign-ins", keywords: signInKeywords },
    { id: "tokens", keywords: tokenKeywords },
    { id: "history", keywords: historyKeywords },
  ] },
];

export type SettingsSection = { id: string; keywords: readonly string[] };
export type SettingsSectionId = string;

const allSections = settingsGroups.flatMap(group => group.sections);

/** The section the open route names, or the first one when Settings itself is open. */
export function activeSection(routeId: string | undefined): SettingsSectionId {
  const id = (routeId ?? "").replace(/^settings\./, "");
  return allSections.some(section => section.id === id) ? id : allSections[0].id;
}

/** The route a section opens; a section the route table does not carry yet is named by its id. */
const fallbacks: Record<string, RouteSpec> = {
  speech: { id: "settings.speech", path: "/settings/speech", area: "system", group: "System",
    section: "Settings", admin: true, hidden: true, label: "Speech", title: "Speech",
    blurb: "The services Chat listens with and answers with." },
};

function specFor(id: string): RouteSpec {
  const known = routes.find(spec => spec.id === `settings.${id}`);
  if (known) return known;
  const fallback = fallbacks[id];
  if (fallback) return fallback;
  const name = id.charAt(0).toUpperCase() + id.slice(1);
  return { id: `settings.${id}`, path: `/settings/${id}`, area: "system", group: "System", section: "Settings",
    admin: true, hidden: true, label: name, title: name, blurb: "" };
}

function navGroups(): NavGroup[] {
  return settingsGroups.map(group => ({
    title: group.title,
    sections: group.sections.map(section => {
      const spec = specFor(section.id);
      return { id: section.id, label: spec.label, to: spec.path, keywords: section.keywords };
    }),
  }));
}

export function Settings({ errors, user, theme, onTheme }: {
  errors: (error: unknown) => void;
  user: User;
  theme: ThemeId;
  onTheme: (id: ThemeId) => void;
}) {
  const current = useRoute();
  const active = activeSection(current.route?.id);
  const spec = specFor(active);
  return <div className="settings-layout">
    <SectionNav groups={navGroups()} active={active} label="Settings sections" searchLabel="Find a setting" />
    <div className="settings-content">
      <Page title={spec.title} blurb={spec.blurb}>
        <SectionBody id={active} user={user} errors={errors} theme={theme} onTheme={onTheme} />
      </Page>
    </div>
  </div>;
}

/** One section at a time: the open one loads its own data and the rest are not mounted. */
function SectionBody({ id, user, errors, theme, onTheme }: {
  id: SettingsSectionId;
  user: User;
  errors: (error: unknown) => void;
  theme: ThemeId;
  onTheme: (id: ThemeId) => void;
}) {
  switch (id) {
    case "appearance":
      return <AppearanceSettings theme={theme} onTheme={onTheme} />;
    case "models":
      return <ModelsSettings />;
    case "conversation":
      return <ConversationSettings />;
    case "tools":
      return <ToolsSettings errors={errors} />;
    case "desktop":
      return <DesktopSettings />;
    case "memory":
      return <MemorySettings />;
    case "prompts":
      return <PromptsSettings />;
    case "home-assistant":
      return <HomeAssistantSection />;
    case "voice-id":
      return <VoiceIdSettings />;
    case "device-control":
      return <DeviceControlSettings />;
    case "music":
      return <MusicSettings />;
    case "locale":
      return <LocaleSettings />;
    case "household-alerts":
      return <AlertsSettings />;
    case "matrix":
      return <MatrixSettings />;
    case "sign-ins":
      return <SignInsSettings />;
    case "tokens":
      return <TokensSettings user={user} />;
    case "voice":
      return <VoiceSettings />;
    case "speech":
      return <SpeechSettings />;
    case "history":
      return <HistorySettings />;
    default:
      return null;
  }
}
