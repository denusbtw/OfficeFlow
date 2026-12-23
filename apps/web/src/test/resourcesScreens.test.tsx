import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { checkContract, contractServer, page, uuid } from "./contract";
import { ADMIN, EMPLOYEE, OTHER_ID, USER_ID, signedIn } from "./fixtures";
import { renderApp } from "./render";
import { error, type Call } from "./server";

afterEach(() => {
  vi.unstubAllGlobals();
  localStorage.clear();
  checkContract();
});

const ROOM = uuid(1);
const DESK = uuid(2);
const BOOKING = uuid(3);
const SALES = uuid(4);
const PLAN = uuid(5);
const CONNECTION = uuid(6);
const hours = (n: number) => new Date(Date.now() + n * 3600_000).toISOString();
const room = {
  id: ROOM, resource_type: "ROOM", custom_type: null, name: "Blue room", description: "Has a screen", location: "HQ", floor: "2", zone: "A",
  floor_plan_id: PLAN, map_x: 100, map_y: 80, capacity: 8, is_shared_capacity: false, max_booking_minutes: 240, requires_approval: false,
  min_priority: 0, status: "ACTIVE", calendar_mode: "INTERNAL", calendar_connection_id: null, external_calendar_id: null, last_pulled_at: null,
};
const desk = { ...room, id: DESK, name: "Desk 1", resource_type: "WORKSTATION", floor: "3", floor_plan_id: null, capacity: null };
const booking = (over: object = {}) => ({
  id: BOOKING, resource_id: ROOM, user_id: USER_ID, booked_for_user_id: null, event_id: null, recurrence_group_id: null, kind: "BOOKING",
  purpose: "Standup", attendee_count: 4, starts_at: hours(24), ends_at: hours(25), timezone: "Europe/Kyiv", status: "CONFIRMED", priority: 0,
  checked_in_at: null, sync_error: null, version: 3, created_at: hours(-5), ...over,
});
const members = page([
  { membership_id: uuid(40), user_id: USER_ID, full_name: "Olena", email: "o@acme.test", department_id: null, status: "ACTIVE", roles: [] },
  { membership_id: uuid(41), user_id: OTHER_ID, full_name: "Taras", email: "t@acme.test", department_id: null, status: "ACTIVE", roles: [] },
], 200);
const connection = {
  id: CONNECTION, name: "Main", provider: "GOOGLE", status: "ACTIVE", has_credentials: true, last_checked_at: null, last_error: null,
  revoked_at: null, created_at: hours(-50),
};

const start = (perms = ADMIN) => signedIn(contractServer(), perms).on("GET /resources", [room, desk])
  .on("GET /resources/availability", [{ resource: room, available: true }, { resource: desk, available: false }])
  .on("GET /departments", [{ id: SALES, name: "Sales", parent_id: null }]).on("GET /organizations/current/members", members)
  .on("GET /floor-plans", [{ id: PLAN, name: "Second floor", floor: "2", width: 900, height: 500 }])
  .on("GET /bookings", page([], 20)).on("GET /waitlist", []).on("GET /booking/quotas", []);
const press = async (name: string | RegExp) => userEvent.click(await screen.findByRole("button", { name }));
const tab = async (name: string) => userEvent.click(await screen.findByRole("tab", { name }));
const fill = (label: string | RegExp, value: string) => fireEvent.change(screen.getByLabelText(label), { target: { value } });
const dialog = async () => within(await screen.findByRole("dialog"));

