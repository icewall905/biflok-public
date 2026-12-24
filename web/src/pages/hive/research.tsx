// Research (W2-32 UI): ask a question at a depth, follow the report through its stages, read it
// with numbered citations that link to their sources, cancel or delete it.
import { useHiveEvents } from "../../lib/hive-events";
import { Fragment, useEffect, useState, type ReactNode } from "react";

import type { PageProps } from "../../lib/api";
import { APIError } from "../../lib/api";
import { problemOf } from "../../lib/automations";
import { relativeTime } from "../../lib/hive-view";
import {
  cancelReport, deleteReport, DEPTHS, filterEngines, getReport, getSearchSettings, hostOf, LANGUAGES, listReports,
  listSearchEngines, parseMarkdown, RUNNING, SAFESEARCH, saveSearchSettings, searchSummary, startReport, statusText,
  stepIndex, trySearch, type Inline, type ResearchReport, type ResearchSource, type ResearchSummary,
  type SearchEngine, type SearchResult, type SearchSettings,
} from "../../lib/hive-research";
import { Link, navigate, pathFor } from "../../lib/router";
import { Badge, Button, Card, ConfirmButton, HexLoader, HexProgress, Page, SelectField, StatusMessage } from "../../ui";

function notReady(failure: unknown): boolean {
  return failure instanceof APIError && (failure.status === 404 || failure.status === 405);
}

function tone(status: string): "ok" | "warn" | "bad" | "muted" {
  return status === "done" ? "ok" : status === "partial" ? "warn" : status === "failed" ? "bad" : "muted";
}

export function ResearchPage({ request, errors }: PageProps) {
  const [reports, setReports] = useState<ResearchSummary[] | null>(null);
  const [missing, setMissing] = useState(false);
  const [question, setQuestion] = useState("");
  const [depth, setDepth] = useState("normal");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const now = Date.now();

  async function load() {
    try { setReports((await listReports(request)).reports ?? []); }
    catch (failure) { if (notReady(failure)) setMissing(true); else errors(failure); setReports(list => list ?? []); }
  }
  useEffect(() => { void load(); }, [request]);
  const running = reports?.some(report => RUNNING.includes(report.status));
  useEffect(() => {
    if (!running) return;
    const timer = window.setInterval(() => void load(), 5000);
    return () => window.clearInterval(timer);
  }, [running]);
  useHiveEvents(["research.status"], () => void load());

  async function start() {
    setError("");
    if (question.trim().length < 5) { setError("Ask a full question."); return; }
    setBusy(true);
    try {
      const created = await startReport(request, question.trim(), depth);
      navigate(pathFor("hive.research.report", { id: String(created.report_id) }));
    } catch (failure) {
      setError(problemOf(failure));
    } finally {
      setBusy(false);
    }
  }

  return <Page title="Research" blurb="Ask a question; the Researcher reads sources, writes a report and checks every citation.">
    {missing && <StatusMessage tone="info">Research reports arrive with the next update of this server.</StatusMessage>}
    <Card title="Ask a question">
      <form className="board-form" onSubmit={event => { event.preventDefault(); void start(); }}>
        <label className="field"><span className="field-label">Question</span>
          <textarea rows={3} maxLength={1000} value={question} onChange={event => setQuestion(event.target.value)}
            placeholder="Which heat pumps work best in Danish winters, and what do they cost to run?" /></label>
        <fieldset className="research-depth">
          <legend>How deep</legend>
          {DEPTHS.map(item => <label key={item.id} className={depth === item.id ? "chosen" : undefined}>
            <input type="radio" name="research-depth" value={item.id} checked={depth === item.id} onChange={() => setDepth(item.id)} />
            <strong>{item.label}</strong><span>{item.hint}</span>
          </label>)}
        </fieldset>
        <div aria-live="polite">{error && <StatusMessage tone="error">{error}</StatusMessage>}</div>
        <div className="button-line"><Button type="submit" variant="primary" busy={busy} disabled={missing}>Start research</Button></div>
      </form>
    </Card>
    {!missing && <SearchSettingsCard request={request} />}
    <section aria-labelledby="research-list" className="research-list">
      <h2 id="research-list">Reports</h2>
      {reports === null && <HexLoader label="Loading reports" />}
      {reports && reports.length === 0 && !missing && <p className="hive-quiet">No reports yet.</p>}
      {reports && reports.length > 0 && <ol className="board-threads">
        {reports.map(report => <li key={report.id}>
          <Link className="board-thread" to={pathFor("hive.research.report", { id: String(report.id) })}>
            <HexProgress value={stepIndex(report.status)} max={4} label={statusText(report.status)} />
            <span className="board-thread-text">
              <span className="board-thread-topic">{report.question}</span>
              <span className="board-thread-excerpt">{statusText(report.status)} · {report.depth}
                {report.stats?.sources_used != null ? ` · ${report.stats.sources_used} sources` : ""}</span>
            </span>
            <span className="board-thread-side"><time dateTime={report.created_at}>{relativeTime(report.created_at, now)}</time>
              <Badge tone={tone(report.status)}>{report.status}</Badge></span>
          </Link>
        </li>)}
      </ol>}
    </section>
  </Page>;
}

