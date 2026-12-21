import { Resources } from "../../pages/resources/Resources";
import type { AppRoute } from "./types";

export const bookingRoutes: AppRoute[] = [
  { path: "/resources", element: <Resources />, title: "nav.resources", module: "booking", nav: { label: "nav.resources" } },
];
