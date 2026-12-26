import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { modules, signedIn, USER_ID } from "./fixtures";
import { renderApp } from "./render";
import { mockServer } from "./server";

afterEach(() => {
  vi.unstubAllGlobals();
  localStorage.clear();
});

const future = (days: number) => new Date(Date.now() + days * 86400000).toISOString();
const event = (patch: Record<string, unknown> = {}) => ({
  id: "e1", organizer_user_id: "someone", department_id: null, template_id: null, template_version: null,
  category: "meeting", capabilities: ["rsvp"], requires_approval: false, title: "All hands", description: "",
  visibility: "ORGANIZATION", location_mode: "ONSITE", location_text: null, online_url: null, starts_at: future(7),
  ends_at: future(7.05), timezone: "Europe/Kyiv", capacity: 1, registration_deadline: null, status: "SCHEDULED",
  status_reason: null, series_id: null, occurrence_key: null, is_exception: false, version: 1,
  created_at: future(-1), updated_at: future(-1), ...patch,
});
const participants = (accepted: number) => ({ items: [], total: 0, limit: 200, offset: 0, summary: { ACCEPTED: accepted } });

describe("event page", () => {
  it("offers the waiting list when the event is full and sends waitlist=true", async () => {
    const server = signedIn(mockServer())
      .on("GET /events/e1", event())
      .on("GET /events/e1/participants", participants(1))
      .on("POST /events/e1/rsvp", {});
    renderApp("/events/e1");
    await userEvent.click(await screen.findByRole("button", { name: "Join waiting list" }, { timeout: 5000 }));
    await waitFor(() => expect(server.called("POST", "/events/e1/rsvp")[0]?.body).toEqual({ status: "ACCEPTED", waitlist: true }));
    expect(screen.queryByRole("button", { name: "Going" })).not.toBeInTheDocument();
  });

  it("does not offer RSVP once the event is active", async () => {
    signedIn(mockServer()).on("GET /events/e1", event({ status: "ACTIVE" })).on("GET /events/e1/participants", participants(0));
    renderApp("/events/e1");
    expect(await screen.findByText(/only while the event is scheduled/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Going" })).not.toBeInTheDocument();
  });

  it("offers submit, not publish, when the organization approves every event", async () => {
    const policy = modules().map((m) => (m.id === "events" ? { ...m, settings: { require_approval_for_all: true } } : m));
    signedIn(mockServer()).on("GET /modules", policy)
      .on("GET /events/e1", event({ status: "DRAFT", organizer_user_id: USER_ID }))
      .on("GET /events/e1/participants", participants(0));
    renderApp("/events/e1");
    expect(await screen.findByRole("button", { name: "Submit for approval" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Publish" })).not.toBeInTheDocument();
  });

  it("takes the check-in code from the scanned address", async () => {
    const code = "scanned-code-0123456789";
    const server = signedIn(mockServer())
      .on("GET /events/e1", event({ starts_at: future(0.005) }))
      .on("GET /events/e1/participants", participants(0))
      .on("POST /events/e1/check-in/qr", { status: "PRESENT", already_checked_in: false });
    renderApp(`/events/e1?checkin=${code}`);
    expect(await screen.findByDisplayValue(code)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Check in with QR code" }));
    await waitFor(() => expect(server.called("POST", "/events/e1/check-in/qr")[0]?.body).toEqual({ token: code }));
  });

  it("publishes a series whose occurrences were approved", async () => {
    signedIn(mockServer()).on("GET /event-series/s1", {
      id: "s1", title: "Weekly", freq: "WEEKLY", interval: 1, by_weekday: [], count: 1, until: null, duration_minutes: 60,
      published: true, status: "ACTIVE", version: 1,
      occurrences: [{ id: "e1", starts_at: future(7), ends_at: future(7.05), status: "APPROVED", is_exception: false }],
    });
    renderApp("/events/series/s1");
    expect(await screen.findByRole("button", { name: /Publish/ })).toBeInTheDocument();
  });

  it("adds an external guest", async () => {
    const server = signedIn(mockServer(), ["events.update"])
      .on("GET /events/e1", event())
      .on("GET /events/e1/participants", participants(0))
      .on("GET /events/e1/guests", [])
      .on("POST /events/e1/guests", {});
    renderApp("/events/e1");
    await userEvent.click(await screen.findByRole("tab", { name: "Guests" }));
    await userEvent.click(await screen.findByRole("button", { name: "Add guest" }));
    await userEvent.type(screen.getByLabelText(/Full name/), "Ira Guest");
    await userEvent.click(screen.getByRole("button", { name: "Add" }));
    await waitFor(() => expect(server.called("POST", "/events/e1/guests")[0]?.body)
      .toEqual({ full_name: "Ira Guest", email: null, company: null }));
  });
});
