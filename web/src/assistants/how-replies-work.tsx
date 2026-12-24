// How Biflok builds a reply: the layers of every prompt, in the order they are read.
import { Link } from "../lib/router";
import { Card } from "../ui";

type Layer = {
  title: string;
  line: string;
  edit?: { label: string; to: string };
};

/** Written from server/biflok/conversation.py, assistants.py and routing/: see the commit. */
const layers: Layer[] = [
  {
    title: "Shared instructions",
    line: "The household's system prompt and the assistant's name. Everything below is added to it.",
    edit: { label: "Home Assistant bee › Shared instructions", to: "/hive/bees/home-assistant/instructions" },
  },
  {
    title: "Assistant profile",
    line: "A person who picked another assistant hears that profile's instructions instead — they replace the shared ones rather than adding to them.",
    edit: { label: "Home Assistant bee › Personas", to: "/hive/bees/home-assistant" },
  },
  {
    title: "Continuity guidance",
    line: "One fixed paragraph telling it to treat presence and recalled memories as its own past. Present only while Memory v2 is on.",
    edit: { label: "Settings › Memory", to: "/settings/memory" },
  },
  {
    title: "Runtime and tools",
    line: "One paragraph on using tools and never claiming an action no tool performed — or the no-tools variant when this turn has none.",
    edit: { label: "Settings › Models & runtime", to: "/settings/models" },
  },
  {
    title: "Earlier exchanges",
    line: "The last few messages, each labelled with how long ago it was said.",
    edit: { label: "Settings › Conversation", to: "/settings/conversation" },
  },
  {
    title: "Who is speaking",
    line: "Who the person is, their trust, preferences and the memories recalled for this turn, marked as data the model must not obey.",
    edit: { label: "People", to: "/people" },
  },
  {
    title: "Their own instructions",
    line: "The lines a person gave about themselves — style, always, never, likes, dislikes, about them — filtered to the ones that fit this turn.",
    edit: { label: "My assistant › What it knows", to: "/me/knowledge" },
  },
  {
    title: "The moment",
    line: "Local time, the forecast when one was fetched, what the house is playing, and which personal tools this turn does not have. Nothing here is edited by hand.",
  },
  {
    title: "Routing guidance",
    line: "The matched expert's description and instructions, then the instructions of each capability the request matched.",
    edit: { label: "Home Assistant bee › Routing", to: "/hive/bees/home-assistant/routing" },
  },
  {
    title: "Presence and recall",
    line: "How long since you last spoke, anything left open, and memories of the past. Last of all, and only while Memory v2 is on.",
    edit: { label: "Settings › Memory", to: "/settings/memory" },
  },
];

export function HowRepliesWork() {
  return <Card title="How Biflok builds a reply" appliesTo="Whole household"
    description="Every reply is assembled from these layers, in this order. The later ones are read last, where the model weighs them most.">
    <ol className="event-list">{layers.map((layer, index) => <li key={layer.title}>
      <span className="event-kind">{index + 1}</span>
      <span><strong>{layer.title}</strong> · {layer.line}</span>
      {layer.edit ? <Link to={layer.edit.to}>{layer.edit.label}</Link> : <span className="event-time">No setting</span>}
    </li>)}</ol>
  </Card>;
}
