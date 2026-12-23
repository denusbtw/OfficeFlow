import { useQueryClient } from "@tanstack/react-query";
import type { EventT } from "../../api/types";

/** Everything an event carries along: the server moves, cancels or creates these with it. */
const DEPENDENT = new Set(["event", "events", "series", "bookings", "availability", "food", "finance"]);

/** Call after any change to events or series; pass the event if the server returned its new state. */
export function useEventsChanged() {
  const qc = useQueryClient();
  return (updated?: EventT) => {
    if (updated) qc.setQueryData(["event", updated.id], updated);
    void qc.invalidateQueries({
      predicate: ({ queryKey: [area, id, ...rest] }) =>
        DEPENDENT.has(area as string) && !(updated && area === "event" && id === updated.id && !rest.length),
    });
  };
}