describe("booking a resource", () => {
  it("keeps availability counts accurate and filters visible resource cards locally", async () => {
    const server = start(EMPLOYEE);
    renderApp("/resources");
    expect(await screen.findByText("1 available of 2")).toBeInTheDocument();
    expect(screen.getByText("Desk 1")).toBeInTheDocument();
    await userEvent.click(screen.getByLabelText("Available only"));
    expect(screen.getByText("Blue room")).toBeInTheDocument();
    expect(screen.queryByText("Desk 1")).not.toBeInTheDocument();
    await userEvent.click(screen.getByLabelText("Available only"));
    await userEvent.type(screen.getByLabelText("Search resources"), "Desk");
    expect(screen.getByText("Desk 1")).toBeInTheDocument();
    expect(screen.queryByText("Blue room")).not.toBeInTheDocument();
    expect(server.called("GET", "/resources/availability")).toHaveLength(1);
  });
  const open = async (perms = ADMIN) => {
    const server = start(perms);
    renderApp("/resources");
    await press("Book");
    return server;
  };

  it("books a series for a colleague with whole numbers only", async () => {
    const server = (await open()).on("POST /bookings/recurring", [booking(), booking()]);
    const d = await dialog();
    fireEvent.change(d.getByLabelText("Purpose"), { target: { value: "Interviews" } });
    fireEvent.change(d.getByLabelText("Attendees"), { target: { value: "3" } });
    await userEvent.selectOptions(d.getByLabelText("Repeat"), "WEEKLY");
    await userEvent.selectOptions(await d.findByLabelText("Book for"), await d.findByRole("option", { name: "Taras" }));
    const confirm = d.getByRole("button", { name: "Confirm booking" });
    fireEvent.change(d.getByLabelText("Every N periods"), { target: { value: "13" } });
    expect(confirm).toBeDisabled();
    fireEvent.change(d.getByLabelText("Every N periods"), { target: { value: "2" } });
    fireEvent.change(d.getByLabelText("Number of bookings"), { target: { value: "" } });
    expect(confirm).toBeDisabled();
    fireEvent.change(d.getByLabelText("Number of bookings"), { target: { value: "2" } });
    await userEvent.click(confirm);
    expect(await screen.findByText("Bookings created: 2")).toBeInTheDocument();
    expect(server.called("POST", "/bookings/recurring")[0].body).toMatchObject({
      resource_id: ROOM, purpose: "Interviews", attendee_count: 3, booked_for_user_id: OTHER_ID, freq: "WEEKLY", interval: 2, count: 2,
    });
  });

  it("sends a new key after the text was corrected and the same key for a plain retry", async () => {
    const server = (await open(EMPLOYEE)).on("POST /bookings", error(409, "booking_conflict"));
    const d = await dialog();
    const attempt = async (purpose: string, n: number) => {
      fireEvent.change(d.getByLabelText("Purpose"), { target: { value: purpose } });
      await userEvent.click(d.getByRole("button", { name: "Confirm booking" }));
      await waitFor(() => expect(server.called("POST", "/bookings")).toHaveLength(n));
      await d.findByRole("alert");
      return server.called("POST", "/bookings").at(-1)!.headers["Idempotency-Key"];
    };
    const first = await attempt("Sales", 1);
    expect(await attempt("Sales", 2)).toBe(first);
    expect(await attempt("Demos", 3)).not.toBe(first);
  });

  it("starts with the lowest priority the resource accepts", async () => {
    const vip = { ...room, min_priority: 20 };
    const server = start(EMPLOYEE).on("GET /resources/availability", [{ resource: vip, available: true }, { resource: { ...vip, id: DESK }, available: false }])
      .on("POST /bookings", booking());
    renderApp("/resources");
    await press("Book");
    await userEvent.click((await dialog()).getByRole("button", { name: "Confirm booking" }));
    expect(await screen.findByText("Booked")).toBeInTheDocument();
    expect(server.called("POST", "/bookings")[0].body).toMatchObject({ priority: 20 });
    // The waiting list has no priority, so the server refuses it for this resource.
    expect(screen.queryByRole("button", { name: "Join waiting list" })).not.toBeInTheDocument();
  });

  it("blocks a resource for maintenance", async () => {
    const server = start().on("POST /bookings/blocks", error(409, "booking_conflict"));
    renderApp("/resources");
    await press("Maintenance block");
    const d = await dialog();
    await userEvent.selectOptions(d.getByLabelText("Resource"), await d.findByRole("option", { name: "Blue room" }));
    fireEvent.change(d.getByLabelText(/^Starts/), { target: { value: "2027-02-01T09:00" } });
    fireEvent.change(d.getByLabelText("Ends"), { target: { value: "2027-02-01T08:00" } });
    expect(d.getByRole("button", { name: "Create" })).toBeDisabled();
    fireEvent.change(d.getByLabelText("Ends"), { target: { value: "2027-02-01T12:00" } });
    await userEvent.click(d.getByRole("button", { name: "Create" }));
    expect(await screen.findByText(/already booked this resource/)).toBeInTheDocument();
    server.on("POST /bookings/blocks", booking({ kind: "BLOCK" }));
    await userEvent.click(d.getByRole("button", { name: "Create" }));
    expect(await screen.findByText("Maintenance block created")).toBeInTheDocument();
    expect(server.called("POST", "/bookings/blocks")[1].body).toEqual({
      resource_id: ROOM, starts_at: "2027-02-01T07:00:00.000Z", ends_at: "2027-02-01T10:00:00.000Z", purpose: "Maintenance",
    });
  });
});

