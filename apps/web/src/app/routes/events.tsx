import { EventBuilder } from "../../pages/events/EventBuilder";
import { EventDetail } from "../../pages/events/EventDetail";
import { EventsList } from "../../pages/events/EventsList";
import type { AppRoute } from "./types";

export const eventsRoutes: AppRoute[] = [
  { path: "/events", element: <EventsList />, title: "nav.events", module: "events", nav: { label: "nav.events" } },
  { path: "/events/new", element: <EventBuilder />, title: "page.newEvent", module: "events" },
  { path: "/events/:id", element: <EventDetail />, title: "page.event", module: "events" },
];
