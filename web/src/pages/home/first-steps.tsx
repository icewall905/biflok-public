// First steps: what a new installation still needs, in order, each with the page that connects and tests it.
import { Link } from "../../lib/router";
import { Badge, Button, Card } from "../../ui";
import { firstSteps } from "../../lib/first-steps";
import type { Probe } from "./shared";

export function FirstSteps({ probes, refresh }: {
  probes: Probe[] | null | undefined;
  refresh: (fresh?: boolean) => void;
}) {
  const steps = firstSteps(probes ?? []);
  // Gone once the essentials work; what is optional stays on the Services card.
  if (!steps.some(step => step.needed && step.state !== "up")) return null;
  return <Card title="First steps" className="home-card home-span-12"
    description="Connect these and Biflok can answer. Each page has its own test."
    actions={<Button variant="secondary" onClick={() => refresh(true)}>Check again</Button>}>
    <ol className="home-steps">
      {steps.map(step => <li key={step.id}>
        <Badge tone={step.state === "up" ? "ok" : step.state === "off" ? undefined : "warn"}>
          {step.state === "up" ? "Works" : step.state === "off" ? "Not set up" : "Needs attention"}</Badge>
        <span><strong>{step.label}</strong>{step.needed ? "" : " (optional)"}. {step.why}
          {step.detail && step.state !== "up" ? ` ${step.detail}` : ""}</span>
        {step.state !== "up" && <Link to={step.path}>Set up →</Link>}
      </li>)}
    </ol>
  </Card>;
}
