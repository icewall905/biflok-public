// People › Voice ID: enroll a voice, manage the samples behind it and calibrate the recogniser.
// Start and stop go through Home Assistant, so the satellite keeps speaking its guide; the listing
// and the single-sample deletes go straight to the speaker-ID backend.
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { APIError, type PageProps } from "../../lib/api";
import { Link } from "../../lib/router";
import { voiceId } from "../../lib/voice-id";
import type { CalibrateReport, EnrollmentStatus, VoiceIdApi, VoiceSpeakers } from "../../lib/voice-id";
import { Button, Card, ConfirmButton, DataTable, EmptyState, NumberField, Page, SelectField, StatusMessage,
  Tabs, useAction } from "../../ui";
import { peopleTabs } from "./index";

const message = (error: unknown) => error instanceof Error ? error.message : "Biflok is unavailable.";

/** A card's own problem line: a 401 goes to the shell, anything else stays in the card. */
function inline(error: unknown, errors: (error: unknown) => void, show: (text: string) => void) {
  if (error instanceof APIError && error.status === 401) errors(error);
  else show(message(error));
}

/** A card's problem, with the retry every read offers. */
function Problem({ text, onRetry }: { text: string; onRetry?: () => void }) {
  return <>
    <StatusMessage tone="error">{text}</StatusMessage>
    {onRetry && <div className="button-line"><Button onClick={onRetry}>Try again</Button></div>}
  </>;
}

/** A summary number that is really there: the backend leaves some of them null, or out. */
function size(value: number | null | undefined): number | undefined {
  return typeof value === "number" && Number.isFinite(value) ? value : undefined;
}

/** A number to a fixed number of decimals, or undefined so the caller can say what it is instead. */
function fixed(value: number | null | undefined, digits: number): string | undefined {
  const number = size(value);
  return number === undefined ? undefined : number.toFixed(digits);
}

/** A count for words and bars: absent, null, NaN and negative all read as none. */
function tally(value: number | null | undefined): number {
  const number = size(value);
  return number === undefined || number < 0 ? 0 : number;
}

type Read<T> = { value?: T; problem: string; status?: number; reload: () => void };

/** One read per card, with the problem it hit (and its status) and a way to read it again. */
function useRead<T>(read: () => Promise<T>): Read<T> {
  const [value, setValue] = useState<T>();
  const [problem, setProblem] = useState("");
  const [status, setStatus] = useState<number>();
  const [attempt, setAttempt] = useState(0);
  const reader = useRef(read);
  reader.current = read;
  useEffect(() => {
    let live = true;
    void reader.current()
      .then(result => {
        if (!live) return;
        setValue(result);
        setProblem("");
        setStatus(undefined);
      })
      .catch((error: unknown) => {
        if (!live) return;
        setProblem(message(error));
        setStatus(error instanceof APIError ? error.status : undefined);
      });
    return () => { live = false; };
  }, [attempt]);
  const reload = useCallback(() => setAttempt(current => current + 1), []);
  return { value, problem, status, reload };
}

export function PeopleVoiceIdPage({ request, errors }: PageProps) {
  const voice = useMemo(() => voiceId(request), [request]);
  // One read of the backend's speakers serves both the person picker and the voices table.
  const roster = useRead(voice.speakers);
  // The connection itself is a setting, so the page only asks whether one is saved.
  const connection = useRead(voice.settings);
  return <Page title="Voice ID">
    <Tabs tabs={peopleTabs} active="people.voiceid" />
    {body()}
  </Page>;

  function body() {
    if (connection.problem) return <Card title="Connection" appliesTo="Whole household"
      description="The speech backend that holds the voiceprints, and the device that records them.">
      <Problem text={connection.problem} onRetry={connection.reload} />
    </Card>;
    if (!connection.value) return <Card title="Connection" appliesTo="Whole household"
      description="The speech backend that holds the voiceprints, and the device that records them.">
      <p className="helper" role="status">Loading the Voice ID connection…</p>
    </Card>;
    if (!connection.value.backend_url || !connection.value.has_token) return <EmptyState
      title="Voice ID is not connected yet"
      actions={<Link className="action" to="/settings/voice-id">Open the Voice ID settings</Link>}>
      Save the speech backend's address and token in Settings › Voice ID, and choose the Speaker ID device there,
      then come back to record and manage voices.
    </EmptyState>;
    return <>
      <RecordCard voice={voice} errors={errors} roster={roster} onRecorded={roster.reload} />
      <VoicesCard voice={voice} errors={errors} roster={roster} />
      <CalibrateCard voice={voice} errors={errors} />
    </>;
  }
}