function InlineView({ parts, sources }: { parts: Inline[]; sources: Map<number, ResearchSource> }): ReactNode {
  return parts.map((part, index) => {
    switch (part.t) {
      case "text": return <Fragment key={index}>{part.v}</Fragment>;
      case "b": return <strong key={index}><InlineView parts={part.v} sources={sources} /></strong>;
      case "i": return <em key={index}><InlineView parts={part.v} sources={sources} /></em>;
      case "code": return <code key={index}>{part.v}</code>;
      case "link": return <a key={index} href={part.href} target="_blank" rel="noopener noreferrer"><InlineView parts={part.v} sources={sources} /></a>;
      case "cite": {
        const source = sources.get(part.n);
        return source
          ? <sup key={index}><a className="research-cite" href={`#source-${part.n}`}
            onClick={event => { event.preventDefault(); document.getElementById(`source-${part.n}`)?.focus(); }}
            aria-label={`Source ${part.n}: ${source.title || hostOf(source.url)}`}>[{part.n}]</a></sup>
          : <sup key={index} className="research-cite missing" title="No source with this number">[{part.n}]</sup>;
      }
    }
  });
}

export function ResearchBody({ body, sources }: { body: string; sources: readonly ResearchSource[] }) {
  const byN = new Map(sources.map(source => [source.n, source]));
  return <div className="research-body">
    {parseMarkdown(body).map((block, index) => {
      if (block.t === "h") {
        const Tag = `h${block.level}` as "h2" | "h3" | "h4";
        return <Tag key={index}><InlineView parts={block.v} sources={byN} /></Tag>;
      }
      if (block.t === "p") return <p key={index}><InlineView parts={block.v} sources={byN} /></p>;
      const List = block.t;
      return <List key={index}>{block.items.map((item, at) => <li key={at}><InlineView parts={item} sources={byN} /></li>)}</List>;
    })}
  </div>;
}

