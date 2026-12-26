import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { isoToZoned, todayIn } from "../app/time";
import { checkContract, contractServer, page, uuid } from "./contract";
import { ADMIN, EMPLOYEE, ORG_ID, OTHER_ID, USER_ID, access, modules, signedIn } from "./fixtures";
import { renderApp } from "./render";
import { error, type Call } from "./server";

afterEach(() => {
  vi.unstubAllGlobals();
  localStorage.clear();
  checkContract();
});

const TZ = "Europe/Kyiv";
const EV = uuid(1);
const SERIES = uuid(2);
const SALES = uuid(3);
const HR = uuid(4);
const ROOM = uuid(5);
const VENDOR = uuid(6);
const CATEGORY = uuid(7);
const E = `/events/${EV}`;
const S = `/event-series/${SERIES}`;
const hours = (n: number) => new Date(Date.now() + n * 3600_000).toISOString();
const event = (over: object = {}) => ({
  id: EV, organizer_user_id: USER_ID, department_id: null, template_id: null, template_version: null, category: "meeting",
  capabilities: ["rsvp"], requires_approval: false, title: "All hands", description: "", visibility: "ORGANIZATION",
  location_mode: "ONSITE", location_text: null, online_url: null, starts_at: hours(48), ends_at: hours(50), timezone: TZ,
  capacity: null, registration_deadline: null, status: "SCHEDULED", status_reason: null, series_id: null, occurrence_key: null,
  is_exception: false, version: 4, archived_at: null, created_at: hours(-50), updated_at: hours(-50), ...over,
});
const person = (n: number, over: object = {}) => ({
  user_id: uuid(1000 + n), full_name: `Person ${n}`, rsvp_status: "INVITED", source: "INVITATION", responded_at: null, ...over,
});
const people = (items: object[], over: object = {}) => ({ ...page(items, 200), summary: { INVITED: items.length }, ...over });
const departments = [{ id: SALES, name: "Sales", parent_id: null }, { id: HR, name: "People team", parent_id: null }];
const members = page([
  { membership_id: uuid(40), user_id: USER_ID, full_name: "Olena", email: "o@acme.test", department_id: null, status: "ACTIVE", roles: [] },
  { membership_id: uuid(41), user_id: OTHER_ID, full_name: "Taras", email: "t@acme.test", department_id: null, status: "ACTIVE", roles: [] },
], 200);

const start = (perms = ADMIN) => signedIn(contractServer(), perms).on("GET /departments", departments)
  .on("GET /organizations/current/members", members).on("GET /event-templates", [])
  .on(`GET ${E}/participants`, people([])).on(`GET ${E}/sessions`, []).on(`GET ${E}/guests`, []);
const press = async (name: string | RegExp) => userEvent.click(await screen.findByRole("button", { name }));
const fill = (label: string | RegExp, value: string) => fireEvent.change(screen.getByLabelText(label), { target: { value } });
const dialog = async () => within(await screen.findByRole("dialog"));

describe("event list", () => {
  it("filters displayed events by human-readable category, title or location without changing pagination", async () => {
    const server = start().on("GET /events", page([event({ title: "Annual review", category: "company_meeting", location_text: "HQ" }), event({ id: uuid(99), title: "Planning session", category: "workshop", location_text: "East room" })], 20));
    renderApp("/events");
    expect(await screen.findByRole("link", { name: "Annual review" })).toBeInTheDocument();
    expect(screen.getByText("Company meeting")).toBeInTheDocument();
    await userEvent.type(screen.getByLabelText("Search displayed events"), "East room");
    expect(screen.getByRole("link", { name: "Planning session" })).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "Annual review" })).not.toBeInTheDocument();
    expect(server.called("GET", "/events")).toHaveLength(1);
  });
  it("counts the results in the grammatical form of the language", async () => {
    localStorage.setItem("officeflow.locale", "uk");
    start().on("GET /events", { ...page([event()], 20), total: 18 });
    renderApp("/events");
    expect(await screen.findByText("18 подій")).toBeInTheDocument();
  });
  it("filters on the server and turns pages", async () => {
    const server = start([...ADMIN, "events.manage_templates"]).on("GET /events", { ...page([event()], 20), total: 45 });
    renderApp("/events");
    expect(await screen.findByRole("link", { name: "All hands" })).toHaveAttribute("href", E);
    expect(screen.getByRole("link", { name: "Event templates" })).toHaveAttribute("href", "/events/templates");
    await press("Next");
    await waitFor(() => expect(server.called("GET", "/events").at(-1)?.query.get("offset")).toBe("20"));
    await userEvent.selectOptions(screen.getByLabelText("Status"), "DRAFT");
    await userEvent.click(screen.getByLabelText("Only mine"));
    await waitFor(() => {
      const q = server.called("GET", "/events").at(-1)!.query;
      expect([q.get("status"), q.get("mine"), q.get("offset")]).toEqual(["DRAFT", "true", "0"]);
    });
  });

  it("shows a month with the events on their day and asks only for that month", async () => {
    const today = todayIn(TZ);
    const server = start().on("GET /events", (c: Call) => page(c.query.has("from") ? [event({ starts_at: `${today}T10:00:00Z` })] : [], 200));
    renderApp("/events");
    await userEvent.selectOptions(await screen.findByLabelText("View"), "calendar");
    const cell = (await screen.findByRole("link", { name: /\d\d:00 All hands/ })).closest("td")!;
    expect(within(cell).getByText(String(Number(today.slice(8))))).toBeInTheDocument();
    const shown = server.called("GET", "/events").at(-1)!.query;
    expect(isoToZoned(shown.get("from")!, TZ)).toBe(`${today.slice(0, 7)}-01T00:00`);
    await press("Next month");
    await waitFor(() => expect(server.called("GET", "/events").at(-1)?.query.get("from")).toBe(shown.get("to")));
    expect(await screen.findByText("No events this month.")).toBeInTheDocument();
    await press("Previous month");
    expect(await screen.findByRole("link", { name: /All hands/ })).toBeInTheDocument();
  });
});

