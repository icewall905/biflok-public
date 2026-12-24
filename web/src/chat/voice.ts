// Chat voice: the microphone, its silence gate, the speech calls and playback.
// No dependencies: one inline AudioWorklet module captures PCM, fetch carries the audio and the
// reply plays through one HTMLAudioElement.
import { APIError } from "../lib/api";
import { STORAGE_KEYS } from "../lib/storage";

/** A voice the speech service offers: its name and the aliases that also select it. */
export type SpeechVoice = { name: string; aliases: string[] };
export type SpeechVoices = { default: string; voices: SpeechVoice[] };
export type Transcript = { text: string; ms: number; model: string };

/** What chat voice remembers between visits: the speak-replies switch and the chosen voice. */
export const SPEAK_REPLIES_KEY = STORAGE_KEYS.speakReplies;
export const VOICE_KEY = STORAGE_KEYS.speechVoice;

/** Everything goes out at 16 kHz mono, the shape the transcription endpoint accepts. */
const RECORD_RATE = 16_000;
const FRAME_MS = 30;
const FLOOR_MS = 300;
const START_MS = 150;
const MIN_FLOOR = 0.0015;
const MAX_FLOOR = 0.012;
const TAIL_FRAMES = 3;

function detailOf(data: unknown): string | undefined {
  if (!data || typeof data !== "object") return undefined;
  const detail = (data as { detail?: unknown }).detail;
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) {
    const first = detail[0] as { msg?: string } | undefined;
    return typeof first?.msg === "string" ? first.msg : undefined;
  }
  return undefined;
}

const failureWords: Record<number, string> = {
  409: "Speech is switched off for this console.",
  413: "That was too much audio to send at once.",
  429: "Too many speech calls just now. Give it a moment.",
  503: "The speech service is not answering right now.",
};

function failure(status: number, data: unknown): APIError {
  return new APIError(status, detailOf(data) ?? failureWords[status] ?? "The speech service could not be reached.");
}

/** The line a failed speech call shows. Warm, plain and never a stack trace. */
export function speechProblem(error: unknown): string {
  if (error instanceof APIError) {
    if (error.status === 409) return "Speech is switched off, so voice stays quiet. Type your message instead.";
    if (error.status === 413) return "That was too long to send in one go. Keep it shorter.";
    if (error.status === 429) return "Too many speech calls just now. Give it a moment and try again.";
    if (error.status === 503) return "The speech service is not answering, so replies stay as text for now.";
  }
  return error instanceof Error ? error.message : "The speech service could not be reached.";
}

/** True while the speech settings are off (409): every voice control hides. */
export const speechOff = (error: unknown) => error instanceof APIError && error.status === 409;

/** The voices the service offers, or null when speech is switched off. Cached for the session. */
let voicesCache: Promise<SpeechVoices | null> | undefined;

export function speechVoices(): Promise<SpeechVoices | null> {
  voicesCache ??= (async () => {
    const response = await fetch("/admin/api/me/speech/voices", { headers: { Accept: "application/json" } });
    if (response.status === 409) return null;
    const data = await response.json().catch(() => null);
    if (!response.ok) throw failure(response.status, data);
    const voices = (data as SpeechVoices | null)?.voices;
    if (!Array.isArray(voices) || !voices.length) throw new APIError(response.status, "The speech service offers no voices.");
    return data as SpeechVoices;
  })().catch(error => {
    voicesCache = undefined;
    throw error;
  });
  return voicesCache;
}

/** Send one WAV recording and get its words back. */
export async function transcribe(wav: Blob): Promise<Transcript> {
  const response = await fetch("/admin/api/me/speech/transcribe", {
    method: "POST",
    headers: { "Content-Type": "audio/wav", Accept: "application/json" },
    body: wav,
  });
  const data = await response.json().catch(() => null);
  if (!response.ok) throw failure(response.status, data);
  const text = typeof (data as Transcript | null)?.text === "string" ? (data as Transcript).text : "";
  return { text, ms: Number((data as Transcript).ms) || 0, model: (data as Transcript).model ?? "" };
}

