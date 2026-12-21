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
    expect(within(nav).getAllByRole("button").map((b) => b.textContent)).toEqual(["Events", "Food", "Bookings", "Inbox", "AI"]);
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
    signedIn(mockServer(), undefined, { off: ["food", "booking"] }).on(AUTH, session).on("GET /events", EMPTY);
    renderWith(<MiniApp initData="query_id=1&hash=abc" />);
    const nav = await screen.findByRole("navigation", { name: "Sections" });
    expect(within(nav).queryByRole("button", { name: "Food" })).toBeNull();
    expect(within(nav).queryByRole("button", { name: "Bookings" })).toBeNull();
  });

  it("accepts only known deep links", () => {
    const id = "11111111-2222-4333-8444-555555555555";
    expect(deepLink(`event_${id}`)).toBe(`/events/${id}`);
    expect(deepLink(`finance_${id}`)).toBe(`/finance/${id}`);
    expect(deepLink("bookings")).toBe("/bookings");
    for (const bad of ["event_../../admin", `admin_${id}`, `event_${id}_x`, "constructor", ""]) expect(deepLink(bad)).toBeNull();
  });
});
