import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { checkContract, contractServer, page, uuid } from "./contract";
import { ADMIN, OTHER_ID, USER_ID, access, me, modules, org, signedIn } from "./fixtures";
import { renderApp } from "./render";
import { error, type Call } from "./server";

afterEach(() => {
  vi.unstubAllGlobals();
  localStorage.clear();
  checkContract();
});

const SALES = uuid(1);
const HR = uuid(2);
const departments = [{ id: SALES, name: "Sales", parent_id: null }, { id: HR, name: "Recruiting", parent_id: SALES }];
const taras = {
  membership_id: uuid(10), user_id: OTHER_ID, email: "taras@acme.test", full_name: "Taras", department_id: SALES, status: "ACTIVE",
  roles: [{ role: "employee", department_id: null }],
};

const admin = () => signedIn(contractServer(), ADMIN, { roles: ["org_admin"] }).on("GET /departments", departments);
const open = async (tab: string) => {
  renderApp("/admin");
  await userEvent.click(await screen.findByRole("tab", { name: tab }));
};
const dialog = async () => within(await screen.findByRole("dialog"));

describe("members and roles", () => {
  it("offers a department only to the role that has one", async () => {
    const server = admin().on("GET /organizations/current/members", page([taras]))
      .on("PUT /organizations/current/members/:id/roles", taras);
    await open("Members and roles");
    await userEvent.click(await screen.findByRole("button", { name: /Taras/ }));
    const d = await dialog();
    expect(d.getByLabelText("Role scope")).toBeDisabled();
    await userEvent.selectOptions(d.getByLabelText("Role"), "department_manager");
    expect(d.getByRole("button", { name: "Save" })).toBeDisabled();
    await userEvent.selectOptions(d.getByLabelText("Role scope"), SALES);
    await userEvent.selectOptions(d.getByLabelText("Role"), "event_organizer");
    await userEvent.click(d.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(server.called("PUT", `/organizations/current/members/${taras.membership_id}/roles`)[0]?.body)
      .toEqual({ assignments: [{ role: "event_organizer", department_id: null }] }));
  });

  it("shows the new department when the roles after it were refused", async () => {
    let department = SALES;
    admin().on("GET /organizations/current/members", () => page([{ ...taras, department_id: department }]))
      .on("PATCH /organizations/current/members/:id", () => { department = HR; return { ...taras, department_id: HR }; })
      .on("PUT /organizations/current/members/:id/roles", error(409, "last_org_admin"));
    await open("Members and roles");
    await userEvent.click(await screen.findByRole("button", { name: /Taras/ }));
    const d = await dialog();
    await userEvent.selectOptions(d.getByLabelText("Department"), HR);
    await userEvent.click(d.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(within(screen.getByRole("table", { hidden: true })).getByText("Recruiting")).toBeInTheDocument());
  });

  it("applies a change of one's own roles at once", async () => {
    let roles = ["org_admin"];
    const self = { ...taras, user_id: USER_ID, full_name: "Olena", roles: [{ role: "org_admin", department_id: null }] };
    const server = admin().on("GET /organizations/current/members", page([self]))
      .on("GET /organizations/current/my-access", () => access(roles.includes("org_admin") ? ADMIN : [], roles))
      .on("PUT /organizations/current/members/:id/roles", () => { roles = ["employee"]; return self; });
    await open("Members and roles");
    await userEvent.click(await screen.findByRole("button", { name: /Edit.*Olena|Olena/ }));
    const d = await dialog();
    await userEvent.selectOptions(d.getByLabelText("Role"), "employee");
    await userEvent.click(d.getByRole("button", { name: "Save" }));
    expect(await screen.findByText(/You do not have access/)).toBeInTheDocument();
    expect(server.called("GET", "/organizations/current/my-access").length).toBeGreaterThan(1);
  });

  it("deactivates after a confirmation and revokes sessions", async () => {
    const server = admin().on("GET /organizations/current/members", page([taras]))
      .on("PATCH /organizations/current/members/:id", { ...taras, status: "DEACTIVATED" })
      .on("POST /organizations/current/members/:id/revoke-sessions", {});
    await open("Members and roles");
    await userEvent.click(await screen.findByRole("button", { name: /Taras/ }));
    await userEvent.click((await dialog()).getByRole("button", { name: "Sign out everywhere" }));
    await waitFor(() => expect(server.called("POST", /revoke-sessions$/)).toHaveLength(1));
    await userEvent.click((await dialog()).getByRole("button", { name: "Deactivate" }));
    await userEvent.click((await dialog()).getByRole("button", { name: "Deactivate" }));
    await waitFor(() => expect(server.called("PATCH", /members/)[0]?.body).toEqual({ status: "DEACTIVATED" }));
  });
});

