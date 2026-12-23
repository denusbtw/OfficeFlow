import { Account } from "../../pages/account/Account";
import { Activity } from "../../pages/activity/Activity";
import { Admin } from "../../pages/admin/Admin";
import { AcceptInvitation } from "../../pages/auth/AuthPages";
import { Dashboard } from "../../pages/Dashboard";
import { Integrations } from "../../pages/integrations/Integrations";
import type { Session } from "../session";
import type { AppRoute } from "./types";

const canAny = (perms: string[]) => (s: Session) => perms.some(s.can);

export const dashboardRoute: AppRoute = {
  path: "/", element: <Dashboard />, title: "nav.dashboard", nav: { label: "nav.dashboard" },
};

export const coreRoutes: AppRoute[] = [
  { path: "/activity", element: <Activity />, title: "nav.activity", nav: { label: "nav.activity" } },
  {
    path: "/admin", element: <Admin />, title: "nav.admin",
    nav: { label: "nav.admin", visible: canAny(["organization.manage", "users.invite", "users.assign_roles", "modules.configure"]) },
  },
  {
    path: "/integrations", element: <Integrations />, title: "nav.integrations",
    nav: {
      label: "nav.integrations",
      visible: canAny(["integrations.manage_webhooks", "integrations.manage_api_tokens",
        "integrations.manage_calendars", "integrations.manage_telegram", "outbox.operate"]),
    },
  },
  { path: "/account", element: <Account />, title: "nav.account" },
  { path: "/invite", element: <AcceptInvitation />, title: "page.invite" },
];
