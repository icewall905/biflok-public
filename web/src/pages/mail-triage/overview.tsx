// Mail triage › Overview (07 §7.2): one status strip per profile with Pause/Resume and Check now,
// range counters, category and timeline charts, the needs-attention list and
// top senders, drawn as a summary hero, KPI tiles and theme-aware charts (charts.tsx).
// Data: GET /mail-triage/overview?profile=<id|all>&range=24h|7d|30d.
import { useCallback, useEffect, useState } from "react";
import type { ReactNode } from "react";

import type { PageProps } from "../../lib/api";
import { relativeTime } from "../../lib/hive-view";
import {
  actionLabel, confidencePct, decisionLabel, profileStatusLabel,
} from "../../lib/mail-triage-view";
import type {
  ItemSummary, Overview, OverviewProfile, OverviewTotals, PollQueued, Profile, ProfileStatus,
} from "../../lib/mail-triage-types";
import { Link, navigate, type RouteState } from "../../lib/router";
import {
  Badge, Button, EmptyState, HexLoader, Page, Section, StatusMessage, Tabs, type TabItem,
} from "../../ui";
import { CategoryChart, Legend, Ring, SenderList, SplitBar, TimelineChart } from "./charts";

export type TriageRange = "24h" | "7d" | "30d";

const RANGES: readonly TriageRange[] = ["24h", "7d", "30d"];
const RANGE_LABELS: Record<TriageRange, string> = { "24h": "Last 24 hours", "7d": "Last 7 days", "30d": "Last 30 days" };
const RETRY_WAIT_MS = 10 * 60_000;

/** `24h` for anything not named; `range` stays in the URL only when it differs from the default. */
export function parseRange(raw: string | null | undefined): TriageRange {
  return raw === "7d" || raw === "30d" ? raw : "24h";
}

export function rangePath(range: TriageRange): string {
  return range === "24h" ? "/mail/postmaster" : `/mail/postmaster?range=${range}`;
}

const STATUS_TONE: Record<ProfileStatus, "ok" | "warn" | "bad" | "info"> = {
  active: "ok", paused: "warn", error: "bad", dry_run: "info",
};

const percent = (fraction: number | null | undefined): string =>
  fraction == null || !Number.isFinite(fraction) ? "—" : `${Math.round(fraction * 100)}%`;

const latency = (ms: number | null | undefined): string =>
  ms == null || !Number.isFinite(ms) ? "—" : `${(ms / 1000).toFixed(1)} s`;

/**
 * Why a summary is in the needs-attention list: deferred, an alert that failed on every channel,
 * still retrying after 10 minutes, or an uncertain dismissal upgraded in the last day. "" when it
 * belongs nowhere; the server already narrows the list, this keeps a stray row out and says why.
 */
export function attentionReason(row: ItemSummary, now: number): string {
  if (row.decision === "deferred") return "Deferred";
  if (row.action === "notified_failed") return "Alert not delivered";
  if (row.state === "retry_wait" && now - Date.parse(row.received_at) > RETRY_WAIT_MS) return "Retrying for over 10 minutes";
  if (row.decision === "upgraded" && now - Date.parse(row.received_at) <= 24 * 3_600_000) return "Uncertain, upgraded";
  return "";
}

/**
 * The page frame: heading, tabs and the optional range links. `active` is passed explicitly, as the
 * console's other pages do, because the tabs are routes of their own.
 */
function MailTriageFrame({ active, query = "", actions, children }: {
  active: "mailbox" | "postmaster" | "activity" | "sent" | "settings"; query?: string; actions?: ReactNode; children: ReactNode;
}) {
  const tabs: TabItem[] = [
    { id: "mailbox", label: "Mailbox", to: "/mail" },
    { id: "postmaster", label: "Postmaster", to: "/mail/postmaster" },
    { id: "activity", label: "Activity", to: `/mail/activity${query}` },
    { id: "sent", label: "Sent", to: "/mail/sent" },
    // Without an id the Settings route lists profiles and creates the first one (MT-27).
    { id: "settings", label: "Settings", to: "/mail/settings" },
  ];
  return <Page title="Mail" actions={actions}>
    <Tabs tabs={tabs} active={active} label="Mail sections" />
    {children}
  </Page>;
}

