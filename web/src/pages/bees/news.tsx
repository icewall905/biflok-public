// The news bees' pages (Herald, Byte): the front page they put together from the sources you follow, with
// a like or dislike on every story, and the Sources tab where you add, switch off and remove them.
import { useCallback, useEffect, useRef, useState } from "react";

import type { Request } from "../../lib/api";
import type { Bee } from "../../lib/bees";
import { relativeTime } from "../../lib/hive-view";
import {
  checkNews, followSource, getNews, lastChecked, layOut, nextVote, removeSource, storyPicture, switchSource, voteOn,
  type NewsPage, type NewsSource, type NewsView, type Story, type Suggestion, type Vote,
} from "../../lib/news-desk";
import { Link } from "../../lib/router";
import { Button, ConfirmButton, StatusMessage, Toggle } from "../../ui";

type Props = { request: Request; bee: Bee; ask: (text: string) => void };
type Note = { tone: "ok" | "warn"; text: string };

const Thumb = ({ down = false }: { down?: boolean }) => <svg viewBox="0 0 20 20" aria-hidden="true" className={down ? "thumb-down" : undefined}>
  <path d="M3 9h3v8H3zM6 9.5 9.6 3c1.3 0 2.1 1 1.9 2.2L11 8h4.6c1 0 1.7.9 1.5 1.9l-1.2 5.6c-.2.9-.9 1.5-1.8 1.5H6" /></svg>;

function Votes({ story, onVote }: { story: Story; onVote: (story: Story, pressed: 1 | -1) => void }) {
  return <span className="votes" role="group" aria-label={`Your view of: ${story.title}`}>
    <button type="button" aria-pressed={story.vote === 1} aria-label="Like" title="More like this" onClick={() => onVote(story, 1)}><Thumb /></button>
    <button type="button" aria-pressed={story.vote === -1} aria-label="Dislike" title="Less like this" onClick={() => onVote(story, -1)}><Thumb down /></button>
  </span>;
}

function StoryCard({ story, bee, now, size, onVote, ask }: {
  story: Story; bee: string; now: number; size: "lead" | "beside" | "row"; onVote: (story: Story, pressed: 1 | -1) => void; ask: (text: string) => void;
}) {
  const [broken, setBroken] = useState(false);
  if (story.vote === -1 && size !== "row") size = "beside";
  return <article className={`story story-${size}${story.vote === -1 ? " story-disliked" : ""}`}>
    {story.image && !broken && size !== "beside" && <a className="story-picture" href={story.url} target="_blank" rel="noreferrer noopener" tabIndex={-1} aria-hidden="true">
      <img src={storyPicture(bee, story.id)} alt="" loading={size === "lead" ? "eager" : "lazy"} onError={() => setBroken(true)} /></a>}
    <div className="story-text">
      <h3><a href={story.url} target="_blank" rel="noreferrer noopener">{story.title}</a></h3>
      {story.summary && <p className="story-summary">{story.summary}</p>}
      {story.why && story.vote === 0 && <p className="story-why">{story.why}</p>}
      <footer><span><strong>{story.outlet}</strong> <time dateTime={story.published_at}>{relativeTime(story.published_at, now)}</time></span>
        <Votes story={story} onVote={onVote} />
        <Button variant="link" onClick={() => ask(`Tell me more about this story: "${story.title}" (${story.url})`)}>Ask about it</Button></footer>
    </div>
  </article>;
}

const VIEWS: ReadonlyArray<readonly [NewsView, string]> = [["for_you", "For you"], ["latest", "Latest"], ["liked", "Liked"], ["disliked", "Disliked"]];

const EMPTY: Record<NewsView, string> = {
  for_you: "No stories yet. They arrive when your sources publish something new.",
  latest: "No stories yet. They arrive when your sources publish something new.",
  liked: "You haven't liked a story yet. A like brings you more from that outlet and about that subject.",
  disliked: "You haven't disliked a story. A dislike hides it and shows you less like it.",
};

function Starter({ request, bee, name, suggestions, onDone }: {
  request: Request; bee: string; name: string; suggestions: Suggestion[]; onDone: () => void;
}) {
  const [picked, setPicked] = useState(() => new Set(suggestions.map(item => item.value)));
  const [busy, setBusy] = useState(false);
  const [problems, setProblems] = useState<string[]>([]);
  async function start() {
    setBusy(true);
    const chosen = suggestions.filter(item => picked.has(item.value));
    const results = await Promise.allSettled(chosen.map(item => followSource(request, bee, item.value, item.name)));
    const failed = results.flatMap((result, index) => result.status === "rejected" ? [`${chosen[index].name}: ${(result.reason as Error).message}`] : []);
    setProblems(failed);
    setBusy(false);
    if (failed.length < chosen.length) onDone();
  }
  return <section className="desk-empty news-starter">
    <h2>What should {name} read for you?</h2>
    <p>Pick a few to start with. You can add your own feeds and topics afterwards.</p>
    <div className="starter-picks">{suggestions.map(item => <label key={item.value}>
      <input type="checkbox" checked={picked.has(item.value)} onChange={event => setPicked(current => {
        const next = new Set(current);
        if (event.target.checked) next.add(item.value); else next.delete(item.value);
        return next;
      })} />{item.name}</label>)}</div>
    {problems.map(text => <StatusMessage key={text} tone="warn">{text}</StatusMessage>)}
    <div className="button-line"><Button variant="primary" busy={busy} disabled={!picked.size} onClick={() => void start()}>
      {picked.size === 1 ? "Follow 1 source" : `Follow ${picked.size} sources`}</Button>
      <Link to={`/bees/${bee}/sources`}>Add my own</Link></div>
  </section>;
}

