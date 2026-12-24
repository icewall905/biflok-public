// HTTP helpers for the admin API. Every console module calls through here.

type RequestMethod = "POST" | "PUT" | "DELETE" | "PATCH";
export type RequestOptions = { signal?: AbortSignal };
export type Request = <T>(path: string, body?: object, method?: RequestMethod, options?: RequestOptions) => Promise<T>;
export type PageProps = { request: Request; errors: (error: unknown) => void };

export class APIError extends Error {
  constructor(public status: number, message: string, public traceId?: number, public detail?: unknown) {
    super(message);
  }
}

export const query = (params: Record<string, string | number>) =>
  "?" + Object.entries(params).map(([key, value]) => `${key}=${encodeURIComponent(String(value))}`).join("&");

export const UNREACHABLE = "Biflok could not be reached. Check the connection and try again.";

/** fetch, with one retry for a read whose connection dropped (Firefox: "NetworkError when attempting
 *  to fetch resource"). A write is never retried: it may have reached the server. */
async function send(url: string, init: RequestInit | undefined): Promise<Response> {
  try {
    return await fetch(url, init);
  } catch (error) {
    if (init?.signal?.aborted || !(error instanceof TypeError)) throw error;
    if (init?.method && init.method !== "GET") throw new APIError(0, UNREACHABLE);
    await new Promise(resolve => setTimeout(resolve, 400));
    init?.signal?.throwIfAborted();
    try {
      return await fetch(url, init);
    } catch (retry) {
      if (init?.signal?.aborted || !(retry instanceof TypeError)) throw retry;
      throw new APIError(0, UNREACHABLE);
    }
  }
}

export async function api<T>(path: string, body?: object, method?: RequestMethod, options?: RequestOptions): Promise<T> {
  const init: RequestInit | undefined = body ? {
    method: method ?? "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  } : method ? { method } : undefined;
  const response = await send(`/admin/api${path}`, options?.signal ? { ...init, signal: options.signal } : init);
  const data = await response.json().catch(() => null);
  options?.signal?.throwIfAborted();
  if (!response.ok) {
    const detail = data?.detail;
    const invalid = Array.isArray(detail) ? detail[0] : undefined;
    throw new APIError(response.status,
      typeof detail === "string" ? detail : invalid?.msg ?? detail?.message ?? "Biflok is unavailable.",
      detail?.trace_id, detail);
  }
  return data as T;
}

export async function* conversationEvents(body: object) {
  const response = await fetch("/admin/api/test", {
    method: "POST",
    headers: { "Content-Type": "application/json", Accept: "text/event-stream" },
    body: JSON.stringify(body),
  });
  if (!response.ok || !response.body || !response.headers.get("content-type")?.startsWith("text/event-stream")) {
    const data = await response.json().catch(() => null);
    throw new APIError(response.status, typeof data?.detail === "string" ? data.detail : "Conversation unavailable.");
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
        if (kind && data) yield { kind, data: JSON.parse(data) };
        end = buffer.indexOf("\n\n");
      }
    }
  } finally { await reader.cancel(); }
}
