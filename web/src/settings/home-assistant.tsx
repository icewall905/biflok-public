// Home Assistant: the connection Biflok talks through, and the integration the household
// installs once so a satellite can reach it.
import { useState } from "react";
import { api } from "../lib/api";
import type { ConnectionTest, HomeAssistantSettings, SettingsView } from "../lib/types";
import { Button, Card, Checkbox, SaveBar, SecretField, StatusMessage, TestResult, TextField, Toggle,
  useAction, useSettingsForm } from "../ui";
import { LoadPanel, useLoaded } from "./loaded";

/** What the settings search matches, beyond the section title. */
export const keywords = ["url", "access token", "tls", "install the integration", "hacs", "api key",
  "entity list", "connection"];

type HaDraft = {
  /** The stored connection, kept so the card can show who saved it and when. */
  saved: HomeAssistantSettings;
  url: string;
  token: string;
  verifyTls: boolean;
  removeToken: boolean;
};

function draftFrom(saved: HomeAssistantSettings): HaDraft {
  return { saved, url: saved.url ?? "", token: "", verifyTls: saved.verify_tls, removeToken: false };
}

function connectionBody(draft: HaDraft, token: string) {
  return { url: draft.url.trim(), verify_tls: draft.verifyTls, clear_token: draft.removeToken,
    ...(token ? { token } : {}) };
}

/** A test reads only the address, the token and the TLS choice; it never writes. */
function probeBody(draft: HaDraft, token: string) {
  return { url: draft.url.trim(), verify_tls: draft.verifyTls, ...(token ? { token } : {}) };
}

export function HomeAssistantSection() {
  const overview = useLoaded(async () => await api<SettingsView>("/settings"));
  if (overview.problem || !overview.value) {
    return <LoadPanel title="Connection" problem={overview.problem} onRetry={overview.reload}
      description="The Home Assistant address and token Biflok talks through." />;
  }
  const view = overview.value;
  return <>
    <ConnectionCard connection={view.home_assistant} canStore={view.secret_storage} />
    <IntegrationCard view={view} />
  </>;
}

function ConnectionCard({ connection, canStore }: { connection: HomeAssistantSettings; canStore: boolean }) {
  const form = useSettingsForm<HaDraft>({
    load: async () => draftFrom((await api<{ home_assistant: HomeAssistantSettings }>("/settings")).home_assistant),
    save: async draft => draftFrom(await api<HomeAssistantSettings>("/settings/home-assistant",
      connectionBody(draft, draft.token.trim()), "PUT")),
    initial: draftFrom(connection),
    leaveMessage: "You have an unsaved Home Assistant connection. Leave it?",
  });
  const test = useAction(async () => api<ConnectionTest>("/settings/home-assistant/test",
    probeBody(form.draft, form.draft.token.trim())));
  const draft = form.draft;
  return <Card title="Connection" appliesTo="Whole household"
    description="The address and long-lived token Biflok uses to read and switch the household's devices.">
    <form onSubmit={event => { event.preventDefault(); void form.save(); }}>
      {!canStore && <StatusMessage tone="warn">
        The server has no BIFLOK_SECRET_KEY, so a token cannot be stored yet.
      </StatusMessage>}
      <TextField label="Address" value={draft.url} maxLength={2048} placeholder="http://homeassistant.local:8123"
        onChange={url => form.set({ url })}
        hint="The Home Assistant address this server can reach, with no trailing slash." />
      <SecretField label="Access token" value={draft.token} stored={draft.saved.has_token} canStore={canStore}
        disabled={draft.removeToken} onChange={token => form.set({ token })}
        hint="A long-lived token from your own Home Assistant profile. Leave it blank to keep the stored one." />
      {draft.saved.has_token && <Checkbox label="Remove the stored token" checked={draft.removeToken}
        onChange={removeToken => form.set({ removeToken, token: "" })} />}
      <Toggle label="Verify TLS certificates" checked={draft.verifyTls}
        onChange={verifyTls => form.set({ verifyTls })}
        hint="Turn it off only for a local address with a self-signed certificate." />
      <SaveBar saving={form.saving} dirty={form.dirty} onSave={() => void form.save()} onDiscard={form.discard}
        status={form.status} error={form.error} at={draft.saved.updated_at} by={draft.saved.updated_by}>
        <Button variant="secondary" busy={test.busy} disabled={!draft.url.trim()} onClick={() => void test.run()}>
          Test connection
        </Button>
      </SaveBar>
      <TestResult result={test.result && { ok: test.result.ok,
        message: test.result.ok
          ? `Connected to ${test.result.location_name ?? "Home Assistant"}, version ${test.result.version ?? "unknown"}.`
          : test.result.message,
        detail: test.result.ok && test.result.entity_count !== null
          ? ` ${test.result.entity_count} ${test.result.entity_count === 1 ? "entity" : "entities"}.` : undefined }} />
    </form>
  </Card>;
}

