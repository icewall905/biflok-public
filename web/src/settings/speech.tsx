// Speech: the two services Chat listens with and answers with, the voice it speaks in, and a test
// that reaches both. Every field here is the C1 speech section; nothing else reads it.
import { api } from "../lib/api";
import { Badge, Button, Card, Checkbox, SaveBar, SecretField, SelectField, StatusMessage, TestResult, TextField,
  Toggle, useAction, useSettingsForm } from "../ui";

/** What the settings search matches, beyond the section title. */
export const keywords = ["speech", "stt", "tts", "transcribe", "transcription", "voice", "voices", "omnivoice",
  "whisper", "microphone", "spoken replies", "text to speech", "speech to text"];

/** One probed service. Both speech backends answer in this shape. */
type Probe = { id: string; label: string; state: "up" | "degraded" | "down" | "off";
  latency_ms: number | null; detail: string | null; checked_at: string };

/** The stored section as the public route reads it: the key is never handed back, only whether one is. */
type Public = {
  stt_url?: string;
  stt_model?: string | null;
  stt_language?: string | null;
  tts_url?: string;
  tts_model?: string;
  tts_voice?: string;
  tts_format?: string;
  enabled?: boolean;
  has_api_key?: boolean;
  api_key?: string | null;
  updated_at?: string | null;
  updated_by?: string | null;
};

type Stored = {
  stt_url: string;
  stt_model: string | null;
  stt_language: string | null;
  tts_url: string;
  tts_model: string;
  tts_voice: string;
  tts_format: string;
  enabled: boolean;
  has_api_key: boolean;
  updated_at: string | null;
  updated_by: string | null;
};

/** The defaults of C1, which a card shows until the server answers. */
function read(raw: Public): Stored {
  return {
    stt_url: raw.stt_url ?? "https://stt.example",
    stt_model: raw.stt_model ?? null,
    stt_language: raw.stt_language ?? null,
    tts_url: raw.tts_url ?? "https://tts.example",
    tts_model: raw.tts_model ?? "omnivoice",
    tts_voice: raw.tts_voice ?? "jarvis",
    tts_format: raw.tts_format === "wav" ? "wav" : "mp3",
    enabled: raw.enabled ?? true,
    has_api_key: Boolean(raw.has_api_key ?? raw.api_key),
    updated_at: raw.updated_at ?? null,
    updated_by: raw.updated_by ?? null,
  };
}

type Draft = {
  /** What the server holds, for the save line and the stored-key badge. */
  saved: Stored;
  sttUrl: string;
  sttModel: string;
  sttLanguage: string;
  ttsUrl: string;
  ttsModel: string;
  ttsVoice: string;
  ttsFormat: string;
  apiKey: string;
  clearKey: boolean;
  enabled: boolean;
};

function draftOf(saved: Stored): Draft {
  return { saved, sttUrl: saved.stt_url, sttModel: saved.stt_model ?? "", sttLanguage: saved.stt_language ?? "",
    ttsUrl: saved.tts_url, ttsModel: saved.tts_model, ttsVoice: saved.tts_voice, ttsFormat: saved.tts_format,
    apiKey: "", clearKey: false, enabled: saved.enabled };
}

/** A blank key keeps the stored one; the remove switch, or "", clears it. */
function body(draft: Draft) {
  const typed = draft.apiKey.trim();
  return {
    stt_url: draft.sttUrl.trim(),
    stt_model: draft.sttModel.trim() || null,
    stt_language: draft.sttLanguage.trim() || null,
    tts_url: draft.ttsUrl.trim(),
    tts_model: draft.ttsModel.trim(),
    tts_voice: draft.ttsVoice.trim(),
    tts_format: draft.ttsFormat,
    enabled: draft.enabled,
    ...(draft.clearKey ? { api_key: "" } : typed ? { api_key: typed } : {}),
  };
}

/** One probe as a line a person reads. */
function line(probe: Probe, name: string): { ok: boolean; message: string } {
  const ms = typeof probe.latency_ms === "number" ? ` in ${Math.round(probe.latency_ms)} ms` : "";
  const detail = probe.detail ? ` ${probe.detail}` : "";
  if (probe.state === "up") return { ok: true, message: `${name} answered${ms}.${detail}` };
  if (probe.state === "degraded") return { ok: false, message: `${name} answered${ms} but looks unwell.${detail}` };
  if (probe.state === "off") return { ok: false, message: `${name} is switched off.` };
  return { ok: false, message: `${name} did not answer${ms}.${detail}` };
}

