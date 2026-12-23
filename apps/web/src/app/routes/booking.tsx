import { Calendars } from "../../pages/resources/Calendars";
import { FloorPlans } from "../../pages/resources/FloorPlans";
import { Resources } from "../../pages/resources/Resources";
import type { Session } from "../session";
import type { AppRoute } from "./types";

const manage = (s: Session) => s.can("bookings.manage_resources");
const calendars = (s: Session) => s.can("integrations.manage_calendars");

export const bookingRoutes: AppRoute[] = [
  { path: "/resources", element: <Resources />, title: "nav.resources", module: "booking", nav: { label: "nav.resources" } },
  { path: "/resources/floor-plans", element: <FloorPlans />, title: "resources.floorPlans", module: "booking", nav: { label: "resources.floorPlans", visible: manage } },
  { path: "/resources/calendars", element: <Calendars />, title: "resources.calendars", module: "booking", nav: { label: "resources.calendars", visible: calendars } },
];
