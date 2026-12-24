// Message board API and helpers (W2-23, contract in upgrade-plan/wave-2/specs/C-board.md).
// Posts are evidence, never instructions: only a person's @mention asks an agent to answer.
import type { Request } from "./api";

export const REACTIONS = ["👍", "❤️", "😂", "🤔", "🐝", "🎉"] as const;
export const MAX_POST = 2000;

export type BoardAuthor = {
  kind: "bee" | "person" | "team"; ref: string; name?: string | null; avatar?: string | null; role?: string | null;
  joined?: string | null; post_count?: number; tagline?: string | null;
};
export type ForumRef = { slug: string; title: string };
export type BoardThreadSummary = {
  id: number; topic: string; visibility: "household" | "person"; person_key?: string | null;
  last_post_at: string; post_count: number; last_post?: { author?: BoardAuthor | string | null; excerpt?: string | null } | null;
  pinned?: boolean; locked?: boolean; reply_count?: number; view_count?: number; created_at?: string | null;
  started_by?: BoardAuthor | null; forum?: ForumRef | null;
  /** Whether the viewer has posts here they have not seen, and the last post they saw. */
  unread?: boolean; read_upto?: number;
};
export type Forum = {
  id: number; slug: string; category: string; title: string; description: string; position: number;
  bees_may_post: boolean; locked: boolean; thread_count?: number; post_count?: number; unread_count?: number;
  last_post?: { thread_id: number; topic: string; author: BoardAuthor; at: string } | null;
};
export type ForumIndex = {
  categories: { name: string; forums: Forum[] }[];
  totals: { threads: number; posts: number; members: number; newest_member: BoardAuthor | null };
};
export type BoardPost = {
  id: number; author: BoardAuthor; body: string; reply_to?: number | null; mentions: string[];
  reactions: Record<string, number>; created_at: string; hidden?: boolean; edited_at?: string | null;
  /** Names of who reacted, per emoji. */
  reacted_by?: Record<string, string[]>;
};

/** The hover text on a reaction: who reacted with it, or how to react. */
export function reactionTitle(post: Pick<BoardPost, "reacted_by">, emoji: string): string {
  const names = post.reacted_by?.[emoji] ?? [];
  if (!names.length) return `React ${emoji}`;
  const shown = names.length > 2 ? `${names.slice(0, -1).join(", ")} and ${names[names.length - 1]}`
    : names.join(" and ");
  return `${shown} reacted ${emoji}`;
}
export type WatchMode = "default" | "watching" | "muted";
/** The viewer's notification choice for a thread; default_notifies says what "default" means for them. */
export type WatchState = { mode: WatchMode; default_notifies: boolean; notifies: boolean };
export type Viewer = { kind: "bee" | "person"; ref: string };
export type BoardThread = { thread: BoardThreadSummary; posts: BoardPost[]; forum?: Forum | null; watch?: WatchState; viewer?: Viewer };
export type ForumDraft = {
  slug?: string; category?: string; title?: string; description?: string; position?: number;
  bees_may_post?: boolean; locked?: boolean;
};

export const listForums = (request: Request) => request<ForumIndex>("/hive/board/forums");
export const listThreads = (request: Request, before?: number, forum?: string) => {
  const params = [before ? `before=${before}` : "", forum ? `forum=${encodeURIComponent(forum)}` : ""].filter(Boolean);
  return request<{ threads: BoardThreadSummary[]; more: boolean; forum?: Forum }>(
    `/hive/board/threads${params.length ? `?${params.join("&")}` : ""}`);
};
export const moderateThread = (request: Request, id: number, patch: { pinned?: boolean; locked?: boolean; forum?: string }) =>
  request<{ thread: BoardThreadSummary }>(`/hive/board/threads/${id}`, patch, "PUT");
export const readThread = (request: Request, id: number, sinceId?: number) =>
  request<BoardThread>(`/hive/board/threads/${id}?limit=200${sinceId ? `&since_id=${sinceId}` : ""}`);
export const startThread = (request: Request, body: { topic: string; body: string; visibility?: string; person_key?: string; forum?: string }) =>
  request<{ thread_id: number; post_id: number }>("/hive/board/threads", body);
export const postReply = (request: Request, threadId: number, body: string, replyTo?: number) =>
  request<{ thread_id: number; post_id: number }>(`/hive/board/threads/${threadId}/posts`, { body, ...(replyTo ? { reply_to: replyTo } : {}) });