/**
 * Activity, item detail and settings land here until MT-26 and MT-27 fill them in: the routes exist
 * and open on their own tab, with a clear explanation in the meantime.
 */
export function MailTriagePendingPage({ current }: { current: RouteState }) {
  const id = current.route?.id;
  const title = id === "mailtriage.activity" ? "Activity"
    : id === "mailtriage.item" ? `Message ${current.params.id}`
      : id === "mailtriage.settings" ? `Settings for profile ${current.params.profileId}` : "Mail settings";
  // Each deep link lights its own tab: activity, one message (found through Activity), settings.
  const active = /^mailtriage\.(item|activity)$/.test(id ?? "") ? "activity" : "settings";
  const text = id === "mailtriage.activity"
    ? "The log of every message Postmaster handled is not built yet. The overview shows what needs your attention."
    : "This screen is not built yet. The overview shows each mailbox, what needs your attention and lets you "
      + "pause a mailbox or check it now.";
  return <MailTriageFrame active={active}>
    <EmptyState title={title}>{text}</EmptyState>
  </MailTriageFrame>;
}

/** What to show while nothing is loaded yet, an error, or one range's data. */
export type Phase =
  | { kind: "loading" }
  | { kind: "error"; message: string }
  | { kind: "loaded"; data: Overview; range: TriageRange };

/** What the Pause/Resume button does next: sent by the request, so its label and action never disagree. */
export function pauseVerb(enabled: boolean | undefined): "pause" | "resume" | null {
  if (enabled === true) return "pause";
  if (enabled === false) return "resume";
  return null;
}

/** The button's label for a profile: from the profile list's `enabled` flag, never the computed status. */
export function pauseLabel(enabled: boolean | undefined): string {
  return enabled === false ? "Resume" : "Pause";
}

export type Notice = { tone: "ok" | "warn"; text: string };

/**
 * One mailbox's action buttons: Check now, then Pause/Resume. Pause/Resume waits (disabled, with an
 * explanation) while the profile list that supplies `enabled` is missing or lacks this profile.
 */
function MailboxActions({ profile, profileEnabled, busy, onToggle, onCheckNow }: {
  profile: OverviewProfile;
  profileEnabled: ((id: number) => boolean | undefined) | undefined;
  busy: boolean;
  onToggle: (profile: OverviewProfile) => void;
  onCheckNow: (profile: OverviewProfile) => void;
}) {
  const enabled = profileEnabled?.(profile.id);
  const verb = pauseVerb(enabled);
  const label = pauseLabel(enabled);
  return <>
    <Badge tone={STATUS_TONE[profile.status]}>{profileStatusLabel(profile.status)}</Badge>
    <Button busy={busy} aria-label={`Check ${profile.name} now`} onClick={() => onCheckNow(profile)}>Check now</Button>
    <Button busy={busy} disabled={!verb} title={verb ? undefined : "Waiting for the mailbox list"}
      aria-label={verb ? `${label} ${profile.name}` : `Pause or resume ${profile.name} is unavailable while the mailbox list is missing`}
      onClick={() => onToggle(profile)}>{label}</Button>
  </>;
}

/** A range change remounts the page (`key`), so the previous range's data is dropped, never relabelled. */
export function MailTriageOverviewPage(props: PageProps & {
  phase?: Phase; range?: string; query?: string; autoLoad?: boolean;
}) {
  return <MailTriageOverviewState key={parseRange(props.range)} {...props} />;
}

