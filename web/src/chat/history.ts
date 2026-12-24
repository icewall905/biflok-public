// The person's own thread as the server keeps it: typed and recognised voice turns alike.
import type { ChatMessage } from "./use-chat";

export type StoredMessage = {
  id: string;
  turn: number;
  at: string;
  channel: string;
  role: "user" | "assistant";
  content: string;
};

export type StoredThread = { messages: StoredMessage[]; next_before: number | null };

function shown(message: StoredMessage): ChatMessage {
  return { role: message.role, content: message.content, channel: message.channel, turn: message.turn, at: message.at };
}

/** The thread to open with: everything the server kept, oldest first. */
export function openingThread(thread: StoredThread): ChatMessage[] {
  return thread.messages.map(shown);
}

/** The highest turn already in the thread, so a refresh only adds what is newer. */
export function lastTurn(history: readonly ChatMessage[]): number {
  return history.reduce((highest, message) => Math.max(highest, message.turn ?? 0), 0);
}

/**
 * What a refresh adds: turns newer than any already shown that did not come from this chat.
 * A turn typed here is already in the thread from its own reply, without a turn number.
 */
export function laterTurns(thread: StoredThread, after: number, typedHere = "console"): ChatMessage[] {
  return thread.messages.filter(message => message.turn > after && message.channel !== typedHere).map(shown);
}
