import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { setOrganization } from "../api/client";
import { EMPLOYEE, USER_ID, signedIn } from "./fixtures";
import { renderApp } from "./render";
import { error, mockServer, type Call } from "./server";

afterEach(() => {
  vi.unstubAllGlobals();
  localStorage.clear();
});

const PASS = "a brand new passphrase";

describe("password", () => {
  it("asks for a reset link and gives the same answer for any address", async () => {
    setOrganization(null);
    const server = mockServer().on("GET /auth/me", error(401, "not_authenticated")).on("POST /auth/password-reset", { status: "accepted" });
    renderApp("/login");
    await userEvent.click(await screen.findByRole("link", { name: "Forgot your password?" }));
    await userEvent.type(await screen.findByLabelText("Work e-mail"), "a@b.c");
    await userEvent.click(screen.getByRole("button", { name: "Send the link" }));
    expect(await screen.findByRole("status")).toHaveTextContent("If this address has an account");
    expect(server.called("POST", "/auth/password-reset")[0].body).toEqual({ email: "a@b.c" });
  });

  it("sets a new password from the fragment token, even when signed in", async () => {
    const server = signedIn(mockServer()).on("POST /auth/password-reset/confirm", { status: 200, body: {} });
    renderApp("/reset-password#token=tok-123");
    const save = await screen.findByRole("button", { name: "Save the new password" });
    await userEvent.type(screen.getByLabelText("New password"), PASS);
    await userEvent.type(screen.getByLabelText("Repeat the new password"), "something else");
    expect(save).toBeDisabled();
    await userEvent.clear(screen.getByLabelText("Repeat the new password"));
    await userEvent.type(screen.getByLabelText("Repeat the new password"), PASS);
    await userEvent.click(save);
    expect(await screen.findByText(/signed out everywhere/)).toBeInTheDocument();
    expect(server.called("POST", "/auth/password-reset/confirm")[0].body).toEqual({ token: "tok-123", new_password: PASS });
  });

  it("changes the password and shows why the server refused", async () => {
    const server = signedIn(mockServer()).on("POST /auth/me/password", error(422, "wrong_password", "The current password is wrong"));
    renderApp("/account");
    await userEvent.type(await screen.findByLabelText("Current password"), "old");
    await userEvent.type(screen.getByLabelText("New password"), PASS);
    await userEvent.type(screen.getByLabelText("Repeat the new password"), PASS);
    await userEvent.click(screen.getByRole("button", { name: "Change password" }));
    expect(await screen.findByText("The current password is wrong")).toBeInTheDocument();
    server.on("POST /auth/me/password", { status: 200, body: {} });
    await userEvent.click(screen.getByRole("button", { name: "Change password" }));
    expect(await screen.findByText("Password changed")).toBeInTheDocument();
    expect(screen.getByLabelText("Current password")).toHaveValue("");
  });
});

describe("language of notifications", () => {
  it("tells the server only about a language the person picked", async () => {
    const server = signedIn(mockServer())
      .on("GET /auth/me/preferences", { email_notifications: true, locale: null })
      .on("PATCH /auth/me/preferences", { email_notifications: true, locale: "uk" });
    renderApp("/account");
    await screen.findByLabelText("Send me notifications by e-mail");
    expect(server.called("PATCH", "/auth/me/preferences")).toHaveLength(0);
    await userEvent.selectOptions(screen.getAllByLabelText("Language")[0], "uk");
    await waitFor(() => expect(server.called("PATCH", "/auth/me/preferences")[0]?.body).toEqual({ locale: "uk" }));
  });

  it("applies the language picked on another device", async () => {
    signedIn(mockServer()).on("GET /auth/me/preferences", { email_notifications: true, locale: "uk" });
    renderApp("/account");
    expect(await screen.findByRole("heading", { name: "Змінити пароль" })).toBeInTheDocument();
  });
});

