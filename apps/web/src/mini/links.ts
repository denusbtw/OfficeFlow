/** Deep links: the bot (or a t.me link) passes `startapp`, e.g. `event_<id>` or `bookings`. */
const SECTIONS: Record<string, string> = { events: "/events", food: "/food", bookings: "/bookings", activity: "/activity", approvals: "/activity", finance: "/finance", ai: "/ai" };
const OBJECTS: Record<string, string> = { event: "/events/", food: "/food/", finance: "/finance/" };
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

/** The route for a start parameter, or null. It is user-controlled, so only known shapes pass. */
export function deepLink(param: string | null | undefined): string | null {
  if (!param) return null;
  if (Object.hasOwn(SECTIONS, param)) return SECTIONS[param];
  const [kind, id, ...rest] = param.split("_");
  return !rest.length && Object.hasOwn(OBJECTS, kind) && UUID.test(id ?? "") ? OBJECTS[kind] + id : null;
}
