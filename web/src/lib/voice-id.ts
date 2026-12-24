// Voice ID: the /admin/api/voice-id contract and one typed call per endpoint.
// The request helper is the console's own (`api`, or the `request` a page is handed).
import type { Request } from "./api";

/** The connection the console holds on the household's behalf; the token never comes back. */
export type VoiceIdSettings = {
  backend_url: string | null;
  has_token: boolean;
  device_id: string | null;
  updated_at: string | null;
  updated_by: string | null;
};

/** A token of "" clears the stored one; leaving it out keeps it. */
export type VoiceIdSettingsUpdate = {
  backend_url?: string;
  token?: string;
  device_id?: string | null;
};

export type VoiceIdTest = {
  backend: { ok: boolean; version?: string | null; speakers?: number | null; error?: string | null };
  home_assistant: { ok: boolean; error?: string | null };
};

/** A Home Assistant device that owns a Speaker ID entity. */
export type VoiceIdDevice = { id: string; name: string };
export type VoiceIdSatellite = { entity_id: string; name: string; area: string | null };
export type VoiceIdPerson = { key: string; display_name: string; speaker_id: string | null };

/**
 * One enrolled voice on the speaker backend, with the person Biflok maps it to.
 *
 * The numbers are as the backend reports them, which is not the same as always there: a voice
 * that was never calibrated on its own reports `threshold: null` and inherits the backend's
 * default, and the summary may leave `recordings` or `seconds` out or null.
 */
export type VoiceSpeaker = {
  id: string;
  name: string;
  threshold?: number | null;
  samples?: number | null;
  recordings?: number | null;
  seconds?: number | null;
  person?: { key: string; display_name: string } | null;
};

export type VoiceSpeakers = { speakers: VoiceSpeaker[]; people: VoiceIdPerson[] };

export type EnrollmentState = "idle" | "recording";

export type EnrollmentStatus = {
  state: EnrollmentState;
  speaker: string | null;
  name: string | null;
  satellite: string | null;
  done: number | null;
  count: number | null;
  total: number | null;
  target: number | null;
};

/** The backend's calibration report, passed through as the backend shapes it. */
export type CalibrateReport = Record<string, unknown>;

export type VoiceIdApi = ReturnType<typeof voiceId>;

const base = "/voice-id";
const one = (id: string) => `${base}/speakers/${encodeURIComponent(id)}`;

/** Every Voice ID call, bound to a request helper. */
export function voiceId(request: Request) {
  return {
    settings: () => request<VoiceIdSettings>(`${base}/settings`),
    saveSettings: (body: VoiceIdSettingsUpdate) => request<VoiceIdSettings>(`${base}/settings`, body, "PUT"),
    test: () => request<VoiceIdTest>(`${base}/settings/test`, {}),
    devices: () => request<{ devices: VoiceIdDevice[] }>(`${base}/devices`),
    satellites: () => request<{ satellites: VoiceIdSatellite[] }>(`${base}/satellites`),
    speakers: () => request<VoiceSpeakers>(`${base}/speakers`),
    status: () => request<EnrollmentStatus>(`${base}/status`),
    /** Starts a round: the speaker is the person's mapping, or one derived from their key. */
    start: (body: { person_key: string; count: number; satellite: string }) =>
      request<EnrollmentStatus>(`${base}/enrollment`, body),
    stop: () => request<EnrollmentStatus>(`${base}/enrollment`, undefined, "DELETE"),
    reset: (id: string) => request<VoiceSpeaker>(`${one(id)}/reset`, {}),
    remove: (id: string, unlink = false) =>
      request<{ deleted: string }>(`${one(id)}${unlink ? "?unlink=1" : ""}`, undefined, "DELETE"),
    /** Sample numbers are 0-based on the backend. */
    removeSample: (id: string, sample: number) =>
      request<VoiceSpeaker>(`${one(id)}/samples/${sample}`, undefined, "DELETE"),
    addLast: (id: string) => request<VoiceSpeaker & { score?: number | null }>(`${one(id)}/samples/last`, {}),
    calibrate: (apply: boolean) => request<CalibrateReport>(`${base}/calibrate`, { apply }),
  };
}