export function ResearchReportPage({ request, errors, id }: PageProps & { id: string }) {
  const reportId = Number(id);
  const [report, setReport] = useState<ResearchReport | null>(null);
  const [sources, setSources] = useState<ResearchSource[]>([]);
  const [missing, setMissing] = useState(false);
  const [error, setError] = useState("");

  async function load() {
    try {
      const result = await getReport(request, reportId);
      setReport(result.report);
      setSources([...(result.sources ?? [])].sort((a, b) => a.n - b.n));
    } catch (failure) {
      if (notReady(failure)) setMissing(true); else errors(failure);
    }
  }
  useEffect(() => { void load(); }, [request, reportId]);
  const live = report ? RUNNING.includes(report.status) : false;
  useEffect(() => {
    if (!live) return;
    const timer = window.setInterval(() => void load(), 4000);
    return () => window.clearInterval(timer);
  }, [live]);
  useHiveEvents(["research.status"], event => {
    if (event.kind === "reset" || Number(event.data.report_id) === reportId) void load();
  }, live);

  async function act(run: () => Promise<unknown>, after?: () => void) {
    setError("");
    try { await run(); if (after) after(); else await load(); } catch (failure) { setError(problemOf(failure)); }
  }

  const stats = report?.stats ?? {};
  return <Page title={report?.question ?? "Research report"} actions={<Link to={pathFor("hive.research", {})}>← All reports</Link>}>
    {missing && <StatusMessage tone="info">This report doesn&apos;t exist, or research isn&apos;t on this server yet.</StatusMessage>}
    {!missing && !report && <HexLoader label="Loading the report" />}
    {report && <>
      <div className="research-status">
        <HexProgress value={stepIndex(report.status)} max={4} label={statusText(report.status)} />
        <span role="status">{statusText(report.status)}</span>
        <Badge tone={tone(report.status)}>{report.depth}</Badge>
        {stats.sources_used != null && <span className="quiet fine">{stats.sources_used} of {stats.sources_found ?? stats.sources_used} sources used</span>}
        {!!stats.claims_dropped && <span className="quiet fine">{stats.claims_dropped} unsupported claim{stats.claims_dropped === 1 ? "" : "s"} removed</span>}
        <span className="button-line research-actions">
          {live && <Button onClick={() => void act(() => cancelReport(request, reportId))}>Cancel</Button>}
          <ConfirmButton variant="secondary" confirmLabel="Delete this report?"
            onConfirm={() => void act(() => deleteReport(request, reportId), () => navigate(pathFor("hive.research", {})))}>Delete</ConfirmButton>
        </span>
      </div>
      <div aria-live="polite">{error && <StatusMessage tone="error">{error}</StatusMessage>}</div>
      {report.status === "failed" && <StatusMessage tone="error">{report.error || "The research didn't find enough to go on."}</StatusMessage>}
      {report.summary && <Card className="research-summary"><p>{report.summary}</p></Card>}
      {report.body
        ? <Card><ResearchBody body={report.body} sources={sources} /></Card>
        : live && <p className="hive-quiet">The report appears here when it&apos;s written.</p>}
      {sources.length > 0 && <Card title={`Sources (${sources.length})`}>
        <ol className="research-sources">
          {sources.map(source => <li key={source.n} id={`source-${source.n}`} tabIndex={-1} value={source.n}>
            <a href={source.url} target="_blank" rel="noopener noreferrer">{source.title || source.url}</a>
            <span className="quiet fine"> · {hostOf(source.url)}</span>
          </li>)}
        </ol>
      </Card>}
    </>}
  </Page>;
}

/**
 * Which SearXNG engines, categories, language and safe-search level the Researcher searches with.
 * Admins only (the routes refuse others, and then the card stays hidden). Empty = SearXNG's defaults.
 */