/** Ask for one piece of text as audio bytes. */
export async function fetchSpeech(text: string, voice?: string): Promise<Blob> {
  const response = await fetch("/admin/api/me/speech/speak", {
    method: "POST",
    headers: { "Content-Type": "application/json", Accept: "audio/*" },
    body: JSON.stringify({ text, ...(voice ? { voice } : {}) }),
  });
  if (!response.ok) throw failure(response.status, await response.json().catch(() => null));
  const audio = await response.blob();
  if (!audio.size) throw new APIError(response.status, "The speech service returned no audio.");
  return audio;
}

/** Split a reply into the pieces worth speaking one after another: sentences, then long ones. */
export function speechChunks(text: string, limit = 280): string[] {
  const flat = text.replace(/\s+/g, " ").trim();
  if (!flat) return [];
  const parts: string[] = [];
  let start = 0;
  for (let at = 0; at < flat.length; at++) {
    if (!".!?…".includes(flat[at])) continue;
    let end = at + 1;
    while (end < flat.length && "\"')]”’".includes(flat[end])) end += 1;
    if (end < flat.length && flat[end] !== " ") { at = end - 1; continue; }
    const piece = flat.slice(start, end).trim();
    if (piece) parts.push(piece);
    start = end + 1;
    at = end;
  }
  const tail = flat.slice(start).trim();
  if (tail) parts.push(tail);
  const merged: string[] = [];
  for (const part of parts) {
    if (merged.length && part.length < 4) merged[merged.length - 1] += ` ${part}`;
    else merged.push(part);
  }
  const chunks: string[] = [];
  for (const part of merged) {
    if (part.length <= limit) { chunks.push(part); continue; }
    let rest = part;
    while (rest.length > limit) {
      const breakAt = Math.max(rest.lastIndexOf(", ", limit), rest.lastIndexOf(" ", limit));
      const cut = breakAt > limit / 3 ? breakAt + 1 : limit;
      chunks.push(rest.slice(0, cut).trim());
      rest = rest.slice(cut).trim();
    }
    if (rest) chunks.push(rest);
  }
  return chunks;
}

/** True when this browser can record at all. */
export function canRecord(): boolean {
  return typeof navigator !== "undefined" && typeof navigator.mediaDevices?.getUserMedia === "function"
    && typeof AudioContext !== "undefined" && typeof AudioWorkletNode !== "undefined";
}

function microphoneProblem(error: unknown): Error {
  const name = (error as { name?: string } | null)?.name;
  if (name === "NotAllowedError" || name === "SecurityError" || name === "PermissionDeniedError") {
    return new Error("Biflok needs the microphone. Allow it beside the address bar, then try again.");
  }
  if (name === "NotFoundError" || name === "DevicesNotFoundError") return new Error("No microphone is connected.");
  if (name === "NotReadableError" || name === "TrackStartError") {
    return new Error("Another app is holding the microphone. Close it and try again.");
  }
  return new Error("The microphone could not be opened. Type your message instead.");
}

export type Recording = { wav: Blob; durationMs: number };
export type ListenOutcome = { kind: "recording"; recording: Recording } | { kind: "silent" } | { kind: "cancelled" };

export type ListenOptions = {
  /** Silence after speech before the recording ends on its own. */
  silenceMs?: number;
  /** Hard cap on one recording. */
  maxMs?: number;
  /** Time without any speech before it gives up. */
  noSpeechMs?: number;
  /** Loudness for the orb, already smoothed, 0 to 1. */
  onLevel?: (level: number) => void;
};

/** The one module the worklet needs: batch the microphone's frames and post them on. */
const captureWorklet = `
class BiflokCapture extends AudioWorkletProcessor {
  constructor() {
    super();
    this.pending = [];
    this.size = 0;
  }
  process(inputs) {
    const channel = inputs[0] && inputs[0][0];
    if (channel) {
      this.pending.push(channel.slice(0));
      this.size += channel.length;
      if (this.size >= 2048) {
        const merged = new Float32Array(this.size);
        let at = 0;
        for (const part of this.pending) { merged.set(part, at); at += part.length; }
        this.pending = [];
        this.size = 0;
        this.port.postMessage(merged, [merged.buffer]);
      }
    }
    return true;
  }
}
registerProcessor("biflok-capture", BiflokCapture);
`;

