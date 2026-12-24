import { useEffect, useState, type FormEvent } from "react";

import type { PageProps } from "../../lib/api";
import { date } from "../../lib/format";
import { Link, navigate } from "../../lib/router";
import { researchPath, useResearchSubmission } from "../../lib/research";
import { Button, Card, DataTable, Field, StatusMessage, type Column } from "../../ui";

type Research = {
  id: string;
  instruction: string;
  created_at: string;
  finished_at: string | null;
  source: "web" | "voice" | "matrix";
  status: string;
};

type Result = Research & {
  reply: string | null;
  sources: { url: string; title: string; opened: boolean }[];
};

const labels: Readonly<Record<string, string>> = {
  queued: "Queued", running: "Working", delivering: "Saving result", ok: "Complete",
  partial: "Partial result", failed: "Failed", cancelled: "Cancelled", identity_revoked: "Access changed",
};
const label = (status: string) => labels[status] ?? "Ended";
const endpoint = (id: string) => `/me/research/${id}`;
const sourceLabel = (source: Research["source"]) => source === "matrix" ? "Matrix" : source === "voice" ? "Voice" : "Web";

const columns: readonly Column<Research>[] = [
  { key: "instruction", header: "Question", render: row => <Link to={researchPath(row.id)}>{row.instruction}</Link> },
  { key: "status", header: "Status", render: row => label(row.status) },
  { key: "source", header: "Started in", render: row => sourceLabel(row.source) },
  { key: "created_at", header: "Started", render: row => date.format(new Date(row.created_at)) },
];

function ResearchList({ request, errors }: PageProps) {
  const [rows, setRows] = useState<Research[]>();
  const [question, setQuestion] = useState("");
  const [search, setSearch] = useState("");
  const [filter, setFilter] = useState("");
  const [refresh, setRefresh] = useState(0);
  const [sending, setSending] = useState(false);
  const [loadError, setLoadError] = useState(false);
  const submitResearch = useResearchSubmission(request);

  useEffect(() => {
    let active = true;
    setLoadError(false);
    const query = filter ? `?q=${encodeURIComponent(filter)}` : "";
    void request<Research[]>(`/me/research${query}`).then(result => {
      if (active) setRows(result);
    }).catch(error => {
      if (active) { setLoadError(true); errors(error); }
    });
    return () => { active = false; };
  }, [request, filter, refresh]);

  function submit(event: FormEvent) {
    event.preventDefault();
    const text = question.trim();
    if (!text || sending) return;
    setSending(true);
    void submitResearch(text).then(result => navigate(researchPath(result.id)))
      .catch(errors).finally(() => setSending(false));
  }

  return <>
    <Card title="Start research" appliesTo="You">
      <form onSubmit={submit}>
        <Field label="Question" hint="Use public search terms. You can leave this page and reopen the saved answer later.">
          <textarea rows={3} maxLength={1000} value={question} onChange={event => setQuestion(event.target.value)} />
        </Field>
        <Button type="submit" variant="primary" busy={sending} disabled={!question.trim()}>Research</Button>
      </form>
    </Card>
    <Card title="Saved research" appliesTo="You">
      <form className="button-line" onSubmit={event => {
        event.preventDefault();
        setFilter(search.trim());
        setRefresh(value => value + 1);
      }}>
        <Field label="Find a question">
          <input type="search" maxLength={180} value={search} onChange={event => setSearch(event.target.value)} />
        </Field>
        <Button type="submit">Search</Button>
      </form>
      {loadError && <StatusMessage tone="warn">Research could not be loaded.</StatusMessage>}
      <DataTable columns={columns} rows={rows ?? []} rowKey={row => row.id}
        loading={!rows && !loadError} empty={filter ? "No matching questions." : "No saved research yet."} />
    </Card>
  </>;
}

function ResearchResult({ id, request, errors }: PageProps & { id: string }) {
  const [result, setResult] = useState<Result>();
  const [refresh, setRefresh] = useState(0);
  const [cancelling, setCancelling] = useState(false);
  const [loadError, setLoadError] = useState(false);

  useEffect(() => {
    let active = true;
    setLoadError(false);
    void request<Result>(endpoint(id)).then(row => {
      if (active) setResult(row);
    }).catch(error => {
      if (active) { setLoadError(true); errors(error); }
    });
    return () => { active = false; };
  }, [id, request, refresh]);

  useEffect(() => {
    if (!result || result.finished_at || loadError) return;
    const timeout = window.setTimeout(() => setRefresh(value => value + 1), 5000);
    return () => window.clearTimeout(timeout);
  }, [result, loadError]);

  function cancel() {
    setCancelling(true);
    void request(`${endpoint(id)}/cancel`, {}).catch(errors).finally(() => {
      setCancelling(false);
      setRefresh(value => value + 1);
    });
  }

  return <>
    <p><Link to="/planner/research">Back to research</Link></p>
    <Card title={result?.instruction ?? "Research result"} appliesTo="You">
      {loadError && <StatusMessage tone="warn">This result could not be loaded.</StatusMessage>}
      {!result && !loadError && <p role="status">Loading research…</p>}
      {result && <>
        <p role="status">{label(result.status)} · {sourceLabel(result.source)}</p>
        {["queued", "running"].includes(result.status) && (
          <Button busy={cancelling} onClick={cancel}>Cancel research</Button>
        )}
        {result.reply && <div style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>{result.reply}</div>}
        {result.sources.length > 0 && <>
          <h3>Sources</h3>
          <ul className="research-sources">
            {result.sources.map(source => <li key={source.url}>
              <a href={source.url} target="_blank" rel="noopener noreferrer">{source.title}</a>
              {!source.opened && <small> · Search result</small>}
            </li>)}
          </ul>
        </>}
      </>}
    </Card>
  </>;
}

export function ResearchPage({ id, ...props }: PageProps & { id?: string }) {
  return id ? <ResearchResult key={id} id={id} {...props} /> : <ResearchList {...props} />;
}