function SearchSettingsCard({ request }: { request: PageProps["request"] }) {
  const [saved, setSaved] = useState<SearchSettings | null>(null);
  const [draft, setDraft] = useState<SearchSettings | null>(null);
  const [engines, setEngines] = useState<SearchEngine[] | null>(null);
  const [categories, setCategories] = useState<string[]>([]);
  const [filter, setFilter] = useState("");
  const [query, setQuery] = useState("");
  const [results, setResults] = useState<SearchResult[] | null>(null);
  const [notice, setNotice] = useState<{ tone: "ok" | "error"; text: string } | null>(null);
  const [busy, setBusy] = useState<"" | "save" | "try">("");
  useEffect(() => {
    getSearchSettings(request).then(value => { setSaved(value); setDraft(value); }).catch(() => setSaved(null));
  }, [request]);
  function open() {
    if (engines !== null) return;
    listSearchEngines(request).then(value => { setEngines(value.engines); setCategories(value.categories); })
      .catch(failure => { setEngines([]); setNotice({ tone: "error", text: problemOf(failure) }); });
  }
  if (!saved || !draft) return null;

  const changed = JSON.stringify([draft.engines, draft.categories, draft.language ?? "", draft.safesearch])
    !== JSON.stringify([saved.engines, saved.categories, saved.language ?? "", saved.safesearch]);
  const toggle = (list: string[], item: string) => list.includes(item) ? list.filter(value => value !== item) : [...list, item];
  const shown = engines ? filterEngines(engines, filter) : [];

  async function save() {
    if (!draft) return;
    setBusy("save"); setNotice(null);
    try {
      const value = await saveSearchSettings(request, draft);
      setSaved(value); setDraft(value);
      setNotice({ tone: "ok", text: "Saved. New research uses these settings." });
    } catch (failure) {
      setNotice({ tone: "error", text: problemOf(failure) });
    } finally { setBusy(""); }
  }
  async function test() {
    if (!draft || query.trim().length < 2) return;
    setBusy("try"); setNotice(null);
    try {
      const outcome = await trySearch(request, query.trim(), draft);
      setResults(outcome.results);
      if (outcome.error) setNotice({ tone: "error", text: outcome.error });
    } catch (failure) {
      setNotice({ tone: "error", text: problemOf(failure) });
    } finally { setBusy(""); }
  }

  return <Card title="Search engines" className="research-search"
    description={saved.service === false
      ? "No search service is configured, so research can't search the web."
      : "The Researcher searches through your SearXNG. Pick the engines and categories it uses; leave them empty to use SearXNG's own defaults."}>
    <p className="research-search-now">Now: {searchSummary(saved)}</p>
    <details onToggle={event => { if ((event.target as HTMLDetailsElement).open) open(); }}>
      <summary>Change search settings</summary>
      <div className="research-search-body">
        <fieldset className="research-search-engines">
          <legend>Engines {draft.engines.length > 0 && <span className="field-hint">({draft.engines.length} chosen)</span>}</legend>
          {draft.engines.length > 0 && <p className="research-search-chosen">{draft.engines.map(name =>
            <button type="button" key={name} className="research-chip chosen" aria-label={`Remove ${name}`}
              onClick={() => setDraft({ ...draft, engines: draft.engines.filter(item => item !== name) })}>{name} ×</button>)}</p>}
          <label className="field"><span className="field-label">Find an engine</span>
            <input value={filter} onChange={event => setFilter(event.target.value)} placeholder="duckduckgo, science, news…" /></label>
          {engines === null && <HexLoader label="Asking SearXNG for its engines" />}
          {engines && <ul className="research-engine-list">{shown.map(engine => <li key={engine.name}>
            <label><input type="checkbox" checked={draft.engines.includes(engine.name)}
              onChange={() => setDraft({ ...draft, engines: toggle(draft.engines, engine.name) })} />
              <span>{engine.name}</span><small>{engine.categories.join(", ")}</small></label>
          </li>)}{shown.length === 0 && <li className="hive-quiet">No engine matches.</li>}</ul>}
        </fieldset>
        {categories.length > 0 && <fieldset className="research-search-categories">
          <legend>Categories</legend>
          <p>{categories.map(category => <button type="button" key={category}
            className={`research-chip${draft.categories.includes(category) ? " chosen" : ""}`}
            aria-pressed={draft.categories.includes(category)}
            onClick={() => setDraft({ ...draft, categories: toggle(draft.categories, category) })}>{category}</button>)}</p>
        </fieldset>}
        <div className="button-line">
          <SelectField label="Language" value={draft.language ?? ""} options={LANGUAGES.map(item => ({ ...item }))}
            onChange={language => setDraft({ ...draft, language: language || null })} />
          <SelectField label="Safe search" value={String(draft.safesearch)} options={SAFESEARCH.map(item => ({ ...item }))}
            onChange={value => setDraft({ ...draft, safesearch: Number(value) as 0 | 1 | 2 })} />
        </div>
        <form className="research-search-try" onSubmit={event => { event.preventDefault(); void test(); }}>
          <label className="field"><span className="field-label">Try a search with these settings</span>
            <input value={query} maxLength={240} onChange={event => setQuery(event.target.value)} placeholder="heat pump noise levels" /></label>
          <Button type="submit" busy={busy === "try"} disabled={query.trim().length < 2}>Try it</Button>
        </form>
        {results && <ol className="research-search-results">{results.length === 0
          ? <li className="hive-quiet">No results.</li>
          : results.map(item => <li key={item.url}><a href={item.url} target="_blank" rel="noopener noreferrer">{item.title}</a>
            <small>{hostOf(item.url)}</small></li>)}</ol>}
        <div aria-live="polite">{notice && <StatusMessage tone={notice.tone}>{notice.text}</StatusMessage>}</div>
        <div className="button-line">
          <Button variant="primary" busy={busy === "save"} disabled={!changed} onClick={() => void save()}>Save</Button>
          {changed && <Button onClick={() => setDraft(saved)}>Undo changes</Button>}
          {(draft.engines.length > 0 || draft.categories.length > 0) &&
            <Button variant="link" onClick={() => setDraft({ ...draft, engines: [], categories: [] })}>Use SearXNG's defaults</Button>}
        </div>
      </div>
    </details>
  </Card>;
}