describe("event builder", () => {
  const rooms = [{
    resource: { id: ROOM, name: "Blue room", capacity: 12, status: "ACTIVE", type: "ROOM" }, available: true, conflicts: [],
  }];
  const vendors = [{ id: VENDOR, name: "Pizza", status: "ACTIVE", currency: "UAH", delivery_fee_minor: 5000 }];
  const template = {
    id: uuid(8), organization_id: null, key: "offsite", name: "Offsite", category: "offsite", description: "",
    capabilities: ["rsvp", "booking", "food", "finance"], requires_approval: false, default_duration_minutes: 120,
    default_visibility: "ORGANIZATION", version: 1, archived: false,
  };
  const next = () => press("Next");
  const open = async () => {
    renderApp("/events/new");
    await screen.findByRole("heading", { name: "Event builder" });
  };

  it("creates the event with its room, food, expense and invitations and publishes it", async () => {
    const server = start().on("GET /event-templates", [template]).on("GET /resources/availability", rooms)
      .on("GET /food/vendors", vendors).on("GET /finance/categories", [{ id: CATEGORY, name: "Travel", archived: false }])
      .on("POST /events", event({ status: "DRAFT" })).on("POST /bookings", { status: "CONFIRMED" })
      .on("POST /food/sessions", { status: "OPEN" }).on("POST /finance/requests", { id: uuid(9), status: "DRAFT" })
      .on(`POST /finance/requests/${uuid(9)}/submit`, { status: "PENDING_APPROVAL" })
      .on(`POST ${E}/invitations`, { invited: 1, already_participating: 0 })
      .on(`POST ${E}/publish`, error(409, "capacity_exceeded", "x")).on(`GET ${E}`, event());
    await open();
    await userEvent.click(screen.getByRole("radio", { name: /Offsite/ }));
    await next();
    expect(screen.getByLabelText(/^Title/)).toHaveValue("Offsite");
    fill("Capacity", "10");
    await next();
    const begins = (screen.getByLabelText(/^Starts/) as HTMLInputElement).value;
    await next();
    await userEvent.click(await screen.findByRole("radio", { name: /Blue room/ }));
    await next();
    await userEvent.click(screen.getByLabelText("Prepare a food-order session"));
    await userEvent.click(await screen.findByRole("checkbox", { name: /Pizza/ }));
    await userEvent.selectOptions(screen.getByLabelText("Who pays"), "MIXED");
    fill(/^Allowance/, "150.50");
    await next();
    await userEvent.click(screen.getByLabelText("Prepare an expense request"));
    await userEvent.selectOptions(await screen.findByLabelText("Category"), CATEGORY);
    fill(/^Estimated amount/, "2000");
    await next();
    await userEvent.click(await screen.findByRole("checkbox", { name: /Taras/ }));
    await next();
    await press("Save and publish");
    expect(await screen.findByText(/Some steps failed/)).toBeInTheDocument();

    const period = (server.called("POST", "/events")[0].body as { starts_at: string; ends_at: string });
    expect(isoToZoned(period.starts_at, TZ)).toBe(begins);
    expect(Date.parse(period.ends_at) - Date.parse(period.starts_at)).toBe(120 * 60000);
    expect(server.called("POST", "/bookings")[0].body).toMatchObject({ resource_id: ROOM, event_id: EV, attendee_count: 10 });
    expect(server.called("POST", "/food/sessions")[0].body).toMatchObject({
      vendor_ids: [VENDOR], vendor_policy: "SINGLE", funding: "MIXED", company_allowance_minor: 15050, audience: "ORGANIZATION",
    });
    expect(server.called("POST", "/finance/requests")[0].body).toMatchObject({ category_id: CATEGORY, estimated_amount_minor: 200000 });
    expect(server.called("POST", `${E}/invitations`)[0].body).toEqual({ department_ids: [], user_ids: [OTHER_ID] });
    await press("Open event");
    expect(await screen.findByRole("heading", { name: "All hands" })).toBeInTheDocument();
  });

  it("creates a weekly series and submits it when approval is required", async () => {
    const server = start().on("POST /event-series", { id: SERIES, status: "ACTIVE" }).on(`POST ${S}/submit`, {});
    await open();
    await next();
    fill(/^Title/, "Standup");
    await userEvent.click(screen.getByLabelText("Requires approval before publishing"));
    await next();
    await userEvent.click(screen.getByLabelText("Repeat this event"));
    fill("Every N periods", "60");
    expect(screen.getByRole("button", { name: "Next" })).toBeDisabled();
    fill("Every N periods", "2");
    await userEvent.click(screen.getByLabelText("Mon"));
    await next();
    await next();
    await press("Save and submit for approval");
    await waitFor(() => expect(server.called("POST", `${S}/submit`)).toHaveLength(1));
    expect(server.called("POST", "/event-series")[0].body).toMatchObject({
      title: "Standup", requires_approval: true, timezone: TZ, duration_minutes: 60,
      recurrence: { freq: "WEEKLY", interval: 2, count: 4, by_weekday: [0] },
    });
    expect(await screen.findByRole("button", { name: "Open series" })).toBeInTheDocument();
  });

  it("wants a meeting link for an online event", async () => {
    start();
    await open();
    await next();
    fill(/^Title/, "Webinar");
    await userEvent.selectOptions(screen.getByLabelText("Location type"), "ONLINE");
    const button = screen.getByRole("button", { name: "Next" });
    expect(button).toBeDisabled();
    fill("Meeting link", "meet.acme.test/1");
    expect(button).toBeDisabled();
    fill("Meeting link", "https://meet.acme.test/1");
    expect(button).toBeEnabled();
  });

  it("offers only departments the person may create events for", async () => {
    start(EMPLOYEE).on("GET /organizations/current/my-access", { ...access(EMPLOYEE), department_id: SALES });
    await open();
    await next();
    await userEvent.selectOptions(screen.getByLabelText("Visibility"), "DEPARTMENT");
    await waitFor(() => expect(screen.getByRole("option", { name: "Sales" })).toBeInTheDocument());
    expect(screen.queryByRole("option", { name: "People team" })).not.toBeInTheDocument();
  });

  it("closes food orders in the future and before the event starts", async () => {
    start().on("GET /event-templates", [{ ...template, capabilities: ["food"] }]).on("GET /food/vendors", vendors);
    await open();
    await userEvent.click(screen.getByRole("radio", { name: /Offsite/ }));
    await next();
    await next();
    const begins = isoToZoned(hours(5), TZ);
    fill(/^Starts/, begins);
    await next();
    await userEvent.click(screen.getByLabelText("Prepare a food-order session"));
    await userEvent.click(await screen.findByRole("checkbox", { name: /Pizza/ }));
    const button = screen.getByRole("button", { name: "Next" });
    expect(button).toBeEnabled();
    fill(/^Orders close/, isoToZoned(hours(-1), TZ));
    expect(button).toBeDisabled();
    fill(/^Orders close/, isoToZoned(hours(9), TZ));
    expect(button).toBeDisabled();
    fill(/^Orders close/, begins);
    expect(button).toBeEnabled();
  });

  it("takes over the name and visibility of the chosen template until the person types a title", async () => {
    const other = { ...template, id: uuid(9), name: "Board meeting", capabilities: ["rsvp"], default_visibility: "INVITE_ONLY" };
    start().on("GET /event-templates", [template, other]);
    await open();
    await userEvent.click(screen.getByRole("radio", { name: /Offsite/ }));
    await userEvent.click(screen.getByRole("radio", { name: /Board meeting/ }));
    await next();
    expect(screen.getByLabelText(/^Title/)).toHaveValue("Board meeting");
    expect(screen.getByLabelText("Visibility")).toHaveValue("INVITE_ONLY");
    await press("Back");
    await userEvent.click(screen.getByRole("radio", { name: /^Custom/ }));
    await next();
    expect(screen.getByLabelText(/^Title/)).toHaveValue("");
    expect(screen.getByLabelText("Visibility")).toHaveValue("ORGANIZATION");
    fill(/^Title/, "Quarter review");
    await press("Back");
    await userEvent.click(screen.getByRole("radio", { name: /Offsite/ }));
    await next();
    expect(screen.getByLabelText(/^Title/)).toHaveValue("Quarter review");
  });

  it("asks for a room again after the capacity changed", async () => {
    start().on("GET /event-templates", [template]).on("GET /resources/availability", (c: Call) => (c.query.get("min_capacity") ? [] : rooms));
    await open();
    await userEvent.click(screen.getByRole("radio", { name: /Offsite/ }));
    await next();
    await next();
    await next();
    await userEvent.click(await screen.findByRole("radio", { name: /Blue room/ }));
    await press("Back");
    await press("Back");
    fill("Capacity", "500");
    await next();
    await next();
    expect(await screen.findByRole("radio", { name: "No room" })).toBeChecked();
  });

  it("goes back to the form when the event is refused", async () => {
    start().on("POST /events", error(403, "permission_denied", "No"));
    await open();
    await next();
    fill(/^Title/, "Lunch");
    for (let i = 0; i < 3; i++) await next();
    await press("Save draft");
    expect(await screen.findByText("Event draft")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Open event" })).not.toBeInTheDocument();
    await press("Back");
    expect(screen.getByRole("button", { name: "Save draft" })).toBeInTheDocument();
  });
});

describe("series", () => {
  const occurrence = (n: number, status: string) => ({
    id: uuid(100 + n), occurrence_key: `k${n}`, starts_at: hours(48 * n), ends_at: hours(48 * n + 1), status, is_exception: false,
  });
  const series = (statuses: string[], over: object = {}) => ({
    id: SERIES, title: "Standup", organizer_user_id: USER_ID, freq: "WEEKLY", interval: 1, by_weekday: [0, 2], count: 4, until: null,
    duration_minutes: 60, published: false, status: "ACTIVE", version: 6,
    occurrences: statuses.map((x, i) => occurrence(i + 1, x)), ...over,
  });
  const show = (statuses: string[], requiresApproval = false) => start().on(`GET ${S}`, series(statuses))
    .on("GET /event-series", [series(statuses)])
    .on(`GET /events/${uuid(101)}`, event({ id: uuid(101), status: "DRAFT", requires_approval: requiresApproval }));

  it("publishes drafts that need no approval and ends the series after a confirmation", async () => {
    const server = show(["DRAFT", "DRAFT"]).on(`POST ${S}/publish`, {}).on(`POST ${S}/end`, {});
    renderApp("/events/series");
    await userEvent.click(await screen.findByRole("link", { name: "Standup" }));
    await press("Publish series");
    expect(await screen.findByText("Series updated")).toBeInTheDocument();
    expect(server.called("POST", `${S}/publish`)).toHaveLength(1);
    expect(screen.queryByRole("button", { name: "Submit for approval" })).not.toBeInTheDocument();
    await press("End series");
    expect(server.called("POST", `${S}/end`)).toHaveLength(0);
    await userEvent.click((await dialog()).getAllByRole("button").at(-1)!);
    await waitFor(() => expect(server.called("POST", `${S}/end`)).toHaveLength(1));
  });

  it("shows an occurrence as published right after the series was", async () => {
    const id = uuid(101);
    const server = show(["DRAFT"]).on(`GET /events/${id}/participants`, people([])).on(`GET /events/${id}/sessions`, []).on(`GET /events/${id}/guests`, []);
    server.on(`POST ${S}/publish`, () => {
      server.on(`GET ${S}`, series(["SCHEDULED"])).on(`GET /events/${id}`, event({ id, status: "SCHEDULED" }));
      return {};
    });
    renderApp(`/events/series/${SERIES}`);
    await press("Publish series");
    await userEvent.click(within(await screen.findByRole("table")).getByRole("link"));
    expect(await screen.findByRole("button", { name: "Start" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Publish" })).not.toBeInTheDocument();
  });

  it("submits drafts that need approval instead of publishing them", async () => {
    const server = show(["DRAFT"], true).on(`POST ${S}/submit`, {});
    renderApp(`/events/series/${SERIES}`);
    await press("Submit for approval");
    await waitFor(() => expect(server.called("POST", `${S}/submit`)).toHaveLength(1));
    expect(screen.queryByRole("button", { name: "Publish series" })).not.toBeInTheDocument();
  });

  it("offers neither while the occurrences wait for approval", async () => {
    show(["PENDING_APPROVAL"], true);
    renderApp(`/events/series/${SERIES}`);
    expect(await screen.findByRole("button", { name: "End series" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Publish series|Submit/ })).not.toBeInTheDocument();
  });

  it("sends only what changed and confirms it", async () => {
    const server = show(["DRAFT"]).on(`PATCH ${S}`, {});
    renderApp(`/events/series/${SERIES}`);
    await press("Edit future occurrences");
    fill(/^New start time/, "11:30");
    fill("Duration (minutes)", "45");
    fill(/^Apply from date/, "2027-02-01");
    await press("Save");
    expect(await screen.findByText("Series updated")).toBeInTheDocument();
    const call = server.called("PATCH", S)[0];
    expect(call.headers["If-Match"]).toBe('"6"');
    expect(call.body).toEqual({ start_time: "11:30", duration_minutes: 45, from_date: "2027-02-01" });
  });

  it("keeps the title another person gave the series while the form was open", async () => {
    const server = show(["DRAFT"]).on(`PATCH ${S}`, error(412, "precondition_failed", "x"));
    renderApp(`/events/series/${SERIES}`);
    await press("Edit future occurrences");
    server.on(`GET ${S}`, series(["DRAFT"], { title: "Daily sync", version: 7 }));
    fill("Duration (minutes)", "45");
    await press("Save");
    await press("Reload latest data");
    await waitFor(() => expect(screen.getByLabelText(/^Title/)).toHaveValue("Daily sync"));
    fill("Duration (minutes)", "45");
    server.on(`PATCH ${S}`, {});
    await press("Save");
    await waitFor(() => expect(server.called("PATCH", S)).toHaveLength(2));
    expect(server.called("PATCH", S)[1]).toMatchObject({ body: { duration_minutes: 45 }, headers: { "If-Match": '"7"' } });
  });

  it("invites a department to all occurrences", async () => {
    const server = show(["DRAFT"]).on(`POST ${S}/invitations`, { invited: 3, already_participating: 1 });
    renderApp(`/events/series/${SERIES}`);
    await press("Invite to all occurrences");
    const d = await dialog();
    await userEvent.click(await d.findByRole("checkbox", { name: "Sales" }));
    await userEvent.click(d.getByRole("button", { name: "Invite" }));
    expect(await screen.findByText("Invited 3; 1 already participating")).toBeInTheDocument();
    expect(server.called("POST", `${S}/invitations`)[0].body).toEqual({ user_ids: [], department_ids: [SALES] });
  });
});

describe("event templates", () => {
  const own = {
    id: uuid(20), organization_id: ORG_ID, key: "party", name: "Party", category: "social", description: "", capabilities: ["rsvp"],
    requires_approval: false, default_duration_minutes: 90, default_visibility: "ORGANIZATION", version: 1, archived: false,
  };
  const show = () => start([...ADMIN, "events.manage_templates"])
    .on("GET /event-templates", [own, { ...own, id: uuid(21), organization_id: null, name: "Meeting" }]);

  it("creates a template with valid values only", async () => {
    const server = show().on("POST /event-templates", own);
    renderApp("/events/templates");
    await press("New template");
    const save = screen.getByRole("button", { name: "Save" });
    fill(/^Key/, "Team Day");
    fill(/^Name/, "Team day");
    expect(save).toBeDisabled();
    fill(/^Key/, "team_day");
    await userEvent.click(screen.getByRole("checkbox", { name: "Room booking" }));
    fill("Default duration (minutes)", "20000");
    expect(save).toBeDisabled();
    fill("Default duration (minutes)", "480");
    await userEvent.click(save);
    expect(await screen.findByText("Template saved")).toBeInTheDocument();
    expect(server.called("POST", "/event-templates")[0].body).toEqual({
      key: "team_day", name: "Team day", category: "meeting", description: "", capabilities: ["rsvp", "booking"],
      requires_approval: false, default_duration_minutes: 480, default_visibility: "ORGANIZATION",
    });
  });

  it("archives an own template and leaves system templates alone", async () => {
    const server = show().on(`PATCH /event-templates/${own.id}`, own);
    renderApp("/events/templates");
    expect(await screen.findByText("System")).toBeInTheDocument();
    await userEvent.click(screen.getByLabelText("Show archived"));
    await waitFor(() => expect(server.called("GET", "/event-templates").at(-1)?.query.get("include_archived")).toBe("true"));
    await press("Archive");
    expect(await screen.findByText("Template saved")).toBeInTheDocument();
    expect(server.called("PATCH", /event-templates/)[0].body).toEqual({ archived: true });
  });

  it("is closed to people without the permission", async () => {
    const server = start(EMPLOYEE);
    renderApp("/events/templates");
    await waitFor(() => expect(server.called("GET", "/modules").length).toBeGreaterThan(0));
    expect(await screen.findByText("You do not have access to this page.")).toBeInTheDocument();
    expect(server.called("GET", "/event-templates")).toHaveLength(0);
  });
});

describe("event page", () => {
  const show = (over: object = {}, perms = ADMIN) => start(perms).on(`GET ${E}`, event(over));
  const tab = async (name: string | RegExp) => userEvent.click(await screen.findByRole("tab", { name }));

  it("finds the own answer in a long participant list", async () => {
    const all = [...Array.from({ length: 200 }, (_, i) => person(i)), person(201, { user_id: USER_ID, rsvp_status: "ACCEPTED" })];
    show().on(`GET ${E}/participants`, (c: Call) => {
      const from = Number(c.query.get("offset") ?? 0);
      return { ...people(all.slice(from, from + 200)), total: all.length, offset: from };
    });
    renderApp(E);
    await waitFor(() => expect(screen.getByRole("button", { name: "Going" })).toHaveAttribute("aria-pressed", "true"));
  });

  it("offers no answer to a person whose participation was cancelled", async () => {
    show({ organizer_user_id: OTHER_ID }).on(`GET ${E}/participants`, people([person(1, { user_id: USER_ID, rsvp_status: "CANCELLED" })]));
    renderApp(E);
    expect(await screen.findByText("The organizer cancelled your participation.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Going" })).not.toBeInTheDocument();
  });

  it("offers no answer to a person who is not on an invitation-only list", async () => {
    show({ visibility: "INVITE_ONLY" });
    renderApp(E);
    expect(await screen.findByText("Only invited people can respond.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Going" })).not.toBeInTheDocument();
  });

  it("edits a draft, wants a link for a hybrid event and refreshes the list", async () => {
    const server = show({ status: "DRAFT" }).on(`PATCH ${E}`, event({ status: "DRAFT", title: "Town hall" }))
      .on("GET /events", page([event({ status: "DRAFT" })], 20));
    renderApp("/events");
    await userEvent.click(await screen.findByRole("link", { name: "All hands" }));
    await press("Edit");
    fill(/^Title/, "Town hall");
    fill("Capacity", "30");
    await userEvent.selectOptions(screen.getByLabelText("Location type"), "HYBRID");
    expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
    fill("Meeting link", "https://meet.acme.test/2");
    await press("Save");
    expect(await screen.findByRole("heading", { name: "Town hall" })).toBeInTheDocument();
    const call = server.called("PATCH", E)[0];
    expect(call.headers["If-Match"]).toBe('"4"');
    expect(call.body).toMatchObject({ title: "Town hall", capacity: 30, location_mode: "HYBRID", online_url: "https://meet.acme.test/2" });
    server.on("GET /events", page([event({ status: "DRAFT", title: "Town hall" })], 20));
    await userEvent.click(screen.getAllByRole("link", { name: "Events" })[0]);
    expect(await screen.findByRole("link", { name: "Town hall" })).toBeInTheDocument();
  });

  it("does not overwrite what another person saved while the form was open", async () => {
    const server = show({ status: "DRAFT" }).on(`PATCH ${E}`, error(412, "precondition_failed", "x"));
    renderApp(E);
    await press("Edit");
    fill("Capacity", "30");
    server.on(`GET ${E}`, event({ status: "DRAFT", title: "Renamed by Taras", version: 5 }));
    await press("Save");
    expect(await screen.findByText(/Someone else updated this event/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
    await press("Reload latest data");
    await waitFor(() => expect(screen.getByLabelText(/^Title/)).toHaveValue("Renamed by Taras"));
    server.on(`PATCH ${E}`, event({ status: "DRAFT", version: 6 }));
    await press("Save");
    await waitFor(() => expect(server.called("PATCH", E)).toHaveLength(2));
    expect(server.called("PATCH", E)[1].headers["If-Match"]).toBe('"5"');
  });

  it("moves an event that changed meanwhile only after its new time was loaded", async () => {
    const server = show().on(`POST ${E}/reschedule`, error(412, "precondition_failed", "x"));
    renderApp(E);
    await press("Reschedule");
    const moved = event({ starts_at: "2027-03-01T08:00:00.000Z", ends_at: "2027-03-01T10:00:00.000Z", version: 5 });
    server.on(`GET ${E}`, moved);
    await userEvent.click((await dialog()).getByRole("button", { name: "Reschedule" }));
    await press("Reload latest data");
    await waitFor(() => expect(screen.getByLabelText("New start")).toHaveValue("2027-03-01T10:00"));
    server.on(`POST ${E}/reschedule`, moved);
    await userEvent.click((await dialog()).getByRole("button", { name: "Reschedule" }));
    await waitFor(() => expect(server.called("POST", `${E}/reschedule`)[1]?.headers["If-Match"]).toBe('"5"'));
  });

  it("moves a published event with the version it was loaded with", async () => {
    const server = show().on(`POST ${E}/reschedule`, event({ version: 5 }));
    renderApp(E);
    await press("Reschedule");
    const d = await dialog();
    fireEvent.change(d.getByLabelText("New start"), { target: { value: "2027-03-01T10:00" } });
    fireEvent.change(d.getByLabelText("New end"), { target: { value: "2027-03-01T09:00" } });
    expect(d.getByRole("button", { name: "Reschedule" })).toBeDisabled();
    fireEvent.change(d.getByLabelText("New end"), { target: { value: "2027-03-01T12:00" } });
    fireEvent.change(d.getByLabelText("Reason (optional)"), { target: { value: "Room is taken" } });
    await userEvent.click(d.getByRole("button", { name: "Reschedule" }));
    expect(await screen.findByText("Event rescheduled.")).toBeInTheDocument();
    const call = server.called("POST", `${E}/reschedule`)[0];
    expect(call.headers["If-Match"]).toBe('"4"');
    expect(call.body).toEqual({ starts_at: "2027-03-01T08:00:00.000Z", ends_at: "2027-03-01T10:00:00.000Z", reason: "Room is taken" });
  });

  it("cancels with a reason and shows a refusal", async () => {
    const server = show().on(`POST ${E}/cancel`, error(409, "invalid_transition", "x"));
    renderApp(E);
    await press("Cancel event");
    const d = await dialog();
    fireEvent.change(d.getByRole("textbox"), { target: { value: "Speaker is ill" } });
    await userEvent.click(d.getByRole("button", { name: "Cancel event" }));
    await waitFor(() => expect(server.called("POST", `${E}/cancel`)[0]?.body).toEqual({ reason: "Speaker is ill" }));
    expect(screen.getByRole("dialog")).toBeInTheDocument();
    server.on(`POST ${E}/cancel`, event({ status: "CANCELLED", status_reason: "Speaker is ill" }));
    await userEvent.click(d.getByRole("button", { name: "Cancel event" }));
    expect(await screen.findByRole("button", { name: "Archive" })).toBeInTheDocument();
  });

  it("shows what became of the room after the event was cancelled", async () => {
    const booking = { id: uuid(30), status: "CONFIRMED", starts_at: hours(48), ends_at: hours(50) };
    const server = show({ capabilities: ["booking"] }).on("GET /bookings", page([booking], 20));
    server.on(`POST ${E}/cancel`, () => {
      server.on("GET /bookings", page([{ ...booking, status: "CANCELLED" }], 20));
      return event({ capabilities: ["booking"], status: "CANCELLED" });
    });
    renderApp(E);
    const room = await screen.findByText(/^Room booking/);
    expect(room).toHaveTextContent("confirmed");
    await press("Cancel event");
    await userEvent.click((await dialog()).getByRole("button", { name: "Cancel event" }));
    await waitFor(() => expect(screen.getByText(/^Room booking/)).toHaveTextContent("cancelled"));
  });

  it("shows the current status when another person changed the event first", async () => {
    const server = show().on(`POST ${E}/start`, error(409, "invalid_transition", "x"));
    renderApp(E);
    await screen.findByRole("button", { name: "Start" });
    server.on(`GET ${E}`, event({ status: "ACTIVE" }));
    await press("Start");
    expect(await screen.findByRole("button", { name: "Complete" })).toBeInTheDocument();
  });

  it("does not offer a rejection reason as the reason to cancel", async () => {
    show({ status: "PENDING_APPROVAL", organizer_user_id: OTHER_ID }, [...ADMIN, "events.cancel"]);
    renderApp(E);
    await press("Reject");
    fireEvent.change((await dialog()).getByRole("textbox"), { target: { value: "Too expensive" } });
    await userEvent.click((await dialog()).getByRole("button", { name: "Back" }));
    await press("Cancel event");
    expect((await dialog()).getByRole("textbox")).toHaveValue("");
  });

  it("shows the room, food order and expense of the event", async () => {
    show({ capabilities: ["booking", "food", "finance"] })
      .on("GET /bookings", page([{ id: uuid(30), status: "CONFIRMED", starts_at: hours(48), ends_at: hours(50) }], 20))
      .on("GET /food/sessions", [{ id: uuid(31), event_id: EV, title: "Lunch", status: "OPEN" }, { id: uuid(32), event_id: null, title: "Other", status: "OPEN" }])
      .on("GET /finance/requests", page([{ id: uuid(33), title: "Venue", estimated_amount_minor: 5000, currency: "UAH", status: "DRAFT" }], 20));
    renderApp(E);
    expect(await screen.findByRole("link", { name: /Lunch/ })).toHaveAttribute("href", `/food/${uuid(31)}`);
    expect(await screen.findByRole("link", { name: /Venue/ })).toHaveAttribute("href", `/finance/${uuid(33)}`);
    expect(screen.queryByRole("link", { name: /Other/ })).not.toBeInTheDocument();
  });

  it("checks the person in while the event is open for it", async () => {
    const server = show({ status: "ACTIVE", starts_at: hours(-1), ends_at: hours(1) }).on(`POST ${E}/check-in`, { status: "LATE" });
    renderApp(E);
    await press("Check in");
    expect(await screen.findByText("late")).toBeInTheDocument();
    expect(server.called("POST", `${E}/check-in`)).toHaveLength(1);
  });

  it("invites and removes participants", async () => {
    const server = show().on(`GET ${E}/participants`, people([person(1, { full_name: "Ira" }), person(2, { full_name: "Gone", rsvp_status: "CANCELLED" })]))
      .on(`POST ${E}/invitations`, { invited: 1, already_participating: 0 }).on(`DELETE ${E}/participants/${uuid(1001)}`, { status: 204 });
    renderApp(E);
    await tab("Participants");
    await press("Invite");
    const d = await dialog();
    expect(d.getByRole("button", { name: "Invite" })).toBeDisabled();
    await userEvent.click(await d.findByRole("checkbox", { name: /Taras/ }));
    await userEvent.click(d.getByRole("button", { name: "Invite" }));
    await waitFor(() => expect(server.called("POST", `${E}/invitations`)[0]?.body).toEqual({ user_ids: [OTHER_ID], department_ids: [] }));
    const remove = await screen.findAllByRole("button", { name: "Remove" });
    expect(remove).toHaveLength(1);
    await userEvent.click(remove[0]);
    await userEvent.click((await dialog()).getByRole("button", { name: "Remove" }));
    expect(await screen.findByText("Participant removed")).toBeInTheDocument();
    expect(server.called("DELETE", /participants/)).toHaveLength(1);
  });

  it("adds an agenda session inside the event and deletes one after a confirmation", async () => {
    const day = { starts_at: "2027-03-01T08:00:00Z", ends_at: "2027-03-01T16:00:00Z" };
    const session = { id: uuid(50), title: "Keynote", description: "", speaker: "Ira", location_text: "Hall", ...day };
    const server = show(day).on(`GET ${E}/sessions`, [session]).on(`POST ${E}/sessions`, session)
      .on(`PUT ${E}/sessions/${uuid(50)}`, session).on(`DELETE ${E}/sessions/${uuid(50)}`, { status: 204 });
    renderApp(E);
    await tab("Agenda");
    await press("Add session");
    fill(/^Session title/, "Workshop");
    fill(/^Ends/, "2027-03-01T19:00");
    expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
    expect(screen.getByText("The session must be within the event.")).toBeInTheDocument();
    fill(/^Ends/, "2027-03-01T12:00");
    await press("Save");
    expect(await screen.findByText("Session saved")).toBeInTheDocument();
    expect(server.called("POST", `${E}/sessions`)[0].body).toEqual({
      title: "Workshop", description: "", speaker: null, location_text: null,
      starts_at: "2027-03-01T08:00:00.000Z", ends_at: "2027-03-01T10:00:00.000Z",
    });
    await press("Edit");
    fill("Speaker", "Taras");
    await press("Save");
    await waitFor(() => expect(server.called("PUT", /sessions/)[0]?.body).toMatchObject({ title: "Keynote", speaker: "Taras", location_text: "Hall" }));
    await press("Delete");
    await userEvent.click((await dialog()).getByRole("button", { name: "Delete" }));
    await waitFor(() => expect(server.called("DELETE", /sessions/)).toHaveLength(1));
    expect(await screen.findByText("Session deleted")).toBeInTheDocument();
  });

  it("records attendance and issues a check-in code", async () => {
    const list = { items: [], summary: {} };
    const server = show({ status: "ACTIVE" }).on(`GET ${E}/participants`, people([person(1, { full_name: "Ira", rsvp_status: "ACCEPTED" })]))
      .on(`GET ${E}/attendance`, list)
      .on(`PUT ${E}/attendance`, {
        items: [{ user_id: uuid(1001), full_name: "Ira", status: "PRESENT", method: "MANUAL", recorded_at: hours(0) }], summary: { PRESENT: 1 },
      })
      .on(`POST ${E}/check-in-code`, { token: "secret-code-123456", expires_at: hours(2), check_in_url: "https://acme.test/x" });
    renderApp(E);
    await tab(/attendance/i);
    await press("Issue / rotate QR code");
    expect(await screen.findByText("secret-code-123456")).toBeInTheDocument();
    await userEvent.selectOptions(await screen.findByLabelText("Attendance of Ira"), "PRESENT");
    await press("Save");
    expect(await screen.findByText("Attendance saved")).toBeInTheDocument();
    expect(server.called("PUT", `${E}/attendance`)[0].body).toEqual({ entries: [{ user_id: uuid(1001), status: "PRESENT" }] });
    expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
  });

  it("checks in a guest", async () => {
    const guest = { id: uuid(60), full_name: "Ira Guest", email: null, company: "Beta", status: "INVITED" };
    const server = show().on(`GET ${E}/guests`, [guest]).on(`POST ${E}/guests/${uuid(60)}/check-in`, { ...guest, status: "CHECKED_IN" });
    renderApp(E);
    await tab("Guests");
    await userEvent.click(within((await screen.findByText("Ira Guest")).closest("tr")!).getByRole("button"));
    await waitFor(() => expect(server.called("POST", /check-in$/)).toHaveLength(1));
  });
});

it("uses the organization policy for a series too", async () => {
  const on = modules().map((m) => (m.id === "events" ? { ...m, settings: { require_approval_for_all: true } } : m));
  start().on("GET /modules", on).on(`GET ${S}`, {
    id: SERIES, title: "Standup", freq: "DAILY", interval: 1, by_weekday: [], count: 2, until: null, duration_minutes: 30, published: false,
    status: "ACTIVE", version: 1, occurrences: [{ id: EV, starts_at: hours(48), ends_at: hours(49), status: "DRAFT", is_exception: false }],
  }).on(`GET ${E}`, event({ status: "DRAFT" }));
  renderApp(`/events/series/${SERIES}`);
  expect(await screen.findByRole("button", { name: "Submit for approval" })).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Publish series" })).not.toBeInTheDocument();
});
