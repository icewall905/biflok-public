// Composer: the textarea and its send row, with pictures to attach when the chat takes them, and
// the voice controls when speech is switched on.
import { useRef, useState } from "react";
import type { ReactNode } from "react";
import { StatusMessage, Toggle } from "../ui";
import { maxPictures, pictureFiles, pictureFrom } from "./pictures";

/** The mic and the voice mode entry; absent entirely while speech is switched off. */
export type VoiceControls = {
  enabled: boolean;
  listening: boolean;
  working: boolean;
  onMic: () => void;
  speakReplies: boolean;
  onSpeakReplies: (on: boolean) => void;
  onTalk?: () => void;
  problem?: string;
};

const micWords = (voice: VoiceControls) =>
  voice.working ? "Transcribing your message…" : voice.listening ? "Stop recording" : "Record a message";

export function Composer({ value, onChange, onSubmit, busy, disabled = false, placeholder, hint, label = "Message",
  inputId, sendLabel = "Send", busyLabel = "Thinking…", restart, restartDisabled = false,
  restartLabel = "New conversation", before, extraActions, pictures, onPictures, voice }: {
  value: string;
  onChange: (value: string) => void;
  onSubmit: () => void;
  busy: boolean;
  disabled?: boolean;
  placeholder?: string;
  hint?: ReactNode;
  label?: string;
  inputId?: string;
  sendLabel?: string;
  busyLabel?: string;
  restart?: () => void;
  restartDisabled?: boolean;
  restartLabel?: string;
  before?: ReactNode;
  extraActions?: ReactNode;
  pictures?: string[];
  onPictures?: (pictures: string[]) => void;
  voice?: VoiceControls;
}) {
  const picker = useRef<HTMLInputElement>(null);
  const [pictureProblem, setPictureProblem] = useState("");
  const attached = pictures ?? [];
  async function add(files: File[]) {
    if (!onPictures || !files.length) return;
    setPictureProblem("");
    const room = maxPictures - attached.length;
    if (room <= 0) { setPictureProblem(`Up to ${maxPictures} pictures a message.`); return; }
    try {
      const read = await Promise.all(files.slice(0, room).map(pictureFrom));
      onPictures([...attached, ...read]);
      if (files.length > room) setPictureProblem(`Up to ${maxPictures} pictures a message.`);
    } catch (error) {
      setPictureProblem((error as Error).message);
    }
  }
  const canSend = !!value.trim() || attached.length > 0;
  return <form className="composer" onSubmit={event => { event.preventDefault(); onSubmit(); }}
    onDragOver={onPictures ? event => { if (pictureFiles(event.dataTransfer.items).length) event.preventDefault(); } : undefined}
    onDrop={onPictures ? event => {
      const files = pictureFiles(event.dataTransfer.files);
      if (files.length) { event.preventDefault(); void add(files); }
    } : undefined}>
    {before}
    {attached.length > 0 && <ul className="composer-pictures" aria-label="Pictures to send">
      {attached.map((url, index) => <li key={index}>
        <img src={url} alt={`Picture ${index + 1} to send`} />
        <button type="button" className="icon-button" aria-label={`Remove picture ${index + 1}`} disabled={busy}
          onClick={() => onPictures?.(attached.filter((_, at) => at !== index))}>×</button>
      </li>)}
    </ul>}
    {pictureProblem && <p className="error" role="alert">{pictureProblem}</p>}
    {voice?.problem && <StatusMessage tone="warn">{voice.problem}</StatusMessage>}
    <textarea id={inputId} rows={2} value={value} maxLength={8192} placeholder={placeholder} aria-label={label}
      disabled={busy || disabled} onChange={event => onChange(event.target.value)}
      onPaste={onPictures ? event => {
        const files = pictureFiles(event.clipboardData.items);
        if (files.length) { event.preventDefault(); void add(files); }
      } : undefined}
      onKeyDown={event => {
        if (event.key === "Enter" && !event.shiftKey) { event.preventDefault(); event.currentTarget.form?.requestSubmit(); }
      }} />
    <div className="composer-bar">
      <span className="chat-hint">{hint ?? "Enter sends, Shift and Enter starts a new line."}</span>
      <div className="button-line">
        {voice?.enabled && <div className="composer-voice">
          {voice.onTalk && <button type="button" className="secondary voice-talk" disabled={busy || disabled}
            onClick={voice.onTalk}>
            <svg viewBox="0 0 20 20" aria-hidden="true">
              <path d="M4 9.2v1.6M7.2 6.4v7.2M10.4 8v4M13.6 5.2v9.6M16.8 8.6v2.8" />
            </svg>
            Talk
          </button>}
          <button type="button" className="icon-button voice-mic" aria-pressed={voice.listening}
            aria-label={micWords(voice)} title={micWords(voice)} disabled={busy || disabled || voice.working}
            onClick={voice.onMic}>
            <svg viewBox="0 0 20 20" aria-hidden="true">
              <path d="M10 3.2a2.3 2.3 0 0 1 2.3 2.3v3.8a2.3 2.3 0 0 1-4.6 0V5.5A2.3 2.3 0 0 1 10 3.2Z" />
              <path d="M5.9 9.1a4.1 4.1 0 0 0 8.2 0M10 13.4v3.1" />
            </svg>
          </button>
          <Toggle label="Speak replies" checked={voice.speakReplies} onChange={voice.onSpeakReplies} />
        </div>}
        {onPictures && <>
          <input ref={picker} type="file" accept="image/*" multiple hidden
            onChange={event => { void add(pictureFiles(event.target.files)); event.target.value = ""; }} />
          <button type="button" className="secondary" disabled={busy || disabled || attached.length >= maxPictures}
            onClick={() => picker.current?.click()}>Add picture</button>
        </>}
        {restart && <button type="button" className="secondary" disabled={busy || restartDisabled} onClick={restart}>
          {restartLabel}
        </button>}
        {extraActions}
        <button className="action" disabled={busy || disabled || !canSend}>{busy ? busyLabel : sendLabel}</button>
      </div>
    </div>
  </form>;
}