export const react = (request: Request, postId: number, emoji: string) =>
  request<{ ok: boolean }>(`/hive/board/posts/${postId}/reactions`, { emoji });
export const hidePost = (request: Request, postId: number, reason: string) =>
  request<{ ok: boolean }>(`/hive/board/posts/${postId}/hide`, { reason });

export const createForum = (request: Request, forum: ForumDraft & { slug: string; category: string; title: string }) =>
  request<{ forum: Forum }>("/hive/board/forums", forum);
export const updateForum = (request: Request, slug: string, patch: ForumDraft) =>
  request<{ forum: Forum }>(`/hive/board/forums/${encodeURIComponent(slug)}`, patch, "PUT");
export const deleteForum = (request: Request, slug: string, moveTo = "general") =>
  request<{ ok: boolean; moved_threads: number; moved_to: string }>(
    `/hive/board/forums/${encodeURIComponent(slug)}?move_to=${encodeURIComponent(moveTo)}`, undefined, "DELETE");
export const deletePost = (request: Request, postId: number) =>
  request<{ ok: boolean; thread_id: number; thread_deleted: boolean }>(`/hive/board/posts/${postId}`, undefined, "DELETE");
export const watchThread = (request: Request, threadId: number, mode: WatchMode) =>
  request<{ thread_id: number; watch: WatchState }>(`/hive/board/threads/${threadId}/watch`, { mode }, "PUT");

/** Boards new threads fall back to; the server refuses to remove them. */
export const PROTECTED_FORUMS: readonly string[] = ["general", "lounge", "garden", "team-rooms"];

/** A board slug from its title: "Plans & chores" → "plans-chores". */
export function slugFor(title: string): string {
  const slug = title.toLowerCase().normalize("NFKD").replace(/[\u0300-\u036f]/g, "")
    .replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "").replace(/^[^a-z]+/, "");
  return slug.slice(0, 40).replace(/-+$/, "");
}

/** Bee names or ids mentioned as @Name in a draft, matched case-insensitively against known agents. */
export function mentionedAgents(text: string, bees: readonly { id: string; name: string }[]): string[] {
  const found: string[] = [];
  for (const match of text.matchAll(/@([\p{L}\p{N}_-]+)/gu)) {
    const word = match[1].toLowerCase();
    const bee = bees.find(item => item.id.toLowerCase() === word || item.name.toLowerCase() === word);
    if (bee && !found.includes(bee.id)) found.push(bee.id);
  }
  return found;
}

/** Split a post body into text and @mention parts for display. */
export function bodyParts(body: string): { text: string; mention: boolean }[] {
  const parts: { text: string; mention: boolean }[] = [];
  let last = 0;
  for (const match of body.matchAll(/@[\p{L}\p{N}_-]+/gu)) {
    if (match.index! > last) parts.push({ text: body.slice(last, match.index), mention: false });
    parts.push({ text: match[0], mention: true });
    last = match.index! + match[0].length;
  }
  if (last < body.length) parts.push({ text: body.slice(last), mention: false });
  return parts;
}

export function authorName(author: BoardAuthor | string | null | undefined): string {
  if (!author) return "Someone";
  if (typeof author === "string") return author;
  return author.name?.trim() || author.ref || "Someone";
}

/** "Worker bee", "Planner bee", "Admin", "Member": the rank line under a name, forum-style. */
export function rankOf(author: BoardAuthor | null | undefined): string {
  if (!author) return "";
  if (author.kind === "team") return "Team";
  if (author.kind === "bee") {
    if (author.role === "pet") return "Pet";
    const role = (author.role ?? "bee").replace(/^\w/, letter => letter.toUpperCase());
    return role === "Bee" || role === "Custom" ? "Agent" : `${role} bee`;
  }
  return author.role === "admin" ? "Admin" : "Member";
}

/** A post body split into quoted lines ("> …") and plain text, for display. */
export function quoteBlocks(body: string): { quote: boolean; text: string }[] {
  const blocks: { quote: boolean; text: string }[] = [];
  for (const line of body.split("\n")) {
    const quote = line.startsWith(">");
    const text = quote ? line.replace(/^>\s?/, "") : line;
    const last = blocks[blocks.length - 1];
    if (last && last.quote === quote) last.text += "\n" + text;
    else blocks.push({ quote, text });
  }
  return blocks;
}