describe("departments", () => {
  it("adds, moves and removes a department", async () => {
    const server = admin().on("POST /departments", departments[0]).on("PATCH /departments/:id", departments[1])
      .on("DELETE /departments/:id", error(409, "department_in_use", "In use"));
    await open("Departments");
    await userEvent.type(await screen.findByLabelText("New department"), " Legal ");
    await userEvent.selectOptions(screen.getByLabelText("Parent department"), SALES);
    await userEvent.click(screen.getByRole("button", { name: "Add" }));
    expect(await screen.findByText("Department added")).toBeInTheDocument();
    expect(server.called("POST", "/departments")[0].body).toEqual({ name: "Legal", parent_id: SALES });

    await userEvent.click(screen.getByRole("button", { name: "Edit Recruiting" }));
    const d = await dialog();
    await userEvent.selectOptions(d.getByLabelText("Parent department"), "");
    await userEvent.click(d.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(server.called("PATCH", `/departments/${HR}`)[0]?.body).toEqual({ name: "Recruiting", parent_id: null }));

    await userEvent.click(screen.getByRole("button", { name: "Delete Sales" }));
    await userEvent.click((await dialog()).getByRole("button", { name: "Delete" }));
    await waitFor(() => expect(server.called("DELETE", `/departments/${SALES}`)).toHaveLength(1));
    expect(screen.getByRole("button", { name: "Edit Sales" })).toBeInTheDocument();
  });
});

describe("org units", () => {
  const office = { id: uuid(20), unit_type: "OFFICE", name: "Kyiv office", code: "KYV", parent_id: null, location: null, created_at: "2026-01-01T00:00:00Z" };

  it("creates a unit under a parent unit", async () => {
    const server = admin().on("GET /organizations/current/org-units", [office]).on("POST /organizations/current/org-units", office);
    await open("Org units");
    await userEvent.click(await screen.findByRole("button", { name: "New org unit" }));
    const d = await dialog();
    await userEvent.selectOptions(d.getByLabelText("Unit type"), "FLOOR");
    await userEvent.type(d.getByLabelText(/^Name/), "Third floor");
    await userEvent.selectOptions(d.getByLabelText("Parent unit"), office.id);
    await userEvent.click(d.getByRole("button", { name: "Add" }));
    await waitFor(() => expect(server.called("POST", "/organizations/current/org-units")[0]?.body)
      .toEqual({ unit_type: "FLOOR", name: "Third floor", code: null, location: null, parent_id: office.id }));
  });

  it("names every member, also one outside the loaded people list", async () => {
    const server = admin().on("GET /organizations/current/org-units", [office])
      .on("GET /organizations/current/members", page([taras], 200))
      .on("GET /organizations/current/org-units/:id/members", [
        { org_unit_id: office.id, user_id: uuid(99), full_name: "Zoriana", role_in_unit: "LEAD", created_at: "2026-01-01T00:00:00Z" },
      ])
      .on("POST /organizations/current/org-units/:id/members", {});
    await open("Org units");
    await userEvent.click(await screen.findByRole("button", { name: "Unit members" }));
    const d = await dialog();
    expect(await d.findByText("Zoriana")).toBeInTheDocument();
    await userEvent.selectOptions(d.getByLabelText("Add member to unit"), OTHER_ID);
    await userEvent.clear(d.getByLabelText("Role in unit"));
    expect(d.getByRole("button", { name: "Add" })).toBeDisabled();
    await userEvent.type(d.getByLabelText("Role in unit"), "LEAD");
    await userEvent.click(d.getByRole("button", { name: "Add" }));
    await waitFor(() => expect(server.called("POST", /org-units\/.+\/members$/)[0]?.body).toEqual({ user_id: OTHER_ID, role_in_unit: "LEAD" }));
  });

  it("deletes a unit after a confirmation", async () => {
    const server = admin().on("GET /organizations/current/org-units", [office]).on("DELETE /organizations/current/org-units/:id", error(409, "org_unit_has_children"));
    await open("Org units");
    await userEvent.click(await screen.findByRole("button", { name: "Delete" }));
    await userEvent.click((await dialog()).getByRole("button", { name: /Confirm|Delete/ }));
    await waitFor(() => expect(server.called("DELETE", `/organizations/current/org-units/${office.id}`)).toHaveLength(1));
  });
});