export function SpeechSettings() {
  const form = useSettingsForm<Draft>({
    load: async () => draftOf(read(await api<Public>("/settings/speech"))),
    save: async draft => draftOf(read(await api<Public>("/settings/speech", body(draft), "PUT"))),
    initial: draftOf(read({})),
    leaveMessage: "The speech settings are not saved. Leave this page?",
  });
  const test = useAction(() => api<{ stt: Probe; tts: Probe }>("/settings/speech/test", {}));
  const draft = form.draft;
  return <Card title="Speech" appliesTo="Whole household"
    description="The service that turns your voice into words, and the one that speaks the answer. Both use the same OpenAI-compatible API as the satellite speakers.">
    <form onSubmit={event => { event.preventDefault(); void form.save(); }}>
      {!draft.saved.updated_at && !form.dirty && form.status === "" && <StatusMessage tone="info">
        Nothing has been changed from the defaults yet. A service that moves only needs its address updated here.
      </StatusMessage>}
      <Toggle label="Speech in Chat" checked={draft.enabled} onChange={enabled => form.set({ enabled })}
        hint="Off hides the microphone, the Talk button and spoken replies in Chat. Settings here are kept." />

      <h3 className="subheading">Listening</h3>
      <TextField label="Speech-to-text address" value={draft.sttUrl} maxLength={2048}
        placeholder="https://stt.example" hint="The base address. Biflok adds /v1/audio/transcriptions."
        onChange={sttUrl => form.set({ sttUrl })} />
      <TextField label="Model" value={draft.sttModel} maxLength={200}
        placeholder="The first model the service lists"
        hint="Leave blank to take whichever model the service offers."
        onChange={sttModel => form.set({ sttModel })} />
      <TextField label="Language" value={draft.sttLanguage} maxLength={16} placeholder="en"
        hint="Two letters, or blank to let the service decide."
        onChange={sttLanguage => form.set({ sttLanguage })} />

      <h3 className="subheading">Answering</h3>
      <TextField label="Text-to-speech address" value={draft.ttsUrl} maxLength={2048}
        placeholder="https://tts.example" hint="The base address. Biflok adds /v1/audio/speech."
        onChange={ttsUrl => form.set({ ttsUrl })} />
      <TextField label="Model" value={draft.ttsModel} maxLength={200} placeholder="omnivoice"
        onChange={ttsModel => form.set({ ttsModel })} />
      <TextField label="Voice" value={draft.ttsVoice} maxLength={200} placeholder="jarvis"
        hint="A name or an alias from the service's voice list. The Chat voice picker chooses from it."
        onChange={ttsVoice => form.set({ ttsVoice })} />
      <SelectField label="Audio format" value={draft.ttsFormat} onChange={ttsFormat => form.set({ ttsFormat })}
        options={[{ value: "mp3", label: "MP3, smaller" }, { value: "wav", label: "WAV, uncompressed" }]}
        hint="What the service sends back for each reply." />

      <h3 className="subheading">Both services</h3>
      <SecretField label={<>API key {draft.saved.has_api_key && <Badge tone="ok">saved</Badge>}</>}
        value={draft.apiKey} stored={draft.saved.has_api_key} disabled={draft.clearKey}
        onChange={apiKey => form.set({ apiKey })}
        hint="Sent to both services. Leave it blank to keep the stored one; it is never shown again." />
      {draft.saved.has_api_key && <Checkbox label="Remove the stored API key" checked={draft.clearKey}
        onChange={clearKey => form.set({ clearKey, apiKey: "" })} />}

      <SaveBar saving={form.saving} dirty={form.dirty} onSave={() => void form.save()} onDiscard={form.discard}
        status={form.status} error={form.error} at={draft.saved.updated_at} by={draft.saved.updated_by}>
        <Button variant="secondary" busy={test.busy} onClick={() => void test.run()}>Test</Button>
      </SaveBar>
      <p className="helper">Test asks both services how they are, so save first.</p>
      {test.error && <StatusMessage tone="error">{test.error}</StatusMessage>}
      {test.result && <>
        <TestResult result={line(test.result.stt, "Speech-to-text")} />
        <TestResult result={line(test.result.tts, "Text-to-speech")} />
      </>}
    </form>
  </Card>;
}