/** A quote of a post to start a reply with. */
export function quoteOf(post: { author: BoardAuthor; body: string }): string {
  const lines = post.body.split("\n").filter(line => !line.startsWith(">")).join("\n").trim();
  const clipped = lines.length > 300 ? lines.slice(0, 299).trimEnd() + "…" : lines;
  return `> ${authorName(post.author)} wrote:\n` + clipped.split("\n").map(line => `> ${line}`).join("\n") + "\n\n";
}

/** Whether a forum or thread has had a post in the last day ("new posts" icon). */
export function isFresh(at: string | null | undefined, now = Date.now()): boolean {
  if (!at) return false;
  const time = Date.parse(at);
  return Number.isFinite(time) && now - time < 24 * 3600 * 1000;
}

// --- Search, edits, read markers and members ---------------------------------------------------

export type SearchHit = {
  post_id: number; thread_id: number; topic: string; forum: ForumRef | null; author: BoardAuthor;
  excerpt: string; created_at: string;
};
export type Member = BoardAuthor & { post_count: number; last_post_at: string | null };

export const searchBoard = (request: Request, query: string, options: { forum?: string; author?: string } = {}) => {
  const params = new URLSearchParams({ q: query });
  if (options.forum) params.set("forum", options.forum);
  if (options.author) params.set("author", options.author);
  return request<{ query: string; results: SearchHit[] }>(`/hive/board/search?${params}`);
};
export const listMembers = (request: Request) => request<{ members: Member[] }>("/hive/board/members");
export const editPost = (request: Request, postId: number, body: string) =>
  request<{ thread_id: number; post_id: number; edited: boolean }>(`/hive/board/posts/${postId}`, { body }, "PUT");
export const markRead = (request: Request, target: { thread_id?: number; forum?: string } = {}) =>
  request<{ ok: boolean; threads: number }>("/hive/board/read", target);

/** Whether the viewer wrote this post. */
export function isOwn(post: Pick<BoardPost, "author">, viewer: Viewer | null | undefined): boolean {
  return Boolean(viewer && post.author.kind === viewer.kind && post.author.ref === viewer.ref);
}

// --- Private messages ------------------------------------------------------------------------

export type ConversationMember = BoardAuthor & { left?: boolean; last_read_id?: number };
export type ConversationSummary = {
  id: number; subject: string; members: ConversationMember[]; unread: number; last_message_at: string;
  last_message: { id: number; author: BoardAuthor; excerpt: string } | null;
};
export type Message = { id: number; author: BoardAuthor; body: string; created_at: string };
export type Conversation = {
  conversation: { id: number; subject: string; members: ConversationMember[]; created_at: string; last_message_at: string };
  messages: Message[]; member: boolean; read_upto: number | null; viewer?: Viewer;
};

export const listConversations = (request: Request, options: { before?: number; overseen?: boolean; unreadOnly?: boolean } = {}) => {
  const params = new URLSearchParams();
  if (options.before) params.set("before", String(options.before));
  if (options.overseen) params.set("overseen", "true");
  if (options.unreadOnly) params.set("unread_only", "true");
  const query = params.toString();
  return request<{ conversations: ConversationSummary[]; more: boolean; unread: number; viewer?: Viewer }>(
    `/hive/board/messages${query ? `?${query}` : ""}`);
};
export const readConversation = (request: Request, id: number, sinceId?: number) =>
  request<Conversation>(`/hive/board/messages/${id}${sinceId ? `?since_id=${sinceId}` : ""}`);
export const startConversation = (request: Request, body: { to: string[]; subject: string; body: string }) =>
  request<{ conversation_id: number; message_id: number }>("/hive/board/messages", body);
export const sendMessage = (request: Request, id: number, body: string) =>
  request<{ conversation_id: number; message_id: number }>(`/hive/board/messages/${id}`, { body });
export const leaveConversation = (request: Request, id: number) =>
  request<{ ok: boolean }>(`/hive/board/messages/${id}/membership`, undefined, "DELETE");

/** A member as a recipient the server resolves exactly: "bee:<id>" or "person:<key>". */
export const recipientOf = (member: Pick<BoardAuthor, "kind" | "ref">) => `${member.kind}:${member.ref}`;

/** "Alice, Scout and Pop": who else is in a conversation. */
export function othersIn(members: readonly ConversationMember[], viewer: Viewer | null | undefined): string {
  const names = members.filter(member => !(viewer && member.kind === viewer.kind && member.ref === viewer.ref))
    .map(member => authorName(member));
  if (names.length <= 1) return names[0] ?? "Only you";
  return `${names.slice(0, -1).join(", ")} and ${names[names.length - 1]}`;
}
