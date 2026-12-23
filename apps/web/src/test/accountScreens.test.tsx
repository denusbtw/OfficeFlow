import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { checkContract, contractServer, page, uuid } from "./contract";
import { ADMIN, ORG_ID, me, org, signedIn } from "./fixtures";
import { renderApp } from "./render";
import { error, type Call } from "./server";

afterEach(() => {
  vi.unstubAllGlobals();
  localStorage.clear();
  checkContract();
});

const BETA = uuid(1);
const membership = (id: string, name: string) => ({
  organization_id: id, organization_name: name, organization_slug: name.toLowerCase(), membership_id: `m-${name}`, roles: [],
});
const profile = () => signedIn(contractServer()).on("GET /auth/me/preferences", { email_notifications: true });

describe("invitation of a member of another organization", () => {
  it("opens the new organization after the invitation is accepted", async () => {
    let joined = false;
    const inOrg = (c: Call) => (c.headers["X-Organization-Id"] === BETA ? { ...org, id: BETA, name: "Beta" } : org);
    const server = signedIn(contractServer())
      .on("GET /auth/me", () => ({ ...me, memberships: [membership(ORG_ID, "Acme"), ...(joined ? [membership(BETA, "Beta")] : [])] }))
      .on("GET /organizations/current", inOrg)
      .on("POST /invitations/accept", (c: Call) => {
        if ((c.body as { token: string }).token !== "right-token-123") return error(422, "invalid_invitation", "The code is wrong");
        joined = true;
        return { ...org, id: BETA, name: "Beta" };
      });
    renderApp("/invite?token=wrong-token-123");
    const field = await screen.findByLabelText("Invitation code");
    await userEvent.click(screen.getByRole("button", { name: "Join organization" }));
    expect(await screen.findByRole("alert")).toBeInTheDocument();
    await userEvent.clear(field);
    await userEvent.type(field, " right-token-123 ");
    await userEvent.click(screen.getByRole("button", { name: "Join organization" }));
    expect(await screen.findByText("Beta", { selector: "p" })).toBeInTheDocument();
    expect(screen.getByRole("combobox", { name: /organization/i })).toHaveValue(BETA);
    // Not the last call of all: the preferences are asked for without an organization, at any moment.
    expect(server.called("GET", "/organizations/current").at(-1)!.headers["X-Organization-Id"]).toBe(BETA);
  });
});

describe("the first steps of a new person", () => {
  it("signs up, signs in and returns to the invitation", async () => {
    let signedInNow = false;
    const server = contractServer()
      .on("GET /auth/me", () => (signedInNow ? { ...me, memberships: [] } : error(401, "unauthenticated")))
      .on("POST /auth/signup", me.user).on("POST /auth/login", () => { signedInNow = true; return { user: me.user }; });
    renderApp("/signup?token=invite-token-1");
    await userEvent.type(await screen.findByLabelText(/^Full name/), "Olena");
    await userEvent.type(screen.getByLabelText(/^Work e-mail/), "olena@acme.test");
    await userEvent.type(screen.getByLabelText(/^Password/), "short");
    expect(screen.getByRole("button", { name: "Create account" })).toBeDisabled();
    await userEvent.type(screen.getByLabelText(/^Password/), " but longer now");
    await userEvent.click(screen.getByRole("button", { name: "Create account" }));
    expect(await screen.findByLabelText("Invitation code")).toHaveValue("invite-token-1");
    expect(server.called("POST", "/auth/signup")[0].body)
      .toEqual({ full_name: "Olena", email: "olena@acme.test", password: "short but longer now" });
  });

  it("creates an organization, and lets a person without one sign out", async () => {
    let memberships: unknown[] = [];
    const server = signedIn(contractServer()).on("GET /auth/me", () => ({ ...me, memberships }))
      .on("POST /organizations", (c: Call) => {
        if ((c.body as { slug: string }).slug === "acme") return error(409, "slug_taken", "Taken");
        memberships = [membership(ORG_ID, "Acme")];
        return org;
      });
    renderApp("/");
    await userEvent.type(await screen.findByLabelText(/^Organization name/), "Acme");
    await userEvent.click(screen.getByRole("button", { name: "Create" }));
    expect(await screen.findByRole("alert")).toBeInTheDocument();
    await userEvent.type(screen.getByLabelText(/address|slug|short name/i), "-ua");
    await userEvent.click(screen.getByRole("button", { name: "Create" }));
    expect(await screen.findByRole("heading", { name: "Dashboard" })).toBeInTheDocument();
    expect(server.called("POST", "/organizations")[1].body)
      .toEqual({ name: "Acme", slug: "acme-ua", timezone: "Europe/Kyiv", currency: "UAH", locale: "en" });
  });

  it("joins with a code, or leaves", async () => {
    let memberships: unknown[] = [];
    let out = false;
    const server = signedIn(contractServer())
      .on("GET /auth/me", () => (out ? error(401, "unauthenticated") : { ...me, memberships }))
      .on("POST /auth/logout", () => { out = true; return { status: 204 }; })
      .on("POST /invitations/accept", error(422, "invalid_invitation"));
    renderApp("/");
    await userEvent.type(await screen.findByLabelText("Invitation code"), "some-token-123");
    await userEvent.click(screen.getByRole("button", { name: "Join organization" }));
    expect(await screen.findByRole("alert")).toBeInTheDocument();
    expect(server.called("POST", "/invitations/accept")[0].body).toEqual({ token: "some-token-123" });
    await userEvent.click(screen.getByRole("button", { name: "Sign out" }));
    expect(await screen.findByRole("button", { name: "Sign in" })).toBeInTheDocument();
    memberships = [];
  });
});

