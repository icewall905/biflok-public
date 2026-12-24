// Voice & noise: every voice setting the noise gate reads, each one said in terms of what a
// person in the room will hear.
import { useState } from "react";
import { Button, Card, Field, NumberField, SaveBar, TextField, Toggle, useSettingsForm } from "../ui";
import { type ConversationRecord, type ConversationView, loadConversation, saveConversation } from "./conversation-form";
import { LoadPanel, useLoaded } from "./loaded";

/** What the settings search matches, beyond the section title. */
export const keywords = ["noise gate", "overheard", "classifier", "confidence", "addressed threshold",
  "media", "media rooms", "ambient areas", "areas", "unknown speakers", "tool rounds", "presumed identity",
  "confirm a change", "follow-up", "follow-up window", "quiet hours", "earcon", "fun fact",
  "speculative prefill", "voice"];

/** The fields these cards own; every other field of the conversation object is sent back as stored. */
function voiceFields(draft: ConversationView): Partial<ConversationRecord> {
  return {
    classifier_min_confidence: draft.classifier_min_confidence,
    addressed_threshold: draft.addressed_threshold,
    media_addressed_threshold: draft.media_addressed_threshold,
    ambient_areas: draft.ambient_areas,
    voice_unidentified_tool_rounds: draft.voice_unidentified_tool_rounds,
    confirm_same_place_unidentified: draft.confirm_same_place_unidentified,
    presumed_identity_seconds: draft.presumed_identity_seconds,
    followup_window_media_seconds: draft.followup_window_media_seconds,
    quiet_hours: draft.quiet_hours,
    gate_earcon: draft.gate_earcon,
    daily_fun_fact: draft.daily_fun_fact,
    speculative_prefill: draft.speculative_prefill,
  };
}

type VoiceForm = ReturnType<typeof useVoiceForm>;

function useVoiceForm(conversation: ConversationView) {
  return useSettingsForm<ConversationView>({
    load: async () => conversation,
    save: draft => saveConversation(voiceFields(draft)),
    initial: conversation,
    leaveMessage: "You have unsaved voice settings. Leave them?",
  });
}

export function VoiceSettings() {
  const overview = useLoaded(loadConversation);
  if (overview.problem || !overview.value) {
    return <LoadPanel title="Noise gate" problem={overview.problem} onRetry={overview.reload}
      description="The checks that decide whether speech was meant for the assistant." />;
  }
  return <VoiceCards conversation={overview.value} />;
}

function VoiceCards({ conversation }: { conversation: ConversationView }) {
  const form = useVoiceForm(conversation);
  return <>
    <NoiseGateCard form={form} />
    <MediaRoomsCard form={form} />
    <UnknownSpeakersCard form={form} />
    <FollowUpCard form={form} />
    <QuietHoursCard form={form} />
    <ExtrasCard form={form} />
  </>;
}

function Bar({ form }: { form: VoiceForm }) {
  return <SaveBar saving={form.saving} dirty={form.dirty} onSave={() => void form.save()} onDiscard={form.discard}
    status={form.status} error={form.error} at={form.draft.updated_at} by={form.draft.updated_by} />;
}

function NoiseGateCard({ form }: { form: VoiceForm }) {
  return <Card title="Noise gate" appliesTo="Whole household"
    description="How sure Biflok must be that speech was meant for it before it answers at all.">
    <form onSubmit={event => { event.preventDefault(); void form.save(); }}>
      <NumberField label="Lowest routing confidence" min={0.3} max={0.9} step={0.05}
        value={form.draft.classifier_min_confidence}
        onChange={value => form.set({ classifier_min_confidence: value ?? 0.55 })}
        hint="A verdict this unsure is not trusted. Higher means Mycroft stays quiet more often when it cannot tell." />
      <NumberField label="How clearly it must be for Mycroft" min={0.2} max={0.9} step={0.05}
        value={form.draft.addressed_threshold}
        onChange={value => form.set({ addressed_threshold: value ?? 0.5 })}
        hint="Higher means it answers fewer remarks that were not meant for it, and may miss a soft one." />
      <Bar form={form} />
    </form>
  </Card>;
}

function MediaRoomsCard({ form }: { form: VoiceForm }) {
  const [rows, setRows] = useState(() => Object.entries(form.draft.ambient_areas)
    .map(([satellite, areas]) => ({ satellite, areas: areas.join(", ") })));

  function commit(next: { satellite: string; areas: string }[]) {
    setRows(next);
    const map: Record<string, string[]> = {};
    for (const row of next) {
      const satellite = row.satellite.trim();
      if (!satellite) continue;
      map[satellite] = row.areas.split(",").map(area => area.trim()).filter(Boolean);
    }
    form.set({ ambient_areas: map });
  }

  return <Card title="Media rooms" appliesTo="Whole household"
    description="Which rooms share their audio with a satellite, and how strictly the gate listens while the TV plays.">
    <form onSubmit={event => { event.preventDefault(); void form.save(); }}>
      <NumberField label="How clearly it must be for Mycroft while the TV plays" min={0.3} max={0.95} step={0.05}
        value={form.draft.media_addressed_threshold}
        onChange={value => form.set({ media_addressed_threshold: value ?? 0.7 })}
        hint="Higher means more of the television is treated as overheard, and a request has to be clearer to get through." />
      <h3 className="subheading">Rooms that share audio</h3>
      <p className="helper">
        A satellite hears the sound of every area you list for it; leave it out and it hears only its own room.
        Use Home Assistant area ids, such as <code>living_room</code>, separated by commas.
      </p>
      {rows.length > 0 && <div className="table-wrap">
        <table className="target-table">
          <thead><tr>
            <th scope="col">Satellite</th>
            <th scope="col">Areas it hears</th>
            <th scope="col" className="target-action">Remove</th>
          </tr></thead>
          <tbody>
            {rows.map((row, index) => <tr key={index}>
              <td data-label="Satellite">
                <TextField label={<span className="visually-hidden">{`Satellite ${index + 1}`}</span>}
                  value={row.satellite} maxLength={128} placeholder="living_room_assist_satellite"
                  onChange={satellite => commit(rows.map((other, position) =>
                    position === index ? { ...other, satellite } : other))} />
              </td>
              <td data-label="Areas it hears">
                <TextField label={<span className="visually-hidden">{`Areas satellite ${index + 1} hears`}</span>}
                  value={row.areas} maxLength={512} placeholder="living_room, kitchen"
                  onChange={areas => commit(rows.map((other, position) =>
                    position === index ? { ...other, areas } : other))} />
              </td>
              <td>
                <Button variant="secondary" aria-label={`Remove satellite ${index + 1}`}
                  onClick={() => commit(rows.filter((_other, position) => position !== index))}>Remove</Button>
              </td>
            </tr>)}
          </tbody>
        </table>
      </div>}
      <div className="button-line">
        <Button variant="secondary" onClick={() => commit([...rows, { satellite: "", areas: "" }])}>
          Add a satellite
        </Button>
      </div>
      <p className="helper">
        Every satellite nobody lists hears only its own room, which needs no row here.
      </p>
      <Bar form={form} />
    </form>
  </Card>;
}

