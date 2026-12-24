// Matrix: the bot's own account, and the people it answers.
import { useState } from "react";
import { api } from "../lib/api";
import type { MatrixAgents, MatrixBotInvite, MatrixBotPing, MatrixBotSettings, MatrixBotTest, MatrixPersonOption } from "../lib/types";
import { Button, Card, SaveBar, SecretField, SelectField, StatusMessage, TextField, Toggle, reportProblem,
  useAction, useSettingsForm } from "../ui";
import { Link } from "../lib/router";
import { LoadPanel, useLoaded } from "./loaded";
import { AgentsCard } from "./matrix-agents";

/** What the settings search matches, beyond the section title. */
export const keywords = ["homeserver", "matrix id", "access token", "allowed people", "invite",
  "test message", "bot", "room", "linked", "agents", "bees", "registration", "application service"];

type Overview = { matrix: MatrixBotSettings; secret_storage: boolean };

type MatrixDraft = {
  saved: MatrixBotSettings;
  url: string;
  username: string;
  token: string;
  verifyTls: boolean;
  enabled: boolean;
};

function draftFrom(saved: MatrixBotSettings): MatrixDraft {
  return { saved, url: saved.url ?? "", username: saved.username ?? "", token: "",
    verifyTls: saved.verify_tls, enabled: saved.enabled };
}

function botBody(draft: MatrixDraft) {
  return {
    url: draft.url.trim(), verify_tls: draft.verifyTls, enabled: draft.enabled, allowed: draft.saved.allowed,
    ...(draft.username.trim() ? { username: draft.username.trim() } : {}),
    ...(draft.token.trim() ? { token: draft.token.trim() } : {}),
  };
}

/** A test reads the sign-in and an optional ping target; it never writes the settings. */
function testBody(draft: MatrixDraft, ping: string) {
  return {
    url: draft.url.trim(), verify_tls: draft.verifyTls,
    ...(draft.username.trim() ? { username: draft.username.trim() } : {}),
    ...(draft.token.trim() ? { token: draft.token.trim() } : {}),
    ...(ping.trim() ? { ping: ping.trim() } : {}),
  };
}

export function MatrixSettings() {
  const overview = useLoaded(async () => await api<Overview>("/settings"));
  const people = useLoaded(async () => await api<MatrixPersonOption[]>("/people"));
  const agents = useLoaded(async () => await api<MatrixAgents>("/settings/matrix/agents"));
  if (overview.problem || !overview.value) {
    return <LoadPanel title="Matrix" problem={overview.problem} onRetry={overview.reload}
      description="The bot's own Matrix account, separate from the account that only delivers reminders." />;
  }
  return <>
    <BotCard matrix={overview.value.matrix} canStore={overview.value.secret_storage} onChanged={overview.reload} />
    <PeopleCard matrix={overview.value.matrix} people={people.value ?? []} onChanged={overview.reload} />
    {agents.problem ? <LoadPanel title="Agents" problem={agents.problem} onRetry={agents.reload}
      description="The agents' own Matrix accounts." />
      : agents.value && <AgentsCard agents={agents.value} people={people.value ?? []}
        linked={overview.value.matrix.linked.map(item => item.person_key)}
        canStore={overview.value.secret_storage} onChanged={agents.reload} />}
  </>;
}

function BotCard({ matrix, canStore, onChanged }: {
  matrix: MatrixBotSettings;
  canStore: boolean;
  onChanged: () => void;
}) {
  const form = useSettingsForm<MatrixDraft>({
    load: async () => draftFrom((await api<Overview>("/settings")).matrix),
    save: async draft => draftFrom(await api<MatrixBotSettings>("/settings/matrix", botBody(draft), "PUT")),
    initial: draftFrom(matrix),
    leaveMessage: "You have unsaved Matrix settings. Leave them?",
  });
  const draft = form.draft;
  const [pingTo, setPingTo] = useState("");
  const test = useAction(async () => api<MatrixBotTest>("/settings/matrix/test", testBody(draft, pingTo)));
  const [account, setAccount] = useState(String(matrix.candidates[0]?.id ?? ""));
  const borrowed = useAction(async () => api<MatrixBotSettings>("/settings/matrix/from-account",
    { account_id: Number(account) }, "POST"));

  async function useConnectedAccount() {
    if (await borrowed.run()) onChanged();
  }

  // One status line, whichever way the card last learned something.
  const line = test.result
    ? { tone: test.result.ok ? "ok" as const : "error" as const,
      text: test.result.ping_message ?? test.result.message }
    : borrowed.error ? { tone: "error" as const, text: borrowed.error } : test.error
      ? { tone: "error" as const, text: test.error } : undefined;

  return <Card title="Matrix bot" appliesTo="Whole household"
    description="Sign in once here and people can message the bot like any other contact; a group room is answered only when the bot is mentioned.">
    <form onSubmit={event => { event.preventDefault(); void form.save(); }}>
      {matrix.candidates.length > 0 && <>
        <SelectField label="Use a connected account" value={account}
          options={matrix.candidates.map(item => ({ value: String(item.id),
            label: [item.label, item.mxid, item.display_name].filter(Boolean).join(" · ") }))}
          onChange={setAccount}
          hint="Already signed in under Connections › Connected accounts? Copy that sign-in here instead of typing it again." />
        <div className="button-line">
          <Button variant="secondary" busy={borrowed.busy} onClick={() => void useConnectedAccount()}>
            Use this sign-in
          </Button>
        </div>
      </>}
      <TextField label="Homeserver address" value={draft.url} maxLength={2048}
        placeholder="https://matrix.example.com" onChange={url => form.set({ url })} />
      <TextField label="Matrix ID" value={draft.username} maxLength={255} placeholder="@biflok:example.com"
        onChange={username => form.set({ username })}
        hint="The account the bot signs in as." />
      <SecretField label="Access token or password" value={draft.token} stored={draft.saved.has_token}
        canStore={canStore} onChange={token => form.set({ token })}
        hint="Tried as an access token first. Refused, it is used once as that account's password and the token it returns is stored; the password itself is not kept." />
      <Toggle label="Verify TLS certificates" checked={draft.verifyTls}
        onChange={verifyTls => form.set({ verifyTls })} />
      <Toggle label="Answer Matrix messages" checked={draft.enabled} onChange={enabled => form.set({ enabled })}
        hint="Off, the sign-in is kept but nobody is answered." />
      <TextField label="Send a test message to" value={pingTo} maxLength={255} placeholder="@you:server.example"
        onChange={setPingTo}
        hint="Test connection also sends that account a message from the bot when this is filled." />
      <SaveBar saving={form.saving} dirty={form.dirty} onSave={() => void form.save()} onDiscard={form.discard}
        status={form.status} error={form.error} at={draft.saved.updated_at} by={draft.saved.updated_by}>
        <Button variant="secondary" busy={test.busy} disabled={!draft.url.trim()} onClick={() => void test.run()}>
          Test connection
        </Button>
      </SaveBar>
      {line && <StatusMessage tone={line.tone}>{line.text}</StatusMessage>}
      {matrix.user_id && <p className="helper">Signed in as <code>{matrix.user_id}</code>.</p>}
    </form>
  </Card>;
}

