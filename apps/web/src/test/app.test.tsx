import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { ApiError, get, setOrganization } from "../api/client";
import { navRoutes } from "../app/routes";
import { zonedToIso } from "../app/time";
import { apiErrorMessage, enumLabel, translate, translateCount } from "../i18n";
import { domains as enDomains } from "../i18n/en";
import { domains as ukDomains } from "../i18n/uk";
import { ErrorBoundary } from "../ui/ErrorBoundary";
import { ADMIN, EMPLOYEE, signedIn } from "./fixtures";
import { renderApp, renderWith } from "./render";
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

  it("generates the complete organization slug until the user edits it", async () => {
    setOrganization(null);
    mockServer().on("GET /auth/me", { user: { id: "u", email: "a@b.c", full_name: "A" }, memberships: [] });
    renderApp();
    const name = await screen.findByLabelText("Organization name");
    const slug = screen.getByLabelText("Short name (URL)");
    await userEvent.type(name, "Acme Office");
    expect(slug).toHaveValue("acme-office");
    expect(screen.getByRole("button", { name: "Create", exact: true })).toBeEnabled();
    await userEvent.clear(slug);
    await userEvent.type(slug, "custom-office");
    await userEvent.type(name, " HQ");
    expect(slug).toHaveValue("custom-office");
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
  it("fills placeholders", () => {
    expect(translate("en", "common.page", { page: 2, pages: 5 })).toBe("Page 2 of 5");
  });

  it("picks the plural form of the language", () => {
    expect(translateCount("en", "count.items", 1)).toBe("1 item");
    expect(translateCount("en", "count.items", 5)).toBe("5 items");
    expect(translateCount("uk", "count.items", 1)).toBe("1 позиція");
    expect(translateCount("uk", "count.items", 3)).toBe("3 позиції");
    expect(translateCount("uk", "count.items", 11)).toBe("11 позицій");
  });

  it("translates server enums and error codes", () => {
    expect(enumLabel("PENDING_APPROVAL", "en")).toBe("pending approval");
    expect(enumLabel("PENDING_APPROVAL", "uk")).toBe("очікує погодження");
    expect(enumLabel("SOMETHING_NEW", "uk")).toBe("something new");
    const e = new ApiError(409, "booking_conflict", "Already booked");
    expect(apiErrorMessage(e, "en")).toBe("Already booked");
    expect(apiErrorMessage(e, "uk")).toBe("Ресурс уже заброньовано на цей час.");
    expect(apiErrorMessage(new ApiError(400, "brand_new_code", "Server text"), "uk")).toBe("Server text");
  });

  it.each(Object.keys(enDomains) as (keyof typeof enDomains)[])("keeps %s in parity", (domain) => {
    const en: Record<string, string> = enDomains[domain];
    const uk: Record<string, string> = ukDomains[domain];
    expect(Object.keys(uk).sort()).toEqual(Object.keys(en).sort());
    const placeholders = (s: string) => (s.match(/\{\w+\}/g) ?? []).sort();
    for (const key of Object.keys(en)) {
      expect(uk[key].trim(), key).not.toBe("");
      expect(placeholders(uk[key]), key).toEqual(placeholders(en[key]));
    }
  });

  it("never defines one key in two dictionaries", () => {
    const keys = Object.values(enDomains).flatMap((d) => Object.keys(d));
    expect(keys.length).toBe(new Set(keys).size);
  });

  it("switches the whole shell to Ukrainian and titles the page", async () => {
    signedIn(mockServer(), EMPLOYEE);
    renderApp("/activity");
    await userEvent.selectOptions(await screen.findByLabelText("Language"), "uk");
    expect(screen.getByRole("navigation", { name: "Головне меню" })).toBeInTheDocument();
    expect(document.title).toBe("Моя активність · OfficeFlow");
    expect(document.documentElement.lang).toBe("uk");
  });
});

describe("shell resilience", () => {
  it("contains a crashing page", () => {
    vi.spyOn(console, "error").mockImplementation(() => {});
    const Broken = (): never => {
      throw new Error("boom");
    };
    renderWith(<ErrorBoundary><Broken /></ErrorBoundary>);
    expect(screen.getByRole("alert")).toHaveTextContent("This page stopped working.");
  });

  it("treats a cleared date input as no value instead of throwing", () => {
    expect(zonedToIso("", "Europe/Kyiv")).toBe("");
    expect(zonedToIso("2026-12-21T15:00", "Europe/Kyiv")).toBe("2026-12-21T13:00:00.000Z");
  });

  it("follows the manifest order and hides modules without a web page", () => {
    expect(navRoutes(["food", "inventory", "events"]).map((r) => r.path).slice(0, 4)).toEqual(["/", "/food", "/events", "/assistant"]);
  });
});
