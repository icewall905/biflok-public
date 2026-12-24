// The noise gate, in plain words: why a voice turn was answered or kept quiet, and the
// household's own label for it ("Was for Mycroft" or "Overheard").
import { useState, type ReactNode } from "react";
import { APIError, api } from "../lib/api";
import type { Trace, TurnLabel } from "../lib/types";
import { Badge, Button, Card } from "../ui";

/** Every reason a turn can be routed for, in the words the household would use. */
export const reasonWords: Record<string, string> = {
  noise: "Only noise",
  reaction: "Sounded like a reaction",
  fragment: "Sounded like half a sentence",
  dialogue: "Sounded like people talking to each other",
  isolated_word: "A single word on its own",
  not_for_me: "Someone said it wasn't for Mycroft",
  not_household_language: "Not in the household's language",
  stale_followup: "An answer to a question asked too long ago",
  offtopic_followup: "Did not answer the question Mycroft asked",
  overlong_utterance: "A long stretch of talk with no request in it",
  classifier_ignore: "Sounded like it wasn't for Mycroft",
  classifier_ignore_low: "Probably wasn't for Mycroft",
  low_confidence_chat: "Not sure it was for Mycroft, so stayed quiet",
  classifier_unavailable: "Could not tell whether it was for Mycroft",
  media_unaddressed: "The TV was on and nobody called Mycroft",
  unaddressed: "Nobody called Mycroft",
  subtitle_match: "Matched what the TV was saying",
  muted: "The room asked Mycroft to stay quiet",
  keyword: "Recognised a request",
  semantic: "Sounded like a request",
  fallback: "Answered by the general assistant",
  deterministic: "Handled without the model",
  structured_router: "Handled without the model",
};

export const reasonOptions = Object.entries(reasonWords)
  .filter(([value]) => !["semantic", "structured_router"].includes(value))
  .map(([value, label]) => ({ value, label }));

export const reasonLabel = (reason: string | null | undefined) =>
  reason ? reasonWords[reason] ?? reason.replaceAll("_", " ") : "—";

type Diagnostic = { stage: string } & Record<string, unknown>;

const signalWords: Record<string, string> = {
  addressed: "Called Mycroft by name",
  request_opening: "Opened like a request",
  second_person: "Spoke to “you”",
  imperative_verb: "Asked for something to be done",
  has_question_mark: "Ended in a question mark",
  decisive: "Named something Mycroft can do",
  third_person_narrative: "Told a story about someone else",
  media_catchphrase: "A TV catch-phrase",
  media_active: "Something was playing in the room",
};

const speakerWords: Record<string, string> = {
  recognized: "Recognised", probable: "Probably recognised", unknown: "Not recognised",
};

function Fact({ term, children }: { term: string; children: ReactNode }) {
  return <div><dt>{term}</dt><dd>{children}</dd></div>;
}

function find(diagnostics: readonly Diagnostic[], stage: string) {
  return diagnostics.find(item => item.stage === stage);
}

/** The noise gate's reading of one retained voice turn. */
export function NoiseGateCard({ trace }: { trace: Trace }) {
  const diagnostics = trace.messages?.diagnostics ?? [];
  const verdict = find(diagnostics, "route.conversation") ?? find(diagnostics, "route.gate");
  const signals = find(diagnostics, "route.signals") ?? find(diagnostics, "route.gate") ?? find(diagnostics, "route.mute");
  const reason = trace.route_reason ?? (verdict?.reason as string | undefined);
  if (!verdict && !signals && !reason) {
    return <Card title="Noise gate" description="This turn kept no routing details. Turn on message retention
      to see why a voice turn was answered or kept quiet." />;
  }
  const heard = Object.entries(signalWords).filter(([key]) => signals?.[key] === true).map(([, words]) => words);
  const addressedBy = verdict?.addressed_by as string | undefined;
  const addressed = verdict?.addressed_to_assistant as number | null | undefined;
  const speaker = signals?.speaker_status as string | null | undefined;
  return <Card title="Noise gate" description={trace.silent ? "Why Mycroft stayed quiet." : "Why Mycroft answered."}
    actions={trace.silent ? <Badge tone="warn">Silent</Badge> : <Badge tone="ok">Answered</Badge>}>
    <dl className="settings-facts">
      <Fact term="Decision">{reasonLabel(reason)}<br /><span className="helper">{reason ?? "no reason recorded"}
        {verdict?.lane ? ` · ${String(verdict.lane)}` : ""}</span></Fact>
      {verdict?.classifier_reason ? <Fact term="Routing model">
        {String(verdict.classifier_reason).replaceAll("_", " ")}
        {verdict.classifier ? <span className="helper"> · {String(verdict.classifier)}</span> : null}</Fact> : null}
      {typeof addressed === "number" && <Fact term="Meant for Mycroft">{Math.round(addressed * 100)}% sure</Fact>}
      {addressedBy && <Fact term="Kept because">{addressedBy.replaceAll("_", " ")}</Fact>}
      <Fact term="Speaker">{speaker ? speakerWords[speaker] ?? speaker : "No voice match"}</Fact>
      <Fact term="Heard">{heard.length ? heard.join(" · ") : "Nothing that marks a request"}</Fact>
      {typeof signals?.word_count === "number" && <Fact term="Words">{signals.word_count}</Fact>}
    </dl>
  </Card>;
}

/** "Was for Mycroft" / "Overheard": saves the household's label for a voice turn. */
export function LabelButtons({ trace, onSaved, errors }: {
  trace: Pick<Trace, "id" | "label">;
  onSaved: (label: TurnLabel) => void;
  errors: (error: unknown) => void;
}) {
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState("");

  async function save(label: TurnLabel) {
    setBusy(true);
    setProblem("");
    try {
      await api(`/turns/${trace.id}/label`, { label }, "PUT");
      onSaved(label);
    } catch (error) {
      if (error instanceof APIError && error.status === 401) errors(error);
      else setProblem((error as Error).message);
    } finally { setBusy(false); }
  }

  return <span className="button-line" role="group" aria-label="Label this turn">
    <Button variant={trace.label === "addressed" ? "primary" : "secondary"} busy={busy}
      aria-pressed={trace.label === "addressed"} onClick={() => void save("addressed")}>Was for Mycroft</Button>
    <Button variant={trace.label === "overheard" ? "primary" : "secondary"} busy={busy}
      aria-pressed={trace.label === "overheard"} onClick={() => void save("overheard")}>Overheard</Button>
    {problem && <span className="helper" role="alert">{problem}</span>}
  </span>;
}