type GateVerdict = "none" | "speech" | "ended" | "silent";

/** RMS over 30 ms frames against a floor learned from the room, as the plan describes. */
class Gate {
  frames = 0;
  started = false;
  endFrame = 0;
  private floor = MIN_FLOOR;
  private floorSum = 0;
  private run = 0;
  private quiet = 0;
  private readonly floorFrames: number;
  private readonly startFrames: number;
  private readonly silenceFrames: number;
  private readonly noSpeechFrames: number;
  private readonly capFrames: number;

  constructor({ silenceMs, noSpeechMs, maxMs }: { silenceMs: number; noSpeechMs: number; maxMs: number }) {
    this.floorFrames = Math.max(1, Math.round(FLOOR_MS / FRAME_MS));
    this.startFrames = Math.max(1, Math.round(START_MS / FRAME_MS));
    this.silenceFrames = Math.max(1, Math.round(silenceMs / FRAME_MS));
    this.noSpeechFrames = Math.max(this.floorFrames + this.startFrames, Math.round(noSpeechMs / FRAME_MS));
    this.capFrames = Math.max(this.floorFrames + this.startFrames + 1, Math.round(maxMs / FRAME_MS));
  }

  get threshold(): number {
    return this.floor * 3;
  }

  push(rms: number): GateVerdict {
    const frame = this.frames;
    this.frames += 1;

    if (frame < this.floorFrames) {
      this.floorSum += rms;
      if (frame + 1 === this.floorFrames) {
        this.floor = Math.min(MAX_FLOOR, Math.max(MIN_FLOOR, this.floorSum / this.floorFrames));
      }
      return "none";
    }

    const loud = rms > this.threshold;

    if (!this.started) {
      if (loud) {
        this.run += 1;
        if (this.run >= this.startFrames) {
          this.started = true;
          this.quiet = 0;
          return "speech";
        }
      } else {
        this.run = 0;
      }
      if (frame >= this.noSpeechFrames) return "silent";
      if (frame >= this.capFrames) { this.endFrame = frame; return "ended"; }
      return "none";
    }

    if (loud) {
      this.quiet = 0;
    } else {
      this.quiet += 1;
      if (this.quiet >= this.silenceFrames) {
        this.endFrame = frame - this.quiet;
        return "ended";
      }
    }
    if (frame >= this.capFrames) { this.endFrame = frame; return "ended"; }
    return "none";
  }
}

const rootMeanSquare = (frame: Float32Array) => {
  let sum = 0;
  for (let at = 0; at < frame.length; at++) sum += frame[at] * frame[at];
  return frame.length ? Math.sqrt(sum / frame.length) : 0;
};

const levelOf = (rms: number) => Math.min(1, rms / 0.1);

/** Averages the microphone down to 16 kHz with a box filter, which is enough anti-aliasing here. */
function resample(input: Float32Array, from: number, to: number): Float32Array {
  if (!input.length || to >= from) return input;
  const ratio = from / to;
  const length = Math.floor(input.length / ratio);
  const out = new Float32Array(length);
  for (let index = 0; index < length; index++) {
    const start = Math.floor(index * ratio);
    const end = Math.min(input.length, Math.floor((index + 1) * ratio));
    let sum = 0;
    for (let at = start; at < end; at++) sum += input[at];
    out[index] = end > start ? sum / (end - start) : 0;
  }
  return out;
}

function writeText(view: DataView, at: number, text: string): void {
  for (let index = 0; index < text.length; index++) view.setUint8(at + index, text.charCodeAt(index));
}

