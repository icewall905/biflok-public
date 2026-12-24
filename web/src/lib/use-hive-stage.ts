// The stage's clock and flights: ticks each second while a bee is out, every 30 s otherwise, and
// hears runs start and finish as they happen instead of waiting for the next poll.
import { useEffect, useState } from "react";

import { applyRunEvent, pruneFlights, stage, type Flights } from "./hive-stage";
import { useHiveEvents } from "./hive-events";
import type { HiveBee } from "./hive-view";

export function useHiveStage(bees: readonly HiveBee[]) {
  const [now, setNow] = useState(() => Date.now());
  const [flights, setFlights] = useState<Flights>({});
  useHiveEvents(["run.started", "run.finished"], event => {
    const at = Date.now();
    setNow(at);
    setFlights(current => event.kind === "reset" ? {} : applyRunEvent(current, event.kind, event.data, at));
  });
  const places = stage(bees, flights, now);
  const busy = places.out.length > 0;
  useEffect(() => {
    const timer = window.setInterval(() => {
      const at = Date.now();
      setNow(at);
      setFlights(current => pruneFlights(current, at));
    }, busy ? 1_000 : 30_000);
    return () => window.clearInterval(timer);
  }, [busy]);
  return { places, now };
}
