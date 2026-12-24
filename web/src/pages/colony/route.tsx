// The mounted Colony route: the grid/table page plus its assignment detail drawer.
import { useState } from "react";
import type { Request } from "../../lib/api";
import type { Slot } from "../../lib/colony";
import { ColonyPage } from "./index";
import { SlotDetails } from "./details";

export type ColonyRouteProps = {
  request: Request;
  errors: (error: unknown) => void;
};

export function ColonyRoute({ request, errors }: ColonyRouteProps) {
  const [slot, setSlot] = useState<Slot | null>(null);
  return <>
    <ColonyPage request={request} errors={errors} onOpenSlot={setSlot} />
    {slot && <SlotDetails key={slot.mission_id + ":" + slot.assignment_id}
      request={request} errors={errors} slot={slot} onClose={() => setSlot(null)} />}
  </>;
}
