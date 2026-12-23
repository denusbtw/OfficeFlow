import type { EventT } from "../../api/types";
import { useRefreshAreas } from "../../app/cache";

/** Everything an event carries along: the server moves, cancels or creates these with it. */
export const EVENT_AREAS = ["event", "events", "series", "bookings", "availability", "food", "finance"];

/** Call after any change to events or series; pass the event if the server returned its new state. */
export function useEventsChanged() {
  const refresh = useRefreshAreas();
  return (updated?: EventT) => refresh(EVENT_AREAS, updated && { key: ["event", updated.id], data: updated });
}