function PeopleCard({ matrix, people, onChanged }: {
  matrix: MatrixBotSettings;
  people: MatrixPersonOption[];
  onChanged: () => void;
}) {
  const [address, setAddress] = useState("");
  const [person, setPerson] = useState("");
  const [line, setLine] = useState<{ tone: "ok" | "error"; text: string }>();
  const [busyRow, setBusyRow] = useState<string>();

  async function sendInvite() {
    if (busyRow || !address.trim()) return;
    setBusyRow("invite");
    try {
      const saved = await api<MatrixBotInvite>("/settings/matrix/invite", {
        address: address.trim(), ...(person ? { person_key: person } : {}),
      }, "POST");
      setLine({ tone: "ok", text: saved.message ?? "Invited." });
      setAddress("");
      onChanged();
    } catch (error) {
      reportProblem(error);
      setLine({ tone: "error", text: (error as Error).message });
    } finally {
      setBusyRow(undefined);
    }
  }

  async function rowAction(mxid: string, act: () => Promise<{ tone: "ok" | "error"; text: string }>) {
    setBusyRow(mxid);
    try {
      setLine(await act());
    } catch (error) {
      reportProblem(error);
      setLine({ tone: "error", text: (error as Error).message });
    } finally {
      setBusyRow(undefined);
    }
  }

  return <Card title="Allowed people" appliesTo="Whole household"
    description="A listed Matrix ID gets answers from the plain assistant: no memories, reminders or device control.">
    {matrix.allowed.length ? <ul className="revision-list">
      {matrix.allowed.map(mxid => <li key={mxid}>
        <span><code>{mxid}</code></span>
        <span className="revision-meta">{matrix.linked.find(item => item.mxid === mxid)?.display_name
          ?? "Plain assistant"}</span>
        <Button variant="secondary" busy={busyRow === mxid} disabled={!!busyRow}
          aria-label={`Send a test message to ${mxid}`}
          onClick={() => void rowAction(mxid, async () => {
            const sent = await api<MatrixBotPing>("/settings/matrix/ping", { mxid }, "POST");
            return { tone: sent.ok ? "ok" as const : "error" as const, text: sent.message };
          })}>Send a test message</Button>
        <Button variant="secondary" busy={busyRow === mxid} disabled={!!busyRow}
          aria-label={`Stop answering ${mxid}`}
          onClick={() => void rowAction(mxid, async () => {
            await api<MatrixBotSettings>("/settings/matrix/remove", { mxid }, "POST");
            onChanged();
            return { tone: "ok" as const, text: `${mxid} is no longer answered.` };
          })}>Remove now</Button>
      </li>)}
    </ul> : <p className="helper">Nobody is listed yet, so only accounts linked to a person are answered.</p>}
    <TextField label="Matrix ID or e-mail" value={address} maxLength={255}
      placeholder="@name:server.example or name@example.com" onChange={setAddress}
      hint="An e-mail is looked up in the homeserver's user directory." />
    <SelectField label="Answers as" value={person}
      options={[{ value: "", label: "Plain assistant" },
        ...people.map(item => ({ value: item.key, label: item.display_name }))]}
      onChange={setPerson}
      hint="Pick a person to answer with their memories and the assistant they chose." />
    <div className="button-line">
      <Button variant="primary" busy={busyRow === "invite"} disabled={!address.trim()}
        onClick={() => void sendInvite()}>Invite now</Button>
    </div>
    {line && <StatusMessage tone={line.tone}>{line.text}</StatusMessage>}
    {matrix.linked.length > 0 && <>
      <h3 className="subheading">Linked under People</h3>
      <ul className="revision-list">
        {matrix.linked.map(item => <li key={item.mxid}>
          <span><code>{item.mxid}</code></span>
          <span className="revision-meta">
            <Link to={`/people/${encodeURIComponent(item.person_key)}/identities`}>{item.display_name}</Link>
          </span>
        </li>)}
      </ul>
    </>}
  </Card>;
}