/** One channel of 16-bit PCM in a RIFF wrapper, which is what the endpoint takes. */
export function encodeWav(samples: Float32Array, sampleRate = RECORD_RATE): Blob {
  const buffer = new ArrayBuffer(44 + samples.length * 2);
  const view = new DataView(buffer);
  writeText(view, 0, "RIFF");
  view.setUint32(4, 36 + samples.length * 2, true);
  writeText(view, 8, "WAVE");
  writeText(view, 12, "fmt ");
  view.setUint32(16, 16, true);
  view.setUint16(20, 1, true);
  view.setUint16(22, 1, true);
  view.setUint32(24, sampleRate, true);
  view.setUint32(28, sampleRate * 2, true);
  view.setUint16(32, 2, true);
  view.setUint16(34, 16, true);
  writeText(view, 36, "data");
  view.setUint32(40, samples.length * 2, true);
  let at = 44;
  for (const sample of samples) {
    const clamped = Math.max(-1, Math.min(1, sample));
    view.setInt16(at, clamped < 0 ? clamped * 0x8000 : clamped * 0x7fff, true);
    at += 2;
  }
  return new Blob([buffer], { type: "audio/wav" });
}

/** One microphone at a time: record, learn the room's floor, and stop when the talking does. */
export class Recorder {
  private control?: { stop: (kind: "stop" | "cancel") => void };

  get listening(): boolean {
    return !!this.control;
  }

  async record(options: ListenOptions = {}): Promise<ListenOutcome> {
    if (!canRecord()) throw new Error("This browser cannot record sound. Type your message instead.");
    this.control?.stop("cancel");

    const context = new AudioContext();
    let stream: MediaStream;
    try {
      stream = await navigator.mediaDevices.getUserMedia({
        audio: { echoCancellation: true, noiseSuppression: true, channelCount: 1 },
      });
    } catch (error) {
      await context.close().catch(() => undefined);
      throw microphoneProblem(error);
    }

    const moduleUrl = URL.createObjectURL(new Blob([captureWorklet], { type: "text/javascript" }));
    try {
      await context.audioWorklet.addModule(moduleUrl);
    } catch {
      URL.revokeObjectURL(moduleUrl);
      for (const track of stream.getTracks()) track.stop();
      await context.close().catch(() => undefined);
      throw new Error("This browser cannot record sound. Type your message instead.");
    }
    URL.revokeObjectURL(moduleUrl);

    const node = new AudioWorkletNode(context, "biflok-capture");
    const source = context.createMediaStreamSource(stream);
    const mute = context.createGain();
    mute.gain.value = 0;
    source.connect(node);
    node.connect(mute);
    mute.connect(context.destination);
    if (context.state === "suspended") await context.resume().catch(() => undefined);

    const frameSize = Math.max(1, Math.round((context.sampleRate * FRAME_MS) / 1000));
    const gate = new Gate({
      silenceMs: options.silenceMs ?? 900,
      noSpeechMs: options.noSpeechMs ?? 8_000,
      maxMs: options.maxMs ?? 30_000,
    });
    const chunks: Float32Array[] = [];
    let pending = new Float32Array(0);
    let settled = false;
    let level = 0;
    let peak = 0;
    let resolve: (outcome: ListenOutcome) => void = () => undefined;
    const done = new Promise<ListenOutcome>(next => { resolve = next; });

    // Two timers keep the promise honest if the graph never delivers a frame: a microphone that
    // starts suspended must not leave voice mode waiting for ever.
    const silentTimer = setTimeout(() => {
      if (!gate.frames) void settle({ kind: "silent" });
    }, 5_000);
    const capTimer = setTimeout(() => {
      void settle(gate.started ? { kind: "recording", recording: recording() } : { kind: "silent" });
    }, (options.maxMs ?? 30_000) + 3_000);

    const close = async () => {
      clearTimeout(silentTimer);
      clearTimeout(capTimer);
      node.port.onmessage = null;
      try {
        source.disconnect();
        node.disconnect();
        mute.disconnect();
      } catch { /* the graph may already be down */ }
      for (const track of stream.getTracks()) track.stop();
      await context.close().catch(() => undefined);
      if (this.control === control) this.control = undefined;
    };

    const take = (limit: number): Float32Array => {
      const total = chunks.reduce((count, chunk) => count + chunk.length, 0);
      const size = Math.min(total, limit);
      const merged = new Float32Array(size);
      let at = 0;
      for (const chunk of chunks) {
        if (at >= size) break;
        const part = chunk.subarray(0, Math.min(chunk.length, size - at));
        merged.set(part, at);
        at += part.length;
      }
      return merged;
    };

    const recording = (limit?: number): Recording => {
      const down = resample(take(limit ?? Number.MAX_SAFE_INTEGER), context.sampleRate, RECORD_RATE);
      return { wav: encodeWav(down), durationMs: Math.round((down.length / RECORD_RATE) * 1000) };
    };

    const settle = async (outcome: ListenOutcome) => {
      if (settled) return;
      settled = true;
      await close();
      resolve(outcome);
    };

    const control = {
      stop: (kind: "stop" | "cancel") => {
        if (settled) return;
        if (kind === "cancel") { void settle({ kind: "cancelled" }); return; }
        // A click can land before the gate ever heard speech; the audio still goes out.
        const heard = gate.started || peak > Math.max(gate.threshold, 0.01);
        void settle(heard ? { kind: "recording", recording: recording() } : { kind: "silent" });
      },
    };
    this.control = control;

    node.port.onmessage = (event: MessageEvent<Float32Array>) => {
      if (settled) return;
      const chunk = event.data;
      if (!(chunk instanceof Float32Array) || !chunk.length) return;
      chunks.push(chunk);
      const joined = new Float32Array(pending.length + chunk.length);
      joined.set(pending);
      joined.set(chunk, pending.length);
      pending = joined.subarray(Math.floor(joined.length / frameSize) * frameSize);
      let at = 0;
      while (at + frameSize <= joined.length) {
        const rms = rootMeanSquare(joined.subarray(at, at + frameSize));
        at += frameSize;
        peak = Math.max(peak, rms);
        level = level * 0.6 + levelOf(rms) * 0.4;
        options.onLevel?.(level);
        const verdict = gate.push(rms);
        if (verdict === "silent") { void settle({ kind: "silent" }); return; }
        if (verdict === "ended") {
          void settle({ kind: "recording", recording: recording((gate.endFrame + TAIL_FRAMES) * frameSize) });
          return;
        }
      }
    };

    return done;
  }