describe("my bookings", () => {
  it("moves a booking with its version and cancels it after a confirmation", async () => {
    const server = start(EMPLOYEE).on("GET /bookings", page([booking()], 20)).on(`POST /bookings/${BOOKING}/reschedule`, error(409, "booking_conflict"))
      .on(`POST /bookings/${BOOKING}/cancel`, booking({ status: "CANCELLED" }));
    renderApp("/resources");
    await tab("My bookings");
    await press("Reschedule");
    fill(/^Starts/, "2027-02-01T09:00");
    fill("Ends", "2027-02-01T10:00");
    await press("Save");
    expect(await (await dialog()).findByText(/already booked this resource/)).toBeInTheDocument();
    server.on(`POST /bookings/${BOOKING}/reschedule`, booking());
    await press("Save");
    expect(await screen.findByText("Booking moved")).toBeInTheDocument();
    const call = server.called("POST", /reschedule/)[1];
    expect(call.headers["If-Match"]).toBe('"3"');
    expect(call.body).toEqual({ starts_at: "2027-02-01T07:00:00.000Z", ends_at: "2027-02-01T08:00:00.000Z" });
    await press("Cancel");
    await userEvent.click((await dialog()).getAllByRole("button", { name: "Cancel" }).at(-1)!);
    expect(await screen.findByText("Booking cancelled")).toBeInTheDocument();
  });

  it("checks in during the booking and retries a failed calendar sync", async () => {
    const now = booking({ starts_at: hours(-0.2), ends_at: hours(1), sync_error: "Calendar is down" });
    const server = start(EMPLOYEE).on("GET /bookings", page([now], 20)).on(`POST /bookings/${BOOKING}/check-in`, now)
      .on(`POST /bookings/${BOOKING}/retry-sync`, now);
    renderApp("/resources");
    await tab("My bookings");
    await press("Check in");
    expect(await screen.findByText("Checked in")).toBeInTheDocument();
    await press("Retry sync");
    expect(await screen.findByText("Sync retried")).toBeInTheDocument();
    expect(server.called("POST", /check-in|retry-sync/)).toHaveLength(2);
  });
});

