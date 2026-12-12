import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { get, setOrganization } from "../api/client";
import { translate } from "../i18n";
import { ADMIN, EMPLOYEE, signedIn } from "./fixtures";
import { renderApp } from "./render";
import { error, mockServer } from "./server";

const nav = async () => within(await screen.findByRole("navigation", { name: "Main" }));

describe("authentication", () => {
  it("shows the sign-in form to anonymous visitors and signs in", async () => {
    setOrganization(null);
    let signedInNow = false;
    const server = mockServer()
      .on("GET /auth/me", () => (signedInNow ? { user: { id: "u", email: "a@b.c", full_name: "A" }, memberships: [] } : error(401, "not_authenticated")))
      .on("POST /auth/login", () => { signedInNow = true; return { user: {}, csrf_token: "x", expires_at: "2030-01-01T00:00:00Z" }; });
    renderApp();
    await userEvent.type(await screen.findByLabelText("Work e-mail"), "a@b.c");
    await userEvent.type(screen.getByLabelText("Password"), "correct-horse-battery");
    await userEvent.click(screen.getByRole("button", { name: "Sign in" }));
    expect(server.called("POST", "/auth/login")[0].body).toEqual({ email: "a@b.c", password: "correct-horse-battery" });
    // No membership yet: the organization setup screen follows.
    expect(await screen.findByText("Set up your organization")).toBeInTheDocument();
  });

  it("shows the session-expired notice after a 401 on a signed-in session", async () => {
    const server = signedIn(mockServer()).on("GET /events", error(401, "not_authenticated"));
    renderApp();
    await nav();
    server.on("GET /auth/me", error(401, "not_authenticated"));
    await get("events").catch(() => undefined);
    expect(await screen.findByText(translate("en", "auth.expired"))).toBeInTheDocument();
  });
});

describe("navigation by permissions and modules", () => {
  it("hides administration and integrations from an employee", async () => {
    signedIn(mockServer(), EMPLOYEE);
    renderApp();
    const n = await nav();
    for (const label of ["Dashboard", "Events", "Resources", "Food orders", "Finance", "AI assistant", "My activity"]) {
      expect(n.getByRole("link", { name: label })).toBeInTheDocument();
    }
    expect(n.queryByRole("link", { name: "Administration" })).toBeNull();
    expect(n.queryByRole("link", { name: "Integration status" })).toBeNull();
  });

  it("shows administration and integrations to an admin", async () => {
    signedIn(mockServer(), ADMIN, { roles: ["org_admin"] });
    renderApp();
    const n = await nav();
    expect(n.getByRole("link", { name: "Administration" })).toBeInTheDocument();
    expect(n.getByRole("link", { name: "Integration status" })).toBeInTheDocument();
  });

  it("hides a disabled module and explains it on its route", async () => {
    signedIn(mockServer(), EMPLOYEE, { off: ["food"] });
    renderApp("/food");
    const n = await nav();
    expect(n.queryByRole("link", { name: "Food orders" })).toBeNull();
    expect(screen.getByText(translate("en", "state.moduleOff"))).toBeInTheDocument();
  });

  it("shows the forbidden state when the server answers 403", async () => {
    signedIn(mockServer(), EMPLOYEE).on("GET /events", error(403, "permission_denied"));
    renderApp("/events");
    expect(await screen.findByText(translate("en", "state.forbidden"))).toBeInTheDocument();
  });
});

describe("role dashboards", () => {
  it("shows finance and admin sections only to roles that have them", async () => {
    signedIn(mockServer(), ADMIN, { roles: ["org_admin", "finance_approver"] });
    renderApp();
    expect(await screen.findByRole("heading", { name: "Expense approvals waiting for you" })).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Integration health" })).toBeInTheDocument();
  });

  it("keeps an employee dashboard to personal sections", async () => {
    signedIn(mockServer(), EMPLOYEE);
    renderApp();
    expect(await screen.findByRole("heading", { name: "Upcoming events" })).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "Expense approvals waiting for you" })).toBeNull();
    expect(screen.queryByRole("heading", { name: "Integration health" })).toBeNull();
  });
});

describe("i18n", () => {
  it("falls back to English for keys missing in Ukrainian", () => {
    expect(translate("uk", "nav.events")).not.toBe("");
    expect(translate("en", "common.page", { page: 2, pages: 5 })).toBe("Page 2 of 5");
  });
});

