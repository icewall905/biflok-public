// useChat: one streamed turn, its progress cues and its history.
import { useCallback, useEffect, useRef, useState } from "react";
import { chatStream } from "./stream";
import { laterTurns, lastTurn, openingThread, type StoredThread } from "./history";
import { api } from "../lib/api";
import type { QueuedResearch } from "../lib/research";

// Pictures are shown in the thread but never sent back as history: each turn sends its own.
// A message read back from the server's thread carries the channel it came in on and its turn.
export type ChatMessage = {
  role: "user" | "assistant"; content: string; images?: string[]; researchId?: string;
  channel?: string; turn?: number; at?: string;
};

export type ChatDone = { trace_id?: number; silent?: boolean };

const historyLimit = 40;
const messageLimit = 2048;

export type ChatState = {
  history: ChatMessage[];
  reply: string;
  updates: string[];
  pending: string;
  pendingImages: string[];
  busy: boolean;
  problem: string;
  silentNote: boolean;
  send: (text: string, images?: string[]) => Promise<boolean>;
  queueResearch: (question: string, submit: (question: string) => Promise<QueuedResearch>) => Promise<boolean>;
  restart: () => void;
};

export function useChat({ endpoint, historyEndpoint, extraBody, onError, onDone }: {
  endpoint: string;
  /** Where the person's own thread is read back, voice turns included; no history without one. */
  historyEndpoint?: string;
  extraBody?: object;
  onError?: (error: unknown) => void;
  onDone?: (done: ChatDone) => void;
}): ChatState {
  const [history, setHistory] = useState<ChatMessage[]>([]);
  const [reply, setReply] = useState("");
  const [updates, setUpdates] = useState<string[]>([]);
  const [pending, setPending] = useState("");
  const [pendingImages, setPendingImages] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState("");
  const [silentNote, setSilentNote] = useState(false);

  const body = useRef(extraBody);
  body.current = extraBody;
  const failed = useRef(onError);
  failed.current = onError;
  const finished = useRef(onDone);
  finished.current = onDone;
  const conversation = useRef<{ endpoint: string; id: string } | null>(null);

  const busyNow = useRef(busy);
  busyNow.current = busy;
  // The thread the server kept opens the chat; coming back to the tab adds what was said since.
  useEffect(() => {
    if (!historyEndpoint) return;
    let live = true;
    let loaded = false;
    const read = () => api<StoredThread>(historyEndpoint).then(thread => {
      if (!live) return;
      if (!loaded) {
        loaded = true;
        setHistory(current => current.length ? current : openingThread(thread));
      } else if (!busyNow.current) {
        setHistory(current => {
          const added = laterTurns(thread, lastTurn(current));
          return added.length ? [...current, ...added] : current;
        });
      }
    }, () => undefined);
    void read();
    const back = () => { if (document.visibilityState === "visible") void read(); };
    document.addEventListener("visibilitychange", back);
    return () => { live = false; document.removeEventListener("visibilitychange", back); };
  }, [historyEndpoint]);

  const restart = useCallback(() => {
    conversation.current = null;
    setHistory([]);
    setReply("");
    setUpdates([]);
    setProblem("");
    setSilentNote(false);
  }, []);

  const send = useCallback(async (text: string, images: string[] = []) => {
    // A picture sent without words still asks something.
    const utterance = text.trim() || (images.length ? "What is in this picture?" : "");
    if (busy || !utterance) return false;
    setBusy(true);
    setPending(utterance);
    setPendingImages(images);
    setReply("");
    setUpdates([]);
    setProblem("");
    setSilentNote(false);
    let answer = "";
    try {
      // Only these endpoints accept Turn.conversation_id; bee-console chat has a
      // different, stricter body. A fresh ID on Restart keeps independent chats' leases apart.
      const extra = body.current as { conversation_id?: unknown } | undefined;
      const supplied = extra !== undefined && "conversation_id" in extra;
      const supportsConversation = endpoint === "/me/chat" || endpoint === "/test";
      let session: { endpoint: string; id: string } | null = null;
      if (supportsConversation && !supplied) {
        if (conversation.current?.endpoint !== endpoint) {
          conversation.current = { endpoint, id: crypto.randomUUID() };
        }
        session = conversation.current;
      }
      let complete = false;
      for await (const { kind, data } of chatStream(endpoint, {
        text: utterance,
        history: history.slice(-historyLimit).map(({ role, content }) => ({ role, content: content.slice(0, messageLimit) })),
        ...(images.length ? { images } : {}), ...body.current,
        ...(session ? { conversation_id: session.id } : {}),
      })) {
        if (kind === "delta" && typeof data.text === "string") {
          if (data.phase === "progress") setUpdates(current => [...current, data.text!.trim()]);
          else {
            answer += data.text;
            setReply(answer);
          }
        } else if (kind === "error") {
          throw new Error(data.message ?? "Conversation unavailable.");
        } else if (kind === "done") {
          complete = true;
          setSilentNote(data.silent === true);
          finished.current?.({ trace_id: data.trace_id, silent: data.silent });
          break;
        }
      }
      if (!complete) throw new Error("The conversation stream ended early.");
      const trimmed = answer.trim();
      if (trimmed) {
        setHistory(current => [...current,
          { role: "user" as const, content: utterance.slice(-messageLimit), ...(images.length ? { images } : {}) },
          { role: "assistant" as const, content: trimmed.slice(0, messageLimit) },
        ].slice(-historyLimit));
      }
      return true;
    } catch (error) {
      setProblem((error as Error).message);
      failed.current?.(error);
      return false;
    } finally {
      setBusy(false);
      setPending("");
      setPendingImages([]);
    }
  }, [busy, endpoint, history]);

  async function queueResearch(text: string, submit: (question: string) => Promise<QueuedResearch>) {
    const question = text.trim();
    if (busy || !question || question.length > 1000) return false;
    setBusy(true);
    setPending(question);
    setPendingImages([]);
    setReply("");
    setUpdates([]);
    setProblem("");
    setSilentNote(false);
    try {
      const job = await submit(question);
      setHistory(current => [...current,
        { role: "user" as const, content: job.instruction },
        { role: "assistant" as const, content: "Research queued. You can keep chatting.", researchId: job.id },
      ].slice(-historyLimit));
      return true;
    } catch (error) {
      setProblem((error as Error).message);
      failed.current?.(error);
      return false;
    } finally {
      setBusy(false);
      setPending("");
    }
  }

  return { history, reply, updates, pending, pendingImages, busy, problem, silentNote, send, queueResearch, restart };
}
