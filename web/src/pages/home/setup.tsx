// Your setup: the assistant answering you, what it remembers, and the accounts it may reach.
import { Link } from "../../lib/router";
import { Card } from "../../ui";
import { Skeleton, Unreadable, number, type Account, type AssistantBrief, type MemoryBrief } from "./shared";

function Assistant({ assistant }: { assistant: AssistantBrief | null }) {
  if (!assistant) return <Unreadable />;
  const traits = assistant.traits?.filter(Boolean) ?? [];
  return <>
    <p className="home-setup-name"><strong>{assistant.name}</strong>
      {assistant.voice && <span className="home-muted"> · speaks as {assistant.voice}</span>}</p>
    {assistant.blurb && <p className="helper">{assistant.blurb}</p>}
    {traits.length > 0 && <ul className="home-traits">
      {traits.slice(0, 4).map(trait => <li key={trait}>{trait}</li>)}
    </ul>}
  </>;
}

function Memory({ memory }: { memory: MemoryBrief | null }) {
  if (!memory) return <Unreadable />;
  return <p className="home-memory">
    {number.format(memory.facts)} facts, {number.format(memory.preferences)} preferences
    and {number.format(memory.instructions)} instructions.
  </p>;
}

function Accounts({ accounts }: { accounts: Account[] | null }) {
  if (!accounts) return <Unreadable />;
  if (accounts.length === 0) return <p className="helper">
    No accounts connected yet. <Link to="/me/accounts">Connect one →</Link>
  </p>;
  return <ul className="home-accounts">
    {accounts.map(account => <li key={`${account.kind}:${account.label}`}>
      <span className={`home-dot ${account.ok === true ? "ok" : account.ok === false ? "bad" : "unknown"}`}
        title={account.ok === true ? "The last test worked." : account.ok === false ? "The last test failed."
          : "Not tested yet."} aria-hidden="true" />
      <span className="home-account-label">{account.label}</span>
      <span className="home-muted">{account.kind}</span>
      <span className="visually-hidden">
        {account.ok === true ? " working" : account.ok === false ? " failing" : " not tested yet"}
      </span>
    </li>)}
  </ul>;
}

export function YourSetup({ assistant, memory, accounts, loading }: {
  assistant: AssistantBrief | null | undefined;
  memory: MemoryBrief | null | undefined;
  accounts: Account[] | null | undefined;
  loading: boolean;
}) {
  const empty = !assistant && !memory && !accounts;
  return <Card title="Your setup" appliesTo="You" className="home-card home-span-5"
    description="Who answers you, what it remembers, and the accounts it may reach."
    actions={<Link to="/me/assistant">Assistant →</Link>}>
    {loading && empty ? <Skeleton rows={3} />
      : empty ? <Unreadable />
        : <dl className="home-setup">
          <div>
            <dt>Assistant</dt>
            <dd><Assistant assistant={assistant ?? null} /></dd>
          </div>
          <div>
            <dt>Memory</dt>
            <dd><Memory memory={memory ?? null} /></dd>
          </div>
          <div>
            <dt>Connected accounts</dt>
            <dd><Accounts accounts={accounts ?? null} />
              {accounts && accounts.length > 0 && <p className="helper">
                <Link to="/me/accounts">Test or add an account →</Link>
              </p>}
            </dd>
          </div>
        </dl>}
  </Card>;
}
