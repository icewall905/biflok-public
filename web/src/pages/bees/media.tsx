// The Media bee's page: Discover (a billboard, what you're watching and shelves of titles to ask for),
// Library (browse, mark as watched, favourite) and Requests (how far each got, and answering them).
import { useCallback, useEffect, useRef, useState } from "react";
import type { ReactNode } from "react";

import type { Request } from "../../lib/api";
import { callBeeTool, decisionProblem, type BeeConsole } from "../../lib/bee-console";
import { relativeTime } from "../../lib/hive-view";
import {
  answerRequest, billboard, cancelRequest, canRequest, discover, getLibrary, getMediaHome, getRequests, getTitle, jellyfinLink,
  markItem, picture, requestWords, runtime, searchTitles, statusWords, trailerAddress,
  type DiscoverShelf, type LibraryItem, type LibraryPage, type LibraryQuery, type MediaHome, type MediaRequest, type RequestPage,
  type TitleCard, type TitleDetails, type TitleKind,
} from "../../lib/media-desk";
import { Link } from "../../lib/router";
import { Badge, Button, ConfirmButton, StatusMessage } from "../../ui";

export type MediaProps = { request: Request; bee: string; console: BeeConsole | null; ask: (text: string) => void };
type Chosen = { kind: TitleKind; id: number };

// ── Pieces ──────────────────────────────────────────────────────────────────────────────────

function Poster({ path, title }: { path: string | null; title: string }) {
  const [broken, setBroken] = useState(false);
  const src = picture(path);
  return <span className="poster">
    {src && !broken ? <img src={src} alt="" loading="lazy" decoding="async" onError={() => setBroken(true)} />
      : <span className="poster-blank" aria-hidden="true">{title}</span>}
  </span>;
}

function Rail({ title, action, children }: { title: string; action?: ReactNode; children: ReactNode }) {
  const track = useRef<HTMLUListElement>(null);
  const move = (way: 1 | -1) => track.current?.scrollBy({ left: way * track.current.clientWidth * .8, behavior: "smooth" });
  return <section className="rail" aria-label={title}>
    <header className="rail-head"><h2>{title}</h2>{action}
      <span className="rail-arrows">
        <button type="button" aria-label={`Scroll ${title} back`} onClick={() => move(-1)}>‹</button>
        <button type="button" aria-label={`Scroll ${title} on`} onClick={() => move(1)}>›</button>
      </span>
    </header>
    <ul className="rail-track" role="list" ref={track}>{children}</ul>
  </section>;
}

function TitleTile({ title, onOpen }: { title: TitleCard; onOpen: (chosen: Chosen) => void }) {
  const state = statusWords(title.status);
  return <li className="tile">
    <button type="button" className="tile-open" onClick={() => onOpen({ kind: title.type, id: title.tmdb_id })}>
      <Poster path={title.poster} title={title.title} />
      <span className="tile-name">{title.title}</span>
      <span className="tile-meta">{title.year ?? "Date not set"}{title.rating ? <span>{title.rating.toFixed(1)} / 10</span> : null}</span>
    </button>
    {state && <span className="tile-state"><Badge tone={state.tone}>{state.text}</Badge></span>}
  </li>;
}

const itemName = (item: LibraryItem) => item.series ?? item.title;

function WatchTile({ item, url }: { item: LibraryItem; url: string | null }) {
  const link = jellyfinLink(url, item.id);
  const inner = <>
    <Poster path={item.poster} title={itemName(item)} />
    {item.progress_percent ? <span className="tile-progress"><span style={{ width: `${Math.min(100, item.progress_percent)}%` }} /></span> : null}
    <span className="tile-name">{itemName(item)}</span>
    <span className="tile-meta">{item.episode ? `${item.episode} ${item.title}` : item.year ?? ""}</span>
    {item.progress_percent ? <span className="visually-hidden">{item.progress_percent}% watched</span> : null}
  </>;
  return <li className="tile">{link ? <a className="tile-open" href={link} target="_blank" rel="noreferrer">{inner}</a>
    : <span className="tile-open">{inner}</span>}</li>;
}

