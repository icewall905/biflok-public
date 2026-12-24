// Voice ID: the speech backend Biflok reads voices from, the token for its API, and the Home
// Assistant device whose enrollment sensor the Voice ID page follows.
import { APIError, api } from "../lib/api";
import { Link } from "../lib/router";
import { voiceId } from "../lib/voice-id";
import type { VoiceIdApi, VoiceIdDevice, VoiceIdSettings as StoredVoiceId, VoiceIdSettingsUpdate } from "../lib/voice-id";
import { Badge, Button, Card, Checkbox, SaveBar, SecretField, SelectField, StatusMessage, TestResult,
  TextField, useAction, useSettingsForm } from "../ui";
import { useLoaded } from "./loaded";

/** What the settings search matches, beyond the section title. */
export const keywords = ["speaker id", "voice id", "speaker backend", "backend token", "assist speaker id",
  "enrollment device", "voiceprint", "samples", "recognition"];

/** The stored section as it reads before the server answers. */
const noSettings: StoredVoiceId = { backend_url: null, has_token: false, device_id: null,
  updated_at: null, updated_by: null };

type Draft = {
  /** What the server holds, so the card can show who saved it and whether a token is stored. */
  saved: StoredVoiceId;
  url: string;
  token: string;
  deviceId: string;
  clearToken: boolean;
};

function draftOf(saved: StoredVoiceId): Draft {
  return { saved, url: saved.backend_url ?? "", token: "", deviceId: saved.device_id ?? "", clearToken: false };
}

/** A blank token keeps the stored one; the clear switch, or "", removes it. */
function connectionBody(draft: Draft): VoiceIdSettingsUpdate {
  const typed = draft.token.trim();
  return { backend_url: draft.url.trim(), device_id: draft.deviceId || null,
    ...(draft.clearToken ? { token: "" } : typed ? { token: typed } : {}) };
}

export function VoiceIdSettings() {
  const voice = voiceId(api);
  const devices = useLoaded(async () => {
    try {
      return { ...(await voice.devices()), needsHomeAssistant: false };
    } catch (error) {
      if (error instanceof APIError && error.status === 409 &&
          error.message === "Save the Home Assistant URL and access token first.") {
        return { devices: [], needsHomeAssistant: true };
      }
      throw error;
    }
  });
  if (devices.problem && !devices.value) {
    // The device list needs Home Assistant; the address and token can still be saved without it.
    return <ConnectionCard voice={voice} devices={[]} problem={devices.problem} onRetry={devices.reload} />;
  }
  return <ConnectionCard voice={voice} devices={devices.value?.devices ?? []} problem=""
    loading={!devices.value} needsHomeAssistant={devices.value?.needsHomeAssistant} onRetry={devices.reload} />;
}

function ConnectionCard({ voice, devices, problem, loading, needsHomeAssistant, onRetry }: {
  voice: VoiceIdApi;
  devices: VoiceIdDevice[];
  problem: string;
  loading?: boolean;
  needsHomeAssistant?: boolean;
  onRetry: () => void;
}) {
  const form = useSettingsForm<Draft>({
    load: async () => draftOf(await voice.settings()),
    save: async draft => draftOf(await voice.saveSettings(connectionBody(draft))),
    initial: draftOf(noSettings),
    leaveMessage: "The Voice ID connection is not saved. Leave this page?",
  });
  const test = useAction(voice.test);
  const draft = form.draft;
  const stored = draft.saved.has_token;
  const connected = Boolean(draft.saved.backend_url && stored);
  const options = [{ value: "", label: loading ? "Loading the devices…" : "Choose a device" },
    ...devices.map(device => ({ value: device.id, label: device.name }))];
  return <Card title="Connection" appliesTo="Whole household"
    description="The address and token of the speech backend that holds the voiceprints, and the Home Assistant device that records the samples.">
    {!connected && !form.dirty && form.status === "" && <StatusMessage tone="info">
      Nothing is connected yet. Save the backend address and token here first; People › Voice ID stays empty until then.
    </StatusMessage>}
    <form onSubmit={event => { event.preventDefault(); void form.save(); }}>
      <TextField label="Backend address" value={draft.url} maxLength={2048} placeholder="http://speaker-id.local:10351"
        hint="The speaker-ID API this server reaches, with no trailing slash."
        onChange={url => form.set({ url })} />
      <SecretField label={<>Backend token {stored && <Badge tone="ok">saved</Badge>}</>} value={draft.token}
        stored={stored} disabled={draft.clearToken} onChange={token => form.set({ token })}
        hint="The bearer token from the speaker-ID add-on's configuration. Leave it blank to keep the stored one; it is never shown again." />
      {stored && <Checkbox label="Remove the stored token" checked={draft.clearToken}
        onChange={clearToken => form.set({ clearToken, token: "" })} />}
      <SelectField label="Speaker ID device" value={draft.deviceId} options={options}
        hint="The Assist Speaker ID device whose enrollment sensor the Voice ID page follows."
        onChange={deviceId => form.set({ deviceId })} />
      {problem && <>
        <StatusMessage tone="error">{problem}</StatusMessage>
        <div className="button-line"><Button onClick={onRetry}>Try again</Button></div>
      </>}
      {needsHomeAssistant && <StatusMessage tone="info">
        Connect <Link to="/settings/home-assistant">Home Assistant</Link> to list Speaker ID devices.
      </StatusMessage>}
      {!problem && !loading && !needsHomeAssistant && !devices.length && <StatusMessage tone="warn">
        Home Assistant lists no device with Speaker ID entities. Install the Assist Speaker ID integration first.
      </StatusMessage>}
      <SaveBar saving={form.saving} dirty={form.dirty} onSave={() => void form.save()} onDiscard={form.discard}
        status={form.status} error={form.error} at={draft.saved.updated_at} by={draft.saved.updated_by}>
        <Button variant="secondary" busy={test.busy} onClick={() => void test.run()}>Test</Button>
      </SaveBar>
      <p className="helper">Test reads the saved connection, so save first.</p>
      {test.error && <StatusMessage tone="error">{test.error}</StatusMessage>}
      {test.result && <>
        <TestResult result={{ ok: test.result.backend.ok, message: backendWord(test.result.backend) }} />
        <TestResult result={{ ok: test.result.home_assistant.ok,
          message: test.result.home_assistant.ok
            ? "Home Assistant answered the Speaker ID service."
            : `Home Assistant did not answer: ${test.result.home_assistant.error ?? "no reason given"}.` }} />
      </>}
      <p className="helper">
        Recording and managing voices happens on <Link to="/people/voice-id">People › Voice ID</Link>.
      </p>
    </form>
  </Card>;
}

/** What a backend answer means in one line; the counts the backend leaves out are left out. */
function backendWord(backend: { ok: boolean; version?: string | null; speakers?: number | null;
  error?: string | null }): string {
  if (!backend.ok) return `The backend did not answer: ${backend.error ?? "no reason given"}.`;
  const version = backend.version ? `, version ${backend.version}` : "";
  const speakers = typeof backend.speakers === "number" && Number.isFinite(backend.speakers)
    ? backend.speakers : undefined;
  const voices = speakers === undefined
    ? "" : `, ${speakers} ${speakers === 1 ? "voice" : "voices"}`;
  return `The backend answered${version}${voices}.`;
}
