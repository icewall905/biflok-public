// API tokens: the bearer tokens scripts and the Home Assistant integration sign in with.
import { useState } from "react";
import { api } from "../lib/api";
import type { User } from "../lib/types";
import { Button, Card, Checkbox, ConfirmButton, EmptyState, SelectField, StatusMessage, TextField } from "../ui";
import { LoadPanel, useLoaded } from "./loaded";
import { dateTime } from "../lib/locale";

/** What the settings search matches, beyond the section title. */
export const keywords = ["api tokens", "bearer", "agent api", "scope", "revoke", "integration", "token"];

export type ApiToken = {
  id: number;
  name: string;
  scope: "full" | "limited";
  person_key: string | null;
  created_by: string;
  created_at: string;
  last_used_at: string | null;
  revoked_at: string | null;
  can_write: boolean;
  can_desktop?: boolean;
};

export const tokenScopeLabel = (scope: ApiToken["scope"]) =>
  scope === "full" ? "Full access" : "Limited to one person";

export const whenLabel = (value: string | null) => value
  ? dateTime(value)
  : "Never";

export function TokensSettings({ user }: { user: User }) {
  const tokens = useLoaded(async () => (await api<{ tokens: ApiToken[] }>("/tokens")).tokens);
  if (tokens.problem || !tokens.value) {
    return <LoadPanel title="API tokens" problem={tokens.problem} onRetry={tokens.reload}
      description="Tokens for scripts and the Home Assistant integration." />;
  }
  return <TokensCard initial={tokens.value} user={user} />;
}

export function TokensCard({ initial, user }: { initial: ApiToken[]; user: User }) {
  const [tokens, setTokens] = useState(initial);
  const admin = user.role === "admin";
  const [name, setName] = useState("");
  const [scope, setScope] = useState<ApiToken["scope"]>("limited");
  const [allowWrites, setAllowWrites] = useState(false);
  const [desktop, setDesktop] = useState(false);
  const [fresh, setFresh] = useState<{ token: string; name: string; desktop: boolean }>();
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState("");
  const [notice, setNotice] = useState("");
  const refresh = () => {
    void api<{ tokens: ApiToken[] }>("/tokens").then(result => setTokens(result.tokens))
      .catch((error: unknown) => setProblem((error as Error).message));
  };

  async function create() {
    setBusy(true);
    setProblem("");
    setNotice("");
    try {
      const created = await api<ApiToken & { token: string }>("/tokens", {
        name, scope, can_write: scope === "full" && allowWrites, can_desktop: scope === "limited" && desktop,
      });
      setFresh({ token: created.token, name: created.name, desktop: Boolean(created.can_desktop) });
      setName("");
      setScope("limited");
      setAllowWrites(false);
      setDesktop(false);
      refresh();
    } catch (error) {
      setProblem((error as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function revoke(token: ApiToken) {
    try {
      await api(`/tokens/${token.id}`, undefined, "DELETE");
      setNotice(`${token.name} is revoked.`);
      setProblem("");
      refresh();
    } catch (error) {
      setProblem((error as Error).message);
    }
  }

  async function copy() {
    if (!fresh) return;
    try {
      await navigator.clipboard.writeText(fresh.token);
      setNotice("Token copied.");
      setProblem("");
    } catch {
      setProblem("The browser blocked the clipboard. Select and copy the token by hand.");
    }
  }

  return <Card title="API tokens" appliesTo="Whole household"
    description="What a script or the Home Assistant integration signs in with, and how much of the household it may read.">
    <form onSubmit={event => { event.preventDefault(); void create(); }}>
      <TextField label="Token name" value={name} required maxLength={64} autoComplete="off" onChange={setName}
        hint="What this token is for, so you recognise it later." />
      <SelectField label="Access" value={scope} onChange={value => {
        const next = value as ApiToken["scope"];
        setScope(next);
        if (next !== "full") setAllowWrites(false);
        if (next !== "limited") setDesktop(false);
      }}
        options={[{ value: "limited", label: "Limited: my person only" },
          ...(admin ? [{ value: "full", label: "Full: every person" }] : [])]}
        hint={scope === "full"
          ? "Reads every person's turns, replies, reminders and watches. Treat it like an administrator password."
          : "Reads only the turns, reminders, watches and memories of the person this sign-in belongs to."} />
      {scope === "full" && <Checkbox label="Allow writes" checked={allowWrites} onChange={setAllowWrites}
        hint="Lets this token call write tools on the MCP endpoint. Every write is recorded in the token audit log." />}
      {scope === "limited" && <Checkbox label="Desktop app" checked={desktop} onChange={setDesktop}
        hint="Lets Desktop Bee sign in with this token and act as your person on this computer." />}
      <div className="button-line">
        <Button type="submit" variant="primary" busy={busy} disabled={!name.trim()}>Create token</Button>
      </div>
      {!admin && <p className="helper">A Basic account can only create limited tokens.</p>}
    </form>
    {fresh && <div className="account-invite">
      <TextField label={`Token for ${fresh.name}`} value={fresh.token} readOnly
        onChange={() => undefined} onFocus={event => event.currentTarget.select()}
        hint={`Shown once. ${fresh.desktop ? "Paste it into Desktop Bee's Settings." : "Give it to the agent as the bearer token for the /agent/api routes."}`} />
      <div className="button-line">
        <Button variant="secondary" onClick={() => void copy()}>Copy the token</Button>
      </div>
    </div>}
    <h3 className="subheading">Existing tokens</h3>
    {tokens.length ? <ul className="account-list">
      {tokens.map(token => <li key={token.id}>
        <div>
          <strong>{token.name}</strong>
          <small>
            {tokenScopeLabel(token.scope)}{token.scope === "full" && token.can_write ? " · writes allowed" : ""}
            {token.can_desktop ? " · Desktop app" : ""}
            {token.person_key ? ` · ${token.person_key}` : ""}
            {admin ? ` · created by ${token.created_by}` : ""}
          </small>
          <small>
            Created {whenLabel(token.created_at)} · Last used {whenLabel(token.last_used_at)}
            {token.revoked_at && ` · Revoked ${whenLabel(token.revoked_at)}`}
          </small>
        </div>
        {token.revoked_at === null && <ConfirmButton confirmLabel="Revoke it" onConfirm={() => void revoke(token)}>
          Revoke
        </ConfirmButton>}
      </li>)}
    </ul> : <EmptyState title="No tokens yet">
      Create one when a script or Home Assistant needs its own way in.
    </EmptyState>}
    {notice && <StatusMessage tone="ok">{notice}</StatusMessage>}
    {problem && <StatusMessage tone="error">{problem}</StatusMessage>}
  </Card>;
}