function MailTriageOverviewState({ request, errors, phase: settled, range: rawRange, query = "", autoLoad = true }: PageProps & {
  phase?: Phase; range?: string; query?: string; autoLoad?: boolean;
}) {
  const range = parseRange(rawRange);
  const [phase, setPhase] = useState<Phase | null>(settled ?? null);

  const load = useCallback(async () => {
    setPhase({ kind: "loading" });
    try {
      const data = await request<Overview>(`/mail-triage/overview?profile=all&range=${range}`);
      setPhase({ kind: "loaded", data, range });
    } catch (error) {
      setPhase({ kind: "error", message: (error as Error).message });
    }
  }, [request, range]);

  // `autoLoad` is off only where a caller or a test supplies the phase itself.
  const auto = autoLoad && settled === undefined;
  useEffect(() => { if (auto) void load(); }, [auto, load]);

  return <MailTriageOverviewView phase={phase} range={range} query={query} onRetry={() => void load()}
    onMountLoad={autoLoad ? undefined : load} request={request} errors={errors} />;
}

/** The frame and every state; loaded data brings its own Pause/Resume component. */
export function MailTriageOverviewView({ phase, range = "24h", query = "", onRetry, onMountLoad, request, errors }: {
  phase: Phase | null;
  range?: TriageRange;
  query?: string;
  onRetry: () => void;
  /** Set by a test that renders one state directly: it runs on mount instead of the fetch. */
  onMountLoad?: () => void;
  request?: PageProps["request"];
  errors?: PageProps["errors"];
}) {
  useEffect(() => { onMountLoad?.(); }, [onMountLoad]);
  const rangeNav = <nav className="button-line" aria-label="Range">
    {RANGES.map(value => <Link key={value} className={value === range ? "action" : "secondary"}
      aria-current={value === range ? "page" : undefined} to={rangePath(value)}>{RANGE_LABELS[value]}</Link>)}
  </nav>;
  const shell = (problem: string | null, body: ReactNode) => <MailTriageFrame active="postmaster" query={query} actions={rangeNav}>
    {problem && <StatusMessage tone="error">Could not load the overview: {problem}{" "}
      <Button onClick={onRetry}>Try again</Button></StatusMessage>}
    {body}
  </MailTriageFrame>;

  if (!phase || phase.kind === "loading") return shell(null, <HexLoader label="Loading the overview" />);
  if (phase.kind === "error") return shell(phase.message, null);
  if (phase.range !== range) return shell(null, <HexLoader label={`Loading ${RANGE_LABELS[range]}`} />);
  if (phase.data.profiles.length === 0) {
    return shell(null, <EmptyState title="No mailbox is triaged yet"
      actions={<Button variant="primary" onClick={() => navigate("/mail/settings")}>Set up a mailbox</Button>}>
      Postmaster reads the unread mail in a mailbox you pick, decides which messages matter, tells you about
      those and marks the rest read. Set up a mailbox to start.
    </EmptyState>);
  }
  if (!request || !errors) return shell(null, <LoadedOverview data={phase.data} range={range} />);
  return shell(null, <MailTriageLoaded request={request} errors={errors} data={phase.data} range={range}
    autoLoad={onMountLoad === undefined} />);
}