export function NewsFront({ request, bee, ask }: Props) {
  const [view, setView] = useState<NewsView>("for_you");
  const [source, setSource] = useState<number | null>(null);
  const [q, setQ] = useState("");
  const [page, setPage] = useState<NewsPage | null>(null);
  const [note, setNote] = useState<Note | null>(null);
  const [checking, setChecking] = useState(false);
  const [tick, setTick] = useState(0);
  const reload = useCallback(() => setTick(value => value + 1), []);

  useEffect(() => {
    const stop = new AbortController();
    const timer = window.setTimeout(() => {
      getNews(request, bee.id, view, source, q, stop.signal).then(value => setPage(value))
        .catch(error => { if (!stop.signal.aborted) setNote({ tone: "warn", text: (error as Error).message }); });
    }, q ? 300 : 0);
    return () => { window.clearTimeout(timer); stop.abort(); };
  }, [request, bee.id, view, source, q, tick]);

  const setVote = (id: number, value: Vote) => setPage(current => current && { ...current,
    stories: current.stories.map(story => story.id === id ? { ...story, vote: value } : story) });
  async function vote(story: Story, pressed: 1 | -1) {
    const next = nextVote(story.vote, pressed);
    setVote(story.id, next);
    try {
      await voteOn(request, bee.id, story.id, next);
      setNote(next === -1 ? { tone: "ok", text: "You'll see less like that. Press dislike again to undo." } : null);
    } catch (error) {
      setVote(story.id, story.vote);
      setNote({ tone: "warn", text: (error as Error).message });
    }
  }
  async function check() {
    setChecking(true);
    setNote(null);
    try {
      const result = await checkNews(request, bee.id);
      setNote({ tone: "ok", text: result.added === 1 ? "1 new story." : result.added ? `${result.added} new stories.` : "Nothing new since the last look." });
      reload();
    } catch (error) {
      setNote({ tone: "warn", text: (error as Error).message });
    } finally {
      setChecking(false);
    }
  }

  if (!page) return note ? <StatusMessage tone="warn">{note.text}</StatusMessage> : <p className="quiet" role="status">Loading…</p>;
  const now = Date.now();
  const checked = lastChecked(page.sources);
  const broken = page.sources.filter(item => item.enabled && item.problem);
  const plain = q.trim() || view === "liked" || view === "disliked";
  const { lead, beside, rest } = plain ? { lead: null, beside: [], rest: page.stories } : layOut(page.stories);
  const card = (story: Story, size: "lead" | "beside" | "row") =>
    <StoryCard key={story.id} story={story} bee={bee.id} now={now} size={size} onVote={(target, pressed) => void vote(target, pressed)} ask={ask} />;
  if (!page.sources.length && !page.votes.liked && !page.votes.disliked) {
    return <Starter request={request} bee={bee.id} name={bee.name} suggestions={page.suggestions} onDone={reload} />;
  }
  return <div className="news-desk">
    <div className="desk-bar">
      <div className="segmented" role="group" aria-label="Stories">{VIEWS.map(([id, label]) =>
        <button key={id} type="button" aria-pressed={view === id} onClick={() => setView(id)}>{label}</button>)}</div>
      <input type="search" aria-label="Search stories" placeholder="Search stories" value={q} onChange={event => setQ(event.target.value)} />
      <label className="desk-sort">From <select value={source ?? ""} onChange={event => setSource(event.target.value ? Number(event.target.value) : null)}>
        <option value="">every source</option>
        {page.sources.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}
      </select></label>
      <span className="news-checked">{checked && <span className="quiet">Checked {relativeTime(checked, now)}</span>}
        <Button busy={checking} disabled={!bee.enabled || !page.sources.some(item => item.enabled)} onClick={() => void check()}>{checking ? "Checking…" : "Check now"}</Button></span>
    </div>
    <div aria-live="polite">{note && <StatusMessage tone={note.tone}>{note.text}</StatusMessage>}</div>
    {!bee.enabled && <StatusMessage tone="info">{bee.name} is switched off, so no new stories come in. Switch it on under Setup.</StatusMessage>}
    {broken.length > 0 && <StatusMessage tone="warn">{broken.length === 1 ? `${broken[0].name} can't be read.` : `${broken.length} sources can't be read.`} <Link to={`/bees/${bee.id}/sources`}>Look at sources</Link></StatusMessage>}
    {page.stories.length === 0 ? <p className="quiet news-none">{q.trim() ? `No story mentions “${q.trim()}”.` : EMPTY[view]}</p> : <>
      {lead && <div className="news-top">{card(lead, "lead")}<div className="news-beside">{beside.map(story => card(story, "beside"))}</div></div>}
      <div className="news-rest">{rest.map(story => card(story, "row"))}</div>
    </>}
  </div>;
}

