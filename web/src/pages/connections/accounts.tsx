// Connected accounts: one personal login per service, its secret sealed on the server and only
// read by a connection test. Moved from pages/accounts.tsx onto the kit (P07).
import { useEffect, useState, type FormEvent } from "react";

import type { PageProps } from "../../lib/api";
import { date } from "../../lib/format";
import {
  Button, Card, Checkbox, ConfirmButton, DataTable, Field, NumberField, SecretField, SelectField, StatusMessage,
  TextField, type Column,
} from "../../ui";

type Kind = "imap" | "caldav" | "carddav" | "matrix" | "nextcloud" | "plex" | "jellyfin" | "jellyseerr"
  | "syndex" | "pantrynanny" | "healthhub" | "lifehub_mcp" | "ntfy" | "gotify" | "custom";
// The settings the server keeps in an account's config; the secret is never among them.
type Config = {
  url?: string;
  host?: string;
  port?: number;
  ssl?: boolean;
  username?: string;
  folder?: string;
  smtp_host?: string;
  smtp_port?: number;
  smtp_security?: "ssl" | "starttls";
  from_address?: string;
  from_name?: string;
  sent_folder?: string;
};
type Account = {
  id: number;
  person_key: string;
  kind: Kind;
  label: string;
  config: Config;
  configured: boolean;
  enabled: boolean;
  verified_at: string | null;
  created_at: string;
  updated_at: string;
};
type TestResult = { ok: boolean; message: string; subject?: string; scopes?: string[]; account: Account };

// A kind either signs in to a host and port (IMAP) or reaches a URL; nothing else is offered.
type KindInfo = { label: string; secret: string; host: boolean; blurb: string };
const kinds: Record<Kind, KindInfo> = {
  imap: { label: "Mail (IMAP)", secret: "Password or app password", host: true,
    blurb: "The inbox Biflok's mail tools read." },
  caldav: { label: "Calendar (CalDAV)", secret: "Password or app password", host: false,
    blurb: "The calendar Biflok's calendar tools read and add to. Use the address of one calendar, not the DAV root; the test lists the ones it finds." },
  carddav: { label: "Contacts (CardDAV)", secret: "Password or app password", host: false,
    blurb: "A contacts server, kept until the contacts tools arrive." },
  matrix: { label: "Matrix", secret: "Access token, or your password when the Matrix ID is set", host: false,
    blurb: "A homeserver URL, your Matrix ID and an access token or password. A password is swapped for an access token at the first test and is not kept." },
  nextcloud: { label: "Nextcloud", secret: "Password or app password", host: false,
    blurb: "A Nextcloud server, kept for the tools that will use it." },
  plex: { label: "Plex", secret: "Plex token", host: false,
    blurb: "A Plex server, kept for the tools that will use it." },
  jellyfin: { label: "Jellyfin", secret: "Jellyfin API key", host: false,
    blurb: "The Jellyfin server Biflok reads your films and programmes from. Put your Jellyfin user name in User name, so what you are part-way through is read for you. The test asks it which build it is, with the API key." },
  jellyseerr: { label: "Jellyseerr", secret: "Jellyseerr API key", host: false,
    blurb: "The Jellyseerr page Biflok asks for something to watch. Its API key is the whole server's, so put your Jellyseerr user name in User name and your requests are filed as yours. The test asks it whose account the key opens." },
  syndex: { label: "Syndex", secret: "MCP API key", host: false,
    blurb: "The Syndex hub Biflok reaches over MCP, so the URL is the hub's MCP endpoint, such as https://syndex.example.org/mcp. The test opens a session there with the key as a bearer token." },
  pantrynanny: { label: "PantryNanny", secret: "Device token", host: false,
    blurb: "Connect your household pantry, shopping list, recipes and meal plan. A read-scope token supports lookup. Use a full-scope token to add shopping items or meals." },
  healthhub: { label: "HealthHub", secret: "Agent token", host: false,
    blurb: "Your HealthHub dashboard. Hale reads and logs through it." },
  lifehub_mcp: { label: "Life Hub", secret: "MCP token", host: false,
    blurb: "Life Hub's read-only MCP, where Hale reads your metrics, symptoms, medications and today's summary." },
  ntfy: { label: "Ntfy (notifications)", secret: "Access token (optional)", host: false,
    blurb: "A push server and, if it wants one, the access token a topic needs." },
  gotify: { label: "Gotify (notifications)", secret: "App token", host: false,
    blurb: "A push server and the app token that posts to your app." },
  custom: { label: "Something else", secret: "Password or token", host: false,
    blurb: "Any service with a URL of its own." },
};
const kindOrder: readonly Kind[] = ["imap", "caldav", "carddav", "matrix", "nextcloud", "plex",
  "jellyfin", "jellyseerr", "syndex", "pantrynanny", "healthhub", "lifehub_mcp", "ntfy", "gotify", "custom"];
