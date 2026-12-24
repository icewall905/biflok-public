// Display helpers shared by every console module.
import { dateFormat } from "./locale";

export const date = dateFormat({ dateStyle: "medium", timeStyle: "short" });
export const time = (ms: number) => ms >= 1000 ? `${(ms / 1000).toFixed(2)} s` : `${ms.toFixed(ms < 1 ? 2 : 0)} ms`;
export const outcome = (status: string) => status === "ok" ? "Complete" : capitalised(status.replaceAll("_", " "));
export const turnDate = dateFormat({ dateStyle: "medium", timeStyle: "long" });
export const traceSource = (source: string) =>
  source === "console" ? "Console" : source === "stream" ? "Streaming turn"
    : source === "matrix" ? "Matrix" : source === "background" ? "Background reply"
      : source === "agent" ? "Standing task" : source === "api" ? "API turn" : capitalised(source.replaceAll("_", " "));
export type TraceScope = "input" | "output" | "tags";
export const traceScopes: Record<TraceScope, string> = {
  input: "Input message", output: "Output message", tags: "Tags",
};
export const scopeHint = (scope: TraceScope) => scope === "tags"
  ? "Tags are each turn's source, outcome and saved request context."
  : scope === "output"
    ? "Searches saved replies. Turns without saved messages cannot match."
    : "Searches saved input. Turns without saved messages cannot match.";
export const turnLink = (id: number) => `#turn-${id}`;
export const turnFromUrl = () => /^#turn-([1-9]\d*)$/.exec(location.hash)?.[1];
export const percent = (rate: number) => `${(rate * 100).toFixed(rate > 0 && rate < 0.01 ? 2 : 1)}%`;
export const stages: Record<string, string> = {
  turn: "Total turn", config: "Load assistant", assemble: "Build prompt",
  "identity.resolve": "Resolve speaker", "memory.recall": "Recall memories",
  "model.primary": "Primary model", "model.fallback": "Fallback model", first_token: "First progress cue", reply: "Prepare reply",
  first_reply_token: "First answer token", "route.conversation": "Conversation routing",
};
export const stageRounds = /^(model\.(?:primary|fallback))\.(\d+)$/;
export const capitalised = (value: string) => value.charAt(0).toUpperCase() + value.slice(1);

export function stageLabel(stage: string) {
  const known = stages[stage];
  if (known) return known;
  const round = stageRounds.exec(stage);
  if (round) return `${stages[round[1]] ?? capitalised(round[1])} (round ${round[2]})`;
  if (stage.startsWith("tool.")) return `Tool ${stage.slice(5)}`;
  return capitalised(stage.replaceAll("_", " "));
}

export const failed = (outcome: string) => /error|fail|timeout|denied|unavailable|uncertain|exceeded/.test(outcome);
export const stageKind = (stage: string) => stage === "turn" ? "total" : stage.startsWith("model") || stage.startsWith("first_") ? "model"
  : stage.startsWith("tool") ? "tool" : stage.startsWith("route") ? "route" : "stage";


export const readable = (key: string) => key.replaceAll("_", " ");
