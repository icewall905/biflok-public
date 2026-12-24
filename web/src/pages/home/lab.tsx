// Homelab: the few things the Syndex hub says need you, shown only when it is connected.
import { Link } from "../../lib/router";
import { Card } from "../../ui";
import { number, type LabBrief } from "./shared";

const syndex = "https://syndex.example";

function Body({ data }: { data: LabBrief }) {
  if (!data.connected) return <p className="helper">
    Your Syndex hub is not connected to this sign-in yet. <Link to="/me/accounts">Connect it →</Link>
  </p>;
  if (data.error) return <p className="home-unreadable" title={data.error}>Couldn't read this right now.</p>;
  const quiet = data.act_now === 0 && data.needs_you === 0;
  return <>
    {quiet
      ? <p className="home-quiet"><span className="home-dot ok" aria-hidden="true" />All quiet in the lab.</p>
      : <dl className="home-stats home-stats-lab">
        <div>
          <dt>To act on now</dt>
          <dd className={data.act_now > 0 ? "warn" : undefined}>{number.format(data.act_now)}</dd>
        </div>
        <div>
          <dt>Waiting on you</dt>
          <dd>{number.format(data.needs_you)}</dd>
        </div>
      </dl>}
    {(data.top ?? []).length > 0 && <ol className="home-lab-items">
      {(data.top ?? []).slice(0, 3).map(item => <li key={`${item.ref}:${item.title}`}>
        <span className="home-lab-title" title={item.ref}>{item.title}</span>
        <span className="home-muted">{item.ref}</span>
      </li>)}
    </ol>}
    <p className="helper"><a href={syndex} target="_blank" rel="noreferrer">Open Syndex →</a></p>
  </>;
}

export function Homelab({ data }: { data: LabBrief }) {
  return <Card title="Homelab" className="home-card home-span-12"
    description="What your Syndex hub says needs a look."
    actions={<a href={syndex} target="_blank" rel="noreferrer">Syndex →</a>}>
    <Body data={data} />
  </Card>;
}