// A URL these kinds cannot work without; custom is the one that may keep none.
const needsUrl = new Set<Kind>(["caldav", "carddav", "matrix", "nextcloud", "plex", "jellyfin",
  "jellyseerr", "syndex", "pantrynanny", "healthhub", "lifehub_mcp", "ntfy", "gotify"]);
// The health accounts hold a URL and a token only; their linkage lives in the Health profile.
const HEALTH_KINDS = new Set<Kind>(["healthhub", "lifehub_mcp"]);
// The example the URL field shows, for the kinds whose address is nothing like the Nextcloud one.
const urlExamples: Partial<Record<Kind, string>> = {
  matrix: "https://matrix.example.com",
  jellyfin: "https://jellyfin.example.org",
  jellyseerr: "https://jellyseerr.example.org",
  syndex: "https://syndex.example.org/mcp",
  pantrynanny: "https://pantry.example/api/mcp",
  healthhub: "https://health.example.org",
  lifehub_mcp: "https://life.example.org/mcp",
};
const urlPlaceholder = (kind: Kind) => urlExamples[kind] ?? "https://cloud.example.com/remote.php/dav";
const labelOf = (kind: Kind) => kinds[kind].label;

export type Draft = {
  kind: Kind;
  label: string;
  url: string;
  host: string;
  port: string;
  ssl: boolean;
  username: string;
  folder: string;
  smtpHost: string;
  smtpPort: string;
  smtpSecurity: "ssl" | "starttls";
  fromAddress: string;
  fromName: string;
  sentFolder: string;
  secret: string;
  enabled: boolean;
};
export const blank: Draft = {
  kind: "imap", label: "", url: "", host: "", port: "", ssl: true,
  username: "", folder: "", smtpHost: "", smtpPort: "", smtpSecurity: "ssl",
  fromAddress: "", fromName: "", sentFolder: "", secret: "", enabled: true,
};

const text = (value: unknown) => (typeof value === "string" ? value : "");
export const draftOf = (account: Account): Draft => ({
  kind: account.kind,
  label: account.label,
  url: text(account.config.url),
  host: text(account.config.host),
  port: typeof account.config.port === "number" ? String(account.config.port) : "",
  ssl: account.config.ssl !== false,
  username: HEALTH_KINDS.has(account.kind) ? "" : text(account.config.username),
  folder: text(account.config.folder),
  smtpHost: account.kind === "imap" ? text(account.config.smtp_host) : "",
  smtpPort: account.kind === "imap" && typeof account.config.smtp_port === "number"
    ? String(account.config.smtp_port) : "",
  smtpSecurity: account.kind === "imap" && account.config.smtp_security === "starttls" ? "starttls" : "ssl",
  fromAddress: account.kind === "imap" ? text(account.config.from_address) : "",
  fromName: account.kind === "imap" ? text(account.config.from_name) : "",
  sentFolder: account.kind === "imap" ? text(account.config.sent_folder) : "",
  secret: "",
  enabled: account.enabled,
});
// Port 993, also the default when none is given, only speaks TLS: without it a connection hangs
// until it times out. The server refuses that pair too.
export const IMAPS_PORT = 993;
export const tlsRequired = (draft: Pick<Draft, "port">): boolean =>
  !draft.port.trim() || Number(draft.port.trim()) === IMAPS_PORT;