  /** Stop now and keep what was heard. */
  stop(): void {
    this.control?.stop("stop");
  }

  /** Stop now and throw the recording away. */
  cancel(): void {
    this.control?.stop("cancel");
  }
}

/** Plays one reply, sentence by sentence, fetching the next while the current one speaks. */
export class Player {
  private attempt = 0;
  private active?: { stop: () => void };

  get playing(): boolean {
    return !!this.active;
  }

  async speakReply(text: string, voice?: string): Promise<void> {
    const chunks = speechChunks(text);
    if (!chunks.length) return;
    this.stop();
    const attempt = ++this.attempt;
    let next: Promise<Blob> | undefined = fetchSpeech(chunks[0], voice);
    next.catch(() => undefined);
    for (let index = 0; index < chunks.length; index++) {
      const audio = await next;
      const following = index + 1 < chunks.length ? fetchSpeech(chunks[index + 1], voice) : undefined;
      following?.catch(() => undefined);
      next = following;
      if (!audio || attempt !== this.attempt) return;
      await this.play(audio);
      if (attempt !== this.attempt) return;
    }
  }

  play(audio: Blob): Promise<void> {
    return new Promise<void>((resolve, reject) => {
      const url = URL.createObjectURL(audio);
      const element = new Audio(url);
      let finished = false;
      const finish = (error?: Error) => {
        if (finished) return;
        finished = true;
        URL.revokeObjectURL(url);
        if (this.active?.stop === stop) this.active = undefined;
        if (error) reject(error); else resolve();
      };
      const stop = () => {
        element.pause();
        finish();
      };
      this.active = { stop };
      element.onended = () => finish();
      element.onerror = () => finish(new Error("The reply could not be played."));
      void element.play().catch((error: unknown) =>
        finish(error instanceof Error ? error : new Error("The reply could not be played.")));
    });
  }

  /** Barge-in: drop the rest of the reply and stop the one playing. */
  stop(): void {
    this.attempt += 1;
    this.active?.stop();
    this.active = undefined;
  }
}