function IntegrationCard({ view }: { view: SettingsView }) {
  const connected = Boolean(view.home_assistant.url && view.home_assistant.has_token);
  const [opened, setOpened] = useState(false);
  const shown = opened || !connected;
  const [revealed, setRevealed] = useState(false);
  const [copied, setCopied] = useState(false);
  const version = view.integration.version || "";
  const label = version || "integration";

  async function copyKey() {
    try {
      await navigator.clipboard.writeText(view.biflok.api_key);
      setCopied(true);
    } catch {
      setCopied(false);
    }
  }

  return <Card title="Install the integration" appliesTo="Whole household"
    description="The Home Assistant integration that lets a satellite take a turn, and the key it signs in with."
    actions={<Button variant="secondary" aria-expanded={shown} onClick={() => setOpened(!opened)}>
      {shown ? "Hide" : "Show"}
    </Button>}>
    {shown && <>
      <dl className="settings-facts">
        <div><dt>Biflok address</dt><dd><code>{window.location.origin}</code></dd></div>
        <div>
          <dt>API key</dt>
          <dd>
            <code>{revealed ? view.biflok.api_key : "•".repeat(24)}</code>
            <div className="button-line">
              <Button variant="secondary" onClick={() => setRevealed(current => !current)}>
                {revealed ? "Hide" : "Reveal"}
              </Button>
              <Button variant="secondary" onClick={() => void copyKey()}>Copy</Button>
              {copied && <StatusMessage tone="ok">Copied</StatusMessage>}
            </div>
          </dd>
        </div>
      </dl>
      <p className="helper">
        Biflok is not in the HACS default list, so it has to be added as a custom repository first.
      </p>
      <h3 className="subheading">HACS (recommended)</h3>
      <ol className="steps">
        <li>In Home Assistant open HACS → Integrations.</li>
        <li>Open the ⋮ menu → Custom repositories.</li>
        <li>Add <a href="https://github.com/example/biflok-home-assistant" target="_blank"
          rel="noopener noreferrer">https://github.com/example/biflok-home-assistant</a> with category Integration.</li>
        <li>Find Biflok in HACS, install it, and restart Home Assistant.</li>
        <li>Open Settings → Devices &amp; services → Add integration → Biflok, then paste the address and API
          key shown above.</li>
      </ol>
      <h3 className="subheading">Manual</h3>
      <div className="button-line download-line">
        <a className="action download" href={view.integration.download} download>Download Biflok {label}</a>
      </div>
      <ol className="steps">
        <li>Press <strong>Download Biflok {label}</strong> to save{" "}
          {version ? <code>biflok-home-assistant-{version}.zip</code> : "the Biflok zip"}.</li>
        <li>Extract <code>custom_components/biflok</code> into your Home Assistant configuration directory
          (next to <code>configuration.yaml</code>) and restart.</li>
        <li>Add the Biflok integration with the address and API key above.</li>
      </ol>
      <p className="helper">Requires Home Assistant 2026.8.2 or newer.</p>
    </>}
  </Card>;
}