// Only the settings this kind actually has; a kind change therefore never sends a stray host
// to a calendar, and a blank field is left out rather than stored as an empty string.
export const configOf = (draft: Draft): Config => {
  const config: Config = {};
  if (kinds[draft.kind].host) {
    config.host = draft.host.trim();
    if (draft.port.trim()) config.port = Number(draft.port.trim());
    config.ssl = draft.ssl || tlsRequired(draft);
  } else if (draft.url.trim()) {
    config.url = draft.url.trim();
  }
  if (!HEALTH_KINDS.has(draft.kind) && draft.username.trim()) config.username = draft.username.trim();
  if (kinds[draft.kind].host && draft.folder.trim()) config.folder = draft.folder.trim();
  if (draft.kind === "imap") {
    const smtpHost = draft.smtpHost.trim();
    if (smtpHost) config.smtp_host = smtpHost;
    if (draft.smtpPort.trim()) config.smtp_port = Number(draft.smtpPort.trim());
    if (smtpHost) {
      config.smtp_security = draft.smtpSecurity === "starttls" ? "starttls" : "ssl";
    }
    if (draft.fromAddress.trim()) config.from_address = draft.fromAddress.trim();
    if (draft.fromName.trim()) config.from_name = draft.fromName.trim();
    if (draft.sentFolder.trim()) config.sent_folder = draft.sentFolder.trim();
  }
  return config;
};
const settingsOf = (account: Account) => {
  const kept: string[] = [];
  const url = text(account.config.url);
  const host = text(account.config.host);
  const port = typeof account.config.port === "number" ? account.config.port : undefined;
  const username = text(account.config.username);
  const folder = text(account.config.folder);
  if (url) kept.push(url);
  if (host) kept.push(`${host}${port ? `:${port}` : ""}${account.config.ssl === false ? " · no TLS" : ""}`);
  if (username) kept.push(username);
  if (folder) kept.push(`Folder ${folder}`);
  return kept;
};
const connection = (account: Account) => {
  const kept = settingsOf(account);
  return kept.length
    ? <>{kept.map((line, index) => <small key={index} className="field-hint">{line}</small>)}</>
    : <span className="helper">No settings kept</span>;
};

type Status = { tone: "ok" | "error"; text: string };

/** The banner after a connection test; HealthHub may also report the subject and scopes the token opens. */
export function testResultText(account: Pick<Account, "label">, result: Omit<TestResult, "account">): string {
  const details: string[] = [];
  if (typeof result.subject === "string" && result.subject.trim()) details.push(`Subject ${result.subject.trim()}.`);
  const scopes = Array.isArray(result.scopes) ? result.scopes.filter(scope => typeof scope === "string" && scope.trim()) : [];
  if (scopes.length) details.push(`Scopes: ${scopes.join(", ")}.`);
  return `${account.label}: ${result.message}${details.length ? ` ${details.join(" ")}` : ""}`;
}

const columns: readonly Column<Account>[] = [
  { key: "label", header: "Account", render: row => <>
    <strong>{row.label}</strong>
    <small className="field-hint">{labelOf(row.kind)}</small>
  </> },
  { key: "connection", header: "Connection", render: connection },
  { key: "configured", header: "Secret",
    render: row => (row.configured ? "Secret stored" : <span className="helper">No secret stored</span>) },
  { key: "enabled", header: "State", render: row => <>
    {row.enabled ? "On" : "Off"}
    <small className="field-hint">{row.verified_at
      ? `Tested ${date.format(new Date(row.verified_at))}`
      : "Not tested yet"}</small>
  </> },
];