describe("account", () => {
  it("shows a confirmed inactive profile without asking to relink", async () => {
    profile().on("GET /me/telegram", { enabled: true, profile_switch_available: true,
      bot_username: "office_bot", linked: { active_profile: false, telegram_user_id: 1,
      username: null, first_name: null, notifications_enabled: true, blocked: false,
      linked_at: "2026-05-01T09:00:00Z" }, pending: null });
    renderApp("/account");
    expect(await screen.findByText(/Verified profile, not active.*\/profiles/)).toBeInTheDocument();
    expect(screen.queryByRole("button", {name:/Link Telegram/})).not.toBeInTheDocument();
  });

  it("links Telegram: opens a link, confirms who opened it, then changes and removes the link", async () => {
    let status: Record<string, unknown> = { enabled: true, bot_username: "office_bot", linked: null, pending: null };
    const linked = (on: boolean) => ({
      ...status, pending: null,
      linked: { telegram_user_id: 1, username: "olena", first_name: "Olena", notifications_enabled: on, blocked: true, linked_at: "2026-05-01T09:00:00Z" },
    });
    const server = profile().on("GET /me/telegram", () => status)
      .on("POST /me/telegram/link-code", { deep_link: "https://t.me/office_bot?start=abc", expires_at: "2026-05-01T09:10:00Z" })
      .on("POST /me/telegram/confirm", () => (status = linked(true)))
      .on("PATCH /me/telegram", (c: Call) => (status = linked((c.body as { notifications_enabled: boolean }).notifications_enabled)))
      .on("DELETE /me/telegram", () => { status = { ...status, linked: null }; return { status: 204 }; });
    renderApp("/account");
    await userEvent.click(await screen.findByRole("button", { name: /Link Telegram/ }));
    expect(await screen.findByRole("link", { name: /t\.me/ })).toHaveAttribute("href", "https://t.me/office_bot?start=abc");
    status = { ...status, pending: { username: "olena", first_name: "Olena", claimed_at: "2026-05-01T09:01:00Z" } };
    await userEvent.click(screen.getByRole("button", { name: "Refresh" }));
    expect(await screen.findByText(/@olena opened your link/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Yes, link this account" }));
    expect(await screen.findByText(/The bot cannot reach you/)).toBeInTheDocument();
    await userEvent.click(screen.getByLabelText("Send me notifications in Telegram"));
    await waitFor(() => expect(screen.getByLabelText("Send me notifications in Telegram")).not.toBeChecked());
    expect(server.called("PATCH", "/me/telegram")[0].body).toEqual({ notifications_enabled: false });
    await userEvent.click(screen.getByRole("button", { name: "Unlink" }));
    await userEvent.click(within(await screen.findByRole("dialog")).getByRole("button", { name: /Confirm|Unlink/ }));
    expect(await screen.findByRole("button", { name: /Link Telegram/ })).toBeInTheDocument();
  });

  it("signs out everywhere without calling it an expired session", async () => {
    let out = false;
    const server = profile().on("GET /me/telegram", { enabled: false, bot_username: null, linked: null, pending: null })
      .on("GET /auth/me", () => (out ? error(401, "unauthenticated") : me))
      .on("POST /auth/logout-all", () => { out = true; return { status: 204 }; });
    renderApp("/account");
    expect(await screen.findByText(/Telegram is not configured/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Sign out all devices" }));
    await userEvent.click(within(await screen.findByRole("dialog")).getByRole("button", { name: /Confirm|Sign out/ }));
    expect(await screen.findByRole("button", { name: "Sign in" })).toBeInTheDocument();
    expect(server.called("POST", "/auth/logout-all")).toHaveLength(1);
    expect(screen.queryByText(/Your session has expired/)).not.toBeInTheDocument();
  });
});

describe("dashboard", () => {
  const day = 24 * 3600_000;
  const at = (n: number) => new Date(Date.now() + n * day).toISOString();
  const event = (n: number, status: string) => ({ id: uuid(n), title: `Event ${n}`, status, starts_at: at(n), ends_at: at(n + 0.1) });
  const booking = (n: number, status: string) => ({ id: uuid(n), resource_id: uuid(90), status, starts_at: at(1), ends_at: at(1.1) });
  const card = async (title: string) => within((await screen.findByRole("heading", { name: title })).closest("section, .card") as HTMLElement);

  it("does not call a cancelled event or booking upcoming", async () => {
    signedIn(contractServer()).on("GET /events", page([event(1, "CANCELLED"), event(2, "SCHEDULED"), event(3, "DRAFT")]))
      .on("GET /bookings", page([booking(1, "CANCELLED"), booking(2, "CONFIRMED")]))
      .on("GET /resources", [{ id: uuid(90), name: "Blue room" }]);
    renderApp("/");
    const events = await card("Upcoming events");
    expect(await events.findByText("Event 2")).toBeInTheDocument();
    expect(events.getByText("Event 3")).toBeInTheDocument();
    expect(events.queryByText("Event 1")).not.toBeInTheDocument();
    expect(await screen.findAllByText("Blue room")).toHaveLength(1);
    const kpi = (name: RegExp) => screen.getAllByRole("link", { name }).find((x) => x.className === "kpi-card");
    expect(kpi(/events/i)?.querySelector(".kpi-value")?.textContent).toBe("2");
    expect(kpi(/bookings/i)?.querySelector(".kpi-value")?.textContent).toBe("1");
  });

  it("gives an administrator the state of the week, money and integrations", async () => {
    const server = signedIn(contractServer(), [...ADMIN, "integrations.manage_calendars"], { roles: ["org_admin"] })
      .on("GET /events", (c: Call) => page(c.query.get("status") === "SCHEDULED" ? [event(2, "SCHEDULED")] : []))
      .on("GET /events/:id/participants", { ...page([]), summary: { ACCEPTED: 4, DECLINED: 1, INVITED: 2, TENTATIVE: 1 } })
      .on("GET /resources", [{ id: uuid(90), name: "Blue room" }])
      .on("GET /bookings", (c: Call) => (c.query.get("mine") ? page([]) : {
        items: [{ ...booking(Number(c.query.get("offset") ?? 0) + 1, "CONFIRMED"), starts_at: "2026-05-01T09:00:00Z", ends_at: "2026-05-01T10:30:00Z" }],
        total: 2, limit: 200, offset: 0,
      }))
      .on("GET /finance/requests", page([{ id: uuid(5), title: "Projector", estimated_amount_minor: 125000, currency: "UAH" }]))
      .on("GET /finance/reports/budgets", [{ id: uuid(6), name: "Marketing", used_minor: 5000, limit_minor: 10000, currency: "UAH", utilization_percent: 50 }])
      .on("GET /finance/reports/summary", [{ key: "APPROVED", currency: "UAH", requests: 3, estimated_minor: 100, approved_minor: 100, actual_minor: 0 }])
      .on("GET /webhooks", [{ id: uuid(7), active: true }, { id: uuid(8), active: false }])
      .on("GET /outbox/deliveries", { ...page([]), total: 7 }).on("GET /calendar-sync-issues", error(500, "internal_error"))
      .on("GET /notifications", page([])).on("GET /food/sessions", []);
    renderApp("/");
    const use = await card("Resource use this week");
    expect(await use.findByText("2")).toBeInTheDocument(); // both pages of bookings
    expect(use.getByText("3")).toBeInTheDocument(); // hours
    const turnout = await card("Attendance (published events)");
    expect(await turnout.findByText("4")).toBeInTheDocument();
    expect(turnout.getByText("3")).toBeInTheDocument(); // invited and tentative
    expect(await screen.findByRole("meter", { name: /Marketing/ })).toHaveAttribute("aria-valuenow", "50");
    expect((await card("Integration health")).getByRole("alert")).toBeInTheDocument();
    expect(server.called("GET", "/bookings").some((c) => c.query.get("offset") === "1")).toBe(true);
  });
});
