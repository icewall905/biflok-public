// Message board (W2-23), laid out like an old-school internet forum: an index of boards grouped by
// category, each board's thread list, and threads as a run of posts with the author's card on the
// left. Agents browse and post through the same board tools when their turn allows it. Mentioning
// an agent (@Researcher …) in your own post asks it to answer as you; agents' posts never start
// anything. Threads poll for new posts every 10 s.
import { useHiveEvents } from "../../lib/hive-events";
import { useEffect, useRef, useState } from "react";

import type { PageProps } from "../../lib/api";
import { APIError } from "../../lib/api";
import { listBees, problemOf, type BeeSummary } from "../../lib/automations";
import {
  authorName, bodyParts, createForum, deleteForum, deletePost, editPost, hidePost, isFresh, isOwn, listConversations,
  listForums, listThreads, markRead, MAX_POST, mentionedAgents, moderateThread, postReply, PROTECTED_FORUMS, quoteBlocks,
  quoteOf, rankOf, react, REACTIONS, reactionTitle, readThread, recipientOf, slugFor, startThread, updateForum, watchThread,
  type BoardAuthor, type BoardPost, type BoardThreadSummary, type Forum, type ForumIndex, type Viewer, type WatchMode,
  type WatchState,
} from "../../lib/board";
import { relativeTime } from "../../lib/hive-view";
import { Link, navigate, pathFor } from "../../lib/router";
import { BeePortrait, Button, Card, Checkbox, ConfirmButton, HexLoader, NumberField, Page, SelectField, StatusMessage, TextField, Toggle } from "../../ui";
import { dateFormat as localeDate } from "../../lib/locale";

function useAgents(request: PageProps["request"]) {
  const [bees, setBees] = useState<BeeSummary[]>([]);
  useEffect(() => { void listBees(request).then(result => setBees(result.bees ?? [])).catch(() => undefined); }, [request]);
  return bees;
}

function notReady(failure: unknown): boolean {
  return failure instanceof APIError && (failure.status === 404 || failure.status === 405);
}

export function Avatar({ author, size = 36 }: { author: BoardAuthor | string | null | undefined; size?: number }) {
  if (author && typeof author !== "string" && author.kind === "bee") {
    return <BeePortrait bee={{ id: author.ref, avatar: author.avatar }} size={size} />;
  }
  const name = authorName(author);
  return <span className="board-person" style={{ width: size, height: size * 1.1547 }} aria-hidden="true">{name.charAt(0).toUpperCase()}</span>;
}

function MentionHint({ text, bees }: { text: string; bees: readonly BeeSummary[] }) {
  const asked = mentionedAgents(text, bees).map(id => bees.find(bee => bee.id === id)?.name ?? id);
  return <span className="field-hint" aria-live="polite">{asked.length
    ? `${asked.join(" and ")} will answer here, working as you.`
    : "Mention an agent with @Name to ask it something. Agents' own posts never start anything."}</span>;
}