/** The client-side checks, lenient but clear; the server validates the same fields again. */
export function validateAccountDraft(draft: Draft): string | null {
  const info = kinds[draft.kind];
  const label = draft.label.trim();
  if (!label) {
    return "Give this account a name of its own, so the other pages can say which one they mean.";
  }
  if (info.host) {
    if (!draft.host.trim()) {
      return "The mail server host is needed: that is where the mail tools sign in.";
    }
    if (!draft.username.trim()) {
      return "The mailbox user name is needed: a mail server cannot sign in without it.";
    }
  } else if (needsUrl.has(draft.kind) && !draft.url.trim()) {
    return `A ${labelOf(draft.kind)} account needs its URL, including http:// or https://.`;
  }
  if (!info.host && draft.url.trim() && !/^https?:\/\//i.test(draft.url.trim())) {
    return "The URL must start with http:// or https://.";
  }
  if (info.host && draft.port.trim()) {
    const port = Number(draft.port.trim());
    if (!Number.isInteger(port) || port < 1 || port > 65535) {
      return "The port must be a whole number between 1 and 65535.";
    }
  }
  if (draft.kind === "imap") {
    if (draft.smtpPort.trim()) {
      const port = Number(draft.smtpPort.trim());
      if (!Number.isInteger(port) || port < 1 || port > 65535) {
        return "The SMTP port must be a whole number between 1 and 65535.";
      }
    }
    if (/[\r\n]/.test(draft.fromAddress)) {
      return "The From address must be one line.";
    }
    const from = draft.fromAddress.trim();
    if (from && !/^[^\s@<>()",;:]+@[^\s@<>()",;:]+$/.test(from)) {
      return "The From address must be one plain mail address, like name@example.com.";
    }
  }
  return null;
}

