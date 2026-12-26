import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ADMIN, EMPLOYEE, signedIn } from "./fixtures";
import { renderApp } from "./render";
import { error, mockServer } from "./server";

afterEach(() => {
  vi.unstubAllGlobals();
  localStorage.clear();
});

const room = {
  id: "r1", resource_type: "ROOM", name: "Blue room", description: "", location: null, capacity: 8,
  max_booking_minutes: 240, status: "ACTIVE", calendar_mode: "INTERNAL", calendar_connection_id: null,
  external_calendar_id: null, last_pulled_at: null, min_priority: 0,
};

describe("resources", () => {
  it("sends the minimum priority as the number the API takes", async () => {
    const server = signedIn(mockServer(), ADMIN).on("GET /resources", []).on("GET /floor-plans", [])
      .on("GET /resources/availability", []).on("POST /resources", room);
    renderApp("/resources");
    await userEvent.click(await screen.findByRole("tab", { name: "Catalog" }));
    await userEvent.click(await screen.findByRole("button", { name: "Add resource" }));
    const dialog = within(await screen.findByRole("dialog"));
    await userEvent.type(dialog.getByLabelText(/^Name/), "Blue room");
    await userEvent.click(dialog.getByRole("button", { name: "Add" }));
    await waitFor(() => expect(server.called("POST", "/resources")).toHaveLength(1));
    expect(server.called("POST", "/resources")[0].body).toMatchObject({ min_priority: 0 });
  });

  it("asks for a priority where one is needed and says that approval is pending", async () => {
    const vip = { ...room, min_priority: 5 };
    const server = signedIn(mockServer()).on("GET /resources/availability", [{ resource: vip, available: true }])
      .on("POST /bookings", { id: "b1", status: "PENDING_APPROVAL" });
    renderApp("/resources");
    await userEvent.click(await screen.findByRole("button", { name: "Book" }));
    const field = await screen.findByLabelText("Priority (at least 5)");
    await userEvent.clear(field);
    await userEvent.type(field, "7");
    await userEvent.click(screen.getByRole("button", { name: "Confirm booking" }));
    expect(await screen.findByText("Request sent; it waits for approval")).toBeInTheDocument();
    expect(server.called("POST", "/bookings")[0].body).toMatchObject({ priority: 7 });
  });

  it("names the state in the accessible list and never calls an unknown one inactive", async () => {
    signedIn(mockServer()).on("GET /resources", [room]).on("GET /floor-plans", [])
      .on("GET /resources/availability", error(500, "internal_error"));
    renderApp("/resources");
    await userEvent.click(await screen.findByRole("tab", { name: "Office map" }));
    await userEvent.click(await screen.findByRole("button", { name: "Accessible list" }));
    const row = await screen.findByRole("row", { name: /Blue room/ });
    expect(within(row).getByText("Availability unknown")).toBeInTheDocument();
  });

  it("lets the owner cancel a booking the calendar never confirmed", async () => {
    const day = 24 * 3600_000;
    const booking = {
      id: "b1", resource_id: "r1", purpose: "Standup", status: "SYNC_ERROR", sync_error: "outage", version: 1,
      starts_at: new Date(Date.now() + day).toISOString(), ends_at: new Date(Date.now() + day + 3600_000).toISOString(),
    };
    signedIn(mockServer()).on("GET /resources", [room]).on("GET /resources/availability", [])
      .on("GET /bookings", { items: [booking], total: 1, limit: 20, offset: 0 });
    renderApp("/resources");
    await userEvent.click(await screen.findByRole("tab", { name: "My bookings" }));
    expect(await screen.findByRole("button", { name: "Cancel" })).toBeInTheDocument();
  });

  it("lets a waiting person see their place and leave the list", async () => {
    const day = 24 * 3600_000;
    const entry = {
      id: "w1", resource_id: "r1", user_id: "u", purpose: "", status: "WAITING", created_at: new Date().toISOString(),
      starts_at: new Date(Date.now() + day).toISOString(), ends_at: new Date(Date.now() + day + 3600_000).toISOString(),
    };
    const server = signedIn(mockServer()).on("GET /resources", [room]).on("GET /resources/availability", [])
      .on("GET /bookings", { items: [], total: 0, limit: 20, offset: 0 })
      .on("GET /waitlist", [entry]).on("DELETE /waitlist/w1", null);
    renderApp("/resources");
    await userEvent.click(await screen.findByRole("tab", { name: "My bookings" }));
    await userEvent.click(await screen.findByRole("button", { name: "Leave the list" }));
    await userEvent.click(within(await screen.findByRole("dialog")).getByRole("button", { name: /Confirm|Leave/ }));
    await waitFor(() => expect(server.called("DELETE", "/waitlist/w1")).toHaveLength(1));
  });
});

describe("calendars", () => {
  it("opens only for people who may manage calendars", async () => {
    signedIn(mockServer(), [...EMPLOYEE, "bookings.manage_resources"]).on("GET /resources", []);
    renderApp("/resources/calendars");
    expect(await screen.findByText(/You do not have access/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "New connection" })).not.toBeInTheDocument();
  });
});
