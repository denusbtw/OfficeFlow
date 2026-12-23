import { setOrganization } from "../api/client";
import type { Access, Me, Module, Organization } from "../api/types";
import type { MockServer } from "./server";

export const ORG_ID = "00000000-0000-4000-8000-000000000001";
export const USER_ID = "00000000-0000-4000-8000-0000000000aa";
export const OTHER_ID = "00000000-0000-4000-8000-0000000000bb";

export const org: Organization = {
  id: ORG_ID, name: "Acme", slug: "acme", timezone: "Europe/Kyiv", currency: "UAH", locale: "en", status: "ACTIVE",
  created_at: "2026-01-01T00:00:00Z",
};

export const me: Me = {
  is_platform_operator: false,
  user: { id: USER_ID, email: "olena@acme.test", full_name: "Olena" },
  memberships: [{ organization_id: ORG_ID, organization_name: "Acme", organization_slug: "acme", membership_id: "m1", roles: [] }],
};

export const EMPLOYEE = ["events.create", "bookings.create", "finance.create_request", "food.create_session", "ai.use_tools"];
export const ADMIN = [...EMPLOYEE, "organization.manage", "users.invite", "users.assign_roles", "modules.configure",
  "events.approve", "events.view_organization", "finance.approve", "finance.view_reports", "outbox.operate",
  "integrations.manage_webhooks", "integrations.manage_api_tokens", "bookings.manage_resources"];

export function access(perms: string[], roles = ["employee"]): Access {
  return {
    user_id: USER_ID, organization_id: ORG_ID, timezone: "Europe/Kyiv", currency: "UAH", membership_kind: "HUMAN",
    department_id: null, roles: roles.map((role) => ({ role, department_id: null })), organization_permissions: perms,
    department_permissions: [], is_token: false,
  } as unknown as Access;
}

export function modules(off: string[] = []): Module[] {
  return ["events", "booking", "food", "finance"].map((id) => ({
    id,
    version: "1.0",
    description: id,
    enabled: !off.includes(id),
    lifecycle_state: off.includes(id) ? "DISABLED" : "ENABLED",
    depends_on: [],
    capabilities: [],
    permissions: [],
    settings: {},
    settings_schema: {},
    business_events: [],
    frontend_routes: [],
    ai_tools: [],
  }));
}

/** Registers a signed-in session; tests add the routes the page under test needs. */
export function signedIn(server: MockServer, perms = EMPLOYEE, opts: { roles?: string[]; off?: string[] } = {}) {
  setOrganization(ORG_ID);
  server
    .on("GET /auth/me", me)
    .on("GET /organizations/current", org)
    .on("GET /organizations/current/my-access", access(perms, opts.roles))
    .on("GET /modules", modules(opts.off));
  return server;
}
