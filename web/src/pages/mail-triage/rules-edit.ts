// Mail triage › Settings: the rules editor's pure helpers (07 §7.4 §3, 03 §3.4). Kept in their
// own file with no React import so the reorder/add/remove moves are tested as plain functions;
// `settings.tsx` is the page that draws them.
import type { RuleMatch, RuleThen } from "../../lib/mail-triage-types";

/** The editor's own rule: one matcher kind and its text, plus what a match decides. */
export type RuleDraft = {
  matchKind: "from" | "subject_regex";
  pattern: string;
  then: RuleThen;
};

export const emptyRule = (): RuleDraft => ({ matchKind: "from", pattern: "", then: "important" });

/** A stored rule as the editor shows it; an unsupported matcher is kept as its text, read-only. */
export function ruleDraft(rule: { match: RuleMatch | Record<string, string>; then: RuleThen }): RuleDraft {
  const match = rule.match as Record<string, unknown>;
  if (typeof match.subject_regex === "string") return { matchKind: "subject_regex", pattern: match.subject_regex, then: rule.then };
  return { matchKind: "from", pattern: typeof match.from === "string" ? match.from : "", then: rule.then };
}

/**
 * The editor's rules as the API's `Rule[]`: `{"match": {"from": "…"}, "then": "…"}` (03 §3.4).
 * Every rule is sent, an empty pattern included, so the server's 422 names its real position.
 */
export function rulesPayload(rules: readonly RuleDraft[]): { match: RuleMatch; then: RuleThen }[] {
  return rules.map(rule => ({
    match: rule.matchKind === "subject_regex" ? { subject_regex: rule.pattern } : { from: rule.pattern },
    then: rule.then,
  }));
}

/** Move one rule up (`-1`) or down (`+1`); out-of-range moves return the same order. */
export function moveRule<T>(rules: readonly T[], index: number, delta: -1 | 1): T[] {
  const target = index + delta;
  if (!Number.isInteger(index) || index < 0 || index >= rules.length || target < 0 || target >= rules.length) {
    return rules.slice() as T[];
  }
  const next = rules.slice() as T[];
  [next[index], next[target]] = [next[target], next[index]];
  return next;
}

/** A rule change at `index`; a `kind` change starts the pattern empty so a glob is not read as a regex. */
export function editRule(rules: readonly RuleDraft[], index: number, patch: Partial<RuleDraft>): RuleDraft[] {
  return rules.map((rule, place) => {
    if (place !== index) return rule;
    const merged = { ...rule, ...patch };
    return patch.matchKind && patch.matchKind !== rule.matchKind ? { ...merged, pattern: "" } : merged;
  });
}

/** Append a blank rule, then remove index `index` (`-1` only appends or removes). */
export function addRule(rules: readonly RuleDraft[]): RuleDraft[] {
  return [...rules, emptyRule()];
}

export function removeRule(rules: readonly RuleDraft[], index: number): RuleDraft[] {
  return rules.filter((_, place) => place !== index);
}

/** The server's 422 detail for rules names each rule: "rule 0: …; rule 2: …". `-1` is the list. */
export type RuleErrors = Map<number, string>;

export function indexRuleError(detail: string): RuleErrors {
  const errors: RuleErrors = new Map();
  for (const part of detail.split(";")) {
    const match = /^\s*rule\s+(\d+):\s*(.+)$/i.exec(part);
    if (match) errors.set(Number(match[1]), match[2].trim());
  }
  return errors;
}

/** A matcher as one line, for labels and the summary beside the fields. */
export function matcherText(rule: RuleDraft): string {
  const kind = rule.matchKind === "subject_regex" ? "subject matches" : "from";
  return `${kind} ${rule.pattern || "…"}`;
}