function Connect({ service, problem }: { service: string; problem: string }) {
  return <div className="desk-empty">
    <h2>{/connected for you yet/i.test(problem) ? `Connect ${service}` : `${service} isn't answering`}</h2>
    <p>{problem}</p>
    <Link className="action" to="/me/accounts">Open connected accounts</Link>
  </div>;
}

// ── One title ───────────────────────────────────────────────────────────────────────────────

function useAsk(request: Request, bee: string) {
  return useCallback(async (title: TitleDetails, seasons: number[] | "all") => {
    const decision = await callBeeTool(request, bee, "jellyseerr.request",
      { tmdb_id: title.tmdb_id, media_type: title.type, ...(title.type === "tv" ? { seasons } : {}) });
    const problem = decisionProblem(decision);
    if (problem) throw new Error(problem);
  }, [request, bee]);
}

function SeasonPicker({ title, picked, onPick }: { title: TitleDetails; picked: number[]; onPick: (seasons: number[]) => void }) {
  return <fieldset className="seasons"><legend>Seasons</legend>
    {title.seasons.map(season => {
      const open = season.status === "not requested";
      const state = statusWords(season.status);
      return <label key={season.number} className={open ? undefined : "season-done"}>
        <input type="checkbox" disabled={!open} checked={open ? picked.includes(season.number) : true}
          onChange={event => onPick(event.target.checked ? [...picked, season.number] : picked.filter(item => item !== season.number))} />
        <span>Season {season.number}</span>
        <span className="quiet">{state?.text ?? (season.episodes ? `${season.episodes} episodes` : "")}</span>
      </label>;
    })}
  </fieldset>;
}

