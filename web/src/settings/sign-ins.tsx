// Sign-ins: who may open this console, what they may do, and which person they are.
import { useState } from "react";
import { api } from "../lib/api";
import { Link } from "../lib/router";
import type { User } from "../lib/types";
import { Button, Card, EmptyState, SelectField, StatusMessage, TextField } from "../ui";
import { LoadPanel, useLoaded } from "./loaded";
import { dateTime } from "../lib/locale";

/** What the settings search matches, beyond the section title. */
export const keywords = ["console login", "accounts", "invite", "access", "person", "username",
  "password", "admin", "basic access"];

export type LocalAccount = User & {
  status: "active" | "pending" | "expired";
  invite_expires_at: string | null;
  person_key: string | null;
  person_name: string | null;
};

export type PersonOption = { key: string; display_name: string };

export const accessLabel = (role: User["role"]) => role === "admin" ? "Full access" : "Basic access";

export const statusLabel = (status: LocalAccount["status"]) => status === "active" ? "Active"
  : status === "pending" ? "Invite pending" : "Invite expired";

export const inviteExpiry = (value: string) => dateTime(value);

export function SignInsSettings() {
  const signIns = useLoaded(async () => (await api<{ accounts: LocalAccount[] }>("/accounts")).accounts);
  const people = useLoaded(async () => await api<PersonOption[]>("/people"));
  if (signIns.problem || !signIns.value) {
    return <LoadPanel title="Sign-ins" problem={signIns.problem} onRetry={signIns.reload}
      description="Who may open this console, and which person each sign-in belongs to." />;
  }
  return <SignInsCard initial={signIns.value} people={people.value ?? []} />;
}

function SignInsCard({ initial, people }: { initial: LocalAccount[]; people: PersonOption[] }) {
  const [accounts, setAccounts] = useState(initial);
  const [username, setUsername] = useState("");
  const [role, setRole] = useState<User["role"]>("viewer");
  const [invite, setInvite] = useState<{ link: string; expiry: string; username: string }>();
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState("");
  const [notice, setNotice] = useState("");
  const refresh = () => {
    void api<{ accounts: LocalAccount[] }>("/accounts").then(result => setAccounts(result.accounts))
      .catch((error: unknown) => setProblem((error as Error).message));
  };
  const replacing = accounts.some(account => account.username === username && account.status !== "active");

  async function generate() {
    setBusy(true);
    setProblem("");
    setNotice("");
    try {
      const result = await api<{ token: string; invite_expires_at: string }>("/accounts/invites",
        { username, role });
      const link = new URL("/", location.origin);
      link.hash = `/invite/${result.token}`;
      setInvite({ link: link.href, expiry: result.invite_expires_at, username });
      setUsername("");
      refresh();
    } catch (error) {
      setProblem((error as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function copy(link: string) {
    try {
      await navigator.clipboard.writeText(link);
      setNotice("Invite link copied.");
      setProblem("");
    } catch {
      setProblem("The browser blocked the clipboard. Select and copy the invite link by hand.");
    }
  }

  return <Card title="Sign-ins" appliesTo="Whole household"
    description="Who may open this console, what they may do, and which person their turns and memories belong to.">
    <form onSubmit={event => { event.preventDefault(); void generate(); }}>
      <TextField label="Username" value={username} required maxLength={128} pattern="[a-zA-Z0-9_.@\-]+"
        autoComplete="off" onChange={setUsername}
        hint="The name this person types to sign in." />
      <SelectField label="Access" value={role} onChange={value => setRole(value as User["role"])}
        options={[{ value: "viewer", label: "Basic access" }, { value: "admin", label: "Full access" }]}
        hint={role === "admin"
          ? "Manages settings, sign-ins and the household's data."
          : "Manages their own memories and preferences, and sees their own activity."} />
      <div className="button-line">
        <Button type="submit" variant="primary" busy={busy} disabled={!username.trim()}>
          {busy ? "Generating…" : replacing ? "Replace the invite link" : "Invite someone"}
        </Button>
      </div>
      {replacing && <p className="helper">Replacing the invite makes the previous link stop working.</p>}
    </form>
    {invite && <div className="account-invite">
      <TextField label={`Invite link for ${invite.username}`} value={invite.link} readOnly
        onChange={() => undefined} onFocus={event => event.currentTarget.select()}
        hint={`Single use · expires ${inviteExpiry(invite.expiry)}`} />
      <div className="button-line">
        <Button variant="secondary" onClick={() => void copy(invite.link)}>Copy the invite link</Button>
      </div>
    </div>}
    <h3 className="subheading">Everyone who may open this console</h3>
    {accounts.length ? <ul className="account-list">
      {accounts.map(account => <SignInRow key={account.username} account={account} people={people}
        refresh={refresh} onProblem={setProblem} />)}
    </ul> : <EmptyState title="Nobody signs in yet">
      Invite the first person above; they choose their own password.
    </EmptyState>}
    {notice && <StatusMessage tone="ok">{notice}</StatusMessage>}
    {problem && <StatusMessage tone="error">{problem}</StatusMessage>}
  </Card>;
}

function SignInRow({ account, people, refresh, onProblem }: {
  account: LocalAccount;
  people: PersonOption[];
  refresh: () => void;
  onProblem: (problem: string) => void;
}) {
  const [role, setRole] = useState<User["role"]>(account.role);
  const [person, setPerson] = useState(account.person_key ?? "");
  const [busy, setBusy] = useState(false);
  const changed = role !== account.role || person !== (account.person_key ?? "");

  async function save() {
    setBusy(true);
    try {
      await api<LocalAccount>(`/accounts/${encodeURIComponent(account.username)}`,
        { role, person_key: person || null }, "PUT");
      onProblem("");
      refresh();
    } catch (error) {
      onProblem((error as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return <li>
    <div>
      <strong>{account.username}</strong>
      <small title={account.invite_expires_at ? inviteExpiry(account.invite_expires_at) : undefined}>
        {accessLabel(account.role)} · {statusLabel(account.status)}
      </small>
      <small>
        {account.person_key
          ? <>Signs in as <Link to={`/people/${encodeURIComponent(account.person_key)}/profile`}>
            {account.person_name ?? account.person_key}</Link></>
          : "Not linked to a person"}
      </small>
    </div>
    <div className="account-edit">
      <SelectField label={<span className="visually-hidden">{`Access for ${account.username}`}</span>}
        value={role} options={[{ value: "viewer", label: "Basic access" }, { value: "admin", label: "Full access" }]}
        onChange={value => setRole(value as User["role"])} />
      <SelectField label={<span className="visually-hidden">{`Person for ${account.username}`}</span>}
        value={person} options={[{ value: "", label: "No person" },
          ...people.map(option => ({ value: option.key, label: option.display_name }))]}
        onChange={setPerson} />
      <Button variant="secondary" busy={busy} disabled={!changed} onClick={() => void save()}>Save</Button>
    </div>
  </li>;
}