/* ── Record ─────────────────────────────────────────────────────── */

function placeName(status: EnrollmentStatus | undefined, satellites: { entity_id: string; name: string;
  area: string | null }[] | undefined): string {
  const id = status?.satellite;
  if (!id) return "the chosen satellite";
  const found = (satellites ?? []).find(item => item.entity_id === id);
  if (found) return found.area ? `${found.name} (${found.area})` : found.name;
  return id.replace(/^assist_satellite\./, "").replace(/_/g, " ");
}

/** What a round has done so far, in words that still read when a count is not known yet. */
function roundWords(status: EnrollmentStatus): string {
  const count = tally(status.count);
  const target = tally(status.target);
  const round = count > 0 ? `${tally(status.done)} of ${count} this round` : "counting this round";
  const all = target > 0
    ? `${tally(status.total)} of ${target} samples in all` : "the target count is not known yet";
  return `${round} · ${all}`;
}

/** total/target as a bar. With no target yet it is an empty track, not a full or a broken bar. */
function Meter({ done, total, label }: { done: number | null | undefined; total: number | null | undefined;
  label: string }) {
  const whole = tally(total);
  const part = Math.min(tally(done), whole);
  const known = whole > 0;
  const share = known ? Math.round((part / whole) * 100) : 0;
  return <div role="progressbar" aria-label={known ? `${label}: ${part} of ${whole}` : label} aria-valuemin={0}
    aria-valuemax={known ? whole : undefined} aria-valuenow={known ? part : undefined}
    aria-valuetext={known ? `${part} of ${whole}` : "Waiting for the first sample"}
    style={{ height: 10, marginTop: ".8rem", borderRadius: 999, background: "var(--line)", overflow: "hidden" }}>
    <div style={{ width: `${share}%`, height: "100%", background: "var(--accent)", transition: "width .3s ease" }} />
  </div>;
}