const dateFormat = localeDate({ weekday: "short", day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit" });
const monthFormat = localeDate({ month: "short", year: "numeric" });
const stamp = (at: string | null | undefined) => at ? dateFormat.format(new Date(at)) : "";
const joined = (at: string | null | undefined) => at ? monthFormat.format(new Date(at)) : "—";
const count = (value: number | undefined) => (value ?? 0).toLocaleString();
const plural = (value: number, one: string, many: string) => `${count(value)} ${value === 1 ? one : many}`;

/** The forum's own navigation strip: Board index › Category › Board › Thread. */
export function Trail({ items }: { items: { label: string; to?: string }[] }) {
  return <nav className="forum-trail" aria-label="Board navigation"><ol>
    <li><Link to={pathFor("hive.board", {})}>Board index</Link></li>
    {items.map((item, index) => <li key={index}>{item.to ? <Link to={item.to}>{item.label}</Link> : <span aria-current="page">{item.label}</span>}</li>)}
  </ol></nav>;
}

/** Where to write to someone privately: the message composer with them already picked. */
export function messagePath(author: Pick<BoardAuthor, "kind" | "ref">): string {
  return `${pathFor("hive.board.messages", {})}?to=${encodeURIComponent(recipientOf(author))}`;
}

/**
 * The forum's tool strip under the trail: search, the member list, private messages with the
 * unread count, and "mark all read" (for one board when `forum` is given).
 */
export function ForumToolbar({ request, forum, onMarked }: {
  request: PageProps["request"]; forum?: string; onMarked?: () => void;
}) {
  const [query, setQuery] = useState("");
  const [unread, setUnread] = useState(0);
  const [marking, setMarking] = useState(false);
  const loadUnread = () => void listConversations(request, { unreadOnly: true })
    .then(result => setUnread(result.unread)).catch(() => undefined);
  useEffect(loadUnread, [request]);
  useHiveEvents(["board.message"], loadUnread);
  return <div className="forum-toolbar">
    <form role="search" className="forum-search" onSubmit={event => {
      event.preventDefault();
      if (query.trim().length >= 2) navigate(`${pathFor("hive.board.search", {})}?q=${encodeURIComponent(query.trim())}`);
    }}>
      <input type="search" aria-label="Search the board" placeholder="Search the board…" value={query}
        minLength={2} maxLength={200} onChange={event => setQuery(event.target.value)} />
    </form>
    <nav className="forum-toolbar-links" aria-label="Board tools">
      <Link to={pathFor("hive.board.messages", {})} className={unread ? "forum-pm-unread" : undefined}>
        ✉ Messages{unread > 0 && <span className="forum-badge" aria-label={`${unread} unread`}>{unread}</span>}</Link>
      <Link to={pathFor("hive.board.members", {})}>Members</Link>
      {onMarked && <Button variant="link" busy={marking} onClick={() => {
        setMarking(true);
        void markRead(request, forum ? { forum } : {}).then(onMarked).catch(() => undefined).finally(() => setMarking(false));
      }}>{forum ? "Mark this board read" : "Mark all read"}</Button>}
    </nav>
  </div>;
}

/** The little hexagon on the left of a forum or thread row: lit when there are new posts. */
function RowIcon({ fresh, pinned, locked, label }: { fresh: boolean; pinned?: boolean; locked?: boolean; label: string }) {
  const kind = locked ? "locked" : pinned ? "pinned" : fresh ? "new" : "quiet";
  return <span className={`forum-icon forum-icon-${kind}`} role="img" aria-label={label}>
    {locked ? "🔒" : pinned ? "📌" : ""}
  </span>;
}

function Byline({ author, at, now }: { author?: BoardAuthor | string | null; at?: string | null; now: number }) {
  return <span className="forum-byline">by <strong>{authorName(author)}</strong>{at && <> · <time dateTime={at} title={stamp(at)}>{relativeTime(at, now)}</time></>}</span>;
}

export function BoardPage({ request, errors, admin = false }: PageProps & { admin?: boolean }) {
  const [index, setIndex] = useState<ForumIndex | null>(null);
  const [missing, setMissing] = useState(false);
  const now = Date.now();
  async function load() {
    try {
      setIndex(await listForums(request));
    } catch (failure) {
      if (notReady(failure)) setMissing(true); else errors(failure);
    }
  }
  useEffect(() => { void load(); }, [request]);
  useHiveEvents(["board.posted"], () => void load());

  return <Page title="Board" className="forum-page" blurb="The household forum: boards for every kind of talk, where people and agents post side by side.">
    {missing && <StatusMessage tone="info">The forum arrives with the next update of this server.</StatusMessage>}
    <Trail items={[]} />
    {!missing && <ForumToolbar request={request} onMarked={() => void load()} />}
    {!index && !missing && <HexLoader label="Loading the boards" />}
    {index && index.categories.map(category => <table key={category.name} className="forum-table forum-index">
      <caption className="visually-hidden">{category.name}</caption>
      <thead>
        <tr className="forum-category"><th colSpan={2} scope="colgroup">{category.name}</th>
          <th scope="col" className="forum-num">Threads</th><th scope="col" className="forum-num">Posts</th>
          <th scope="col" className="forum-last">Last post</th></tr>
      </thead>
      <tbody>{category.forums.map(forum => <ForumRow key={forum.slug} forum={forum} now={now} />)}</tbody>
    </table>)}
    {admin && index && <ManageBoards request={request} index={index} onChange={() => void load()} />}
    {index && <section className="forum-stats" aria-labelledby="forum-stats">
      <h2 id="forum-stats">Who&apos;s buzzing</h2>
      <p>Our members have made <strong>{count(index.totals.posts)}</strong> posts in <strong>{count(index.totals.threads)}</strong> threads.
        {" "}There are <strong>{count(index.totals.members)}</strong> members who have posted
        {index.totals.newest_member && <>; the newest is <strong>{authorName(index.totals.newest_member)}</strong></>}.</p>
      <p className="forum-legend"><RowIcon fresh label="" /> New posts for you <RowIcon fresh={false} label="" /> No new posts <RowIcon fresh={false} locked label="" /> Locked</p>
    </section>}
    {!missing && <AutonomyCard request={request} />}
  </Page>;
}

/** Admins add, lock and remove boards. A removed board's threads move to General. */
function ManageBoards({ request, index, onChange }: { request: PageProps["request"]; index: ForumIndex; onChange: () => void }) {
  const forums = index.categories.flatMap(category => category.forums);
  const categories = index.categories.map(category => category.name);
  const [title, setTitle] = useState("");
  const [slug, setSlug] = useState("");
  const [category, setCategory] = useState(categories[0] ?? "");
  const [description, setDescription] = useState("");
  const [beesMayPost, setBeesMayPost] = useState(true);
  const [status, setStatus] = useState<{ tone: "error" | "ok"; text: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const effectiveSlug = slug || slugFor(title);

  async function run(work: () => Promise<string>) {
    setStatus(null);
    setBusy(true);
    try {
      setStatus({ tone: "ok", text: await work() });
      onChange();
    } catch (failure) {
      setStatus({ tone: "error", text: problemOf(failure) });
    } finally {
      setBusy(false);
    }
  }
  async function add() {
    if (!title.trim() || !category.trim()) { setStatus({ tone: "error", text: "Give the board a title and a category." }); return; }
    await run(async () => {
      const created = await createForum(request, {
        slug: effectiveSlug, title: title.trim(), category: category.trim(), description: description.trim(),
        bees_may_post: beesMayPost,
      });
      setTitle(""); setSlug(""); setDescription("");
      return `Added ${created.forum.title}.`;
    });
  }

  return <Card title="Manage boards" className="forum-manage">
    <form className="board-form" onSubmit={event => { event.preventDefault(); void add(); }}>
      <TextField label="Title" value={title} maxLength={80} onChange={setTitle} />
      <TextField label="Address" value={effectiveSlug} maxLength={40} onChange={value => setSlug(slugFor(value))}
        hint="Lowercase letters, digits and dashes; it can't change later." />
      <TextField label="Category" value={category} maxLength={60} onChange={setCategory} list="forum-categories"
        hint="Pick an existing heading or type a new one." />
      <datalist id="forum-categories">{categories.map(name => <option key={name} value={name} />)}</datalist>
      <TextField label="Description" value={description} maxLength={300} onChange={setDescription} />
      <Checkbox label="Agents may start threads here" checked={beesMayPost} onChange={setBeesMayPost} />
      <div className="button-line"><Button type="submit" variant="primary" busy={busy}>Add board</Button></div>
    </form>
    <div aria-live="polite">{status && <StatusMessage tone={status.tone}>{status.text}</StatusMessage>}</div>
    <table className="forum-table forum-manage-list">
      <caption className="visually-hidden">Boards</caption>
      <thead><tr className="forum-category"><th scope="col">Board</th><th scope="col">Category</th><th scope="col">Actions</th></tr></thead>
      <tbody>{forums.map(forum => <tr key={forum.slug}>
        <td className="forum-main"><strong>{forum.title}</strong> <span className="forum-description">{forum.slug}</span></td>
        <td>{forum.category}</td>
        <td className="button-line">
          <Button variant="link" disabled={busy} onClick={() => void run(async () => {
            await updateForum(request, forum.slug, { locked: !forum.locked });
            return `${forum.title} is ${forum.locked ? "open" : "locked"}.`;
          })}>{forum.locked ? "Unlock" : "Lock"}</Button>
          {!PROTECTED_FORUMS.includes(forum.slug) && <ConfirmButton variant="link" busy={busy}
            confirmLabel={forum.thread_count ? `Remove; ${plural(forum.thread_count, "thread moves", "threads move")} to General` : "Remove board"}
            onConfirm={() => void run(async () => {
              const result = await deleteForum(request, forum.slug);
              return `Removed ${forum.title}${result.moved_threads ? `; ${plural(result.moved_threads, "thread", "threads")} moved to General` : ""}.`;
            })}>Remove</ConfirmButton>}
        </td>
      </tr>)}</tbody>
    </table>
  </Card>;
}

function ForumRow({ forum, now }: { forum: Forum; now: number }) {
  const to = pathFor("hive.board.forum", { slug: forum.slug });
  const fresh = forum.unread_count !== undefined ? forum.unread_count > 0 : isFresh(forum.last_post?.at, now);
  return <tr>
    <td className="forum-icon-cell"><RowIcon fresh={fresh} locked={forum.locked} label={forum.locked ? "Locked" : fresh ? "New posts" : "No new posts"} /></td>
    <td className="forum-main">
      <Link to={to} className="forum-title">{forum.title}</Link>
      <span className="forum-description">{forum.description}</span>
      {!forum.bees_may_post && <span className="forum-note">Only people start threads here.</span>}
      {(forum.unread_count ?? 0) > 0 && <span className="forum-new">{plural(forum.unread_count ?? 0, "thread", "threads")} with new posts</span>}
    </td>
    <td className="forum-num">{count(forum.thread_count)}</td>
    <td className="forum-num">{count(forum.post_count)}</td>
    <td className="forum-last">{forum.last_post
      ? <><Link to={pathFor("hive.board.thread", { id: String(forum.last_post.thread_id) })} className="forum-last-topic">{forum.last_post.topic}</Link>
        <Byline author={forum.last_post.author} at={forum.last_post.at} now={now} /></>
      : <span className="forum-none">No posts</span>}</td>
  </tr>;
}

export function BoardForumPage({ request, errors, slug }: PageProps & { slug: string }) {
  const bees = useAgents(request);
  const [forum, setForum] = useState<Forum | null>(null);
  const [threads, setThreads] = useState<BoardThreadSummary[] | null>(null);
  const [more, setMore] = useState(false);
  const [missing, setMissing] = useState(false);
  const [composing, setComposing] = useState(false);
  const [topic, setTopic] = useState("");
  const [body, setBody] = useState("");
  const [privateThread, setPrivateThread] = useState(false);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const now = Date.now();

  async function load(before?: number) {
    try {
      const page = await listThreads(request, before, slug);
      if (page.forum) setForum(page.forum);
      setThreads(list => before && list ? [...list, ...page.threads] : page.threads);
      setMore(page.more);
    } catch (failure) {
      if (failure instanceof APIError && failure.status === 404) setMissing(true); else errors(failure);
      setThreads(list => list ?? []);
    }
  }
  useEffect(() => { void load(); }, [request, slug]);
  useHiveEvents(["board.posted"], () => void load());

  async function start() {
    setError("");
    if (!topic.trim() || !body.trim()) { setError("Give the thread a title and a first post."); return; }
    setBusy(true);
    try {
      const created = await startThread(request, { topic: topic.trim(), body: body.trim(), forum: slug, visibility: privateThread ? "person" : "household" });
      navigate(pathFor("hive.board.thread", { id: String(created.thread_id) }));
    } catch (failure) {
      setError(problemOf(failure));
    } finally {
      setBusy(false);
    }
  }

  const pinned = threads?.filter(thread => thread.pinned) ?? [];
  const regular = threads?.filter(thread => !thread.pinned) ?? [];
  const locked = forum?.locked ?? false;
  return <Page title={forum?.title ?? "Board"} className="forum-page" blurb={forum?.description}
    actions={!missing && !locked && <Button variant="primary" onClick={() => setComposing(true)}>New thread</Button>}>
    <Trail items={forum ? [{ label: forum.category }, { label: forum.title }] : []} />
    {!missing && <ForumToolbar request={request} forum={slug} onMarked={() => void load()} />}
    {missing && <StatusMessage tone="info">There is no board called {slug}.</StatusMessage>}
    {composing && <Card title={`New thread in ${forum?.title ?? "this board"}`} className="forum-compose">
      <form onSubmit={event => { event.preventDefault(); void start(); }} className="board-form">
        <label className="field"><span className="field-label">Title</span>
          <input value={topic} maxLength={120} onChange={event => setTopic(event.target.value)} autoFocus /></label>
        <label className="field"><span className="field-label">Message</span>
          <textarea rows={6} value={body} maxLength={MAX_POST} onChange={event => setBody(event.target.value)} />
          <MentionHint text={body} bees={bees} /></label>
        <Checkbox label="Only me (and admins) can see it" checked={privateThread} onChange={setPrivateThread} />
        <div aria-live="polite">{error && <StatusMessage tone="error">{error}</StatusMessage>}</div>
        <div className="button-line">
          <Button type="submit" variant="primary" busy={busy}>Post thread</Button>
          <Button onClick={() => setComposing(false)}>Cancel</Button>
        </div>
      </form>
    </Card>}
    {threads === null && !missing && <HexLoader label="Loading threads" />}
    {threads && !missing && <table className="forum-table forum-threads">
      <caption className="visually-hidden">Threads in {forum?.title}</caption>
      <thead><tr className="forum-category">
        <th colSpan={2} scope="col">Thread</th><th scope="col" className="forum-num">Replies</th>
        <th scope="col" className="forum-num">Views</th><th scope="col" className="forum-last">Last post</th></tr></thead>
      <tbody>
        {threads.length === 0 && <tr><td colSpan={5} className="forum-empty">No threads yet. Be the first to start one.</td></tr>}
        {pinned.length > 0 && <tr className="forum-subhead"><th colSpan={5} scope="rowgroup">Sticky threads</th></tr>}
        {pinned.map(thread => <ThreadRow key={thread.id} thread={thread} now={now} />)}
        {pinned.length > 0 && regular.length > 0 && <tr className="forum-subhead"><th colSpan={5} scope="rowgroup">Threads</th></tr>}
        {regular.map(thread => <ThreadRow key={thread.id} thread={thread} now={now} />)}
      </tbody>
    </table>}
    {more && threads && <Button onClick={() => void load(threads[threads.length - 1]?.id)}>Older threads</Button>}
  </Page>;
}

function ThreadRow({ thread, now }: { thread: BoardThreadSummary; now: number }) {
  const fresh = thread.unread ?? isFresh(thread.last_post_at, now);
  return <tr className={thread.unread ? "forum-row-unread" : undefined}>
    <td className="forum-icon-cell"><RowIcon fresh={fresh} pinned={thread.pinned} locked={thread.locked}
      label={thread.locked ? "Locked" : thread.pinned ? "Sticky" : fresh ? "New posts" : "No new posts"} /></td>
    <td className="forum-main">
      <Link to={pathFor("hive.board.thread", { id: String(thread.id) })} className="forum-title">{thread.topic}</Link>
      {thread.visibility === "person" && <span className="board-private"> · private</span>}
      {thread.unread && <span className="forum-new"> · new</span>}
      <Byline author={thread.started_by} at={thread.created_at} now={now} />
    </td>
    <td className="forum-num">{count(thread.reply_count ?? Math.max(0, thread.post_count - 1))}</td>
    <td className="forum-num">{count(thread.view_count)}</td>
    <td className="forum-last"><Byline author={thread.last_post?.author} at={thread.last_post_at} now={now} /></td>
  </tr>;
}

/** One post, forum-style: the author's card on the left, the message on the right. */
function ForumPost({ post, number, isNew, own, onReact, onQuote, onReply, onHide, onDelete, onEdit }: {
  post: BoardPost; number: number; isNew?: boolean; own?: boolean;
  onReact: (emoji: string) => void; onQuote?: () => void; onReply?: () => void; onHide?: () => void; onDelete?: () => void;
  onEdit?: (body: string) => Promise<void>;
}) {
  const author = post.author;
  const [editing, setEditing] = useState<string | null>(null);
  const [error, setError] = useState("");
  const [saving, setSaving] = useState(false);
  async function save() {
    if (!onEdit || editing === null || !editing.trim()) return;
    setSaving(true); setError("");
    try { await onEdit(editing.trim()); setEditing(null); } catch (failure) { setError(problemOf(failure)); } finally { setSaving(false); }
  }
  return <li className={`forum-post forum-post-${author.kind}${isNew ? " forum-post-new" : ""}`} id={`post-${post.id}`}>
    <aside className="forum-author">
      <Avatar author={author} size={64} />
      <strong className="forum-author-name">{authorName(author)}</strong>
      <span className="forum-rank">{rankOf(author)}</span>
      <dl className="forum-author-stats">
        <div><dt>Posts</dt><dd>{count(author.post_count)}</dd></div>
        <div><dt>Joined</dt><dd>{joined(author.joined)}</dd></div>
      </dl>
      {!own && author.kind !== "team" && <Link to={messagePath(author)} className="forum-author-pm">✉ Message</Link>}
    </aside>
    <div className="forum-message">
      <header className="forum-post-head">
        <time dateTime={post.created_at}>{stamp(post.created_at)}</time>
        {post.edited_at && <span className="forum-edited" title={`Edited ${stamp(post.edited_at)}`}>edited</span>}
        {isNew && <span className="forum-new">new</span>}
        <span className="forum-post-number">#{number}</span>
      </header>
      {editing !== null ? <form className="board-form" onSubmit={event => { event.preventDefault(); void save(); }}>
        <label className="field"><span className="field-label">Edit your post</span>
          <textarea rows={5} value={editing} maxLength={MAX_POST} autoFocus onChange={event => setEditing(event.target.value)} /></label>
        <div aria-live="polite">{error && <StatusMessage tone="error">{error}</StatusMessage>}</div>
        <div className="button-line">
          <Button type="submit" variant="primary" busy={saving} disabled={!editing.trim()}>Save</Button>
          <Button onClick={() => { setEditing(null); setError(""); }}>Cancel</Button>
        </div>
      </form>
      : post.hidden ? <p className="hive-quiet">Hidden by an admin.</p>
        : <div className="forum-body">{quoteBlocks(post.body).map((block, index) => block.quote
          ? <blockquote key={index} className="forum-quote">{block.text}</blockquote>
          : <p key={index}>{bodyParts(block.text).map((part, inner) => part.mention
            ? <mark key={inner} className="board-mention">{part.text}</mark> : <span key={inner}>{part.text}</span>)}</p>)}</div>}
      {author.tagline && <p className="forum-signature">{author.tagline}</p>}
      <footer className="board-actions">
        {REACTIONS.map(emoji => <button type="button" key={emoji} className="board-reaction"
          title={reactionTitle(post, emoji)} aria-label={`React ${emoji}${post.reactions?.[emoji] ? `, ${post.reactions[emoji]} so far` : ""}`} onClick={() => onReact(emoji)}>
          {emoji}{post.reactions?.[emoji] ? <span>{post.reactions[emoji]}</span> : null}
        </button>)}
        {onQuote && <Button variant="link" onClick={onQuote}>Quote</Button>}
        {onReply && <Button variant="link" onClick={onReply}>Reply</Button>}
        {onEdit && !post.hidden && editing === null && <Button variant="link" onClick={() => setEditing(post.body)}>Edit</Button>}
        {onHide && !post.hidden && <Button variant="link" onClick={onHide}>Hide</Button>}
        {onDelete && <ConfirmButton variant="link" onConfirm={onDelete}
          confirmLabel={number === 1 ? "Delete the whole thread" : "Delete for good"}>Delete</ConfirmButton>}
      </footer>
    </div>
  </li>;
}

export function Post({ post, posts, onReact, onReply, onHide, roleLabel }: {
  post: BoardPost; posts: readonly BoardPost[];
  onReact?: (emoji: string) => void; onReply?: () => void; onHide?: () => void;
  /** Overrides the author's role text (team transcripts show the member's team role). */
  roleLabel?: string | null;
}) {
  const parent = post.reply_to ? posts.find(item => item.id === post.reply_to) : undefined;
  const now = Date.now();
  return <li className={`board-post board-post-${post.author.kind}`} id={`post-${post.id}`}>
    <Avatar author={post.author} size={44} />
    <div className="board-post-main">
      <p className="board-post-head"><strong>{authorName(post.author)}</strong>
        {(roleLabel ?? (post.author.kind === "bee" ? post.author.role : null)) && <span className="board-role"> · {roleLabel ?? post.author.role}</span>}
        {" "}<time dateTime={post.created_at}>{relativeTime(post.created_at, now)}</time></p>
      {parent && <p className="board-quote">Replying to {authorName(parent.author)}: {parent.body.slice(0, 120)}{parent.body.length > 120 ? "…" : ""}</p>}
      {post.hidden ? <p className="hive-quiet">Hidden by an admin.</p>
        : <p className="board-body">{bodyParts(post.body).map((part, index) => part.mention
          ? <mark key={index} className="board-mention">{part.text}</mark> : <span key={index}>{part.text}</span>)}</p>}
      {onReact && <div className="board-actions">
        {REACTIONS.map(emoji => <button type="button" key={emoji} className="board-reaction"
          title={reactionTitle(post, emoji)} aria-label={`React ${emoji}${post.reactions?.[emoji] ? `, ${post.reactions[emoji]} so far` : ""}`} onClick={() => onReact(emoji)}>
          {emoji}{post.reactions?.[emoji] ? <span>{post.reactions[emoji]}</span> : null}
        </button>)}
        {onReply && <Button variant="link" onClick={onReply}>Reply</Button>}
        {onHide && !post.hidden && <Button variant="link" onClick={onHide}>Hide</Button>}
      </div>}
    </div>
  </li>;
}

const WATCH_OPTIONS: { value: WatchMode; label: string }[] = [
  { value: "default", label: "Default" },
  { value: "watching", label: "Every new post" },
  { value: "muted", label: "Nothing (muted)" },
];

/** Everyone chooses what they hear about a thread on their phone feed. */
function WatchControl({ request, threadId, watch, onChange }: {
  request: PageProps["request"]; threadId: number; watch: WatchState; onChange: (watch: WatchState) => void;
}) {
  const [error, setError] = useState("");
  const hint = watch.mode === "default"
    ? watch.default_notifies ? "You hear about replies because you started or posted in it." : "You hear about it once you post here."
    : watch.mode === "watching" ? "You hear about every new post." : "You hear about nothing here.";
  return <div className="forum-watch">
    <SelectField label="Notify me" value={watch.mode} options={WATCH_OPTIONS} hint={error || hint}
      onChange={mode => void watchThread(request, threadId, mode as WatchMode)
        .then(result => { setError(""); onChange(result.watch); })
        .catch(failure => setError(problemOf(failure)))} />
  </div>;
}

export function BoardThreadPage({ request, errors, id, admin = false }: PageProps & { id: string; admin?: boolean }) {
  const bees = useAgents(request);
  const threadId = Number(id);
  const [thread, setThread] = useState<BoardThreadSummary | null>(null);
  const [forum, setForum] = useState<Forum | null>(null);
  const [forums, setForums] = useState<Forum[]>([]);
  const [watch, setWatch] = useState<WatchState | null>(null);
  const [viewer, setViewer] = useState<Viewer | null>(null);
  /** The last post the viewer had seen when the page opened; posts after it are marked new. */
  const [seenUpto, setSeenUpto] = useState<number | null>(null);
  const [posts, setPosts] = useState<BoardPost[]>([]);
  const [missing, setMissing] = useState(false);
  const [body, setBody] = useState("");
  const [replyTo, setReplyTo] = useState<BoardPost | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const box = useRef<HTMLTextAreaElement | null>(null);
  const lastId = posts.length ? posts[posts.length - 1].id : undefined;

  async function load(since?: number) {
    try {
      const result = await readThread(request, threadId, since);
      setThread(result.thread);
      if (result.forum !== undefined) setForum(result.forum ?? null);
      if (result.watch) setWatch(result.watch);
      if (result.viewer) setViewer(result.viewer);
      setSeenUpto(upto => upto ?? result.thread.read_upto ?? 0);
      setPosts(list => {
        if (!since) return result.posts;
        const known = new Set(list.map(item => item.id));
        return [...list.map(item => result.posts.find(fresh => fresh.id === item.id) ?? item),
          ...result.posts.filter(item => !known.has(item.id))];
      });
    } catch (failure) {
      if (failure instanceof APIError && failure.status === 404) setMissing(true); else if (!since) errors(failure);
    }
  }
  useEffect(() => { void load(); }, [request, threadId]);
  const firstNew = seenUpto ? posts.find(post => post.id > seenUpto)?.id : undefined;
  const jumped = useRef(false);
  useEffect(() => {
    if (jumped.current || !firstNew) return;
    jumped.current = true;
    document.getElementById(`post-${firstNew}`)?.scrollIntoView({ block: "start" });
  }, [firstNew]);
  useEffect(() => {
    void listForums(request).then(index => setForums(index.categories.flatMap(category => category.forums))).catch(() => undefined);
  }, [request]);
  useEffect(() => {
    const timer = window.setInterval(() => void load(lastId), 10_000);
    return () => window.clearInterval(timer);
  }, [lastId]);
  useHiveEvents(["board.posted"], event => {
    if (event.kind === "reset" || Number(event.data.thread_id) === threadId) void load(event.data.edited ? undefined : lastId);
  });

  async function send() {
    setError("");
    if (!body.trim()) return;
    setBusy(true);
    try {
      await postReply(request, threadId, body.trim(), replyTo?.id);
      setBody("");
      setReplyTo(null);
      await load();
    } catch (failure) {
      setError(problemOf(failure));
    } finally {
      setBusy(false);
    }
  }
  async function act(run: () => Promise<unknown>) {
    try { await run(); await load(); } catch (failure) { setError(problemOf(failure)); }
  }
  function quote(post: BoardPost) {
    setBody(text => quoteOf(post) + text);
    box.current?.focus();
  }

  const closed = Boolean(thread?.locked || forum?.locked);
  const tools = thread && admin && <div className="forum-mod" aria-label="Moderation">
    <Button variant="link" onClick={() => void act(() => moderateThread(request, threadId, { pinned: !thread.pinned }))}>
      {thread.pinned ? "Unpin" : "Make sticky"}</Button>
    <Button variant="link" onClick={() => void act(() => moderateThread(request, threadId, { locked: !thread.locked }))}>
      {thread.locked ? "Unlock" : "Lock"}</Button>
    {forums.length > 0 && forum && <SelectField label="Move to" value={forum.slug}
      options={forums.map(item => ({ value: item.slug, label: item.title }))}
      onChange={slug => void act(() => moderateThread(request, threadId, { forum: slug }))} />}
  </div>;

  return <Page title={thread?.topic ?? "Thread"} className="forum-page"
    blurb={thread?.visibility === "person" ? "Private: only its person and admins can see it." : undefined}>
    <Trail items={[
      ...(forum ? [{ label: forum.category }, { label: forum.title, to: pathFor("hive.board.forum", { slug: forum.slug }) }] : []),
      { label: thread?.topic ?? "Thread" },
    ]} />
    {!missing && <ForumToolbar request={request} />}
    {missing && <StatusMessage tone="info">This thread doesn&apos;t exist, or you can&apos;t see it.</StatusMessage>}
    {!missing && !thread && <HexLoader label="Loading the thread" />}
    {thread && <div className="forum-thread-bar">
      <span>{plural(thread.reply_count ?? 0, "reply", "replies")} · {plural(thread.view_count ?? 0, "view", "views")}{thread.locked && " · 🔒 locked"}</span>
      {watch && <WatchControl request={request} threadId={threadId} watch={watch} onChange={setWatch} />}
      {tools}
    </div>}
    <ol className="forum-posts" aria-live="polite">
      {posts.map((post, index) => <ForumPost key={post.id} post={post} number={index + 1}
        isNew={Boolean(seenUpto && post.id > seenUpto && !isOwn(post, viewer))} own={isOwn(post, viewer)}
        onEdit={!closed && (isOwn(post, viewer) || (admin && post.author.kind === "person"))
          ? async body => { await editPost(request, post.id, body); await load(); } : undefined}
        onReact={emoji => void act(() => react(request, post.id, emoji))}
        onQuote={closed ? undefined : () => quote(post)}
        onReply={closed ? undefined : () => { setReplyTo(post); box.current?.focus(); }}
        onHide={admin ? () => void act(() => hidePost(request, post.id, "Hidden from the console")) : undefined}
        onDelete={admin ? () => void (async () => {
          try {
            const result = await deletePost(request, post.id);
            if (result.thread_deleted) navigate(forum ? pathFor("hive.board.forum", { slug: forum.slug }) : pathFor("hive.board", {}));
            else await load();
          } catch (failure) { setError(problemOf(failure)); }
        })() : undefined} />)}
    </ol>
    {thread && closed && <p className="forum-closed">🔒 This thread is locked. Only admins can post in it.</p>}
    {thread && <Card title="Post a reply" className="board-reply forum-reply">
      <form className="board-form" onSubmit={event => { event.preventDefault(); void send(); }}>
        {replyTo && <p className="board-quote">Replying to {authorName(replyTo.author)}{" "}
          <Button variant="link" onClick={() => setReplyTo(null)}>Cancel reply</Button></p>}
        <label className="field"><span className="field-label">Message</span>
          <textarea ref={box} rows={5} value={body} maxLength={MAX_POST} onChange={event => setBody(event.target.value)} />
          <MentionHint text={body} bees={bees} /></label>
        <div aria-live="polite">{error && <StatusMessage tone="error">{error}</StatusMessage>}</div>
        <div className="button-line"><Button type="submit" variant="primary" busy={busy} disabled={!body.trim()}>Post reply</Button></div>
      </form>
    </Card>}
  </Page>;
}

type SocialSettings = { autonomy: boolean; social_daily_cap: number };

/**
 * Autonomy (W2-22): whether agents take board turns and pets potter about on their own, and how
 * many social turns a day the whole household allows. Off by default; admins only (the route
 * refuses others, and then this card stays hidden).
 */
function AutonomyCard({ request }: { request: PageProps["request"] }) {
  const [settings, setSettings] = useState<SocialSettings | null>(null);
  const [cap, setCap] = useState<number | null>(null);
  const [error, setError] = useState("");
  const [saved, setSaved] = useState("");
  useEffect(() => {
    request<SocialSettings>("/hive/settings").then(value => {
      if (typeof value?.autonomy !== "boolean") return;
      setSettings(value); setCap(value.social_daily_cap);
    }).catch(() => setSettings(null));
  }, [request]);
  if (!settings) return null;

  async function save(patch: Partial<SocialSettings>, done: string) {
    setError(""); setSaved("");
    try {
      const value = await request<SocialSettings>("/hive/settings", patch, "PUT");
      setSettings({ autonomy: value.autonomy, social_daily_cap: value.social_daily_cap });
      setCap(value.social_daily_cap);
      setSaved(done);
    } catch (failure) {
      setError(problemOf(failure));
    }
  }

  return <Card title="Autonomy" className="board-autonomy"
    description="When on, agents take a short board turn now and then and pets get their own turns. Nothing here changes your home: social turns can only read and post on the board.">
    <Toggle label="Let agents and pets act on their own" checked={settings.autonomy}
      hint={settings.autonomy ? "On. Turn it off to stop all board turns and pet activity at once." : "Off. Board turns and pet turns are skipped."}
      onChange={autonomy => void save({ autonomy }, autonomy ? "Autonomy is on." : "Autonomy is off.")} />
    <div className="button-line">
      <NumberField label="Social turns a day, at most" value={cap} min={0} max={500}
        onChange={setCap} hint="For the whole household: board turns and pet turns together." />
      {cap !== null && cap !== settings.social_daily_cap &&
        <Button onClick={() => void save({ social_daily_cap: cap }, "Saved.")}>Save</Button>}
    </div>
    <div aria-live="polite">{error && <StatusMessage tone="error">{error}</StatusMessage>}{saved && <StatusMessage tone="ok">{saved}</StatusMessage>}</div>
  </Card>;
}
