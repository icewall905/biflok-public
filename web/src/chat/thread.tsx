// ChatThread: the message log itself, without any knowledge of where the events came from.
import { useEffect, useRef } from "react";
import type { ReactNode } from "react";
import type { ChatMessage } from "./use-chat";
import { Link } from "../lib/router";
import { researchPath } from "../lib/research";

function Pictures({ images }: { images?: string[] }) {
  if (!images?.length) return null;
  return <div className="bubble-pictures">
    {images.map((url, index) => <img key={index} src={url} alt={`Picture ${index + 1} sent with this message`} />)}
  </div>;
}

const channels: Record<string, string> = { voice: "Said aloud", matrix: "Matrix", api: "Elsewhere" };

function channelLabel(channel: string) {
  return channels[channel] ?? channel;
}

export function ChatThread({ history, pending, pendingImages, busy, reply, updates, silentNote, problem, silentText, empty }: {
  history: ChatMessage[];
  pending: string;
  pendingImages?: string[];
  busy: boolean;
  reply: string;
  updates: readonly string[];
  silentNote: boolean;
  problem: string;
  silentText?: ReactNode;
  empty?: ReactNode;
}) {
  const log = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const box = log.current;
    if (box) box.scrollTop = box.scrollHeight;
  }, [history, reply, updates, pending, problem]);

  return <div className="chat-log" role="log" aria-live="polite" ref={log}>
    {!history.length && !busy && !problem && empty}
    {history.map((message, index) => <div key={index} className={`bubble ${message.role}`}>
      {message.channel && message.channel !== "console" && message.role === "user"
        && <span className="bubble-channel">{channelLabel(message.channel)}</span>}
      <Pictures images={message.images} />{message.content}
      {message.researchId && <div><Link to={researchPath(message.researchId)}>Open research report</Link></div>}
    </div>)}
    {pending && <div className="bubble user"><Pictures images={pendingImages} />{pending}</div>}
    {busy && <div className="bubble assistant live">
      {updates.length > 0 && <ul className="progress">{updates.map((update, index) => <li key={index}>{update}</li>)}</ul>}
      {reply ? <p>{reply}</p> : <span className="typing" aria-label="Waiting for reply"><i /><i /><i /></span>}
    </div>}
    {silentNote && !busy && <p className="chat-silent">{silentText ?? "It stayed silent for that turn."}</p>}
    {problem && <p className="error" role="alert">{problem}</p>}
  </div>;
}
