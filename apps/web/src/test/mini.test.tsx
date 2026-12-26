import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { deepLink } from "../mini/links";
import { MiniApp } from "../mini/Mini";
import { signedIn } from "./fixtures";
import { renderWith } from "./render";
import { error, mockServer, type MockServer } from "./server";

const AUTH = "POST /auth/telegram/mini-app";
const EMPTY = { items: [], total: 0, limit: 30, offset: 0 };
const session = { user: {}, csrf_token: "x", expires_at: "2030-01-01T00:00:00Z" };

function linked(server: MockServer = mockServer()) {
  return signedIn(server).on(AUTH, session).on("GET /events", EMPTY);
}

describe("Telegram Mini App", () => {
  it("asks to open it from Telegram when there is no initData", () => {
    mockServer();
    renderWith(<MiniApp initData={null} />);
    expect(screen.getByRole("alert")).toHaveTextContent("Open this app from the OfficeFlow bot");
  });

  it("signs in with initData and shows the sections", async () => {
    const server = linked();
    renderWith(<MiniApp initData="query_id=1&hash=abc" />);
    const nav = await screen.findByRole("navigation", { name: "Sections" });
    expect(within(nav).getAllByRole("button").map((b) => b.textContent)).toEqual(["Events", "Food", "Bookings", "Finance", "Inbox", "AI"]);
    await waitFor(() => expect(within(nav).getByRole("button", { name: "Events" })).toHaveAttribute("aria-current", "page"));
    expect(within(nav).getAllByRole("button").every((button) => button.querySelector("svg")?.getAttribute("aria-hidden") === "true")).toBe(true);
    expect(server.called("POST", "/auth/telegram/mini-app")[0].body).toEqual({ init_data: "query_id=1&hash=abc" });
    expect(await screen.findByRole("heading", { name: "Upcoming events" })).toBeInTheDocument();
  });

  it("explains an unlinked Telegram account", async () => {
    mockServer().on(AUTH, error(401, "telegram_not_linked"));
    renderWith(<MiniApp initData="query_id=1&hash=abc" />);
    expect(await screen.findByRole("alert")).toHaveTextContent(/not linked to OfficeFlow/);
  });

  it("keeps the existing session when a reload resends initData", async () => {
    linked().on(AUTH, error(401, "init_data_replayed"));
    renderWith(<MiniApp initData="query_id=1&hash=abc" />);
    expect(await screen.findByRole("navigation", { name: "Sections" })).toBeInTheDocument();
  });

  it("offers to retry after a server failure", async () => {
    let fail = true;
    linked().on(AUTH, () => (fail ? error(503, "unavailable") : session));
    renderWith(<MiniApp initData="query_id=1&hash=abc" />);
    const retry = await screen.findByRole("button", { name: "Try again" });
    fail = false;
    await userEvent.click(retry);
    expect(await screen.findByRole("navigation", { name: "Sections" })).toBeInTheDocument();
  });

  it("offers resource search and booking, and switches to Ukrainian", async () => {
    linked().on("GET /resources/availability", []).on("GET /resources", []).on("GET /bookings", EMPTY);
    renderWith(<MiniApp initData="query_id=1&hash=abc" />);
    await userEvent.click(await screen.findByRole("button", { name: "Bookings" }));
    expect(await screen.findByLabelText("Date")).toBeInTheDocument();
    await userEvent.selectOptions(screen.getByRole("combobox", { name: /language|мова/i }), "uk");
    await waitFor(() => expect(screen.getByRole("button", { name: "Бронювання" })).toBeInTheDocument());
  });

  it("hides sections of disabled modules", async () => {
    signedIn(mockServer(), undefined, { off: ["food", "booking", "finance"] }).on(AUTH, session).on("GET /events", EMPTY);
    renderWith(<MiniApp initData="query_id=1&hash=abc" />);
    const nav = await screen.findByRole("navigation", { name: "Sections" });
    expect(within(nav).queryByRole("button", { name: "Food" })).toBeNull();
    expect(within(nav).queryByRole("button", { name: "Bookings" })).toBeNull();
    expect(within(nav).queryByRole("button", { name: "Finance" })).toBeNull();
  });

  it("opens finance from Telegram's module navigation", async () => {
    const server = linked().on("GET /finance/requests", EMPTY);
    renderWith(<MiniApp initData="query_id=1&hash=abc" />);
    await userEvent.click(await screen.findByRole("button", { name: "Finance" }));
    expect(await screen.findByRole("heading", { name: "Finance" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Finance" })).toHaveAttribute("aria-current", "page");
    expect(screen.getByRole("button", { name: "Events" })).not.toHaveAttribute("aria-current");
    expect(screen.getByRole("main")).toHaveFocus();
    expect(screen.getByRole("tab", { name: "My requests" })).toHaveAttribute("aria-selected", "true");
    await waitFor(() => expect(server.called("GET", "/finance/requests")).toHaveLength(1));
    expect(server.called("POST", "/auth/telegram/mini-app")).toHaveLength(1);
  });

  it("shows real event and food details as accessible, full-row links", async () => {
    const eventId = "11111111-2222-4333-8444-555555555555";
    const foodId = "11111111-2222-4333-8444-555555555556";
    const when = new Date(Date.now() + 7 * 86400000).toISOString();
    linked()
      .on("GET /events", { ...EMPTY, total: 1, items: [{
        id: eventId, title: "Planning session", starts_at: when, ends_at: when,
        location_text: "Meeting room B", status: "SCHEDULED",
      }] })
      .on("GET /food/sessions", [{ id: foodId, title: "Team lunch", deadline_at: when, status: "OPEN" }]);
    renderWith(<MiniApp initData="query_id=1&hash=abc" />);
    const event = await screen.findByRole("link", { name: /Planning session/ });
    expect(event).toHaveAttribute("href", `/events/${eventId}`);
    expect(event).toHaveTextContent("Meeting room B");
    expect(event).toHaveTextContent(/scheduled/i);
    await userEvent.click(screen.getByRole("button", { name: "Food" }));
    const meal = await screen.findByRole("link", { name: /Team lunch/ });
    expect(meal).toHaveAttribute("href", `/food/${foodId}`);
    expect(meal).toHaveTextContent(/orders close/i);
    expect(meal).toHaveTextContent(/open/i);
    expect(screen.getByRole("button", { name: "Food" })).toHaveAttribute("aria-current", "page");
  });

  it("opens the event deep link in the signed-in Mini App and sends an RSVP", async () => {
    const id = "11111111-2222-4333-8444-555555555555";
    const future = (days: number) => new Date(Date.now() + days * 86400000).toISOString();
    const event = { id, organizer_user_id: "someone", department_id: null, template_id: null, template_version: null,
      category: "meeting", capabilities: ["rsvp"], requires_approval: false, title: "All hands", description: "",
      visibility: "ORGANIZATION", location_mode: "ONSITE", location_text: null, online_url: null,
      starts_at: future(7), ends_at: future(7.05), timezone: "Europe/Kyiv", capacity: 10, registration_deadline: null,
      status: "SCHEDULED", status_reason: null, series_id: null, occurrence_key: null, is_exception: false,
      version: 1, created_at: future(-1), updated_at: future(-1) };
    const server = linked()
      .on(`GET /events/${id}`, event)
      .on(`GET /events/${id}/participants`, { ...EMPTY, summary: { ACCEPTED: 0 } })
      .on(`POST /events/${id}/rsvp`, {});
    renderWith(<MiniApp initData="query_id=1&hash=abc" />, { route: deepLink(`event_${id}`)! });
    await userEvent.click(await screen.findByRole("button", { name: "Going" }));
    await waitFor(() => expect(server.called("POST", `/events/${id}/rsvp`)[0]?.body).toEqual({ status: "ACCEPTED" }));
    expect(server.called("POST", "/auth/telegram/mini-app")).toHaveLength(1);
    await userEvent.click(screen.getByRole("button", { name: /Back$/ }));
    expect(await screen.findByRole("heading", { name: "Upcoming events" })).toBeInTheDocument();
  });

  it("accepts only known deep links", () => {
    const id = "11111111-2222-4333-8444-555555555555";
    expect(deepLink(`event_${id}`)).toBe(`/events/${id}`);
    expect(deepLink(`finance_${id}`)).toBe(`/finance/${id}`);
    expect(deepLink("bookings")).toBe("/bookings");
    expect(deepLink("finance")).toBe("/finance");
    expect(deepLink("approvals")).toBe("/activity");
    expect(deepLink("ai")).toBe("/ai");
    for (const bad of ["event_../../admin", `admin_${id}`, `event_${id}_x`, "constructor", ""]) expect(deepLink(bad)).toBeNull();
  });
});