export function AccountsPage({ request, errors }: PageProps) {
  const [accounts, setAccounts] = useState<Account[]>();
  const [failed, setFailed] = useState(false);
  const [draft, setDraft] = useState<Draft>(blank);
  const [editing, setEditing] = useState<number>();
  const [saving, setSaving] = useState(false);
  const [busy, setBusy] = useState("");
  const [status, setStatus] = useState<Status>();

  const load = () => request<Account[]>("/me/accounts")
    .then(listed => { setAccounts(listed); setFailed(false); })
    .catch(error => { setFailed(true); setAccounts([]); errors(error); });
  useEffect(() => { void load(); }, [request]);

  const locked = saving || !!busy;
  const update = (changes: Partial<Draft>) => setDraft(current => ({ ...current, ...changes }));
  const reset = () => { setEditing(undefined); setDraft(blank); setStatus(undefined); };
  const info = kinds[draft.kind];
  const edited = accounts?.find(account => account.id === editing);

  function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const problem = validateAccountDraft(draft);
    if (problem) {
      setStatus({ tone: "error", text: problem });
      return;
    }
    const label = draft.label.trim();
    // A blank secret is left out, so an edit keeps the one already sealed on the server.
    const secret = draft.secret.trim() ? draft.secret : undefined;
    const body = {
      label, config: configOf(draft), enabled: draft.enabled,
      ...(secret === undefined ? {} : { secret }),
    };
    const wasEditing = editing !== undefined;
    setSaving(true);
    setStatus(undefined);
    const sent = editing === undefined
      ? request<Account>("/me/accounts", { kind: draft.kind, ...body })
      : request<Account>(`/me/accounts/${editing}`, body, "PUT");
    void sent.then(account => {
      reset();
      setStatus({ tone: "ok", text: secret === undefined && wasEditing
        ? `Saved ${account.label}. Its stored secret is kept.`
        : `Saved ${account.label}.` });
      return load();
    }).catch(error => { errors(error); setStatus(undefined); }).finally(() => setSaving(false));
  }

  function test(account: Account) {
    setBusy(`test-${account.id}`);
    setStatus(undefined);
    void request<TestResult>(`/me/accounts/${account.id}/test`, {})
      .then(result => {
        setStatus({ tone: "ok", text: testResultText(account, result) });
        return load();
      })
      .catch(error => {
        // The server writes every test message, including "cannot test this kind yet" and the
        // one it gives when no secret key is set; show it beside the account as well as in the banner.
        setStatus({ tone: "error",
          text: `${account.label}: ${error instanceof Error ? error.message : "The test did not answer."}` });
        errors(error);
      })
      .finally(() => setBusy(""));
  }

  function remove(account: Account) {
    setBusy(`delete-${account.id}`);
    setStatus(undefined);
    void request(`/me/accounts/${account.id}`, {}, "DELETE")
      .then(() => {
        if (editing === account.id) reset();
        setStatus({ tone: "ok", text: `${account.label} deleted. Its secret went with it.` });
        return load();
      })
      .catch(errors)
      .finally(() => setBusy(""));
  }

  const actions = (account: Account) => <>
    <Button variant="link" disabled={locked} busy={busy === `test-${account.id}`}
      onClick={() => test(account)}>Test connection</Button>
    <Button variant="link" disabled={locked} onClick={() => {
      setEditing(account.id);
      setDraft(draftOf(account));
      setStatus(undefined);
    }}>Edit</Button>
    <ConfirmButton variant="link" busy={busy === `delete-${account.id}`}
      confirmLabel={`Delete ${account.label}`} disabled={locked}
      onConfirm={() => remove(account)}>Delete</ConfirmButton>
  </>;

  return <>
    <Card title="Connected accounts" appliesTo="You"
      description="The mailboxes, calendars and services Biflok may reach for you; secrets stay on the server."
      actions={editing !== undefined && <Button onClick={reset}>New account</Button>}>
      {status && <StatusMessage tone={status.tone}>{status.text}</StatusMessage>}
      <p className="helper">Mail tools read your enabled Mail (IMAP) account, and calendar tools your enabled
        Calendar (CalDAV) account; with more than one of a kind, the one tested most recently is used. The other
        kinds wait for the tools Biflok is still connecting, and a disabled account stays saved without being
        used. A secret is sealed with the server's key: it is written once, never shown back, and only a
        connection test reads it. Mail, calendar, Matrix, Jellyfin, Jellyseerr, Syndex, PantryNanny, HealthHub and
        Life Hub can be tested here; the other kinds answer that they cannot be tested yet.</p>
      <DataTable columns={columns} rows={accounts ?? []} rowKey={row => row.id} actions={actions}
        loading={!accounts} empty={failed
          ? "Your accounts could not be loaded. Reload the page to try again."
          : "No accounts connected yet. Connect a mailbox or a calendar below, and Biflok's tools can use it."} />
    </Card>

    <Card title={editing === undefined ? "Connect an account" : "Edit account"} appliesTo="You"
      description={info.blurb}>
      <p className="helper">{editing === undefined
        ? "Its kind is chosen once, when you connect it."
        : "This account's kind cannot be changed; delete it and connect another to change it."}</p>
      <form onSubmit={save}>
        {editing === undefined
          ? <SelectField label="Kind" value={draft.kind} disabled={saving}
            options={kindOrder.map(kind => ({ value: kind, label: labelOf(kind) }))}
            onChange={kind => update({
              kind: kind as Kind,
              ...(kind === "pantrynanny" ? { url: urlExamples.pantrynanny } :
                draft.kind === "pantrynanny" ? { url: "" } : {}),
            })} />
          : <Field label="Kind"><input value={labelOf(draft.kind)} readOnly /></Field>}
        <TextField label="Name" value={draft.label} maxLength={80} disabled={saving} placeholder="Home mail"
          hint="Your own name for it; two accounts of one kind cannot share it."
          onChange={label => update({ label })} />
        {info.host ? <>
          <TextField label="Server host" value={draft.host} maxLength={255} disabled={saving}
            placeholder="imap.example.com" onChange={host => update({ host })} />
          <NumberField label="Port" min={1} max={65535} disabled={saving}
            value={draft.port.trim() ? Number(draft.port) : null}
            hint={`Leave it empty to use the default port, ${IMAPS_PORT}.`}
            onChange={port => update({ port: port === null ? "" : String(port) })} />
          <Checkbox label="Use TLS" checked={draft.ssl || tlsRequired(draft)} disabled={saving || tlsRequired(draft)}
            hint={tlsRequired(draft) ? `Port ${IMAPS_PORT} always uses TLS.` : undefined}
            onChange={ssl => update({ ssl })} />
        </> : <TextField label="URL" value={draft.url} maxLength={2048} disabled={saving}
          placeholder={urlPlaceholder(draft.kind)}
          hint="Include http:// or https://; a username or password goes in the fields below, never here."
          onChange={url => update({ url })} />}
        {!HEALTH_KINDS.has(draft.kind) && <TextField label={draft.kind === "matrix" ? "Matrix ID" : "User name"} value={draft.username}
          maxLength={255} disabled={saving}
          placeholder={draft.kind === "matrix" ? "@hugo:example.com" : "hugo"}
          hint={info.host ? "The mailbox account's user name."
            : draft.kind === "matrix"
              ? "Your login name, e.g. @hugo:example.com. Needed to sign in with a password; with an access token the test fills it in."
              : "Optional, when the service needs one."}
          onChange={username => update({ username })} />}
        {info.host && <TextField label="Folder" value={draft.folder} maxLength={255} disabled={saving}
          placeholder="INBOX" hint="The mailbox the mail tools read; leave it empty for INBOX."
          onChange={folder => update({ folder })} />}
        {draft.kind === "imap" && <>
          {/* TODO(design) MC-20: the outgoing server fields' layout in the accounts form. */}
          <TextField label="Outgoing server (SMTP)" value={draft.smtpHost} maxLength={255} disabled={saving}
            placeholder="smtp.example.com"
            hint="Optional; needed to send mail. Leave it empty to read mail only."
            onChange={smtpHost => update({ smtpHost })} />
          <TextField label="SMTP port" value={draft.smtpPort} maxLength={5} disabled={saving}
            placeholder="465" hint="Defaults to 465 when left empty."
            onChange={smtpPort => update({ smtpPort })} />
          <SelectField label="SMTP security" value={draft.smtpSecurity} disabled={saving}
            options={[{ value: "ssl", label: "SSL/TLS" }, { value: "starttls", label: "STARTTLS" }]}
            hint="SSL/TLS is the default; STARTTLS upgrades a plain connection."
            onChange={smtpSecurity => update({ smtpSecurity: smtpSecurity === "starttls" ? "starttls" : "ssl" })} />
          <TextField label="From address" value={draft.fromAddress} maxLength={255} disabled={saving}
            placeholder="you@example.com"
            hint="Defaults to the user name when it is a mail address."
            onChange={fromAddress => update({ fromAddress })} />
          <TextField label="From name" value={draft.fromName} maxLength={255} disabled={saving}
            placeholder="Your name" hint="Optional; the display name on outgoing mail."
            onChange={fromName => update({ fromName })} />
          <TextField label="Sent folder" value={draft.sentFolder} maxLength={255} disabled={saving}
            placeholder="Sent"
            hint="Optional; blank discovers the Sent folder. The Test button also checks the outgoing server when set."
            onChange={sentFolder => update({ sentFolder })} />
        </>}
        <SecretField label={HEALTH_KINDS.has(draft.kind) ? info.secret : "Secret"} value={draft.secret} disabled={saving}
          stored={edited?.configured ?? false}
          hint={`${info.secret}. It is written once, never shown back, and only a connection test reads it, so a blank field keeps the stored one. A server without a secret key refuses it and says why.`}
          onChange={secret => update({ secret })} />
        <Checkbox label="Enabled" checked={draft.enabled} disabled={saving}
          hint="A disabled account stays here with its secret, but no tool uses it until you turn it back on."
          onChange={enabled => update({ enabled })} />
        <div className="button-line">
          <Button variant="primary" type="submit" busy={saving}>
            {editing === undefined ? "Connect account" : "Save account"}</Button>
          {editing !== undefined && <Button disabled={saving} onClick={reset}>Cancel</Button>}
        </div>
      </form>
    </Card>
  </>;
}