describe("booking approvals and quotas", () => {
  it("names the requester, decides, and offers no approval of the own request", async () => {
    const own = booking({ id: uuid(31), purpose: "Mine", status: "PENDING_APPROVAL" });
    const other = booking({ user_id: OTHER_ID, status: "PENDING_APPROVAL" });
    const server = start().on("GET /bookings", (c: Call) => page(c.query.get("status") ? [own, other] : [], 50))
      .on(`POST /bookings/${BOOKING}/approve`, booking()).on(`POST /bookings/${uuid(31)}/reject`, booking());
    renderApp("/resources");
    await tab("Approvals & Quotas");
    const row = await screen.findByRole("row", { name: /Taras.*Standup|Standup.*Taras/ });
    await userEvent.click(within(row).getByRole("button", { name: "Approve" }));
    expect(await screen.findByText("Booking approved")).toBeInTheDocument();
    expect(server.called("POST", `/bookings/${BOOKING}/approve`)).toHaveLength(1);
    const mine = screen.getByRole("row", { name: /Mine/ });
    expect(within(mine).queryByRole("button", { name: "Approve" })).not.toBeInTheDocument();
    await userEvent.click(within(mine).getByRole("button", { name: "Reject" }));
    expect(await screen.findByText("Booking rejected")).toBeInTheDocument();
  });

  it("turns the page of a long list of requests", async () => {
    const server = start().on("GET /bookings", (c: Call) => ({ ...page([booking({ status: "PENDING_APPROVAL", user_id: OTHER_ID })], 50), total: 60, offset: Number(c.query.get("offset")) }));
    renderApp("/resources");
    await tab("Approvals & Quotas");
    await press("Next");
    await waitFor(() => expect(server.called("GET", "/bookings").at(-1)?.query.get("offset")).toBe("50"));
  });

  it("saves a quota of whole numbers and deletes one", async () => {
    const quota = { id: uuid(50), department_id: SALES, resource_type: "ROOM", max_hours_per_week: 10, max_active_bookings: null };
    const server = start().on("GET /booking/quotas", [quota]).on("PUT /booking/quotas", quota).on(`DELETE /booking/quotas/${uuid(50)}`, { status: 204 });
    renderApp("/resources");
    await tab("Approvals & Quotas");
    const row = await screen.findByRole("row", { name: /Sales/ });
    expect(within(row).getByText("Room")).toBeInTheDocument();
    await userEvent.selectOptions(screen.getByLabelText("Department"), await screen.findByRole("option", { name: "Sales" }));
    const save = screen.getByRole("button", { name: "Save quota" });
    fill("Max hours / week", "0");
    expect(save).toBeDisabled();
    fill("Max hours / week", "");
    fill("Max active bookings", "");
    expect(save).toBeDisabled();
    fill("Max active bookings", "3");
    await userEvent.click(save);
    expect(await screen.findByText("Department quota saved")).toBeInTheDocument();
    expect(server.called("PUT", "/booking/quotas")[0].body).toEqual({ department_id: SALES, max_hours_per_week: null, max_active_bookings: 3 });
    await userEvent.click(within(row).getByRole("button", { name: "Delete" }));
    await userEvent.click((await dialog()).getAllByRole("button", { name: "Delete" }).at(-1)!);
    expect(await screen.findByText("Department quota removed")).toBeInTheDocument();
  });
});