function UnknownSpeakersCard({ form }: { form: VoiceForm }) {
  return <Card title="Unknown speakers" appliesTo="Whole household"
    description="What a voice it does not recognise may do, and how long a room keeps the person it last recognised.">
    <form onSubmit={event => { event.preventDefault(); void form.save(); }}>
      <NumberField label="Tool steps an unknown voice may take" min={0} max={8} step={1}
        value={form.draft.voice_unidentified_tool_rounds}
        onChange={value => form.set({ voice_unidentified_tool_rounds: value ?? 3 })}
        hint="At 0 an unknown voice is answered from what Biflok already knows and never reaches for a device." />
      <Toggle label="A plain yes from the same room may confirm a change"
        checked={form.draft.confirm_same_place_unidentified}
        onChange={confirm_same_place_unidentified => form.set({ confirm_same_place_unidentified })}
        hint="Only when nobody else was recognised there, so “yes” still completes the change it was asked about." />
      <NumberField label="Keep the recognised speaker for (seconds)" min={0} max={300} step={10}
        value={form.draft.presumed_identity_seconds}
        onChange={value => form.set({ presumed_identity_seconds: value ?? 90 })}
        hint="A follow-up in the same room needs no name for this long. At 0 every turn asks again." />
      <Bar form={form} />
    </form>
  </Card>;
}

function FollowUpCard({ form }: { form: VoiceForm }) {
  return <Card title="Follow-up listening" appliesTo="Whole household"
    description="How long the microphone stays open for one more sentence after a question.">
    <form onSubmit={event => { event.preventDefault(); void form.save(); }}>
      <NumberField label="Listen again for (seconds) with media playing" min={0} max={30} step={1}
        value={form.draft.followup_window_media_seconds}
        onChange={value => form.set({ followup_window_media_seconds: value ?? 5 })}
        hint="A shorter window means less of a film is heard after an answer. At 0 the microphone closes at once." />
      <Bar form={form} />
    </form>
  </Card>;
}

function QuietHoursCard({ form }: { form: VoiceForm }) {
  const quiet = form.draft.quiet_hours;
  return <Card title="Quiet hours" appliesTo="Whole household"
    description="A window in which Biflok keeps to itself unless somebody speaks to it.">
    <form onSubmit={event => { event.preventDefault(); void form.save(); }}>
      <Toggle label="Keep quiet hours" checked={quiet !== null}
        onChange={on => form.set({ quiet_hours: on ? { start: "22:00", end: "07:00" } : null })}
        hint="Inside the window nothing is announced or started on Biflok's own account; asking a question still works." />
      {quiet && <div className="button-line">
        <Field label="From">
          <input type="time" value={quiet.start} aria-label="Quiet hours start"
            onChange={event => form.set({ quiet_hours: { ...quiet, start: event.target.value } })} />
        </Field>
        <Field label="Until">
          <input type="time" value={quiet.end} aria-label="Quiet hours end"
            onChange={event => form.set({ quiet_hours: { ...quiet, end: event.target.value } })} />
        </Field>
      </div>}
      <p className="helper">Local time. A window that ends before it starts runs over midnight.</p>
      <Bar form={form} />
    </form>
  </Card>;
}

function ExtrasCard({ form }: { form: VoiceForm }) {
  return <Card title="Extras" appliesTo="Whole household"
    description="Small sounds and habits that make the assistant's choices audible.">
    <form onSubmit={event => { event.preventDefault(); void form.save(); }}>
      <Toggle label="A soft chirp when it stays quiet" checked={form.draft.gate_earcon}
        onChange={gate_earcon => form.set({ gate_earcon })}
        hint="After the wake word, a short chirp tells the room it heard and chose not to answer." />
      <Toggle label="A fun fact on the first morning turn" checked={form.draft.daily_fun_fact}
        onChange={daily_fun_fact => form.set({ daily_fun_fact })}
        hint="Once a day, added to the first greeting of the morning." />
      <Toggle label="Keep the voice prompt ready" checked={form.draft.speculative_prefill}
        onChange={speculative_prefill => form.set({ speculative_prefill })}
        hint="Voice answers arrive sooner, because the model rereads the instructions every question shares every minute or so, when it is free." />
      <Bar form={form} />
    </form>
  </Card>;
}
