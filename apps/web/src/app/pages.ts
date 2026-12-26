/** The pages, each loaded when its route is first opened. The web app and the Telegram Mini App share them. */
import { lazy, type ComponentType } from "react";

const page = <N extends string>(load: () => Promise<Record<N, ComponentType>>, name: N) =>
  lazy(() => load().then((module) => ({ default: module[name] })));

export const AcceptInvitation = page(() => import("../pages/auth/AuthPages"), "AcceptInvitation");
export const Account = page(() => import("../pages/account/Account"), "Account");
export const Activity = page(() => import("../pages/activity/Activity"), "Activity");
export const Admin = page(() => import("../pages/admin/Admin"), "Admin");
export const Assistant = page(() => import("../pages/ai/Assistant"), "Assistant");
export const Calendars = page(() => import("../pages/resources/Calendars"), "Calendars");
export const EventBuilder = page(() => import("../pages/events/EventBuilder"), "EventBuilder");
export const EventDetail = page(() => import("../pages/events/EventDetail"), "EventDetail");
export const EventsList = page(() => import("../pages/events/EventsList"), "EventsList");
export const Finance = page(() => import("../pages/finance/Finance"), "Finance");
export const FinanceRequestPage = page(() => import("../pages/finance/Request"), "FinanceRequestPage");
export const FindAndBook = page(() => import("../pages/resources/FindAndBook"), "FindAndBook");
export const FloorPlans = page(() => import("../pages/resources/FloorPlans"), "FloorPlans");
export const FoodList = page(() => import("../pages/food/Food"), "FoodList");
export const FoodSessionPage = page(() => import("../pages/food/Food"), "FoodSessionPage");
export const FoodVendors = page(() => import("../pages/food/Vendors"), "FoodVendors");
export const Integrations = page(() => import("../pages/integrations/Integrations"), "Integrations");
export const MyBookings = page(() => import("../pages/resources/MyBookings"), "MyBookings");
export const Resources = page(() => import("../pages/resources/Resources"), "Resources");
export const SeriesDetail = page(() => import("../pages/events/Series"), "SeriesDetail");
export const SeriesList = page(() => import("../pages/events/Series"), "SeriesList");
export const Templates = page(() => import("../pages/events/Templates"), "Templates");