export function TitleDialog({ request, bee, chosen, mayAsk, trailer: startWithTrailer, onOpen, onClose, onAsk, onRequested }: {
  request: Request; bee: string; chosen: Chosen; mayAsk: boolean; trailer: boolean;
  onOpen: (chosen: Chosen) => void; onClose: () => void; onAsk: (text: string) => void; onRequested: () => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [title, setTitle] = useState<TitleDetails | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [playing, setPlaying] = useState<string | null>(null);
  const [picked, setPicked] = useState<number[]>([]);
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<{ tone: "ok" | "error"; text: string } | null>(null);
  const send = useAsk(request, bee);

  useEffect(() => { if (dialog.current && !dialog.current.open) dialog.current.showModal(); }, []);
  useEffect(() => {
    const stop = new AbortController();
    setTitle(null); setProblem(null); setPlaying(null); setNote(null);
    dialog.current?.scrollTo({ top: 0 });
    getTitle(request, chosen.kind, chosen.id, stop.signal).then(value => {
      setTitle(value);
      setPicked(value.seasons.filter(season => season.status === "not requested").map(season => season.number));
      if (startWithTrailer) setPlaying(value.trailers[0]?.key ?? null);
    }).catch(error => { if (!stop.signal.aborted) setProblem((error as Error).message); });
    return () => stop.abort();
  }, [request, chosen.kind, chosen.id]);

  async function requestIt() {
    if (!title) return;
    setBusy(true);
    setNote(null);
    try {
      await send(title, title.seasons.length ? picked : "all");
      setNote({ tone: "ok", text: `Requested ${title.title}. It shows up in Jellyfin when it's ready.` });
      onRequested();
      setTitle({ ...title, status: "pending", seasons: title.seasons.map(season =>
        picked.includes(season.number) ? { ...season, status: "pending" } : season) });
      setPicked([]);
    } catch (error) {
      setNote({ tone: "error", text: (error as Error).message });
    } finally {
      setBusy(false);
    }
  }

  const state = title && statusWords(title.status);
  const watch = title && jellyfinLink(title.jellyfin_url, title.library_id);
  const facts = title ? [title.year, runtime(title.minutes), title.genres.join(", "), title.rating && `${title.rating.toFixed(1)} / 10`].filter(Boolean) : [];
  return <dialog ref={dialog} className="title-dialog" aria-label={title?.title ?? "Title"} onClose={onClose}
    onClick={event => { if (event.target === dialog.current) dialog.current?.close(); }}>
    <div className="title-body">
      <button type="button" className="title-close" onClick={() => dialog.current?.close()} aria-label="Close">×</button>
      {problem && <div className="title-text"><StatusMessage tone="warn">{problem}</StatusMessage></div>}
      {!title && !problem && <p className="title-text quiet" role="status">Loading…</p>}
      {title && <>
        <div className="title-stage">
          {playing ? <iframe key={playing} src={trailerAddress(playing)} title={`${title.title} trailer`} allowFullScreen
            allow="autoplay; encrypted-media; fullscreen; picture-in-picture" referrerPolicy="strict-origin-when-cross-origin" />
            : title.backdrop ? <img src={picture(title.backdrop)} alt="" /> : <span className="title-stage-blank" />}
        </div>
        <div className="title-text">
          <h2>{title.title}</h2>
          {title.tagline && <p className="title-tagline">{title.tagline}</p>}
          <ul className="title-facts" role="list">{facts.map(fact => <li key={String(fact)}>{fact}</li>)}
            {state && <li><Badge tone={state.tone}>{state.text}</Badge></li>}</ul>
          <div className="button-line">
            {watch && <a className="action" href={watch} target="_blank" rel="noreferrer">Watch in Jellyfin</a>}
            {mayAsk && canRequest(title) && <Button variant={watch ? "secondary" : "primary"} busy={busy}
              disabled={title.seasons.length > 0 && !picked.length} onClick={() => void requestIt()}>
              {title.seasons.length ? `Request ${picked.length === 1 ? "1 season" : `${picked.length} seasons`}` : "Request"}</Button>}
            {title.trailers.map((trailer, index) => index < 3 && <Button key={trailer.key} aria-pressed={playing === trailer.key}
              title={trailer.name} onClick={() => setPlaying(playing === trailer.key ? null : trailer.key)}>
              {playing === trailer.key ? "Stop" : index === 0 ? "Watch trailer" : `${trailer.type} ${index + 1}`}</Button>)}
            <Button variant="link" onClick={() => onAsk(`Tell me about ${title.title}${title.year ? ` (${title.year})` : ""}. Would we like it?`)}>Ask Media about it</Button>
          </div>
          {title.trailers.length === 0 && <p className="quiet fine">No trailer is listed for this title.</p>}
          <div aria-live="polite">{note && <StatusMessage tone={note.tone}>{note.text}</StatusMessage>}</div>
          {title.about && <p className="title-about">{title.about}</p>}
          {title.makers.length > 0 && <p className="quiet">{title.type === "tv" ? "Created by" : "Directed by"} {title.makers.join(", ")}</p>}
          {mayAsk && title.seasons.length > 0 && <SeasonPicker title={title} picked={picked} onPick={setPicked} />}
          {title.cast.length > 0 && <><h3>Cast</h3><ul className="cast" role="list">{title.cast.map(person =>
            <li key={`${person.name}-${person.as}`}>{person.photo ? <img src={picture(person.photo)} alt="" loading="lazy" /> : <span className="cast-blank" />}
              <strong>{person.name}</strong><span className="quiet">{person.as}</span></li>)}</ul></>}
          {title.similar.length > 0 && <Rail title="More like this">{title.similar.map(item =>
            <TitleTile key={item.tmdb_id} title={item} onOpen={onOpen} />)}</Rail>}
        </div>
      </>}
    </div>
  </dialog>;
}

/** The open title and the dialog that shows it, shared by the three tabs. */
function useTitle({ request, bee, console, ask }: MediaProps, onRequested: () => void = () => undefined) {
  const [chosen, setChosen] = useState<Chosen | null>(null);
  const [trailer, setTrailer] = useState(false);
  const open = useCallback((next: Chosen, withTrailer = false) => { setTrailer(withTrailer); setChosen(next); }, []);
  const mayAsk = Boolean(console?.tools.some(tool => tool.id === "jellyseerr.request"));
  const dialog = chosen && <TitleDialog request={request} bee={bee} chosen={chosen} trailer={trailer} mayAsk={mayAsk}
    onOpen={next => open(next)} onClose={() => setChosen(null)} onAsk={ask} onRequested={onRequested} />;
  return { open, dialog };
}

// ── Discover ────────────────────────────────────────────────────────────────────────────────

const SHELVES: Array<[DiscoverShelf, string]> = [
  ["trending", "Trending this week"], ["movies", "Popular films"], ["series", "Popular series"],
  ["upcoming_movies", "Films coming soon"], ["upcoming_series", "Series coming soon"],
];

function DiscoverRail({ request, shelf, title, onOpen }: { request: Request; shelf: DiscoverShelf; title: string; onOpen: (chosen: Chosen) => void }) {
  const [titles, setTitles] = useState<TitleCard[] | null>(null);
  const [page, setPage] = useState(1);
  const [more, setMore] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  useEffect(() => {
    let live = true;
    setProblem(null);
    discover(request, shelf, page).then(value => {
      if (!live) return;
      setMore(value.more);
      // A title can move between pages while they are read.
      setTitles(current => [...(page === 1 ? [] : current ?? []), ...value.results].filter((item, index, all) =>
        all.findIndex(other => other.tmdb_id === item.tmdb_id && other.type === item.type) === index));
    }).catch(error => { if (live) setProblem((error as Error).message); });
    return () => { live = false; };
  }, [request, shelf, page]);
  if (problem && !titles) return <section className="rail"><header className="rail-head"><h2>{title}</h2></header><p className="quiet">{problem}</p></section>;
  if (titles && !titles.length) return null;
  return <Rail title={title}>
    {titles ? titles.map(item => <TitleTile key={`${item.type}-${item.tmdb_id}`} title={item} onOpen={onOpen} />)
      : Array.from({ length: 8 }, (_, index) => <li key={index} className="tile tile-waiting" aria-hidden="true"><span className="poster" /></li>)}
    {titles && more && <li className="tile tile-more"><button type="button" onClick={() => setPage(page + 1)}>{problem ? "Try again" : "Show more"}</button></li>}
  </Rail>;
}

function Billboard({ title, onOpen }: { title: TitleCard; onOpen: (chosen: Chosen, trailer?: boolean) => void }) {
  const chosen = { kind: title.type, id: title.tmdb_id };
  return <section className="billboard" aria-label={`Featured: ${title.title}`}>
    <img src={picture(title.backdrop)} alt="" />
    <div className="billboard-text">
      <h2>{title.title}</h2>
      {title.about && <p>{title.about}</p>}
      <div className="button-line">
        <Button variant="primary" onClick={() => onOpen(chosen, true)}>Watch trailer</Button>
        <Button onClick={() => onOpen(chosen)}>Details</Button>
      </div>
    </div>
  </section>;
}

export function MediaDiscover(props: MediaProps) {
  const { request } = props;
  const { open, dialog } = useTitle(props);
  const [home, setHome] = useState<MediaHome | null>(null);
  const [featured, setFeatured] = useState<TitleCard | null>(null);
  const [seerr, setSeerr] = useState<string | null>(null);
  const [q, setQ] = useState("");
  const [found, setFound] = useState<TitleCard[] | null>(null);
  const [problem, setProblem] = useState<string | null>(null);

  useEffect(() => {
    getMediaHome(request).then(setHome)
      .catch(error => setHome({ connected: false, problem: (error as Error).message, jellyfin_url: null }));
    discover(request, "trending").then(value => setFeatured(billboard(value.results))).catch(error => setSeerr((error as Error).message));
  }, [request]);
  useEffect(() => {
    const words = q.trim();
    setProblem(null);
    if (words.length < 2) { setFound(null); return; }
    const stop = new AbortController();
    const timer = window.setTimeout(() => {
      searchTitles(request, words, stop.signal).then(value => setFound(value.results))
        .catch(error => { if (!stop.signal.aborted) { setFound([]); setProblem((error as Error).message); } });
    }, 350);
    return () => { window.clearTimeout(timer); stop.abort(); };
  }, [request, q]);

  const searching = q.trim().length >= 2;
  const url = home?.jellyfin_url ?? null;
  const playing = home?.playing?.items ?? [];
  return <div className="media-desk">
    {!seerr && <form className="desk-search" role="search" onSubmit={event => event.preventDefault()}>
      <input type="search" aria-label="Find a film or series" placeholder="Find a film or series" value={q} onChange={event => setQ(event.target.value)} />
    </form>}
    {searching ? <section aria-live="polite">
      {problem && <StatusMessage tone="warn">{problem}</StatusMessage>}
      {found === null ? <p className="quiet" role="status">Searching…</p>
        : found.length ? <ul className="poster-grid" role="list">{found.map(item => <TitleTile key={`${item.type}-${item.tmdb_id}`} title={item} onOpen={open} />)}</ul>
          : !problem && <p className="quiet">No film or series matches “{q.trim()}”. Check the spelling, or try the original title.</p>}
    </section> : <>
      {featured && <Billboard title={featured} onOpen={open} />}
      {playing.length > 0 && <ul className="now-playing" role="list" aria-label="Playing now">{playing.map((item, index) => <li key={index}>
        <strong>{item.series ?? item.title}</strong> {item.series && `${item.episode ?? ""} ${item.title}`}
        <span className="quiet">{[item.paused ? "Paused" : "Playing", item.device && `on ${item.device}`, item.user && `for ${item.user}`,
          item.minutes_left && `with ${item.minutes_left} min left`].filter(Boolean).join(" ")}</span></li>)}</ul>}
      {home && !home.connected && <Connect service="Jellyfin" problem={home.problem ?? "Jellyfin could not be read."} />}
      {home?.connected && home.problem && <StatusMessage tone="warn">{home.problem}</StatusMessage>}
      {!!home?.resume?.items.length && <Rail title="Continue watching">{home.resume.items.map(item => <WatchTile key={item.id} item={item} url={url} />)}</Rail>}
      {!!home?.next_up?.items.length && <Rail title="Next episodes">{home.next_up.items.map(item => <WatchTile key={item.id} item={item} url={url} />)}</Rail>}
      {!!home?.latest?.items.length && <Rail title="New in the library" action={<Link to={`/bees/${props.bee}/library`}>Open the library</Link>}>
        {home.latest.items.map(item => <WatchTile key={item.id} item={item} url={url} />)}</Rail>}
      {seerr ? <Connect service="Jellyseerr" problem={seerr} />
        : SHELVES.map(([shelf, title]) => <DiscoverRail key={shelf} request={request} shelf={shelf} title={title} onOpen={open} />)}
    </>}
    {dialog}
  </div>;
}

// ── Library ─────────────────────────────────────────────────────────────────────────────────

function Choice<T extends string>({ label, value, options, onChange }: {
  label: string; value: T; options: ReadonlyArray<readonly [T, string]>; onChange: (value: T) => void;
}) {
  return <div className="segmented" role="group" aria-label={label}>{options.map(([id, text]) =>
    <button key={id} type="button" aria-pressed={value === id} onClick={() => onChange(id)}>{text}</button>)}</div>;
}

function LibraryTile({ item, url, onOpen, onMark }: {
  item: LibraryItem; url: string; onOpen: (chosen: Chosen) => void; onMark: (item: LibraryItem, mark: "watched" | "favourite") => void;
}) {
  const link = jellyfinLink(url, item.id) ?? undefined;
  const inner = <><Poster path={item.poster} title={item.title} />
    {item.progress_percent ? <span className="tile-progress"><span style={{ width: `${Math.min(100, item.progress_percent)}%` }} /></span> : null}
    <span className="tile-name">{item.title}</span>
    <span className="tile-meta">{item.year ?? ""}{item.unwatched_episodes ? <span>{item.unwatched_episodes} to watch</span> : null}</span></>;
  return <li className="tile">
    {item.tmdb_id ? <button type="button" className="tile-open" onClick={() => onOpen({ kind: item.type === "Series" ? "tv" : "movie", id: item.tmdb_id! })}>{inner}</button>
      : <a className="tile-open" href={link} target="_blank" rel="noreferrer">{inner}</a>}
    <span className="tile-marks">
      <button type="button" aria-pressed={item.watched} aria-label={`${item.title}: watched`} onClick={() => onMark(item, "watched")}>{item.watched ? "Watched" : "Mark watched"}</button>
      <button type="button" aria-pressed={item.favourite} aria-label={`${item.title}: favourite`} title={item.favourite ? "Remove from favourites" : "Add to favourites"}
        onClick={() => onMark(item, "favourite")}>{item.favourite ? "♥" : "♡"}</button>
    </span>
  </li>;
}

export function MediaLibrary(props: MediaProps) {
  const { request } = props;
  const { open, dialog } = useTitle(props);
  const [query, setQuery] = useState<LibraryQuery>({ kind: "any", show: "all", sort: "added", q: "" });
  const [page, setPage] = useState<LibraryPage | null>(null);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const serial = useRef(0);
  const change = (patch: Partial<LibraryQuery>) => setQuery(current => ({ ...current, ...patch }));

  useEffect(() => {
    const mine = ++serial.current;
    const stop = new AbortController();
    const timer = window.setTimeout(() => {
      setBusy(true);
      getLibrary(request, query, 0, stop.signal).then(value => { if (mine === serial.current) { setPage(value); setProblem(null); } })
        .catch(error => { if (mine === serial.current && !stop.signal.aborted) setProblem((error as Error).message); })
        .finally(() => { if (mine === serial.current) setBusy(false); });
    }, query.q ? 300 : 0);
    return () => { window.clearTimeout(timer); stop.abort(); };
  }, [request, query]);

  async function more() {
    if (!page) return;
    const mine = serial.current;
    setBusy(true);
    try {
      const next = await getLibrary(request, query, page.items.length);
      if (mine === serial.current) setPage({ ...next, items: [...page.items, ...next.items.filter(item => !page.items.some(old => old.id === item.id))] });
    } catch (error) {
      if (mine === serial.current) setProblem((error as Error).message);
    } finally {
      if (mine === serial.current) setBusy(false);
    }
  }

  async function mark(item: LibraryItem, what: "watched" | "favourite") {
    const put = (on: boolean) => setPage(current => current && { ...current, items: current.items.map(old => old.id === item.id ? { ...old, [what]: on } : old) });
    put(!item[what]);
    setProblem(null);
    try {
      await markItem(request, item.id, what, !item[what]);
    } catch (error) {
      put(item[what]);
      setProblem((error as Error).message);
    }
  }

  if (!page && problem) return <Connect service="Jellyfin" problem={problem} />;
  return <div className="media-desk">
    <div className="desk-bar">
      <input type="search" aria-label="Search the library" placeholder="Search the library" value={query.q} onChange={event => change({ q: event.target.value })} />
      <Choice label="Kind" value={query.kind} onChange={kind => change({ kind })} options={[["any", "Everything"], ["movie", "Films"], ["series", "Series"]]} />
      <Choice label="Show" value={query.show} onChange={show => change({ show })} options={[["all", "All"], ["unwatched", "Unwatched"], ["favourites", "Favourites"]]} />
      <label className="desk-sort">Sort by <select value={query.sort} onChange={event => change({ sort: event.target.value as LibraryQuery["sort"] })}>
        <option value="added">Newest added</option><option value="title">Title</option><option value="rating">Rating</option><option value="year">Year</option>
      </select></label>
      {page && <span className="quiet" role="status">{page.total === 1 ? "1 title" : `${page.total.toLocaleString()} titles`}</span>}
    </div>
    {problem && <StatusMessage tone="warn">{problem}</StatusMessage>}
    {!page ? <p className="quiet" role="status">Loading…</p>
      : page.items.length === 0 ? <p className="quiet">Nothing in the library matches. Clear a filter, or <Link to={`/bees/${props.bee}`}>find something new</Link>.</p>
        : <ul className="poster-grid" role="list" aria-busy={busy}>{page.items.map(item =>
          <LibraryTile key={item.id} item={item} url={page.jellyfin_url} onOpen={open} onMark={(target, what) => void mark(target, what)} />)}</ul>}
    {page && page.items.length < page.total && page.items.length > 0 && <div className="desk-more"><Button busy={busy} onClick={() => void more()}>Show more</Button></div>}
    {dialog}
  </div>;
}

// ── Requests ────────────────────────────────────────────────────────────────────────────────

const REQUEST_VIEWS = [["all", "All"], ["pending", "Waiting"], ["processing", "On the way"], ["available", "Ready"], ["failed", "Failed"]] as const;

export function MediaRequests(props: MediaProps) {
  const { request } = props;
  const [show, setShow] = useState<(typeof REQUEST_VIEWS)[number][0]>("all");
  const [page, setPage] = useState<RequestPage | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [busy, setBusy] = useState<number | "more" | null>(null);
  const serial = useRef(0);
  const load = useCallback((clear: boolean) => {
    const mine = ++serial.current;
    if (clear) setPage(null);
    getRequests(request, show).then(value => { if (mine === serial.current) { setPage(value); setProblem(null); } })
      .catch(error => { if (mine === serial.current) setProblem((error as Error).message); });
  }, [request, show]);
  useEffect(() => load(true), [load]);
  const { open, dialog } = useTitle(props, () => load(false));

  async function change(item: MediaRequest, work: () => Promise<unknown>) {
    setBusy(item.id);
    setProblem(null);
    try { await work(); load(false); } catch (error) { setProblem((error as Error).message); } finally { setBusy(null); }
  }
  async function more() {
    if (!page) return;
    const mine = serial.current;
    setBusy("more");
    try {
      const next = await getRequests(request, show, page.requests.length);
      if (mine === serial.current) setPage({ ...next, requests: [...page.requests, ...next.requests.filter(row => !page.requests.some(old => old.id === row.id))] });
    } catch (error) { setProblem((error as Error).message); } finally { setBusy(null); }
  }

  const now = Date.now();
  return <div className="media-desk">
    <div className="desk-bar">
      <Choice label="Requests" value={show} onChange={setShow} options={REQUEST_VIEWS} />
      <Button variant="link" onClick={() => load(false)}>Refresh</Button>
    </div>
    <div aria-live="polite">{problem && page && <StatusMessage tone="warn">{problem}</StatusMessage>}</div>
    {!page ? problem ? <Connect service="Jellyseerr" problem={problem} /> : <p className="quiet" role="status">Loading…</p>
      : page.requests.length === 0 ? <div className="desk-empty"><h2>{show === "all" ? "No requests yet" : "Nothing here"}</h2>
        <p>Find a film or series and ask for it. You can follow the download here.</p>
        <Link className="action" to={`/bees/${props.bee}`}>Find something new</Link></div>
        : <ul className="request-list" role="list">{page.requests.map(item => {
          const state = requestWords(item);
          const waiting = item.request === "waiting for approval";
          const own = busy === item.id;
          return <li key={item.id}>
            <Poster path={item.poster} title={item.title} />
            <div className="request-text">
              <h3>{item.tmdb_id ? <button type="button" className="link" onClick={() => open({ kind: item.type, id: item.tmdb_id! })}>{item.title}</button> : item.title}
                {item.year && <span className="quiet"> {item.year}</span>}</h3>
              <p className="quiet">{item.requested_by ? `Asked for by ${item.requested_by}` : "Requested"} {relativeTime(item.requested_at, now)}
                {item.seasons.length > 0 && `, season ${item.seasons.join(", ")}`}</p>
              <Badge tone={state.tone}>{state.text}</Badge>
              {item.progress !== null && item.library !== "available" && <progress max={100} value={item.progress} aria-label={`${item.title} download`} />}
            </div>
            <div className="button-line request-actions">
              {waiting && page.may_manage && <><Button variant="primary" busy={own} onClick={() => void change(item, () => answerRequest(request, item.id, "approve"))}>Approve</Button>
                <Button busy={own} onClick={() => void change(item, () => answerRequest(request, item.id, "decline"))}>Decline</Button></>}
              {item.request === "failed" && page.may_manage && <Button busy={own} onClick={() => void change(item, () => answerRequest(request, item.id, "retry"))}>Try again</Button>}
              {(page.may_manage || (item.mine && waiting)) && <ConfirmButton variant="link" busy={own} confirmLabel="Remove this request" cancelLabel="Keep it"
                onConfirm={() => void change(item, () => cancelRequest(request, item.id))}>Remove</ConfirmButton>}
            </div>
          </li>;
        })}</ul>}
    {page?.more && <div className="desk-more"><Button busy={busy === "more"} onClick={() => void more()}>Show more</Button></div>}
    {dialog}
  </div>;
}