/** Loaded data's own state: the profile list behind Pause/Resume, the last action's result, a busy id. */
export function MailTriageLoaded({ request, errors, data, range: rawRange = "24h", autoLoad = true }: PageProps & {
  data: Overview; range?: string; autoLoad?: boolean;
}) {
  const range = parseRange(rawRange);
  const [profiles, setProfiles] = useState<Profile[] | null>(null);
  const [profilesProblem, setProfilesProblem] = useState<string | null>(null);
  const [busyProfile, setBusyProfile] = useState<number | null>(null);
  const [notice, setNotice] = useState<Notice | null>(null);

  // The strip carries only the computed status; Pause/Resume needs each profile's `enabled` flag,
  // so its failure is shown and the button waits rather than acting on a guess.
  const loadProfiles = useCallback(async () => {
    setProfilesProblem(null);
    try {
      const value = await request<Profile[]>("/mail-triage/profiles");
      setProfiles(Array.isArray(value) ? value : []);
    } catch (error) {
      setProfiles(null);
      setProfilesProblem((error as Error).message);
    }
  }, [request]);
  useEffect(() => { if (autoLoad) void loadProfiles(); }, [autoLoad, loadProfiles]);

  async function toggle(profile: OverviewProfile) {
    const verb = pauseVerb(profiles?.find(item => item.id === profile.id)?.enabled);
    if (!verb) return;
    setBusyProfile(profile.id);
    setNotice(null);
    try {
      await request<Profile>(`/mail-triage/profiles/${profile.id}/${verb}`, {});
      setNotice({ tone: "ok", text: `${profile.name} ${verb === "pause" ? "paused" : "resumed"}.` });
      await loadProfiles();
    } catch (error) {
      setNotice({ tone: "warn", text: `Could not ${verb} ${profile.name}: ${(error as Error).message}` });
    } finally {
      setBusyProfile(null);
    }
  }

  async function checkNow(profile: OverviewProfile) {
    setBusyProfile(profile.id);
    setNotice(null);
    try {
      await request<PollQueued>(`/mail-triage/profiles/${profile.id}/poll`, {});
      setNotice({ tone: "ok", text: `${profile.name} will be checked on the next tick.` });
    } catch (error) {
      setNotice({ tone: "warn", text: `Could not check ${profile.name} now: ${(error as Error).message}` });
    } finally {
      setBusyProfile(null);
    }
  }

  return <LoadedOverview data={data} range={range} onToggle={toggle} onCheckNow={checkNow}
    busyProfile={busyProfile} notice={notice} profilesProblem={profilesProblem}
    onRetryProfiles={() => void loadProfiles()}
    profileEnabled={profiles ? id => profiles.find(item => item.id === id)?.enabled : undefined} />;
}


/**
 * Everything once data is in: the strip, counters and the tables. `toggle` and `checkNow` act on one
 * profile.
 */
