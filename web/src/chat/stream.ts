// One SSE parser for every chat surface. The endpoint is relative to /admin/api.
import { APIError } from "../lib/api";

export type ChatEventData = {
  text?: string;
  phase?: string;
  message?: string;
  silent?: boolean;
  trace_id?: number;
};

export type ChatEvent = { kind: string; data: ChatEventData };

export async function* chatStream(endpoint: string, body: object): AsyncGenerator<ChatEvent> {
  const response = await fetch(`/admin/api${endpoint}`, {
    method: "POST",
    headers: { "Content-Type": "application/json", Accept: "text/event-stream" },
    body: JSON.stringify(body),
  });
  if (!response.ok || !response.body || !response.headers.get("content-type")?.startsWith("text/event-stream")) {
    const data = await response.json().catch(() => null);
    throw new APIError(response.status, typeof data?.detail === "string" ? data.detail : "Conversation unavailable.",
      data?.detail?.trace_id);
  }
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  try {
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += value;
      let end = buffer.indexOf("\n\n");
      while (end !== -1) {
        const lines = buffer.slice(0, end).split("\n");
        buffer = buffer.slice(end + 2);
        const kind = lines.find(line => line.startsWith("event:"))?.slice(6).trim();
        const data = lines.filter(line => line.startsWith("data:")).map(line => line.slice(5)).join("\n");
        if (kind && data) yield { kind, data: JSON.parse(data) as ChatEventData };
        end = buffer.indexOf("\n\n");
      }
    }
  } finally { await reader.cancel(); }
}