describe("organization settings", () => {
  it("saves and renames the organization in the switcher too", async () => {
    let name = "Acme";
    const second = { ...me.memberships[0], organization_id: uuid(50), organization_name: "Beta", membership_id: "m2" };
    const server = admin()
      .on("GET /auth/me", () => ({ ...me, memberships: [{ ...me.memberships[0], organization_name: name }, second] }))
      .on("GET /organizations/current", () => ({ ...org, name }))
      .on("PATCH /organizations/current", (c: Call) => { name = (c.body as { name: string }).name; return { ...org, name }; });
    await open("Organization");
    const field = await screen.findByLabelText(/^Organization name|^Name/);
    await userEvent.clear(field);
    await userEvent.type(field, "Acme Group");
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByRole("option", { name: "Acme Group" })).toBeInTheDocument();
    expect(server.called("PATCH", "/organizations/current")[0].body)
      .toEqual({ name: "Acme Group", timezone: "Europe/Kyiv", currency: "UAH", locale: "en" });
  });
});

describe("role matrix and audit", () => {
  it("lists the permissions of a role", async () => {
    admin().on("GET /roles", [{ role: "finance_approver", permissions: ["finance.approve"] }]);
    await open("Role permissions");
    expect(await screen.findByText("finance.approve")).toBeInTheDocument();
  });

  it("filters by an id that is not a UUID instead of showing the whole log", async () => {
    const event = {
      id: 1, actor_user_id: USER_ID, action: "module.configured", entity_type: "module", entity_id: "events",
      data: { enabled: true }, correlation_id: "c-1", created_at: "2026-05-01T09:00:00Z",
    };
    const server = admin().on("GET /audit-events", (c: Call) => page(c.query.get("entity_id") === "nothing" ? [] : [event]));
    await open("Audit log");
    expect(await screen.findByText("module.configured")).toBeInTheDocument();
    await userEvent.type(screen.getByLabelText("Entity type"), "module");
    await userEvent.type(screen.getByLabelText("Entity ID"), " events ");
    await waitFor(() => {
      const last = server.called("GET", "/audit-events").at(-1)!;
      expect(last.query.get("entity_id")).toBe("events");
      expect(last.query.get("entity_type")).toBe("module");
    });
    await userEvent.clear(screen.getByLabelText("Entity ID"));
    await userEvent.type(screen.getByLabelText("Entity ID"), "nothing");
    await waitFor(() => expect(screen.queryByText("module.configured")).not.toBeInTheDocument());
  });
});

describe("modules", () => {
  it("reports the new state in the language of the page", async () => {
    localStorage.setItem("officeflow.locale", "uk");
    admin().on("POST /modules/events/lifecycle", modules(["events"])[0]);
    renderApp("/admin");
    await userEvent.click(await screen.findByRole("tab", { name: "Модулі" }));
    await userEvent.click(await screen.findByRole("switch", { name: /Події/ }));
    await userEvent.click((await dialog()).getAllByRole("button").at(-1)!);
    expect(await screen.findByText(/Події.*вимкнено/)).toBeInTheDocument();
  });
});
