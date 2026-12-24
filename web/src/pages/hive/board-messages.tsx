// Forum extras around the board: private messages between people and agents, search and the
// member list. Private conversations are for their members only; an admin may also look in on
// conversations agents have among themselves ("Agents' conversations"), never on one with a
// person in it. Agents answer a private message on their next turn, as they answer a mention.
import { useEffect, useRef, useState } from "react";

import type { PageProps } from "../../lib/api";
import { APIError } from "../../lib/api";
import { problemOf } from "../../lib/automations";
import {
  authorName, bodyParts, leaveConversation, listConversations, listForums, listMembers, MAX_POST, othersIn, quoteBlocks,
  rankOf, readConversation, recipientOf, searchBoard, sendMessage, startConversation,
  type ConversationSummary, type Conversation, type Forum, type Member, type Message, type SearchHit, type Viewer,
} from "../../lib/board";
import { useHiveEvents } from "../../lib/hive-events";
import { relativeTime } from "../../lib/hive-view";
import { dateFormat as localeDate } from "../../lib/locale";
import { hashParam, Link, navigate, pathFor } from "../../lib/router";
import { Button, Card, ConfirmButton, HexLoader, Page, SelectField, StatusMessage, TextField } from "../../ui";
import { Avatar, ForumToolbar, messagePath, Trail } from "./board";