describe("catalog", () => {
  it("edits a resource and refuses numbers the server does not take", async () => {
    const server = start().on(`PATCH /resources/${ROOM}`, room);
    renderApp("/resources");
    await tab("Catalog");
    await userEvent.click(within(await screen.findByRole("row", { name: /Blue room/ })).getByRole("button", { name: "Edit" }));
    const save = screen.getByRole("button", { name: "Save" });
    for (const [label, bad, good] of [["Max booking (min)", "20000", "120"], ["Map X", "-1", "150"], ["Minimum priority", "101", "5"], ["Capacity", "0", "10"]]) {
      fill(label, bad);
      expect(save).toBeDisabled();
      fill(label, good);
      expect(save).toBeEnabled();
    }
    await userEvent.selectOptions(screen.getByLabelText("Floor plan"), PLAN);
    await userEvent.selectOptions(screen.getByLabelText("Status"), "INACTIVE");
    await userEvent.click(save);
    expect(await screen.findByText("Saved")).toBeInTheDocument();
    expect(server.called("PATCH", `/resources/${ROOM}`)[0].body).toMatchObject({
      name: "Blue room", map_x: 150, capacity: 10, max_booking_minutes: 120, min_priority: 5, floor_plan_id: PLAN, status: "INACTIVE",
    });
  });

  it("adds a custom shared resource and shows who waits", async () => {
    const waiting = { id: uuid(60), resource_id: ROOM, starts_at: hours(5), ends_at: hours(6), status: "WAITING", purpose: "Yoga" };
    const server = start().on("POST /resources", room).on(`GET /resources/${ROOM}/waitlist`, [waiting]);
    renderApp("/resources");
    await tab("Catalog");
    await press("Add resource");
    const add = (await dialog()).getByRole("button", { name: "Add" });
    fill(/^Name/, "Gym");
    await userEvent.selectOptions((await dialog()).getByLabelText("Type"), "CUSTOM");
    expect(add).toBeDisabled();
    fill(/^Custom type name/, "Gym");
    await userEvent.click(screen.getByLabelText(/^Shared capacity/));
    expect(add).toBeDisabled();
    fill("Capacity", "12");
    await userEvent.click(add);
    expect(await screen.findByText("Resource added")).toBeInTheDocument();
    expect(server.called("POST", "/resources")[0].body).toMatchObject({ resource_type: "CUSTOM", custom_type: "Gym", is_shared_capacity: true, capacity: 12 });
    await userEvent.click(within(await screen.findByRole("row", { name: /Blue room/ })).getByRole("button", { name: "Waiting list" }));
    expect(await screen.findByText(/Yoga/)).toBeInTheDocument();
  });
});

describe("office map", () => {
  it("adapts marker widths to stored plan spacing without moving resource centers", async () => {
    const other = { ...room, id: uuid(88), name: "Desk 02", map_x: 215, map_y: 80 };
    start(EMPLOYEE).on("GET /resources", [room, other]).on("GET /resources/availability", [{ resource: room, available: true }, { resource: other, available: true }]);
    renderApp("/resources");
    await tab("Office map");
    await userEvent.selectOptions(screen.getByLabelText("Floor plan"), PLAN);
    const a = (await screen.findByRole("button", { name: "Blue room: Free" })).querySelector("rect")!;
    const b = screen.getByRole("button", { name: "Desk 02: Free" }).querySelector("rect")!;
    const x1 = Number(a.getAttribute("x")), x2 = Number(b.getAttribute("x"));
    const width1 = Number(a.getAttribute("width")), width2 = Number(b.getAttribute("width"));
    expect(x1 + width1).toBeLessThan(x2);
    expect(x1 + width1 / 2).toBe(room.map_x);
    expect(x2 + width2 / 2).toBe(other.map_x);
  });
  it("filters by plan and books the selected resource from the keyboard", async () => {
    const server = start(EMPLOYEE).on("POST /bookings", booking());
    renderApp("/resources");
    await tab("Office map");
    expect(await screen.findByRole("button", { name: "Desk 1: Busy" })).toBeInTheDocument();
    await userEvent.selectOptions(screen.getByLabelText("Floor plan"), PLAN);
    expect(screen.queryByRole("button", { name: /Desk 1/ })).not.toBeInTheDocument();
    fireEvent.keyDown(screen.getByRole("button", { name: "Blue room: Free" }), { key: "Enter" });
    expect(await screen.findByText("Has a screen")).toBeInTheDocument();
    await press("Book");
    await press("Confirm booking");
    await waitFor(() => expect(server.called("POST", "/bookings")[0]?.body).toMatchObject({ resource_id: ROOM }));
  });

  it("filters the list by type and floor", async () => {
    start();
    renderApp("/resources");
    await tab("Office map");
    await press("Accessible list");
    await userEvent.selectOptions(screen.getByLabelText("Type"), "WORKSTATION");
    await waitFor(() => expect(screen.queryByRole("cell", { name: "Blue room" })).not.toBeInTheDocument());
    expect(screen.getByRole("cell", { name: "Desk 1" })).toBeInTheDocument();
    await userEvent.selectOptions(screen.getByLabelText("Floor"), "2");
    expect(screen.queryByRole("cell", { name: "Desk 1" })).not.toBeInTheDocument();
  });
});

