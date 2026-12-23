import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { signedIn } from "./fixtures";
import { renderApp } from "./render";
import { error, mockServer } from "./server";

afterEach(() => {
  vi.unstubAllGlobals();
  localStorage.clear();
});

const room = {
  id: "r1", resource_type: "ROOM", name: "Blue room", description: "", location: null, capacity: 8,
  max_booking_minutes: 240, status: "ACTIVE", calendar_mode: "INTERNAL", calendar_connection_id: null,
  external_calendar_id: null, last_pulled_at: null,
};

async function openMap() {
  renderApp("/resources");
  await userEvent.click(await screen.findByRole("tab", { name: "Office map" }));
}

describe("office map", () => {
  it("never shows a resource as free when availability failed", async () => {
    signedIn(mockServer()).on("GET /resources", [room]).on("GET /floor-plans", [])
      .on("GET /resources/availability", error(500, "internal_error"));
    await openMap();
    expect(await screen.findByRole("button", { name: "Blue room: Availability unknown" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Blue room: Free" })).not.toBeInTheDocument();
  });

  it("survives a cleared date field", async () => {
    signedIn(mockServer()).on("GET /resources", [room]).on("GET /floor-plans", [])
      .on("GET /resources/availability", [{ resource: room, available: true }]);
    await openMap();
    expect(await screen.findByRole("button", { name: "Blue room: Free" })).toBeInTheDocument();
    await userEvent.clear(screen.getByLabelText("Date"));
    await waitFor(() => expect(screen.getByRole("button", { name: "Blue room: Availability unknown" })).toBeInTheDocument());
  });
});

describe("find and book", () => {
  it("joins the waiting list for a busy resource", async () => {
    const server = signedIn(mockServer())
      .on("GET /resources/availability", [{ resource: room, available: false }])
      .on("POST /resources/r1/waitlist", {});
    renderApp("/resources");
    await userEvent.click(await screen.findByRole("button", { name: "Join waiting list" }));
    await waitFor(() => expect(server.called("POST", "/resources/r1/waitlist")).toHaveLength(1));
  });
});