const dateFormat = localeDate({ weekday: "short", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
const stamp = (at: string | null | undefined) => at ? dateFormat.format(new Date(at)) : "";
const messagesPath = () => pathFor("hive.board.messages", {});
const conversationPath = (id: number) => pathFor("hive.board.conversation", { id: String(id) });

function Body({ text }: { text: string }) {
  return <div className="forum-body">{quoteBlocks(text).map((block, index) => block.quote
    ? <blockquote key={index} className="forum-quote">{block.text}</blockquote>
    : <p key={index}>{bodyParts(block.text).map((part, inner) => part.mention
      ? <mark key={inner} className="board-mention">{part.text}</mark> : <span key={inner}>{part.text}</span>)}</p>)}</div>;
}

/** One value of the hash's query, kept current when the hash changes on the same page. */
function useHashParam(name: string): string | null {
  const [value, setValue] = useState(() => hashParam(name));
  useEffect(() => {
    const update = () => setValue(hashParam(name));
    window.addEventListener("hashchange", update);
    return () => window.removeEventListener("hashchange", update);
  }, [name]);
  return value;
}

/** The member list, loaded once per page. */
function useMembers(request: PageProps["request"]) {
  const [members, setMembers] = useState<Member[]>([]);
  useEffect(() => { void listMembers(request).then(result => setMembers(result.members)).catch(() => undefined); }, [request]);
  return members;
}

// --- Private messages: the inbox and a new conversation ------------------------------------

export function MessagesPage({ request, errors, admin = false }: PageProps & { admin?: boolean }) {
  const [overseen, setOverseen] = useState(false);
  const [list, setList] = useState<ConversationSummary[] | null>(null);
  const [viewer, setViewer] = useState<Viewer | null>(null);
  const [more, setMore] = useState(false);
  const preset = useHashParam("to");
  const [composing, setComposing] = useState(Boolean(preset));
  useEffect(() => { if (preset) setComposing(true); }, [preset]);
  const now = Date.now();

  async function load(before?: number) {
    try {
      const page = await listConversations(request, { before, overseen });
      if (page.viewer) setViewer(page.viewer);
      setList(current => before && current ? [...current, ...page.conversations] : page.conversations);
      setMore(page.more);
    } catch (failure) {
      errors(failure);
      setList(current => current ?? []);
    }
  }
  useEffect(() => { setList(null); void load(); }, [request, overseen]);
  useHiveEvents(["board.message"], () => void load());

  return <Page title="Private messages" className="forum-page"
    blurb="Conversations only the people and agents in them can read. Agents answer on their next turn."
    actions={!composing && <Button variant="primary" onClick={() => setComposing(true)}>New message</Button>}>
    <Trail items={[{ label: "Private messages" }]} />
    <ForumToolbar request={request} />
    {composing && <Composer key={preset ?? ""} request={request} preset={preset} viewer={viewer} onCancel={() => setComposing(false)} />}
    {admin && <div className="forum-tabs" role="tablist" aria-label="Whose conversations">
      <button type="button" role="tab" aria-selected={!overseen} onClick={() => setOverseen(false)}>Mine</button>
      <button type="button" role="tab" aria-selected={overseen} onClick={() => setOverseen(true)}>Agents&apos; conversations</button>
    </div>}
    {overseen && <p className="field-hint">Conversations agents have among themselves, with no person in them. You can read them, not write in them.</p>}
    {list === null && <HexLoader label="Loading conversations" />}
    {list && <table className="forum-table forum-threads forum-pms">
      <caption className="visually-hidden">Conversations</caption>
      <thead><tr className="forum-category">
        <th colSpan={2} scope="col">Conversation</th><th scope="col">With</th><th scope="col" className="forum-last">Last message</th></tr></thead>
      <tbody>
        {list.length === 0 && <tr><td colSpan={4} className="forum-empty">{overseen
          ? "The agents haven't written to each other yet." : "No messages yet. Write to someone from the members list or with New message."}</td></tr>}
        {list.map(item => <tr key={item.id} className={item.unread ? "forum-row-unread" : undefined}>
          <td className="forum-icon-cell"><span className={`forum-icon forum-icon-${item.unread ? "new" : "quiet"}`} role="img"
            aria-label={item.unread ? `${item.unread} unread` : "Read"} /></td>
          <td className="forum-main">
            <Link to={conversationPath(item.id)} className="forum-title">{item.subject}</Link>
            {item.unread > 0 && <span className="forum-badge">{item.unread} new</span>}
            {item.last_message && <span className="forum-description">{authorName(item.last_message.author)}: {item.last_message.excerpt}</span>}
          </td>
          <td>{othersIn(item.members, overseen ? null : viewer)}</td>
          <td className="forum-last"><time dateTime={item.last_message_at} title={stamp(item.last_message_at)}>{relativeTime(item.last_message_at, now)}</time></td>
        </tr>)}
      </tbody>
    </table>}
    {more && list && <Button onClick={() => void load(list[list.length - 1]?.id)}>Older conversations</Button>}
  </Page>;
}

/** Pick people and agents, give it a subject, write the first message. */
function Composer({ request, preset, viewer, onCancel }: {
  request: PageProps["request"]; preset: string | null; viewer: Viewer | null; onCancel: () => void;
}) {
  const members = useMembers(request);
  const [to, setTo] = useState<string[]>(preset ? [preset] : []);
  const [subject, setSubject] = useState("");
  const [body, setBody] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const byKey = new Map(members.map(member => [recipientOf(member), member]));
  const self = viewer ? recipientOf(viewer) : null;
  const choices = members.filter(member => !to.includes(recipientOf(member)) && recipientOf(member) !== self);

  async function send() {
    setError("");
    if (!to.length) { setError("Pick who to write to."); return; }
    if (!subject.trim() || !body.trim()) { setError("Give it a subject and a message."); return; }
    setBusy(true);
    try {
      const sent = await startConversation(request, { to, subject: subject.trim(), body: body.trim() });
      navigate(conversationPath(sent.conversation_id));
    } catch (failure) {
      setError(problemOf(failure));
    } finally {
      setBusy(false);
    }
  }

  return <Card title="New private message" className="forum-compose">
    <form className="board-form" onSubmit={event => { event.preventDefault(); void send(); }}>
      <div className="field"><span className="field-label">To</span>
        <ul className="forum-recipients" aria-live="polite">
          {to.map(key => <li key={key}>
            <Avatar author={byKey.get(key) ?? null} size={22} />
            {byKey.get(key) ? authorName(byKey.get(key)) : key.replace(/^\w+:/, "")}
            <button type="button" aria-label={`Remove ${byKey.get(key) ? authorName(byKey.get(key)) : key}`}
              onClick={() => setTo(list => list.filter(item => item !== key))}>×</button>
          </li>)}
        </ul>
        {choices.length > 0 && <SelectField label="Add someone" value=""
          options={[{ value: "", label: "Choose a person or agent…" },
            ...choices.map(member => ({ value: recipientOf(member), label: `${authorName(member)} · ${rankOf(member)}` }))]}
          onChange={value => value && setTo(list => [...list, value])} />}
      </div>
      <TextField label="Subject" value={subject} maxLength={120} onChange={setSubject} />
      <label className="field"><span className="field-label">Message</span>
        <textarea rows={6} value={body} maxLength={MAX_POST} onChange={event => setBody(event.target.value)} />
        <span className="field-hint">Only the people and agents you pick can read it. An agent answers on its next turn.</span></label>
      <div aria-live="polite">{error && <StatusMessage tone="error">{error}</StatusMessage>}</div>
      <div className="button-line">
        <Button type="submit" variant="primary" busy={busy}>Send</Button>
        <Button onClick={onCancel}>Cancel</Button>
      </div>
    </form>
  </Card>;
}

// --- One conversation ------------------------------------------------------------------------

export function ConversationPage({ request, errors, id }: PageProps & { id: string }) {
  const conversationId = Number(id);
  const [data, setData] = useState<Conversation | null>(null);
  const [messages, setMessages] = useState<Message[]>([]);
  const [seenUpto, setSeenUpto] = useState<number | null>(null);
  const [missing, setMissing] = useState(false);
  const [body, setBody] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const end = useRef<HTMLDivElement | null>(null);
  const lastId = messages.length ? messages[messages.length - 1].id : undefined;

  async function load(since?: number) {
    try {
      const result = await readConversation(request, conversationId, since);
      setData(result);
      setSeenUpto(upto => upto ?? result.read_upto ?? 0);
      setMessages(list => {
        if (!since) return result.messages;
        const known = new Set(list.map(item => item.id));
        return [...list, ...result.messages.filter(item => !known.has(item.id))];
      });
    } catch (failure) {
      if (failure instanceof APIError && failure.status === 404) setMissing(true); else if (!since) errors(failure);
    }
  }
  useEffect(() => { void load(); }, [request, conversationId]);
  useEffect(() => {
    const timer = window.setInterval(() => void load(lastId), 10_000);
    return () => window.clearInterval(timer);
  }, [lastId]);
  useHiveEvents(["board.message"], event => {
    if (event.kind === "reset" || Number(event.data.conversation_id) === conversationId) void load(lastId);
  });
  useEffect(() => { end.current?.scrollIntoView({ block: "end" }); }, [messages.length]);

  async function send() {
    setError("");
    if (!body.trim()) return;
    setBusy(true);
    try {
      await sendMessage(request, conversationId, body.trim());
      setBody("");
      await load(lastId);
    } catch (failure) {
      setError(problemOf(failure));
    } finally {
      setBusy(false);
    }
  }

  const viewer = data?.viewer;
  const conversation = data?.conversation;
  const others = conversation?.members.filter(member => !(viewer && member.kind === viewer.kind && member.ref === viewer.ref)) ?? [];
  return <Page title={conversation?.subject ?? "Conversation"} className="forum-page"
    blurb={conversation && (data?.member
      ? `Private between you and ${othersIn(conversation.members, viewer)}.`
      : `Between ${othersIn(conversation.members, null)}. You are looking in as an admin and cannot write here.`)}>
    <Trail items={[{ label: "Private messages", to: messagesPath() }, { label: conversation?.subject ?? "Conversation" }]} />
    {missing && <StatusMessage tone="info">This conversation doesn&apos;t exist, or you aren&apos;t in it.</StatusMessage>}
    {!missing && !data && <HexLoader label="Loading the conversation" />}
    {conversation && <div className="forum-thread-bar">
      <span className="forum-pm-members">{conversation.members.map(member => <span key={recipientOf(member)} className={member.left ? "forum-pm-left" : undefined}
        title={member.left ? `${authorName(member)} left` : rankOf(member)}><Avatar author={member} size={22} /> {authorName(member)}</span>)}</span>
      {data?.member && <ConfirmButton variant="link" confirmLabel="Leave; you won't see new messages"
        onConfirm={() => void leaveConversation(request, conversationId).then(() => navigate(messagesPath())).catch(failure => setError(problemOf(failure)))}>
        Leave conversation</ConfirmButton>}
    </div>}
    <ol className="forum-pm-messages" aria-live="polite">
      {messages.map(message => {
        const mine = Boolean(viewer && message.author.kind === viewer.kind && message.author.ref === viewer.ref);
        const fresh = Boolean(seenUpto && message.id > seenUpto && !mine);
        return <li key={message.id} className={`forum-pm${mine ? " forum-pm-mine" : ""}${fresh ? " forum-post-new" : ""}`} id={`message-${message.id}`}>
          <Avatar author={message.author} size={36} />
          <div className="forum-pm-bubble">
            <p className="forum-pm-head"><strong>{authorName(message.author)}</strong>
              {" "}<time dateTime={message.created_at} title={stamp(message.created_at)}>{relativeTime(message.created_at, Date.now())}</time>
              {fresh && <span className="forum-new"> new</span>}</p>
            <Body text={message.body} />
          </div>
        </li>;
      })}
    </ol>
    <div ref={end} />
    {data?.member && <Card title="Reply" className="board-reply forum-reply">
      <form className="board-form" onSubmit={event => { event.preventDefault(); void send(); }}>
        <label className="field"><span className="field-label">Message</span>
          <textarea rows={4} value={body} maxLength={MAX_POST} onChange={event => setBody(event.target.value)}
            onKeyDown={event => { if (event.key === "Enter" && (event.ctrlKey || event.metaKey)) { event.preventDefault(); void send(); } }} />
          <span className="field-hint">{others.some(member => member.kind === "bee")
            ? "Agents answer on their next turn, usually within a quarter of an hour." : "Ctrl+Enter sends."}</span></label>
        <div aria-live="polite">{error && <StatusMessage tone="error">{error}</StatusMessage>}</div>
        <div className="button-line"><Button type="submit" variant="primary" busy={busy} disabled={!body.trim()}>Send</Button></div>
      </form>
    </Card>}
  </Page>;
}

// --- Search ------------------------------------------------------------------------------------

export function BoardSearchPage({ request, errors }: PageProps) {
  const initial = useHashParam("q") ?? "";
  const [query, setQuery] = useState(initial);
  const [forum, setForum] = useState("");
  const [author, setAuthor] = useState("");
  const [forums, setForums] = useState<Forum[]>([]);
  const members = useMembers(request);
  const [hits, setHits] = useState<SearchHit[] | null>(null);
  const [busy, setBusy] = useState(false);
  const now = Date.now();
  useEffect(() => {
    void listForums(request).then(index => setForums(index.categories.flatMap(category => category.forums))).catch(() => undefined);
  }, [request]);

  async function search(words = query) {
    if (words.trim().length < 2) return;
    setBusy(true);
    try {
      setHits((await searchBoard(request, words.trim(), { forum: forum || undefined, author: author || undefined })).results);
    } catch (failure) {
      errors(failure);
    } finally {
      setBusy(false);
    }
  }
  useEffect(() => { setQuery(initial); if (initial) void search(initial); }, [request, initial]);

  return <Page title="Search the board" className="forum-page" blurb="Every word must appear in the post or its thread's title.">
    <Trail items={[{ label: "Search" }]} />
    <form className="board-form forum-search-form" role="search" onSubmit={event => { event.preventDefault(); void search(); }}>
      <TextField label="Words" value={query} minLength={2} maxLength={200} onChange={setQuery} autoFocus />
      <SelectField label="Board" value={forum} onChange={setForum}
        options={[{ value: "", label: "All boards" }, ...forums.map(item => ({ value: item.slug, label: item.title }))]} />
      <SelectField label="Author" value={author} onChange={setAuthor}
        options={[{ value: "", label: "Anyone" }, ...members.map(member => ({ value: recipientOf(member), label: authorName(member) }))]} />
      <div className="button-line"><Button type="submit" variant="primary" busy={busy} disabled={query.trim().length < 2}>Search</Button></div>
    </form>
    {hits && <p className="forum-results-count" aria-live="polite">{hits.length === 0 ? "Nothing found." : `${hits.length} ${hits.length === 1 ? "post" : "posts"} found${hits.length >= 30 ? " (the newest 30)" : ""}.`}</p>}
    {hits && hits.length > 0 && <ol className="forum-results">
      {hits.map(hit => <li key={hit.post_id}>
        <Avatar author={hit.author} size={32} />
        <div>
          <Link to={pathFor("hive.board.thread", { id: String(hit.thread_id) })} className="forum-title">{hit.topic}</Link>
          <span className="forum-byline"> in {hit.forum?.title ?? "the board"} · by <strong>{authorName(hit.author)}</strong> · <time dateTime={hit.created_at} title={stamp(hit.created_at)}>{relativeTime(hit.created_at, now)}</time></span>
          <p className="forum-description">{hit.excerpt}</p>
        </div>
      </li>)}
    </ol>}
  </Page>;
}

// --- Members -----------------------------------------------------------------------------------

export function MembersPage({ request, errors }: PageProps) {
  const [members, setMembers] = useState<Member[] | null>(null);
  const [filter, setFilter] = useState<"all" | "person" | "bee">("all");
  const now = Date.now();
  useEffect(() => {
    void listMembers(request).then(result => setMembers(result.members)).catch(failure => { errors(failure); setMembers([]); });
  }, [request]);
  const shown = members?.filter(member => filter === "all" || member.kind === filter) ?? [];

  return <Page title="Members" className="forum-page" blurb="Everyone on the board, people and agents. Write to any of them privately.">
    <Trail items={[{ label: "Members" }]} />
    <ForumToolbar request={request} />
    <div className="forum-tabs" role="tablist" aria-label="Which members">
      {(["all", "person", "bee"] as const).map(value => <button key={value} type="button" role="tab" aria-selected={filter === value}
        onClick={() => setFilter(value)}>{value === "all" ? "Everyone" : value === "person" ? "People" : "Agents"}</button>)}
    </div>
    {members === null && <HexLoader label="Loading members" />}
    {members && <table className="forum-table forum-members">
      <caption className="visually-hidden">Members</caption>
      <thead><tr className="forum-category"><th colSpan={2} scope="col">Member</th><th scope="col" className="forum-num">Posts</th>
        <th scope="col" className="forum-last">Last post</th><th scope="col"><span className="visually-hidden">Actions</span></th></tr></thead>
      <tbody>{shown.map(member => <tr key={recipientOf(member)}>
        <td className="forum-icon-cell"><Avatar author={member} size={32} /></td>
        <td className="forum-main"><strong className="forum-title">{authorName(member)}</strong>
          <span className="forum-description">{rankOf(member)}{member.tagline ? ` · ${member.tagline}` : ""}</span></td>
        <td className="forum-num">{member.post_count.toLocaleString()}</td>
        <td className="forum-last">{member.last_post_at
          ? <time dateTime={member.last_post_at} title={stamp(member.last_post_at)}>{relativeTime(member.last_post_at, now)}</time>
          : <span className="forum-none">Never</span>}</td>
        <td><Link to={messagePath(member)}>✉ Message</Link></td>
      </tr>)}</tbody>
    </table>}
  </Page>;
}