// ── Sources ─────────────────────────────────────────────────────────────────────────────────

export function NewsSources({ request, bee }: Pick<Props, "request" | "bee">) {
  const [page, setPage] = useState<NewsPage | null>(null);
  const [value, setValue] = useState("");
  const [busy, setBusy] = useState<string | null>(null);
  const [note, setNote] = useState<Note | null>(null);
  const field = useRef<HTMLInputElement>(null);
  const load = useCallback(() => getNews(request, bee.id, "latest", null, "").then(setPage)
    .catch(error => setNote({ tone: "warn", text: (error as Error).message })), [request, bee.id]);
  useEffect(() => { void load(); }, [load]);

  async function change(key: string, work: () => Promise<string | null>) {
    setBusy(key);
    setNote(null);
    try {
      const done = await work();
      if (done) setNote({ tone: "ok", text: done });
      await load();
    } catch (error) {
      setNote({ tone: "warn", text: (error as Error).message });
    } finally {
      setBusy(null);
    }
  }
  const follow = (address: string, name?: string) => change(name ? address : "add", async () => {
    const added = await followSource(request, bee.id, address, name);
    if (!name) { setValue(""); field.current?.focus(); }
    return `Following ${added.name}. ${added.added === 1 ? "1 story" : `${added.added} stories`} found.`;
  });

  const now = Date.now();
  const about = (source: NewsSource) => [source.kind === "topic" ? "Topic searched in the news" : source.value.replace(/^https?:\/\/(www\.)?/, "")].join("");
  return <div className="news-desk">
    <form className="source-add" onSubmit={event => { event.preventDefault(); if (value.trim()) void follow(value.trim()); }}>
      <label htmlFor="news-source">Add a source</label>
      <div><input id="news-source" ref={field} value={value} maxLength={500} placeholder={page?.topics === false ? "A site or feed address, like dr.dk" : "A site, a feed address or a topic, like offshore wind"}
        onChange={event => setValue(event.target.value)} />
        <Button variant="primary" type="submit" busy={busy === "add"} disabled={!value.trim() || busy !== null}>{busy === "add" ? "Reading…" : "Follow"}</Button></div>
      <p className="quiet fine">Give a site's address and {bee.name} looks for its feed. Sources are shared by the household; likes are your own.</p>
    </form>
    <div aria-live="polite">{note && <StatusMessage tone={note.tone}>{note.text}</StatusMessage>}</div>
    {page && page.suggestions.length > 0 && <section className="source-ideas" aria-label="Suggested sources"><h2>Suggested</h2>
      <div>{page.suggestions.map(item => <Button key={item.value} busy={busy === item.value} disabled={busy !== null} onClick={() => void follow(item.value, item.name)}>Follow {item.name}</Button>)}</div></section>}
    {!page ? !note && <p className="quiet" role="status">Loading…</p>
      : page.sources.length === 0 ? <p className="quiet">{bee.name} isn't following anything yet.</p>
        : <section aria-label="Sources you follow"><h2>Following</h2><ul className="source-list" role="list">{page.sources.map(source => <li key={source.id} className={source.enabled ? undefined : "source-off"}>
          <div className="source-text"><h3>{source.name}</h3>
            <p className="quiet">{about(source)}</p>
            {source.problem ? <p className="source-problem">{source.problem}</p>
              : <p className="quiet fine">{source.stories === 1 ? "1 story" : `${source.stories} stories`}{source.checked_at && `, checked ${relativeTime(source.checked_at, now)}`}{source.liked > 0 && `, ${source.liked} liked`}{source.disliked > 0 && `, ${source.disliked} disliked`}</p>}</div>
          <Toggle label={<span className="visually-hidden">Read {source.name}</span>} checked={source.enabled} disabled={busy !== null}
            onChange={on => void change(`s${source.id}`, async () => { await switchSource(request, bee.id, source.id, on); return null; })} />
          <ConfirmButton variant="link" busy={busy === `r${source.id}`} aria-label={`Remove ${source.name}`} confirmLabel="Remove source and its stories" cancelLabel="Keep"
            onConfirm={() => void change(`r${source.id}`, async () => { await removeSource(request, bee.id, source.id); return `Stopped following ${source.name}. Stories you voted on are kept.`; })}>Remove</ConfirmButton>
        </li>)}</ul></section>}
  </div>;
}
