// Health strip: model slot use, service probes and the release, linking to the Monitoring pages
// (UP-62). It reads the same `/workbench/overview` Home uses, on Home's 30 s cadence.
import type { Request } from "../../lib/api";
import { Link } from "../../lib/router";
import { useOverview, type WorkbenchOverview } from "../home/shared";

export function HealthStrip({ request, errors }: { request: Request; errors: (error: unknown) => void }) {
  const overview = useOverview<WorkbenchOverview>(request, "/workbench/overview", { onAuth: errors });
  const data = overview.data;
  if (overview.denied) return null;
  const probes = data?.services ?? [];
  const down = probes.filter(probe => probe.state === "down" || probe.state === "degraded");
  const slots = data?.now?.llm_slots ?? [];

  return <section className="hive-health" aria-label="System health">
    <Link to="/monitor/status" className={`hive-health-item ${down.length ? "attention" : ""}`}>
      <span className={`hive-dot ${!data ? "" : down.length ? "bad" : "ok"}`} aria-hidden="true" />
      <span>{!data ? (overview.failed ? "Health unavailable" : "Checking services…")
        : down.length ? `${down.length} ${down.length === 1 ? "service needs" : "services need"} attention: ${down.map(probe => probe.label).join(", ")}`
          : `All ${probes.filter(probe => probe.state !== "off").length} services up`}</span>
    </Link>
    {slots.map(slot => <Link key={slot.backend} to="/monitor/performance" className="hive-health-item">
      <span className="hive-health-label">{slot.backend}</span>
      <span className="hive-meter" role="meter" aria-valuemin={0} aria-valuemax={slot.max} aria-valuenow={slot.used}
        aria-label={`${slot.backend} model slots in use`}>
        <span style={{ width: `${slot.max ? Math.min(100, (slot.used / slot.max) * 100) : 0}%` }} />
      </span>
      <span>{slot.used}/{slot.max}</span>
    </Link>)}
    {data?.now && <Link to="/monitor/queue" className="hive-health-item">
      <span>{data.now.jobs_due_next_hour} jobs due this hour</span>
    </Link>}
    {data?.release && <span className="hive-health-item hive-health-release">Release {data.release}</span>}
  </section>;
}
