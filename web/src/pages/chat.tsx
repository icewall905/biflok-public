import { useEffect, useState } from "react";

import { Chat } from "../chat";
import type { PageProps } from "../lib/api";
import { Link } from "../lib/router";
import { useResearchSubmission } from "../lib/research";
import { Card, Page } from "../ui";

type Assistant = { choice: string; options: Array<{ id: string; name: string }> };

/** Home's Talk button lands on `#/chat?voice=1`; the router's hash rewrite drops the query, so read it once. */
function asksForVoice(): boolean {
  if (typeof location === "undefined") return false;
  const hash = location.hash.includes("?") ? location.hash.slice(location.hash.indexOf("?") + 1) : "";
  return new URLSearchParams(hash).get("voice") === "1"
    || new URLSearchParams(location.search).get("voice") === "1";
}

export function ChatPage({ request, errors, initialVoiceMode }: PageProps & { initialVoiceMode?: boolean }) {
  const submitResearch = useResearchSubmission(request);
  const [assistant, setAssistant] = useState<Assistant>();
  const [voiceMode] = useState(() => initialVoiceMode ?? asksForVoice());
  useEffect(() => {
    void request<Assistant>("/me/assistant").then(setAssistant).catch(error => {
      if ((error as { status?: number }).status !== 401) errors(error);
    });
  }, [request]);

  const name = assistant?.options.find(option => option.id === assistant.choice)?.name ?? "your assistant";
  return <Page title="Chat"
    actions={<Link to="/me/assistant">Answers as <strong>{name}</strong> →</Link>}>
    <Card as="div" className="chat">
      <Chat endpoint="/me/chat" historyEndpoint="/me/chat/history" promptId="chat-prompt" placeholder={`Message ${name}…`}
        initialVoiceMode={voiceMode} submitResearch={submitResearch}
        silentText="It stayed silent for that turn."
        onError={error => { if ((error as { status?: number }).status === 401) errors(error); }} />
    </Card>
  </Page>;
}