function RecordCard({ voice, errors, roster, onRecorded }: {
  voice: VoiceIdApi;
  errors: (error: unknown) => void;
  roster: Read<VoiceSpeakers>;
  onRecorded: () => void;
}) {
  const satellites = useRead(voice.satellites);
  const [status, setStatus] = useState<EnrollmentStatus>();
  const [checked, setChecked] = useState(false);
  const [person, setPerson] = useState("");
  const [satellite, setSatellite] = useState("");
  const [count, setCount] = useState<number | null>(10);
  const [problem, setProblem] = useState("");
  const start = useAction(async () => voice.start({ person_key: person, count: count ?? 10, satellite }), { errors });
  const stop = useAction(voice.stop, { errors });
  const recording = status?.state === "recording";
  // A poll that lands after the page is gone must not touch anything, and one slow poll must not
  // stack up behind the next tick.
  const alive = useRef(true);
  const pending = useRef(false);
  useEffect(() => () => { alive.current = false; }, []);

  const read = useCallback(async () => {
    const next = await voice.status();
    if (!alive.current) return;
    setStatus(next);
    setProblem("");
    if (next.state !== "recording") onRecorded();
  }, [voice, onRecorded]);

  // One read on mount: the card has to know whether a round is already running.
  useEffect(() => {
    let live = true;
    void voice.status()
      .then(next => { if (live) { setStatus(next); setProblem(""); } })
      .catch((error: unknown) => { if (live) inline(error, errors, setProblem); })
      .finally(() => { if (live) setChecked(true); });
    return () => { live = false; };
  }, [voice, errors]);

  // Poll every two seconds while a round runs. The interval goes when the state turns idle and on
  // unmount; a poll that fails says so in the card and keeps trying, one request at a time.
  useEffect(() => {
    if (!recording) return;
    const timer = window.setInterval(() => {
      if (pending.current) return;
      pending.current = true;
      void read()
        .catch((error: unknown) => { if (alive.current) inline(error, errors, setProblem); })
        .finally(() => { pending.current = false; });
    }, 2000);
    return () => window.clearInterval(timer);
  }, [recording, read, errors]);

  function begin() {
    setProblem("");
    if (!person) return setProblem("Choose whose voice this is.");
    if (count == null || !Number.isInteger(count) || count < 1 || count > 50) {
      return setProblem("Ask for a whole number of samples, from 1 to 50.");
    }
    if (!satellite) return setProblem("Choose the satellite that records.");
    void start.run().then(result => {
      if (!result) return;
      setStatus(result);
      onRecorded();
    });
  }

  function end() {
    setProblem("");
    void stop.run().then(result => {
      if (!result) return;
      setStatus(result);
      onRecorded();
    });
  }

  const people = roster.value?.people ?? [];
  const personOptions = [{ value: "", label: people.length ? "Choose a person" : "No people yet" },
    ...people.map(item => ({ value: item.key,
      label: item.speaker_id ? `${item.display_name} · ${item.speaker_id}` : item.display_name }))];
  const satelliteOptions = [{ value: "", label: satellites.value ? "Choose a satellite" : "Loading the satellites…" },
    ...(satellites.value?.satellites ?? []).map(item => ({ value: item.entity_id,
      label: item.area ? `${item.name} · ${item.area}` : item.name }))];
  return <Card title="Record" appliesTo="Whole household"
    description="A round of utterances, recorded on one satellite, so the recogniser learns a voice. The satellite asks for each phrase out loud.">
    <form onSubmit={event => { event.preventDefault(); begin(); }}>
      <SelectField label="Person" value={person} options={personOptions} onChange={setPerson} disabled={recording}
        hint="Biflok keeps the speaker id this person already has, or derives one from their key." />
      <SelectField label="Satellite" value={satellite} options={satelliteOptions} onChange={setSatellite}
        disabled={recording} hint="The satellite whose microphone records, and which speaks the guide." />
      <NumberField label="Samples" value={count} min={1} max={50} step={1} onChange={setCount} disabled={recording}
        hint="How many utterances to record this round, from 1 to 50." />
      <div className="button-line">
        <Button type="submit" variant="primary" busy={start.busy} disabled={recording}>
          {recording ? "Recording…" : "Start recording"}
        </Button>
        <Button variant="secondary" busy={stop.busy} disabled={!recording} onClick={end}>Stop</Button>
      </div>
      {roster.status === 409 && <StatusMessage tone="warn">
        The speech backend is not connected any more. <Link to="/settings/voice-id">Open the Voice ID settings</Link>.
      </StatusMessage>}
      {roster.value && !people.length && <StatusMessage tone="warn">
        There is nobody to enroll yet. <Link to="/people">Add a person</Link> first.
      </StatusMessage>}
      {roster.problem && roster.status !== 409 && <StatusMessage tone="warn">
        The people list could not be read, so nobody can be chosen here. Voices below says why.
      </StatusMessage>}
      {satellites.status === 409 && <StatusMessage tone="warn">
        Home Assistant is not connected, so there is no satellite to record on.{" "}
        <Link to="/settings/home-assistant">Open the Home Assistant settings</Link>.
      </StatusMessage>}
      {satellites.problem && satellites.status !== 409 && <Problem text={satellites.problem} onRetry={satellites.reload} />}
      {satellites.value && !satellites.value.satellites.length && <StatusMessage tone="warn">
        Home Assistant lists no Assist satellites. Add one before recording a voice.
      </StatusMessage>}
      {problem && <StatusMessage tone="error">{problem}</StatusMessage>}
      {start.error && <StatusMessage tone="error">{start.error}</StatusMessage>}
      {stop.error && <StatusMessage tone="error">{stop.error}</StatusMessage>}
      {recording
        ? <>
          <p className="helper" role="status">
            Recording {status.name ?? status.speaker ?? "a voice"} on {placeName(status, satellites.value?.satellites)}.
            {" "}{roundWords(status)}.
          </p>
          <Meter done={status.total} total={status.target} label="Samples recorded" />
        </>
        : !checked
          ? <p className="helper" role="status">Checking the Speaker ID device…</p>
          : status && <p className="helper">The device is idle. Nothing is recording.</p>}
    </form>
  </Card>;
}

/* ── Voices ─────────────────────────────────────────────────────── */

