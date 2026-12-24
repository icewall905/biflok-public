// Flow view model (W2-63): Triggers → Automations → Agents → Outputs as four lanes of nodes and
// the edges between them. Pure, so it is tested without a DOM.
//
// Triggers and outputs are grouped by kind (one "Schedule" node, one "Chat" node…), so the outer
// lanes stay short. Past GROUP_AT live automations, the middle lane groups automations per agent
// ("Monitor · 14 automations") so 60 automations still fit on one screen. Done automations are
// left out. An edge is "live" while the agent at its end is running that automation.
import type { Automation, Trigger } from "./automations-view";
import { triggerWords } from "./automations-view";

export const GROUP_AT = 24;

export type FlowLane = "trigger" | "automation" | "agent" | "output";
export type FlowNode = {
  id: string;
  lane: FlowLane;
  label: string;
  /** Second line: "every day at 06:30", "checking 4 releases", "3 automations". */
  detail: string;
  href: string;
  tone?: "running" | "needs_you" | "paused" | "idle";
  /** For agent nodes: the bee, so the view can draw its portrait. */
  bee?: { id: string; avatar?: string | null };
  count?: number;
};
export type FlowEdge = { from: string; to: string; live: boolean };
export type Flow = { lanes: Record<FlowLane, FlowNode[]>; edges: FlowEdge[]; grouped: boolean; empty: boolean };

export type FlowBee = { id: string; name: string; state?: string | null; text?: string | null;
  automation_id?: number | null; avatar?: string | null };
export type FlowAutomation = Pick<Automation, "id" | "title" | "bee_id" | "trigger" | "delivery" | "status"> & {
  person_key?: string | null;
  probe?: { kind?: string } | null;
  kind?: string | null;
};

const TRIGGER_LABEL: Record<string, string> = {
  schedule: "Schedule", manual: "Run now", webhook: "Webhook", ha_state: "Home Assistant", mail: "Mail",
  after: "After another", probe: "Check (probe)",
};
const OUTPUT_LABEL: Record<string, string> = {
  chat: "Chat", matrix: "Matrix", speak: "Speaker", inbox: "Morning brief", silent: "Run log", board: "Board",
  notify: "Notification",
};

function triggerKind(automation: FlowAutomation): string {
  if (automation.probe) return "probe";
  return (automation.trigger as Trigger | undefined)?.type ?? "manual";
}

/** Where an automation's result goes, as output kinds. */
export function outputsOf(automation: Pick<FlowAutomation, "delivery">): string[] {
  const delivery = automation.delivery;
  if (!delivery) return ["silent"];
  if (delivery.mode === "notify") {
    const channels = (delivery.channels ?? []).map(channel => channel.toLowerCase()).filter(Boolean);
    return channels.length ? [...new Set(channels)] : ["chat"];
  }
  return [delivery.mode];
}

function plural(count: number, word: string): string {
  return `${count} ${word}${count === 1 ? "" : "s"}`;
}