describe("CSV import", () => {
  const vendor = { id: "v1", name: "Pizza Place", kind: "RESTAURANT", currency: "UAH", min_order_minor: 0, delivery_fee_minor: 0, integration: "MANUAL", status: "ACTIVE" };

  it("checks the file first, lists bad lines, and imports only a valid file", async () => {
    let good = false;
    const server = signedIn(mockServer(), [...EMPLOYEE, "food.manage_vendors"])
      .on("GET /food/vendors", [vendor])
      .on("GET /food/vendors/v1/menu", [])
      .on("POST /food/vendors/v1/menu/import", (c: Call) => good
        ? { dry_run: (c.body as { dry_run: boolean }).dry_run, created: 2, updated: 1 }
        : { status: 422, body: { error: { code: "csv_rows_invalid", message: "1 row(s) cannot be imported", details: { errors: [{ line: 3, message: "not an amount" }] } } } });
    renderApp("/food/vendors");
    await userEvent.click(await screen.findByRole("button", { name: "Menu" }));
    await userEvent.click(await screen.findByRole("button", { name: "Import CSV" }));
    const dialog = within(await screen.findByRole("dialog"));
    const input = dialog.getByLabelText("CSV file");
    await userEvent.upload(input, new File(["name,price\nSoup,x\n"], "menu.csv", { type: "text/csv" }));
    await userEvent.click(dialog.getByRole("button", { name: "Check the file" }));
    expect(await dialog.findByText(/Line 3/)).toHaveTextContent("not an amount");
    expect(dialog.queryByRole("button", { name: "Import" })).toBeNull();
    good = true;
    await userEvent.upload(input, new File(["name,price\nSoup,5\n"], "menu.csv", { type: "text/csv" }));
    await userEvent.click(dialog.getByRole("button", { name: "Check the file" }));
    await userEvent.click(await dialog.findByRole("button", { name: "Import" }));
    expect(await screen.findByText("Imported. New: 2, changed: 1.")).toBeInTheDocument();
    const sent = server.called("POST", "/food/vendors/v1/menu/import").map((c) => c.body);
    expect(sent.at(-1)).toEqual({ csv: "name,price\nSoup,5\n", dry_run: false });
  });
});

describe("finished events", () => {
  const event = {
    id: "e1", organizer_user_id: USER_ID, department_id: null, template_id: null, template_version: null, category: "meeting",
    capabilities: [], requires_approval: false, title: "Retro", description: "", visibility: "ORGANIZATION", location_mode: "ONSITE",
    location_text: null, online_url: null, starts_at: "2026-01-01T10:00:00Z", ends_at: "2026-01-01T11:00:00Z", timezone: "Europe/Kyiv",
    capacity: null, registration_deadline: null, status: "COMPLETED", status_reason: null, archived_at: null, series_id: null,
    occurrence_key: null, is_exception: false, version: 1, created_at: "2026-01-01T00:00:00Z", updated_at: "2026-01-01T00:00:00Z",
  };

  it("archives, restores and shows the turnout report", async () => {
    const server = signedIn(mockServer())
      .on("GET /events/e1", event)
      .on("GET /events/e1/attendance", { items: [], summary: {} })
      .on("GET /events/e1/participants", { items: [], total: 0, limit: 200, offset: 0, summary: {} })
      .on("GET /events/e1/report", {
        event_id: "e1", status: "COMPLETED", capacity: null, invited: 5, accepted: 4, tentative: 0, declined: 0, waitlisted: 0, no_answer: 1,
        present: 2, late: 1, absent: 0, excused: 0, no_show: 1, response_rate: 80, turnout_rate: 75, guests: 2, guests_checked_in: 1,
      })
      .on("POST /events/e1/archive", { ...event, archived_at: "2026-02-01T00:00:00Z" });
    renderApp("/events/e1");
    await userEvent.click(await screen.findByRole("button", { name: "Archive" }));
    expect(await screen.findByRole("button", { name: "Restore from archive" })).toBeInTheDocument();
    expect(server.called("POST", "/events/e1/archive")).toHaveLength(1);
    await userEvent.click(screen.getByRole("tab", { name: /attendance/i }));
    expect(await screen.findByText("75%")).toBeInTheDocument();
    expect(screen.getByText("1 / 2")).toBeInTheDocument();
  });
});
