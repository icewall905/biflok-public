// Connections: the two ways a person's own services reach Biflok — where it writes to you and
// what it may read for you. Household-wide alerts stay in Settings, not here.
import type { PageProps } from "../../lib/api";
import { Link, useRoute } from "../../lib/router";
import { NotificationsEditor, type PersonScope } from "../../person";
import { Page, Tabs } from "../../ui";
import { AccountsPage } from "./accounts";

const tabs = [
  { id: "notifications", label: "Notifications", to: "/me/notifications" },
  { id: "accounts", label: "Connected accounts", to: "/me/accounts" },
] as const;

const me: PersonScope = { kind: "me" };

export function ConnectionsPage({ request, errors, admin = false }: PageProps & { admin?: boolean }) {
  const current = useRoute();
  return <Page title="Connections">
    <Tabs tabs={tabs} active={current.page} />
    <p className="helper">These are your own ways of being reached and of letting Biflok read for
      you. {admin
        ? <>Who is told when something happens in the house is set in{" "}
          <Link to="/settings/household-alerts">Settings › Speakers &amp; household alerts</Link>.</>
        : "Who is told when something happens in the house is an administrator's to set."}</p>
    {current.page === "accounts"
      ? <AccountsPage request={request} errors={errors} />
      : <NotificationsEditor request={request} errors={errors} admin={admin} scope={me} />}
  </Page>;
}
