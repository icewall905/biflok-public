// Hale chat panel on the Health page (08 §8.6): the health SSE endpoint posts to
// /admin/api/health/chat and yields delta/done/error events (progress deltas have phase "progress").
// Reuse the house chat pieces so streaming, image limits and prompt restore stay one behaviour.
import { useState } from "react";

import { ChatThread, Composer, useChat } from "../../chat";
import { APIError } from "../../lib/api";
import { Card } from "../../ui";

export const HEALTH_CHAT_ENDPOINT = "/health/chat";
export const HEALTH_CHAT_TEXT_MAX = 4000;
export const HEALTH_CHAT_IMAGES_MAX = 4;
export const HEALTH_CHAT_SUGGESTIONS = [
  "Log breakfast: oats and coffee",
  "How am I doing this week?",
  "What should I train today?",
] as const;

const IMAGE_DATA_URL = /^data:image\/[a-z0-9.+-]+;base64,/i;

/** The endpoint's own body rules (HealthChatBody): text up to 4,000 chars, max four image data URLs. */
export function healthChatPromptProblem(text: string, images: readonly string[] = []): string {
  if (images.length > HEALTH_CHAT_IMAGES_MAX) return `Up to ${HEALTH_CHAT_IMAGES_MAX} pictures a message.`;
  if (images.some(image => !IMAGE_DATA_URL.test(image))) return "Each picture must be an image data URL.";
  if (text.trim().length > HEALTH_CHAT_TEXT_MAX) {
    return `Messages can be up to ${HEALTH_CHAT_TEXT_MAX.toLocaleString("en")} characters.`;
  }
  if (!text.trim() && images.length === 0) return "Write a message or attach a picture.";
  return "";
}

/** An image-only message still sends text: the endpoint requires a non-empty text field. */
export function healthChatText(text: string, images: readonly string[] = []): string {
  return text.trim() || (images.length ? "What is in this picture?" : "");
}

export function HealthChatPanel({ errors, endpoint = HEALTH_CHAT_ENDPOINT }: {
  errors: (error: unknown) => void; endpoint?: string;
}) {
  const chat = useChat({
    endpoint,
    onError: error => { if (error instanceof APIError && error.status === 401) errors(error); },
  });
  const [prompt, setPrompt] = useState("");
  const [pictures, setPictures] = useState<string[]>([]);
  const [problem, setProblem] = useState("");

  async function send() {
    const check = healthChatPromptProblem(prompt, pictures);
    if (check) { setProblem(check); return; }
    const text = prompt;
    const images = pictures;
    setPrompt("");
    setPictures([]);
    setProblem("");
    // Restore what was typed and attached when the turn fails, so nothing is lost.
    if (!(await chat.send(healthChatText(text, images), images))) {
      setPrompt(text);
      setPictures(images);
    }
  }

  return <Card as="div" className="chat">
    <header className="chat-head">
      <strong>Chat with Hale</strong>
      <span className="quiet fine">Your health data and principles guide the answer.</span>
    </header>
    <ChatThread history={chat.history} pending={chat.pending} pendingImages={chat.pendingImages}
      busy={chat.busy} reply={chat.reply} updates={chat.updates} silentNote={chat.silentNote}
      problem={problem || chat.problem} silentText="Hale had nothing to say."
      empty={<div className="chat-empty">
        <p>Ask Hale about your day, or log a meal, weight or symptom.</p>
        <div className="chat-suggestions">
          {HEALTH_CHAT_SUGGESTIONS.map(text => <button type="button" key={text}
            onClick={() => { setPrompt(text); setProblem(""); }}>{text}</button>)}
        </div>
      </div>} />
    <Composer value={prompt} onChange={value => { setPrompt(value); setProblem(""); }}
      onSubmit={() => void send()} busy={chat.busy} placeholder="Message Hale…" label="Message Hale"
      inputId="health-chat-prompt" restart={chat.restart} restartDisabled={!chat.history.length}
      hint={`Up to ${HEALTH_CHAT_TEXT_MAX.toLocaleString("en")} characters and ${HEALTH_CHAT_IMAGES_MAX} pictures. Enter sends, Shift and Enter starts a new line.`}
      pictures={pictures} onPictures={setPictures} />
  </Card>;
}