export function buildFlow(automations: readonly FlowAutomation[], bees: readonly FlowBee[]): Flow {
  const live = automations.filter(item => item.status !== "done");
  const grouped = live.length > GROUP_AT;
  const beeById = new Map(bees.map(bee => [bee.id, bee]));
  const titleCount = new Map<string, number>();
  for (const item of live) titleCount.set(item.title, (titleCount.get(item.title) ?? 0) + 1);
  const running = new Set(bees.filter(bee => bee.state === "running" && bee.automation_id != null).map(bee => bee.automation_id!));

  const triggers = new Map<string, FlowNode>();
  const outputs = new Map<string, FlowNode>();
  const middle = new Map<string, FlowNode>();
  const edges = new Map<string, FlowEdge>();
  const addEdge = (from: string, to: string, isLive: boolean) => {
    const key = `${from}>${to}`;
    const existing = edges.get(key);
    if (existing) existing.live ||= isLive;
    else edges.set(key, { from, to, live: isLive });
  };

  for (const automation of live) {
    const isLive = running.has(automation.id);
    const kind = triggerKind(automation);
    const triggerId = `trigger:${kind}`;
    const trigger = triggers.get(triggerId) ?? { id: triggerId, lane: "trigger" as const, label: TRIGGER_LABEL[kind] ?? kind,
      detail: "", href: "/hive/automations", count: 0 };
    trigger.count = (trigger.count ?? 0) + 1;
    triggers.set(triggerId, trigger);

    const agentId = `agent:${automation.bee_id}`;
    let middleId: string;
    if (grouped) {
      middleId = `group:${automation.bee_id}`;
      const group = middle.get(middleId) ?? { id: middleId, lane: "automation" as const,
        label: beeById.get(automation.bee_id)?.name ?? automation.bee_id, detail: "",
        href: `/hive/bees/${encodeURIComponent(automation.bee_id)}`, count: 0, tone: "idle" as const };
      group.count = (group.count ?? 0) + 1;
      if (isLive) group.tone = "running";
      else if (automation.status === "needs_you" && group.tone !== "running") group.tone = "needs_you";
      middle.set(middleId, group);
    } else {
      middleId = `automation:${automation.id}`;
      middle.set(middleId, {
        id: middleId, lane: "automation", label: automation.title,
        detail: (kind === "probe" ? `Checks ${automation.probe?.kind ?? "a source"}` : triggerWords(automation.trigger))
          + ((titleCount.get(automation.title) ?? 0) > 1 && automation.person_key ? ` · ${automation.person_key}` : ""),
        href: `/hive/automations/${automation.id}`,
        tone: isLive ? "running" : automation.status === "needs_you" ? "needs_you" : automation.status === "paused" ? "paused" : "idle",
      });
    }
    addEdge(triggerId, middleId, isLive);
    addEdge(middleId, agentId, isLive);
    for (const output of outputsOf(automation)) {
      const outputId = `output:${output}`;
      const node = outputs.get(outputId) ?? { id: outputId, lane: "output" as const, label: OUTPUT_LABEL[output] ?? output,
        detail: "", href: "/hive/automations", count: 0 };
      node.count = (node.count ?? 0) + 1;
      outputs.set(outputId, node);
      addEdge(agentId, outputId, isLive);
    }
  }

  const agents: FlowNode[] = bees.map(bee => ({
    id: `agent:${bee.id}`, lane: "agent", label: bee.name,
    detail: bee.text?.trim() || (bee.state === "running" ? "Working" : "Ready"),
    href: `/hive/bees/${encodeURIComponent(bee.id)}`,
    tone: bee.state === "running" ? "running" : bee.state === "needs_you" ? "needs_you" : "idle",
    bee: { id: bee.id, avatar: bee.avatar },
  }));
  // Agents with work first, in the order of the automations that use them; idle ones after.
  const order = new Map<string, number>();
  live.forEach((automation, index) => { if (!order.has(automation.bee_id)) order.set(automation.bee_id, index); });
  agents.sort((a, b) => (order.get(a.id.slice(6)) ?? 1e9) - (order.get(b.id.slice(6)) ?? 1e9));

  for (const node of triggers.values()) node.detail = plural(node.count ?? 0, "automation");
  for (const node of outputs.values()) node.detail = plural(node.count ?? 0, "automation");
  for (const node of middle.values()) if (grouped) node.detail = plural(node.count ?? 0, "automation");

  return {
    lanes: { trigger: [...triggers.values()], automation: [...middle.values()], agent: agents, output: [...outputs.values()] },
    edges: [...edges.values()],
    grouped,
    empty: live.length === 0,
  };
}

/** The accessible name of a node: label, detail and state in words. */
export function nodeLabel(node: FlowNode): string {
  const state = node.tone === "running" ? ", working now" : node.tone === "needs_you" ? ", needs you" : node.tone === "paused" ? ", paused" : "";
  return `${node.label}${node.detail ? `: ${node.detail}` : ""}${state}`;
}
