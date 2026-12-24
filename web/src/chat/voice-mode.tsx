// Voice mode: listen, send, speak, listen again — and the strip that shows what it is doing.
// The plain mic in the composer fills the textarea; this loop sends on its own until it is stopped.
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { CSSProperties } from "react";
import { Button, StatusMessage } from "../ui";
import { STORAGE_KEYS, readStorageValue, writeStorageValue } from "../lib/storage";
import { Player, Recorder, speechOff, speechProblem, speechVoices, transcribe, type SpeechVoice } from "./voice";

export type VoicePhase = "off" | "listening" | "thinking" | "speaking";
export type MicState = "idle" | "listening" | "working";

export type VoiceState = {
  /** Speech is on and the service listed its voices; otherwise every voice control hides. */
  available: boolean;
  phase: VoicePhase;
  mode: boolean;
  level: number;
  heard: string;
  problem: string;
  voices: SpeechVoice[];
  voice: string;
  chooseVoice: (name: string) => void;
  speakReplies: boolean;
  setSpeakReplies: (on: boolean) => void;
  mic: MicState;
  toggleMic: () => void;
  start: () => void;
  stop: () => void;
  orb: () => void;
};

/** One reply's worth of listening, sending and speaking, shared by Chat and its strip. */
export function useVoice({ send, busy, reply, problem: turnProblem, onTranscript, initialMode = false }: {
  send: (text: string) => Promise<boolean>;
  busy: boolean;
  reply: string;
  problem: string;
  onTranscript: (text: string) => void;
  initialMode?: boolean;
}): VoiceState {
  const recorder = useMemo(() => new Recorder(), []);
  const player = useMemo(() => new Player(), []);
  const [enabled, setEnabled] = useState<"unknown" | "on" | "off">("unknown");
  const [voices, setVoices] = useState<SpeechVoice[]>([]);
  const [voice, setVoice] = useState(() => readStorageValue(localStorage, STORAGE_KEYS.speechVoice) ?? "");
  const [speakReplies, setSpeakRepliesState] = useState(
    () => readStorageValue(localStorage, STORAGE_KEYS.speakReplies) === "true");
  const [phase, setPhase] = useState<VoicePhase>("off");
  const [level, setLevel] = useState(0);
  const [heard, setHeard] = useState("");
  const [problem, setProblem] = useState("");
  const [mic, setMic] = useState<MicState>("idle");
  const [round, setRound] = useState(0);

  const stopped = useRef(true);
  const empties = useRef(0);
  const session = useRef(0);
  const wasBusy = useRef(false);
  const stopRef = useRef<() => void>(() => undefined);
  const voiceRef = useRef(voice);
  voiceRef.current = voice;

  useEffect(() => {
    let live = true;
    void speechVoices().then(result => {
      if (!live) return;
      if (!result) { setEnabled("off"); return; }
      setEnabled("on");
      setVoices(result.voices);
      // A stored alias ("jarvis") still has to resolve to the name the picker shows.
      const known = (value?: string | null) => value
        ? result.voices.find(item => item.name === value || item.aliases.includes(value))?.name
        : undefined;
      setVoice(known(readStorageValue(localStorage, STORAGE_KEYS.speechVoice)) ?? known(result.default)
        ?? result.voices[0].name);
    }).catch(() => { if (live) setEnabled("off"); });
    return () => { live = false; };
  }, []);

  const stop = useCallback(() => {
    stopped.current = true;
    session.current += 1;
    empties.current = 0;
    wasBusy.current = false;
    recorder.cancel();
    player.stop();
    setPhase("off");
    setLevel(0);
    setMic(current => (current === "listening" ? "idle" : current));
  }, [recorder, player]);
  stopRef.current = stop;

  const start = useCallback(() => {
    if (enabled !== "on") return;
    stopped.current = false;
    session.current += 1;
    empties.current = 0;
    setProblem("");
    setHeard("");
    setLevel(0);
    setMic("idle");
    setRound(0);
    setPhase("listening");
  }, [enabled]);

  const chooseVoice = useCallback((name: string) => {
    setVoice(name);
    writeStorageValue(localStorage, STORAGE_KEYS.speechVoice, name);
  }, []);

  const setSpeakReplies = useCallback((on: boolean) => {
    setSpeakRepliesState(on);
    writeStorageValue(localStorage, STORAGE_KEYS.speakReplies, String(on));
    if (!on) player.stop();
  }, [player]);

  const fail = useCallback((error: unknown) => {
    setProblem(speechProblem(error));
    if (speechOff(error)) setEnabled("off");
    stopRef.current();
  }, []);

  const retry = useCallback((message: string) => {
    empties.current += 1;
    setProblem(message);
    if (empties.current >= 2 || stopped.current) { stopRef.current(); return; }
    setRound(count => count + 1);
  }, []);

  // Listening: record one utterance, then send what it heard.
  useEffect(() => {
    if (phase !== "listening" || stopped.current) return;
    const mine = session.current;
    let live = true;
    setLevel(0);
    void (async () => {
      let outcome;
      try {
        outcome = await recorder.record({ onLevel: next => { if (live) setLevel(next); } });
      } catch (error) {
        if (live) fail(error);
        return;
      }
      if (!live || stopped.current || session.current !== mine) return;
      if (outcome.kind === "cancelled") return;
      if (outcome.kind === "silent") { retry("I did not hear anything. Tap the orb to try again."); return; }
      let text = "";
      try {
        text = (await transcribe(outcome.recording.wav)).text.trim();
      } catch (error) {
        if (live) fail(error);
        return;
      }
      if (!live || stopped.current || session.current !== mine) return;
      if (!text) { retry("I did not catch that one."); return; }
      empties.current = 0;
      setLevel(0);
      setProblem("");
      setHeard(text);
      setPhase("thinking");
      void send(text).then(ok => {
        if (ok || stopped.current || session.current !== mine) return;
        stopRef.current();
      }).catch(() => undefined);
    })();
    return () => { live = false; };
  }, [phase, round, recorder, send, fail, retry]);

  // Thinking: the turn is running. When it ends, speak the reply and listen again.
  useEffect(() => {
    if (phase !== "thinking" || busy) return;
    const mine = session.current;
    if (stopped.current || session.current !== mine) return;
    const said = reply.trim();
    if (!said) {
      setProblem(turnProblem || "It did not answer out loud. Try saying it another way.");
      stopRef.current();
      return;
    }
    setProblem("");
    setPhase("speaking");
    void player.speakReply(said, voiceRef.current).then(() => {
      if (stopped.current || session.current !== mine) return;
      setPhase("listening");
    }).catch((error: unknown) => {
      if (stopped.current || session.current !== mine) return;
      fail(error);
    });
  }, [phase, busy, reply, turnProblem, player, fail]);

  // Speak replies in plain chat: one finished turn, one spoken answer.
  useEffect(() => {
    if (phase !== "off") { wasBusy.current = busy; return; }
    if (busy) { wasBusy.current = true; return; }
    if (!wasBusy.current) return;
    wasBusy.current = false;
    if (!speakReplies) return;
    const said = reply.trim();
    if (!said) return;
    void player.speakReply(said, voiceRef.current).catch(error => setProblem(speechProblem(error)));
  }, [busy, reply, phase, speakReplies, player]);

  // Voice mode ends on Esc and whenever the tab goes away.
  useEffect(() => {
    if (phase === "off") return;
    const onKey = (event: KeyboardEvent) => { if (event.key === "Escape") stopRef.current(); };
    const onHidden = () => { if (document.visibilityState === "hidden") stopRef.current(); };
    window.addEventListener("keydown", onKey);
    document.addEventListener("visibilitychange", onHidden);
    return () => {
      window.removeEventListener("keydown", onKey);
      document.removeEventListener("visibilitychange", onHidden);
    };
  }, [phase]);

  useEffect(() => () => { recorder.cancel(); player.stop(); }, [recorder, player]);

  const started = useRef(false);
  useEffect(() => {
    if (!initialMode || started.current || enabled !== "on") return;
    started.current = true;
    start();
  }, [initialMode, enabled, start]);

  // The plain mic: record one message, then put its words in the textarea.
  const toggleMic = useCallback(() => {
    if (enabled !== "on" || phase !== "off") return;
    if (mic === "listening") { recorder.stop(); return; }
    if (mic === "working") return;
    player.stop();
    setProblem("");
    setMic("listening");
    void (async () => {
      let outcome;
      try {
        outcome = await recorder.record({ onLevel: () => undefined });
      } catch (error) {
        setProblem(speechProblem(error));
        setMic("idle");
        return;
      }
      if (outcome.kind === "cancelled") { setMic("idle"); return; }
      if (outcome.kind === "silent") { setProblem("I did not hear anything. Try again."); setMic("idle"); return; }
      setMic("working");
      try {
        const text = (await transcribe(outcome.recording.wav)).text.trim();
        if (text) onTranscript(text);
        else setProblem("I did not catch that one. Try again.");
      } catch (error) {
        setProblem(speechProblem(error));
        if (speechOff(error)) setEnabled("off");
      } finally {
        setMic("idle");
      }
    })();
  }, [enabled, phase, mic, recorder, player, onTranscript]);

  const orb = useCallback(() => {
    if (phase === "speaking") {
      player.stop();
      setPhase("listening");
      setRound(count => count + 1);
      return;
    }
    if (phase === "listening") recorder.stop();
  }, [phase, player, recorder]);

  return {
    available: enabled === "on" && voices.length > 0,
    phase,
    mode: phase !== "off",
    level,
    heard,
    problem,
    voices,
    voice,
    chooseVoice,
    speakReplies,
    setSpeakReplies,
    mic,
    toggleMic,
    start,
    stop,
    orb,
  };
}