function seconds(value: number | null | undefined): string {
  const shown = fixed(value, 1);
  return shown === undefined ? "—" : `${shown} s`;
}

/** A voice with no threshold of its own inherits the backend's default, which the summary does not carry. */
function Threshold({ value }: { value: number | null | undefined }) {
  const shown = fixed(value, 2);
  if (shown !== undefined) return <>{shown}</>;
  return <span className="helper" title="This voice has no threshold of its own; the recogniser's default applies.">
    uses the default
  </span>;
}

function VoicesCard({ voice, errors, roster }: {
  voice: VoiceIdApi;
  errors: (error: unknown) => void;
  roster: Read<VoiceSpeakers>;
}) {
  const [problem, setProblem] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState("");

  async function act(key: string, action: () => Promise<string | void>) {
    setProblem("");
    setNotice("");
    setBusy(key);
    try {
      const done = await action();
      if (done) setNotice(done);
      roster.reload();
    } catch (error) {
      inline(error, errors, setProblem);
    } finally {
      setBusy("");
    }
  }

  function listing() {
    if (roster.status === 409) return <EmptyState title="The speech backend is not connected"
      actions={<><Link className="action" to="/settings/voice-id">Open the Voice ID settings</Link>
        <Button onClick={roster.reload}>Check again</Button></>}>
      Save its address and token there, then this list fills itself.
    </EmptyState>;
    if (roster.problem) return <Problem text={roster.problem} onRetry={roster.reload} />;
    if (!roster.value) return <p className="helper" role="status">Loading the voices…</p>;
    if (!roster.value.speakers.length) return <EmptyState title="No voices are enrolled yet">
      Choose a person and a satellite in the Record card above and record a first round of samples.
    </EmptyState>;
    return <DataTable rows={roster.value.speakers} rowKey={row => row.id}
      empty="No voice is enrolled yet." columns={[
        { key: "name", header: "Name", render: row => <>
          <strong>{row.name}</strong>
          <small>{row.id}</small>
        </> },
        { key: "person", header: "Person", render: row => row.person
          ? <>{row.person.display_name}<small>{row.person.key}</small></>
          : <span className="helper">Not mapped</span> },
        { key: "samples", header: "Samples", text: row => tally(row.samples) || "",
          render: row => {
            // The backend reports a count, not the samples, so the list is numbers up to it.
            const samples = tally(row.samples);
            if (!samples) return "—";
            return <details onKeyDown={event => { if (event.key === "Escape") event.currentTarget.open = false; }}>
              <summary>{samples} {samples === 1 ? "sample" : "samples"}</summary>
              <ol style={{ listStyle: "none", margin: ".4rem 0 0", padding: 0 }}>
                {Array.from({ length: samples }, (_, index) => <li key={index}
                  style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: ".5rem" }}>
                  <span>Sample {index + 1}</span>
                  <ConfirmButton variant="link" busy={busy === `${row.id}:sample:${index}`}
                    confirmLabel="Delete it — cannot be undone"
                    aria-label={`Delete sample ${index + 1} of ${row.name}`}
                    onConfirm={() => void act(`${row.id}:sample:${index}`,
                      async () => { await voice.removeSample(row.id, index); return `Removed sample ${index + 1} of ${row.name}.`; })}>
                    <svg viewBox="0 0 20 20" aria-hidden="true">
                      <path d="M4 6h12M8 6V4h4v2M6 6l.8 10h6.4L14 6M8.5 9v4M11.5 9v4" />
                    </svg>
                  </ConfirmButton>
                </li>)}
              </ol>
            </details>;
          } },
        { key: "seconds", header: "Seconds", align: "end", text: row => seconds(row.seconds),
          render: row => seconds(row.seconds) },
        { key: "threshold", header: "Threshold", align: "end", text: row => fixed(row.threshold, 2) ?? "",
          render: row => <Threshold value={row.threshold} /> },
      ]}
      actions={row => <>
        <Button variant="link" busy={busy === `${row.id}:last`}
          onClick={() => void act(`${row.id}:last`, async () => {
            const added = await voice.addLast(row.id);
            const score = fixed(added.score, 3);
            return `Added the last utterance to ${row.name}${score === undefined ? "" : ` (score ${score})`}.`;
          })}>Add last utterance</Button>
        <ConfirmButton confirmLabel="Reset it — cannot be undone" busy={busy === `${row.id}:reset`}
          onConfirm={() => void act(`${row.id}:reset`, async () => {
            await voice.reset(row.id);
            return `Reset ${row.name}.`;
          })}>Reset</ConfirmButton>
        <ConfirmButton confirmLabel="Delete it — cannot be undone" busy={busy === `${row.id}:delete`}
          onConfirm={() => void act(`${row.id}:delete`, async () => {
            await voice.remove(row.id);
            return `Deleted ${row.name}.`;
          })}>Delete</ConfirmButton>
      </>} />;
  }

  return <Card title="Voices" appliesTo="Whole household"
    description="Every voice the recogniser holds, the person Biflok maps it to, and its samples. A voice without a threshold of its own uses the recogniser's default. Resetting or deleting a voice cannot be undone.">
    {problem && <StatusMessage tone="error">{problem}</StatusMessage>}
    {notice && <StatusMessage tone="ok">{notice}</StatusMessage>}
    {listing()}
  </Card>;
}

