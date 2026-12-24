// Chat: thread and composer wired to one streaming endpoint, with voice when it is switched on.
import { useCallback, useEffect, useRef, useState } from "react";
import type { ReactNode } from "react";
import type { QueuedResearch } from "../lib/research";
import { Composer, type VoiceControls } from "./composer";
import { ChatThread } from "./thread";
import { useChat, type ChatDone } from "./use-chat";
import { VoiceMode, useVoice } from "./voice-mode";

export const chatSuggestions = [
  "What's the weather tomorrow?",
  "Turn off the office lights",
  "Remind me to call mum at six",
  "Tell me something interesting",
];

export function Chat({ endpoint, historyEndpoint, extraBody, empty, placeholder, hint, silentText, promptId, onError, onDone,
  suggestions = chatSuggestions, before, submitResearch, initialVoiceMode = false, outgoing, allowPictures = true }: {
  endpoint: string;
  /** Read the person's own thread back from here, so recognised voice turns show too. */
  historyEndpoint?: string;
  extraBody?: object;
  empty?: ReactNode;
  placeholder?: string;
  hint?: ReactNode;
  silentText?: ReactNode;
  promptId?: string;
  onError?: (error: unknown) => void;
  onDone?: (done: ChatDone) => void;
  suggestions?: readonly string[];
  before?: ReactNode;
  submitResearch?: (question: string) => Promise<QueuedResearch>;
  /** Open in voice mode at once: the Home page's Talk button lands here. */
  initialVoiceMode?: boolean;
  /** A message to send as soon as it changes, e.g. from a button beside the chat. */
  outgoing?: { text: string; nonce: number } | null;
  /** Offer attaching pictures; endpoints that cannot read them turn it off. */
  allowPictures?: boolean;
}) {
  const [prompt, setPrompt] = useState("");
  const [pictures, setPictures] = useState<string[]>([]);
  const chat = useChat({ endpoint, historyEndpoint, extraBody, onError, onDone });
  const dictate = useCallback((text: string) => {
    setPrompt(current => (current.trim() ? `${current.trim()} ${text}` : text));
  }, []);
  const voice = useVoice({ send: chat.send, busy: chat.busy, reply: chat.reply, problem: chat.problem,
    onTranscript: dictate, initialMode: initialVoiceMode });
  const sent = useRef(outgoing?.nonce);
  useEffect(() => {
    if (!outgoing || outgoing.nonce === sent.current) return;
    sent.current = outgoing.nonce;
    void chat.send(outgoing.text);
  }, [outgoing, chat.send]);
  async function send() {
    const text = prompt;
    const sent = pictures;
    setPrompt("");
    setPictures([]);
    if (!(await chat.send(text, sent))) {
      setPrompt(text);
      setPictures(sent);
    }
  }
  async function sendResearch() {
    if (!submitResearch || pictures.length) return;
    const text = prompt;
    setPrompt("");
    if (!(await chat.queueResearch(text, submitResearch))) setPrompt(text);
  }
  const controls: VoiceControls | undefined = voice.available ? {
    enabled: true,
    listening: voice.mic === "listening",
    working: voice.mic === "working",
    onMic: voice.toggleMic,
    speakReplies: voice.speakReplies,
    onSpeakReplies: voice.setSpeakReplies,
    onTalk: voice.start,
    problem: voice.mode ? "" : voice.problem,
  } : undefined;
  return <>
    <ChatThread history={chat.history} pending={chat.pending} pendingImages={chat.pendingImages} busy={chat.busy} reply={chat.reply}
      updates={chat.updates} silentNote={chat.silentNote} problem={chat.problem} silentText={silentText}
      empty={empty ?? <div className="chat-empty">
        <p>Say something the way you would to a speaker.</p>
        <div className="chat-suggestions">
          {suggestions.map(text => <button type="button" key={text} onClick={() => setPrompt(text)}>{text}</button>)}
        </div>
      </div>} />
    {voice.mode
      ? <VoiceMode phase={voice.phase} level={voice.level} heard={voice.heard} problem={voice.problem}
        voices={voice.voices} voice={voice.voice} onVoice={voice.chooseVoice} onOrb={voice.orb}
        onStop={voice.stop} />
      : <Composer value={prompt} onChange={setPrompt} onSubmit={() => void send()} busy={chat.busy}
        placeholder={placeholder} hint={hint} inputId={promptId} restart={chat.restart}
        restartDisabled={!chat.history.length} before={before} pictures={pictures}
        onPictures={allowPictures ? setPictures : undefined}
        extraActions={submitResearch && <button type="button" className="secondary"
          disabled={chat.busy || !prompt.trim() || prompt.trim().length > 1000 || pictures.length > 0}
          title="Start a public-source research question in the background. Text only, up to 1,000 characters."
          onClick={() => void sendResearch()}>Research in background</button>}
        voice={controls} />}
  </>;
}