describe("floor plans", () => {
  it("creates a plan of an allowed size and keeps the form after a refusal", async () => {
    const server = start().on("POST /floor-plans", error(409, "floor_plan_exists"));
    renderApp("/resources/floor-plans");
    expect(await screen.findByText("900 × 500")).toBeInTheDocument();
    await press("New floor plan");
    fill(/^Plan name/, "Roof");
    fill("Floor", "R");
    const create = (await dialog()).getByRole("button", { name: "Create" });
    for (const bad of ["30000", "100.5", ""]) {
      fill("Width", bad);
      expect(create).toBeDisabled();
    }
    fill("Width", "1200");
    await userEvent.click(create);
    await waitFor(() => expect(server.called("POST", "/floor-plans")[0]?.body).toEqual({ name: "Roof", floor: "R", width: 1200, height: 600 }));
    expect(screen.getByLabelText(/^Plan name/)).toHaveValue("Roof");
    server.on("POST /floor-plans", { id: uuid(70) });
    await userEvent.click(create);
    expect(await screen.findByText("Floor plan created")).toBeInTheDocument();
  });
});

describe("calendars", () => {
  const show = (resource: object = {}, rows: object[] = [connection]) => start([...ADMIN, "integrations.manage_calendars"])
    .on("GET /calendar-connections", rows).on("GET /resources", [{ ...room, ...resource }]);

  it("adds a Google connection only with valid JSON", async () => {
    const server = show().on("POST /calendar-connections", connection);
    renderApp("/resources/calendars");
    await press("New connection");
    fill(/^Connection name/, "Office");
    const create = (await dialog()).getByRole("button", { name: "Create" });
    fill("Service account key (JSON)", "{not json");
    expect(screen.getByText("This is not valid JSON.")).toBeInTheDocument();
    expect(create).toBeDisabled();
    fill("Service account key (JSON)", '{"client_email":"x@y.test"}');
    await userEvent.click(create);
    expect(await screen.findByText("Connection created")).toBeInTheDocument();
    expect(server.called("POST", "/calendar-connections")[0].body).toEqual({
      name: "Office", provider: "GOOGLE", credentials: { client_email: "x@y.test" },
    });
  });

  it("reports a failed test as a failure and revokes after a confirmation", async () => {
    const broken = { ...connection, status: "ERROR", last_error: "invalid_grant" };
    const server = show().on(`POST /calendar-connections/${CONNECTION}/test`, broken)
      .on(`POST /calendar-connections/${CONNECTION}/revoke`, { ...connection, status: "REVOKED" });
    renderApp("/resources/calendars");
    await press("Test");
    expect((await screen.findByText(/^Connection status/)).closest(".toast")).toHaveClass("toast-bad");
    await press("Revoke");
    await userEvent.click((await dialog()).getAllByRole("button", { name: "Revoke" }).at(-1)!);
    await waitFor(() => expect(server.called("POST", /revoke/)).toHaveLength(1));
  });

  it("maps a resource and wants a new connection when the old one was revoked", async () => {
    const old = { ...connection, id: uuid(61), name: "Old", status: "REVOKED", revoked_at: hours(-1) };
    const server = show({ calendar_mode: "EXTERNAL", calendar_connection_id: old.id, external_calendar_id: "blue@acme.test" }, [connection, old])
      .on(`PUT /resources/${ROOM}/calendar`, room);
    renderApp("/resources/calendars");
    await press("Configure");
    const save = screen.getByRole("button", { name: "Save" });
    expect(save).toBeDisabled();
    await userEvent.selectOptions(screen.getByLabelText("Connection"), CONNECTION);
    await userEvent.click(save);
    expect(await screen.findByText("Calendar settings saved")).toBeInTheDocument();
    expect(server.called("PUT", `/resources/${ROOM}/calendar`)[0].body).toEqual({
      mode: "EXTERNAL", connection_id: CONNECTION, external_calendar_id: "blue@acme.test",
    });
  });
});