/* ── Calibrate ──────────────────────────────────────────────────── */

function title(key: string): string {
  return key.replace(/_/g, " ");
}

function flat(value: unknown): string {
  if (value === null || value === undefined) return "—";
  if (Array.isArray(value)) return value.length ? value.map(item => flat(item)).join(", ") : "—";
  if (typeof value === "object") return JSON.stringify(value) ?? "—";
  if (typeof value === "number") return size(value) === undefined ? "—" : String(value);
  if (typeof value === "boolean") return value ? "yes" : "no";
  return String(value);
}

function isTable(value: unknown): value is Record<string, unknown>[] {
  return Array.isArray(value) && value.length > 0 &&
    value.every(item => item !== null && typeof item === "object" && !Array.isArray(item));
}

function ReportView({ report }: { report: CalibrateReport }) {
  const entries = Object.entries(report);
  if (!entries.length) return <p className="helper">The backend returned an empty report.</p>;
  const tables = entries.filter(([, value]) => isTable(value));
  const facts = entries.filter(([, value]) => !isTable(value));
  return <>
    {facts.length > 0 && <dl className="settings-facts">
      {facts.map(([key, value]) => <div key={key}><dt>{title(key)}</dt><dd>{flat(value)}</dd></div>)}
    </dl>}
    {tables.map(([key, value]) => {
      const rows = value as Record<string, unknown>[];
      const columns = [...new Set(rows.flatMap(row => Object.keys(row)))];
      return <div key={key}>
        <h3 className="subheading">{title(key)}</h3>
        <DataTable rows={rows} rowKey={row => rows.indexOf(row)} empty="Nothing to show."
          columns={columns.map(column => ({ key: column, header: title(column) }))} />
      </div>;
    })}
  </>;
}

function CalibrateCard({ voice, errors }: { voice: VoiceIdApi; errors: (error: unknown) => void }) {
  const [report, setReport] = useState<CalibrateReport>();
  const [problem, setProblem] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState("");

  async function calibrate(apply: boolean) {
    setProblem("");
    setNotice("");
    setBusy(apply ? "apply" : "run");
    try {
      setReport(await voice.calibrate(apply));
      setNotice(apply ? "Applied the calibration." : "Measured the voices. Nothing was changed.");
    } catch (error) {
      inline(error, errors, setProblem);
    } finally {
      setBusy("");
    }
  }

  return <Card title="Calibrate" appliesTo="Whole household"
    description="Measures how far apart the enrolled voices are. Run it first; apply it to change how strictly the recogniser matches a voice.">
    <div className="button-line">
      <Button variant="primary" busy={busy === "run"} onClick={() => void calibrate(false)}>
        {busy === "run" ? "Measuring…" : "Run"}
      </Button>
      <ConfirmButton confirmLabel="Apply it" busy={busy === "apply"} disabled={!report}
        onConfirm={() => void calibrate(true)}>{busy === "apply" ? "Applying…" : "Apply"}</ConfirmButton>
    </div>
    {!report && !busy && <p className="helper">Apply needs a report, so run the calibration first.</p>}
    {problem && <StatusMessage tone="error">{problem}</StatusMessage>}
    {notice && <StatusMessage tone="ok">{notice}</StatusMessage>}
    {report && <ReportView report={report} />}
  </Card>;
}