const words: Record<Exclude<VoicePhase, "off">, string> = {
  listening: "Listening…",
  thinking: "Thinking…",
  speaking: "Speaking…",
};

const orbWords: Record<Exclude<VoicePhase, "off">, string> = {
  listening: "Finish speaking now",
  thinking: "Wait for the answer",
  speaking: "Interrupt and listen again",
};

/** The strip voice mode opens in the composer's place: one orb, what it is doing, and the voice. */
export function VoiceMode({ phase, level, heard, problem, voices, voice, onVoice, onOrb, onStop }: {
  phase: VoicePhase;
  level: number;
  heard: string;
  problem: string;
  voices: SpeechVoice[];
  voice: string;
  onVoice: (name: string) => void;
  onOrb: () => void;
  onStop: () => void;
}) {
  if (phase === "off") return null;
  return <div className="voice-mode" role="region" aria-label="Voice mode">
    <button type="button" className="voice-orb" data-phase={phase} onClick={onOrb}
      aria-label={orbWords[phase]} style={{ "--level": level.toFixed(2) } as CSSProperties}>
      <span className="voice-orb-ring" aria-hidden="true" />
      <span className="voice-orb-core" aria-hidden="true" />
    </button>
    <div className="voice-mode-body">
      <p className="voice-word" role="status" aria-live="polite">{words[phase]}</p>
      {phase === "speaking" && <p className="voice-hint">Tap the orb to interrupt.</p>}
      {phase === "listening" && heard && <p className="voice-hint">Last time you said “{heard}”.</p>}
      {phase === "thinking" && heard && <p className="voice-hint">You said “{heard}”.</p>}
      {problem && <StatusMessage tone="warn">{problem}</StatusMessage>}
    </div>
    <div className="voice-mode-actions">
      <label className="voice-picker">
        <span>Voice</span>
        <select value={voice} disabled={voices.length < 2} onChange={event => onVoice(event.target.value)}>
          {voices.map(item => <option key={item.name} value={item.name}>{item.name}</option>)}
        </select>
      </label>
      <Button variant="secondary" onClick={onStop}>Stop and type</Button>
    </div>
    <p className="voice-hint voice-mode-note">Stop or Esc ends voice mode. The conversation stays in the thread.</p>
  </div>;
}
