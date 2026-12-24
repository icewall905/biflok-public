// The conversation lab: one streamed test turn, its waterfall, and the options only it uses.
import { useEffect, useRef, useState } from "react";
import { ChatThread, Composer, chatSuggestions, useChat } from "../chat";
import { APIError, api } from "../lib/api";
import { Link } from "../lib/router";
import type { AssistantProfile, Trace, User } from "../lib/types";
import { openTurnsWith } from "../monitor/turns";
import { SpeakAs, type Speaker } from "../pages/speak-as";
import { Card, Checkbox, Field, Page } from "../ui";
import { LabOptions } from "./options";
import { SimulateRoom, describeSimulation, type Simulation } from "./simulate";
import { Waterfall } from "./waterfall";

export function Workspace({ errors }: { user: User; errors: (error: unknown) => void }) {
  const [assistants, setAssistants] = useState<AssistantProfile[]>([]);
  const [assistantId, setAssistantId] = useState("");
  const [retainMessages, setRetainMessages] = useState(false);
  const [speaker, setSpeaker] = useState<Speaker>({});
  const [trace, setTrace] = useState<Trace>();
  const [prompt, setPrompt] = useState("");
  const sent = useRef("");
  // A room simulation applies to the next turn only; the turn it went with keeps its badge.
  const [armed, setArmed] = useState<Simulation | null>(null);
  const [simulated, setSimulated] = useState("");
  const [pictures, setPictures] = useState<string[]>([]);

  const chat = useChat({
    endpoint: "/test",
    // A simulated turn keeps its messages, so its waterfall can show what the gate decided.
    extraBody: { assistant_id: assistantId, retain_messages: retainMessages || armed !== null, ...speaker,
      ...(armed ? { simulate: armed } : {}) },
    onError: error => { if (error instanceof APIError && error.status === 401) errors(error); },
    onDone: done => {
      if (done.trace_id === undefined) return;
      void api<Trace>(`/traces/${done.trace_id}`).then(setTrace).catch(errors);
    },
  });

  useEffect(() => {
    // The server lists the saved default assistant first, so the lab opens with it.
    void api<AssistantProfile[]>("/assistants").then(rows => {
      setAssistants(rows);
      setAssistantId(rows[0]?.id ?? "biflok");
    }).catch(errors);
  }, []);

  // Show what the lab sent and heard even when the turn did not keep its messages.
  useEffect(() => {
    if (chat.busy || !sent.current) return;
    setTrace(current => !current || current.messages?.input ? current : {
      ...current,
      messages: { input: sent.current, output: chat.reply, progress: chat.updates, silent: chat.silentNote },
    });
  }, [chat.busy, chat.reply, chat.updates, chat.silentNote, trace]);

  async function send() {
    const text = prompt;
    const attached = pictures;
    setPrompt("");
    if (!text.trim() && !attached.length) return;
    setPictures([]);
    sent.current = text.trim();
    const simulation = armed;
    setSimulated(simulation ? describeSimulation(simulation) : "");
    const ok = await chat.send(text, attached);
    if (!ok) {
      setPrompt(text);
      setPictures(attached);
    }
    else if (simulation) setArmed(null);
  }

  const selected = assistants.find(assistant => assistant.id === assistantId);
  return <Page title="Conversation lab" actions={<>
    <Link to="/monitor/turns">All turns</Link>
    <Link to="/monitor/turns" onClick={() => openTurnsWith({ source: "agent" })}>Standing task runs</Link>
  </>}>
    <div className="workspace">
      <Card className="chat">
        <header className="panel-title chat-head">
          <div>
            <h2>Test conversation</h2>
            <p>{selected ? `Answering as ${selected.name}.` : "Loading assistants…"}{" "}
              Device commands can change real devices when Home Assistant control is on.</p>
          </div>
        </header>
        <ChatThread history={chat.history} pending={chat.pending} pendingImages={chat.pendingImages} busy={chat.busy} reply={chat.reply}
          updates={chat.updates} silentNote={chat.silentNote} problem={chat.problem}
          silentText="The assistant stayed silent for that turn. Its waterfall shows what ran."
          empty={<div className="chat-empty">
            <p>Say something the way you would to a speaker.</p>
            <div className="chat-suggestions">
              {chatSuggestions.map(text => <button type="button" key={text} onClick={() => setPrompt(text)}>{text}</button>)}
            </div>
          </div>} />
        <Composer value={prompt} onChange={setPrompt} onSubmit={() => void send()} busy={chat.busy}
          disabled={!assistants.length} placeholder="Type an utterance…" label="Utterance" inputId="lab-prompt"
          busyLabel="Running…" hint="Enter sends, Shift and Enter starts a new line."
          restart={chat.restart} restartDisabled={!chat.history.length} restartLabel="New conversation"
          pictures={pictures} onPictures={setPictures}
          before={<div className="people-actions">
            <Field label="Assistant">
              <select aria-label="Assistant" value={assistantId} disabled={chat.busy || !assistants.length}
                onChange={event => { setAssistantId(event.target.value); chat.restart(); }}>
                {!assistants.length && <option value="">Loading assistants…</option>}
                {assistants.map(assistant => <option key={assistant.id} value={assistant.id}>{assistant.name}</option>)}
              </select>
            </Field>
            <SpeakAs disabled={chat.busy} onChange={next => { setSpeaker(next); chat.restart(); }} />
            <Checkbox label="Save messages in the turn log" checked={retainMessages} disabled={chat.busy}
              onChange={setRetainMessages}
              hint="Keeps this turn's input, reply and progress cues in Monitoring › Turns." />
          </div>} />
      </Card>
      <Waterfall trace={trace} simulated={simulated} />
    </div>
    <SimulateRoom armed={armed} onArm={setArmed} disabled={chat.busy} />
    <LabOptions errors={errors} />
  </Page>;
}
