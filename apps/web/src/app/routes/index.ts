import { aiRoutes } from "./ai";
import { bookingRoutes } from "./booking";
import { coreRoutes, dashboardRoute } from "./core";
import { eventsRoutes } from "./events";
import { financeRoutes } from "./finance";
import { foodRoutes } from "./food";
import type { AppRoute } from "./types";

export type { AppRoute } from "./types";

/** A new module's web pages are registered here; the sidebar follows the manifest. */
const moduleRoutes: AppRoute[] = [...eventsRoutes, ...bookingRoutes, ...foodRoutes, ...financeRoutes];

export const routes: AppRoute[] = [dashboardRoute, ...moduleRoutes, ...aiRoutes, ...coreRoutes];

/** Sidebar entries: dashboard, then enabled modules in manifest order, then platform pages. */
export function navRoutes(enabledModules: string[]): AppRoute[] {
  return [
    dashboardRoute,
    ...enabledModules.flatMap((id) => moduleRoutes.filter((r) => r.module === id)),
    ...aiRoutes,
    ...coreRoutes,
  ].filter((r) => r.nav);
}
