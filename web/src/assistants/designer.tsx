// Assistants › Profiles: the profile library, its instructions and a try-a-reply box.
import { useEffect, useRef, useState } from "react";
import type { Request } from "../lib/api";
import { Button, Card, Field, SaveBar, SelectField, StatusMessage, TextField } from "../ui";
import { SelfModeSwitch, SelfPanel, useSelf } from "./self-panel";

type Draft = { name: string; system_prompt: string };
type Profile = Draft & { id: string; version: number };
type Library = { profiles: Profile[]; templates: Profile[] };

const endpoint = "/assistant-designer";
const promptLimit = 12000;
const blank: Draft = { name: "", system_prompt: "" };
const guidance = [
  { title: "Identity", question: "Who is this assistant, and what is its role?",
    example: "You are a calm, quick-witted household companion. Be dependable and speak like a familiar friend." },
  { title: "Voice", question: "How should its replies sound?",
    example: "Lead with the answer. Use one or two short sentences, natural wording, and gentle dry humor." },
  { title: "Behavior", question: "How should it handle uncertainty or a difficult situation?",
    example: "Ask one specific question when a detail is essential. When someone is upset, respond warmly and drop the jokes." },
  { title: "Boundaries", question: "What should it avoid saying or claiming?",
    example: "Never claim an action succeeded unless it was confirmed. Avoid inventing details about the household." },
  { title: "Examples", question: "What would a good reply sound like in a specific situation?",
    example: 'User: How are you today?\nAssistant: Quite well. The kettle and I have reached an understanding.' },
];

