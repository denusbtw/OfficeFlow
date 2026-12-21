import { EventBuilder } from "../../pages/events/EventBuilder";
import { EventDetail } from "../../pages/events/EventDetail";
import { EventsList } from "../../pages/events/EventsList";
import { SeriesDetail, SeriesList } from "../../pages/events/Series";
import { Templates } from "../../pages/events/Templates";
import type { AppRoute } from "./types";

export const eventsRoutes: AppRoute[] = [
  { path: "/events", element: <EventsList />, title: "nav.events", module: "events", nav: { label: "nav.events" } },
  { path: "/events/new", element: <EventBuilder />, title: "page.newEvent", module: "events" },
  // Reached from the events page header, so they need no sidebar entry of their own.
  { path: "/events/series", element: <SeriesList />, title: "events.series", module: "events" },
  { path: "/events/series/:id", element: <SeriesDetail />, title: "events.series", module: "events" },
  { path: "/events/templates", element: <Templates />, title: "events.templates", module: "events" },
  { path: "/events/:id", element: <EventDetail />, title: "page.event", module: "events" },
];
