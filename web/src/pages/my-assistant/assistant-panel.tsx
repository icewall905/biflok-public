// P06: who answers you. The choice is saved the moment it is made and read back from the server,
// so the panel names the assistant answering however you arrive at it; the preferences beside it
// shape the answer before the chosen assistant's own instructions do.
import { useEffect, useState } from "react";

import type { PageProps } from "../../lib/api";
import { Badge, Card } from "../../ui";

type Assistant = { choice: string; options: Array<{ id: string; name: string }> };

export function AssistantPanel({ request, errors }: PageProps) {
  const [assistant, setAssistant] = useState<Assistant>();
  const [pending, setPending] = useState("");

  const load = () => request<Assistant>("/me/assistant")
    .then(setAssistant)
    .catch(error => { if ((error as { status?: number }).status !== 401) errors(error); });
  useEffect(() => { void load(); }, [request]);

  function pick(choice: string) {
    if (pending || choice === assistant?.choice) return;
    setPending(choice);
    void request<{ choice: string }>("/me/assistant", { choice }, "PUT")
      .then(saved => setAssistant(current => current && { ...current, choice: saved.choice }))
      .catch(errors)
      .finally(() => setPending(""));
  }

  const answering = assistant?.options.find(option => option.id === assistant.choice);

  return <Card title="Who answers you" appliesTo="You"
    description="Talk to a character, or to the default assistant with only its own instructions. Whatever you pick, the preferences below shape the answer first.">
    {!assistant && <p className="helper" role="status">Loading the assistants…</p>}
    {assistant && <>
      <p className="assistant-now" role="status">
        <strong>{answering?.name ?? assistant.choice}</strong> answers you now. Your preferences still come first.
      </p>
      <div className="assistant-choices" role="group" aria-label="Assistants"
        aria-busy={Boolean(pending)}>
        {assistant.options.map(option => {
          const selected = option.id === assistant.choice;
          const saving = option.id === pending;
          return <button type="button" key={option.id} aria-pressed={selected}
            className="assistant-choice" onClick={() => pick(option.id)}>
            <strong>
              {option.name}
              {saving ? <Badge>Saving…</Badge> : selected ? <Badge tone="accent">Answering</Badge> : null}
            </strong>
            <small>{option.id === "biflok"
              ? "The default assistant: the household's own instructions, nothing acted."
              : "A character with its own voice and habits."}</small>
          </button>;
        })}
      </div>
    </>}
  </Card>;
}