export function LoadedOverview({ data, range = "24h", onToggle = () => undefined, onCheckNow = () => undefined,
  busyProfile = null, profileEnabled, notice = null, profilesProblem = null, onRetryProfiles }: {
  data: Overview;
  range?: TriageRange;
  onToggle?: (profile: OverviewProfile) => void;
  onCheckNow?: (profile: OverviewProfile) => void;
  busyProfile?: number | null;
  /**
   * The `enabled` flag from the profile list, one source for the button's label and its request; a
   * missing function means that list is unavailable, so the button waits rather than guessing.
   */
  profileEnabled?: (id: number) => boolean | undefined;
  /** The result of the last action, shown in the page's `aria-live` region. */
  notice?: Notice | null;
  /** The mailbox list failed: Pause/Resume waits and the retry is offered. */
  profilesProblem?: string | null;
  onRetryProfiles?: () => void;
}) {
  const now = Date.now();
  const totals: OverviewTotals = data.totals;
  const flag = (count: number, tone: string): string => count > 0 ? tone : "";
  const counters: Array<[string, string | number, string]> = [
    ["Handled", totals.handled, "lead"],
    ["Important (notified)", totals.important, "accent"],
    ["Not important (marked read)", totals.not_important, ""],
    ["Upgraded (uncertain)", totals.upgraded, flag(totals.upgraded, "info")],
    ["Deferred", totals.deferred, flag(totals.deferred, "warn")],
    ["Failed alerts", totals.alert_failed, flag(totals.alert_failed, "bad")],
    ["Skipped", totals.skipped, ""],
    ["Corrections", totals.corrections, ""],
    ["Agreement rate", percent(totals.agreement_rate), ""],
    ["Median latency", latency(totals.median_latency_ms), ""],
  ];
  const attention = data.attention.filter(row => attentionReason(row, now) !== "");
  const quietCount = totals.not_important;
  const headline = totals.handled === 0
    ? "No mail handled yet"
    : `${totals.important} of ${totals.handled} ${totals.handled === 1 ? "message" : "messages"} needed you`;
  return <>
    <div aria-live="polite">
      {notice && <StatusMessage tone={notice.tone}>{notice.text}</StatusMessage>}
      {profilesProblem && <StatusMessage tone="warn">
        Could not load the mailbox list, so Pause/Resume waits: {profilesProblem}{" "}
        <Button onClick={onRetryProfiles}>Try again</Button>
      </StatusMessage>}
    </div>

    <section className="mt-hero" aria-label="Summary">
      <div className="mt-hero-text">
        <p className="mt-kicker">Postmaster · {RANGE_LABELS[range]}</p>
        <p className="mt-headline">{headline}</p>
        <p className="mt-subline">
          {quietCount} handled quietly
          {totals.upgraded > 0 && <> · {totals.upgraded} flagged as uncertain</>}
          {totals.deferred > 0 && <> · <span className="mt-warn">{totals.deferred} waiting for you</span></>}
        </p>
        <SplitBar important={totals.important} quiet={quietCount} label={RANGE_LABELS[range]} />
        <Legend />
      </div>
      <div className="mt-hero-ring">
        <Ring value={totals.agreement_rate} label="Agreement rate" />
        <span className="mt-ring-figure">{percent(totals.agreement_rate)}</span>
        <span className="mt-ring-label">Agreement rate</span>
      </div>
    </section>

    <Section title="Mailboxes">
      <div className="mt-mailboxes">
        {data.profiles.map(profile => <article key={profile.id} className={`mt-mailbox ${profile.status}`}>
          <header>
            <span className={`mt-dot ${STATUS_TONE[profile.status]}`} aria-hidden="true" />
            <div>
              <h3>{profile.name}</h3>
              <p className="mt-mailbox-addr">{profile.mailbox}</p>
            </div>
          </header>
          <dl className="mt-mailbox-facts">
            <div><dt>Last poll</dt><dd>{profile.last_poll_at
              ? <time dateTime={profile.last_poll_at}>{relativeTime(profile.last_poll_at, now)}</time> : "Never"}</dd></div>
            <div><dt>Next poll</dt><dd>{profile.next_poll_at
              ? <time dateTime={profile.next_poll_at}>{relativeTime(profile.next_poll_at, now)}</time> : "—"}</dd></div>
            <div><dt>Dry run</dt><dd>{profile.dry_run ? "On: decides, never acts" : "Off"}</dd></div>
          </dl>
          {profile.last_error && <p className="mt-mailbox-error" role="note">{profile.last_error}</p>}
          <footer className="button-line">
            <MailboxActions profile={profile} profileEnabled={profileEnabled} busy={busyProfile === profile.id}
              onToggle={onToggle} onCheckNow={onCheckNow} />
            <Link className="secondary" to={`/mail/settings/${profile.id}`}>Settings</Link>
          </footer>
        </article>)}
      </div>
    </Section>

    <Section title={`Counters · ${RANGE_LABELS[range]}`}>
      <dl className="mt-tiles">
        {counters.map(([label, value, tone]) => <div key={label} className={tone ? `mt-tile ${tone}` : "mt-tile"}>
          <dt>{label}</dt><dd>{value}</dd>
        </div>)}
      </dl>
    </Section>

    <Section title="Needs attention">
      {attention.length === 0
        ? <p className="mt-calm">Nothing needs your attention.</p>
        : <ul className="mt-attention">
          {attention.map(row => <li key={row.id}>
            <Link to={`/mail/items/${row.id}`}>
              <span className="mt-attention-why">{attentionReason(row, now)}</span>
              <span className="mt-attention-subject">{row.subject || "(no subject)"}</span>
              <span className="mt-attention-meta">
                <span title={row.from_addr ?? undefined}>{row.from_name || row.from_addr || "—"}</span>
                {" · "}<time dateTime={row.received_at}>{relativeTime(row.received_at, now)}</time>
                {" · "}{decisionLabel(row.decision)}{row.confidence != null && <> · {confidencePct(row.confidence)}</>}
                {" · "}{actionLabel(row.action)}
              </span>
            </Link>
          </li>)}
        </ul>}
    </Section>

    <div className="mt-chart-grid">
      <Section title={range === "24h" ? "Timeline (hourly)" : "Timeline (daily)"} className="mt-chart-wide">
        <Legend />
        <TimelineChart rows={data.timeline} hourly={range === "24h"} />
      </Section>
      <Section title="By category">
        <CategoryChart rows={data.by_category} />
      </Section>
    </div>

    <Section title="Top senders">
      <SenderList rows={data.top_senders} />
    </Section>
  </>;
}
