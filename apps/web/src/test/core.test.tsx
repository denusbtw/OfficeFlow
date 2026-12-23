import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { ADMIN, EMPLOYEE, OTHER_ID, modules, signedIn } from "./fixtures";
import { renderApp } from "./render";
import { mockServer } from "./server";

const member = {
  membership_id: "m2", user_id: OTHER_ID, email: "bo@acme.test", full_name: "Bo", department_id: null,
  status: "ACTIVE", roles: [{ role: "employee", department_id: null }],
};
const page = (items: unknown[]) => ({ items, total: items.length, limit: 25, offset: 0 });
const admin = () => signedIn(mockServer(), ADMIN, { roles: ["org_admin"] }).on("GET /departments", []);

describe("member offboarding", () => {
  it("asks before deactivating a member", async () => {
    const server = admin()
      .on("GET /organizations/current/members", page([member]))
      .on("PATCH /organizations/current/members/m2", { ...member, status: "DEACTIVATED" });
    renderApp("/admin");
    await userEvent.click(await screen.findByRole("tab", { name: "Members and roles" }));
    await userEvent.click(await screen.findByRole("button", { name: "Edit Bo" }));
    await userEvent.click(screen.getByRole("button", { name: "Deactivate" }));
    expect(screen.getByText(/revokes all active sessions|revokes approval delegations/)).toBeInTheDocument();
    expect(server.called("PATCH", "/organizations/current/members/m2")).toHaveLength(0);
    await userEvent.click(screen.getByRole("button", { name: "Deactivate" }));
    await waitFor(() => expect(server.called("PATCH", "/organizations/current/members/m2")[0]?.body).toEqual({ status: "DEACTIVATED" }));
  });
});

describe("invitations", () => {
  it("lists pending invitations and requires a department for a department manager", async () => {
    const server = admin()
      .on("GET /organizations/current/invitations", [
        { id: "i1", email: "new@acme.test", status: "PENDING", expires_at: "2030-01-01T00:00:00Z" },
      ])
      .on("POST /organizations/current/invitations/i1/revoke", {});
    renderApp("/admin");
    await userEvent.click(await screen.findByRole("tab", { name: "Invitations" }));
    expect(await screen.findByText("new@acme.test")).toBeInTheDocument();
    await userEvent.type(screen.getByLabelText(/E-mail/), "x@acme.test");
    await userEvent.selectOptions(screen.getByLabelText("Role"), "department_manager");
    expect(screen.getByRole("button", { name: "Invite" })).toBeDisabled();
    await userEvent.click(screen.getByRole("button", { name: "Revoke" }));
    const revoke = screen.getAllByRole("button", { name: "Revoke" });
    await userEvent.click(revoke[revoke.length - 1]);
    await waitFor(() => expect(server.called("POST", "/organizations/current/invitations/i1/revoke")).toHaveLength(1));
  });
});

describe("module lifecycle", () => {
  it("confirms uninstall and sends confirm=true", async () => {
    const server = admin().on("POST /modules/food/lifecycle", { ...modules()[2], enabled: false, lifecycle_state: "UNINSTALLED" });
    renderApp("/admin");
    await userEvent.click(await screen.findByRole("tab", { name: "Modules" }));
    const buttons = await screen.findAllByRole("button", { name: "Uninstall" });
    await userEvent.click(buttons[2]);
    const again = screen.getAllByRole("button", { name: "Uninstall" });
    await userEvent.click(again[again.length - 1]);
    await waitFor(() => expect(server.called("POST", "/modules/food/lifecycle")[0]?.body)
      .toEqual({ lifecycle_state: "UNINSTALLED", confirm: true }));
  });
});

describe("account", () => {
  it("saves the e-mail notification preference", async () => {
    const server = signedIn(mockServer(), EMPLOYEE)
      .on("GET /auth/me/preferences", { email_notifications: true })
      .on("PATCH /auth/me/preferences", { email_notifications: false })
      .on("GET /me/telegram", { enabled: false, bot_username: null, linked: null, pending: null });
    renderApp("/account");
    await userEvent.click(await screen.findByLabelText("Send me notifications by e-mail"));
    await waitFor(() => expect(server.called("PATCH", "/auth/me/preferences")[0]?.body).toEqual({ email_notifications: false }));
  });
});