export function AssistantDesigner({ request, errors }: { request: Request; errors: (error: unknown) => void }) {
  const [library, setLibrary] = useState<Library>();
  const [profileId, setProfileId] = useState("");
  const [draft, setDraft] = useState<Draft>(blank);
  const [guide, setGuide] = useState("0");
  const [notes, setNotes] = useState("");
  const [test, setTest] = useState("");
  const [reply, setReply] = useState("");
  const [notice, setNotice] = useState("");
  const [problem, setProblem] = useState("");
  const [previewProblem, setPreviewProblem] = useState("");
  const [busy, setBusy] = useState<"save" | "preview" | "reload">();
  const instructions = useRef<HTMLTextAreaElement>(null);
  const saved = library?.profiles.find(profile => profile.id === profileId);
  const baseline = saved ?? blank;
  const dirty = draft.name !== baseline.name || draft.system_prompt !== baseline.system_prompt;
  const valid = !!draft.name.trim() && !!draft.system_prompt.trim() && draft.system_prompt.length <= promptLimit;
  const topic = guidance[Number(guide)] ?? guidance[0];
  const addition = [draft.system_prompt.trimEnd(), `${topic.title}\n${notes.trim()}`].filter(Boolean).join("\n\n");
  // The open profile's self. The switch beside its name reads the mode from this one read
  // and the panel below the card shows what the switch turned on, so what an operator edits
  // is always the self the assistant is living with.
  const self = useSelf(saved?.id, request, errors);

  function report(error: unknown) {
    if ((error as { status?: number }).status === 401) errors(error);
    else setProblem((error as Error).message);
  }

  function open(profile?: Profile) {
    setProfileId(profile?.id ?? "");
    setDraft(profile ? { name: profile.name, system_prompt: profile.system_prompt } : blank);
    setReply("");
    setNotes("");
    setNotice("");
    setProblem("");
    setPreviewProblem("");
  }

  useEffect(() => {
    void request<Library>(endpoint).then(data => {
      setLibrary(data);
      open(data.profiles[0]);
    }).catch(report);
  }, []);

  function edit(patch: Partial<Draft>) {
    setDraft(current => ({ ...current, ...patch }));
    setReply("");
    setNotice("");
  }

  function copy(profile: Profile) {
    open();
    setDraft({ name: `${profile.name.slice(0, 75)} copy`, system_prompt: profile.system_prompt });
    setNotice("Copy ready to edit and save as a new profile.");
  }

  async function save() {
    if (!valid || busy || !dirty) {
      if (!valid) setProblem("Give the profile a name and instructions before saving it.");
      return;
    }
    setBusy("save");
    setProblem("");
    try {
      const profile = saved
        ? await request<Profile>(`${endpoint}/${saved.id}`, { ...draft, base_version: saved.version }, "PUT")
        : await request<Profile>(endpoint, draft);
      setLibrary(current => current && {
        ...current,
        profiles: saved ? current.profiles.map(item => item.id === profile.id ? profile : item)
          : [...current.profiles, profile],
      });
      setProfileId(profile.id);
      setDraft({ name: profile.name, system_prompt: profile.system_prompt });
      setNotice(`${profile.name} saved and available in the assistant selector.`);
    } catch (error) {
      report(error);
    } finally { setBusy(undefined); }
  }

  async function discard() {
    if (!saved) { open(); return; }
    setBusy("reload");
    setProblem("");
    try {
      const data = await request<Library>(endpoint);
      setLibrary(data);
      open(data.profiles.find(profile => profile.id === profileId));
    } catch (error) {
      report(error);
    } finally { setBusy(undefined); }
  }

  async function preview() {
    if (!valid || !test.trim() || busy) return;
    setBusy("preview");
    setReply("");
    setPreviewProblem("");
    try {
      const result = await request<{ text: string }>(`${endpoint}/preview`, { ...draft, text: test });
      setReply(result.text);
    } catch (error) {
      if ((error as { status?: number }).status === 401) errors(error);
      else setPreviewProblem((error as Error).message);
    } finally { setBusy(undefined); }
  }

  if (!library) return problem
    ? <StatusMessage tone="error">{problem}</StatusMessage>
    : <StatusMessage tone="info">Loading assistant profiles…</StatusMessage>;

  return <>
    <Card title="Profiles" appliesTo="Whole household"
      description="One personality per profile. A person picks the one they hear in My assistant; the console keeps the instructions.">
      <SelectField label="Profile" value={profileId} disabled={!!busy || dirty}
        options={[{ value: "", label: "New profile" },
          ...library.profiles.map(profile => ({ value: profile.id, label: profile.name }))]}
        onChange={id => open(library.profiles.find(profile => profile.id === id))} />
      <div className="button-line">
        <Button disabled={!!busy || dirty} onClick={() => open()}>New from scratch</Button>
        {saved && <Button disabled={!!busy || dirty} onClick={() => copy(saved)}>Duplicate profile</Button>}
      </div>
      <SelectField label="Start from a template" value="" disabled={!!busy || dirty}
        options={[{ value: "", label: "Choose a template" },
          ...library.templates.map(profile => ({ value: profile.id, label: profile.name }))]}
        onChange={id => {
          const template = library.templates.find(item => item.id === id);
          if (template) copy(template);
        }} />
    </Card>

    <Card title={saved ? `Edit ${saved.name}` : "Create a profile"} appliesTo="Whole household"
      description="The name a person sees, and the instructions this assistant answers from."
      actions={saved && <SelfModeSwitch assistantId={saved.id} mode={self.view?.mode ?? "static"}
        problem={self.problem} request={request} errors={errors} onSwitched={self.reload} />}>
      <TextField label="Assistant name" value={draft.name} maxLength={80} disabled={!!busy}
        onChange={name => edit({ name })} />
      <Field label="Instructions"
        hint={`${draft.system_prompt.length.toLocaleString()} of ${promptLimit.toLocaleString()} characters.`}>
        <textarea ref={instructions} value={draft.system_prompt} rows={17} maxLength={promptLimit}
          disabled={!!busy} onChange={event => edit({ system_prompt: event.target.value })} />
      </Field>
      <SaveBar saving={busy === "save"} dirty={dirty} saveLabel="Save profile"
        onSave={() => void save()} onDiscard={() => void discard()}
        status={notice} error={problem} />
    </Card>

    {saved && self.view?.mode === "evolving" && <SelfPanel assistantId={saved.id} view={self.view}
      request={request} errors={errors} reload={self.reload} />}

    <Card title="Writing guide" appliesTo="Whole household"
      description="Answer one question at a time, then add the answer to the instructions.">
      <SelectField label="What to define" value={guide} disabled={!!busy}
        options={guidance.map((item, index) => ({ value: String(index), label: item.title }))}
        onChange={value => { setGuide(value); setNotes(""); }} />
      <Field label={topic.question}>
        <textarea rows={3} value={notes} placeholder={topic.example} disabled={!!busy}
          onChange={event => setNotes(event.target.value)} />
      </Field>
      <div className="button-line">
        <Button disabled={!!busy} onClick={() => setNotes(topic.example)}>Use example</Button>
        <Button disabled={!!busy || !notes.trim() || addition.length > promptLimit} onClick={() => {
          edit({ system_prompt: addition });
          setNotes("");
          instructions.current?.focus();
        }}>Add to instructions</Button>
      </div>
    </Card>

    <Card title="Try a reply" appliesTo="Whole household"
      description="Preview with the current draft. Tools are off during previews.">
      <Field label="Test message">
        <textarea rows={3} value={test} disabled={!!busy} maxLength={8192}
          placeholder="Introduce yourself in one sentence."
          onChange={event => { setTest(event.target.value); setReply(""); }} />
      </Field>
      <div className="button-line">
        <Button busy={busy === "preview"} disabled={!!busy || !valid || !test.trim()}
          onClick={() => void preview()}>Preview reply</Button>
      </div>
      {previewProblem && <StatusMessage tone="error">{previewProblem}</StatusMessage>}
      {reply && <div className="reply" aria-live="polite"><h3>Draft reply</h3><p>{reply}</p></div>}
    </Card>
  </>;
}
