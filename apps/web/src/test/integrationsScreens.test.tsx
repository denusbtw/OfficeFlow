import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { checkContract, contractServer, page, uuid } from "./contract";
import { ADMIN, EMPLOYEE, me, signedIn } from "./fixtures";
import { renderApp } from "./render";
import { error, type Call } from "./server";

afterEach(() => {
  vi.unstubAllGlobals();
  localStorage.clear();
  checkContract();
});

const ALL = [...ADMIN, "integrations.manage_calendars", "integrations.manage_telegram"];
const T = "2026-12-01T10:00:00Z";
const HOOK = uuid(1);
const hook = (over: object = {}) => ({
  id: HOOK, url: "https://erp.acme.test/hook", description: "ERP", event_types: ["event.published"], active: true, secret_hint: "ab12",
  created_at: T, updated_at: T, ...over,
});
const delivery = (n: number, status: string) => ({
  id: uuid(100 + n), message_id: uuid(200 + n), event_type: `type.${status.toLowerCase()}`, status, attempts: 2, next_attempt_at: T,
  last_status_code: 500, last_error: status === "DEAD" ? "timeout" : null, delivered_at: null, created_at: T,
});
const token = (n: number, over: object = {}) => ({
  id: uuid(300 + n), name: `Token ${n}`, display_prefix: "of_abc", scopes: ["events.read"], expires_at: "2099-01-01T00:00:00Z",
  last_used_at: null, revoked_at: null, previous_expires_at: null, created_at: T, ...over,
});

const start = (perms = ALL) => signedIn(contractServer(), perms).on("GET /webhooks", [hook()])
  .on("GET /webhooks/event-types", ["event.published", "booking.approved"]).on(`GET /webhooks/${HOOK}/deliveries`, page([], 20));
const open = async (name?: string) => {
  renderApp("/integrations");
  if (name) await userEvent.click(await screen.findByRole("tab", { name }));
};
const press = async (name: string | RegExp) => userEvent.click(await screen.findByRole("button", { name }));
const fill = (label: string | RegExp, value: string) => fireEvent.change(screen.getByLabelText(label), { target: { value } });
const dialog = async () => within(await screen.findByRole("dialog"));
const confirm = async (name: string) => userEvent.click((await dialog()).getByRole("button", { name }));

describe("webhooks", () => {
  it("creates a webhook and shows its secret once", async () => {
    const server = start().on("POST /webhooks", { ...hook(), secret: "whsec_1" });
    await open();
    await press("Add webhook");
    const create = (await dialog()).getByRole("button", { name: "Create" });
    fill("HTTPS URL", "https://crm.acme.test/in");
    expect(create).toBeDisabled();
    await userEvent.click(await screen.findByLabelText("booking.approved"));
    await userEvent.click(create);
    expect(await screen.findByText("whsec_1")).toBeInTheDocument();
    expect(server.called("POST", "/webhooks")[0].body).toEqual({ url: "https://crm.acme.test/in", event_types: ["booking.approved"], description: "" });
    await press("I have stored it");
    expect(screen.queryByText("whsec_1")).not.toBeInTheDocument();
  });

  it("edits, rotates and deletes a webhook", async () => {
    const server = start().on(`PATCH /webhooks/${HOOK}`, hook()).on(`POST /webhooks/${HOOK}/rotate-secret`, { ...hook(), secret: "whsec_2" })
      .on(`DELETE /webhooks/${HOOK}`, { status: 204 });
    await open();
    await press("Edit");
    await userEvent.click(screen.getByLabelText("Active"));
    await press("Save");
    expect(await screen.findByText("Saved")).toBeInTheDocument();
    expect(server.called("PATCH", `/webhooks/${HOOK}`)[0].body).toEqual({ url: hook().url, description: "ERP", active: false });
    await press("Rotate secret");
    await confirm("Rotate secret");
    expect(await screen.findByText("whsec_2")).toBeInTheDocument();
    await press("I have stored it");
    await press("Delete");
    await confirm("Delete");
    expect(await screen.findByText("Deleted")).toBeInTheDocument();
  });

  it("sends a ping and redelivers only what is not queued", async () => {
    const server = start().on(`GET /webhooks/${HOOK}/deliveries`, page([delivery(1, "DEAD"), delivery(2, "PENDING"), delivery(3, "DELIVERED")], 20))
      .on(`POST /webhooks/${HOOK}/ping`, { status: 202, body: delivery(4, "PENDING") })
      .on(`POST /webhooks/${HOOK}/deliveries/${uuid(101)}/redeliver`, error(500, "internal_error"));
    await open();
    await press("Ping");
    expect(await screen.findByText("Ping queued")).toBeInTheDocument();
    await press("Deliveries");
    expect(await screen.findByText("timeout")).toBeInTheDocument();
    const again = screen.getAllByRole("button", { name: "Redeliver" });
    expect(again).toHaveLength(1);
    await userEvent.click(again[0]);
    await waitFor(() => expect(server.called("POST", /redeliver/)).toHaveLength(1));
    server.on(`POST /webhooks/${HOOK}/deliveries/${uuid(101)}/redeliver`, delivery(1, "PENDING"));
    await userEvent.click(screen.getByRole("button", { name: "Redeliver" }));
    expect(await screen.findByText("Redelivery queued")).toBeInTheDocument();
  });

  it("offers no sending for an inactive webhook", async () => {
    start().on("GET /webhooks", [hook({ active: false })]).on(`GET /webhooks/${HOOK}/deliveries`, page([delivery(1, "DEAD")], 20));
    await open();
    await press("Deliveries");
    expect(await screen.findByText("timeout")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Ping|Redeliver/ })).not.toBeInTheDocument();
  });
});

describe("API tokens", () => {
  it("creates tokens one after another with an empty form each time", async () => {
    const server = start().on("GET /api-tokens", []).on("GET /api-tokens/scopes", ["events.read", "bookings.read"])
      .on("POST /api-tokens", { ...token(1), token: "of_secret" });
    await open("API tokens");
    await press("New token");
    fill("Name", "ERP");
    await userEvent.click(await screen.findByLabelText("events.read"));
    const create = (await dialog()).getByRole("button", { name: "Create" });
    fill("Expires in (days)", "400");
    expect(create).toBeDisabled();
    fill("Expires in (days)", "30");
    await userEvent.click(create);
    expect(await screen.findByText("of_secret")).toBeInTheDocument();
    expect(server.called("POST", "/api-tokens")[0].body).toEqual({ name: "ERP", scopes: ["events.read"], expires_in_days: 30 });
    await press("I have stored it");
    await press("New token");
    expect(screen.getByLabelText("Name")).toHaveValue("");
    expect(screen.getByLabelText("events.read")).not.toBeChecked();
  });

  it("rotates only an active token and revokes after a confirmation", async () => {
    const server = start().on("GET /api-tokens", [token(1), token(2, { expires_at: "2026-01-01T00:00:00Z" }), token(3, { revoked_at: T })])
      .on(`POST /api-tokens/${uuid(301)}/rotate`, { ...token(1), token: "of_new" }).on(`DELETE /api-tokens/${uuid(301)}`, { status: 204 });
    await open("API tokens");
    expect(await screen.findByText(/Token 3/)).toBeInTheDocument();
    expect(screen.getAllByRole("button", { name: "Rotate" })).toHaveLength(1);
    await press("Rotate");
    expect(await screen.findByText("of_new")).toBeInTheDocument();
    await press("I have stored it");
    await userEvent.click(within(screen.getByRole("row", { name: /Token 1/ })).getByRole("button", { name: "Revoke" }));
    await confirm("Revoke");
    expect(await screen.findByText("Token revoked")).toBeInTheDocument();
    expect(server.called("DELETE", /api-tokens/)).toHaveLength(1);
  });
});

describe("calendars and Telegram", () => {
  it("separates configured transport from observed checks and hides revoked actions", async () => {
    const row = { id: uuid(40), name: "Untested calendar", provider: "GOOGLE", status: "ACTIVE", has_credentials: true,
      last_checked_at: null, last_error: null, revoked_at: null, created_at: T };
    start().on("GET /calendar-connections", [
      row, { ...row, id: uuid(41), name: "Demo calendar", provider: "MOCK", last_checked_at: T, provider_mode: "MOCK", check_status: "SUCCEEDED" },
      { ...row, id: uuid(42), name: "Revoked calendar", status: "REVOKED", last_checked_at: T, revoked_at: T },
      { ...row, id: uuid(43), name: "Failed calendar", status: "ERROR", last_checked_at: T, last_error: "Provider unavailable" },
    ]).on("GET /calendar-sync-issues", page([], 50));
    await open("Calendars");
    const result = (name: string) => within(screen.getByText(name).closest("li")!);
    await screen.findByText("Untested calendar");
    expect(result("Untested calendar").getByText("LIVE")).toBeInTheDocument();
    expect(result("Untested calendar").getByText("Not checked")).toBeInTheDocument();
    expect(result("Demo calendar").getByText("MOCK", { selector: ".badge" })).toBeInTheDocument();
    expect(result("Demo calendar").getByText("Check passed")).toBeInTheDocument();
    expect(result("Revoked calendar").getByText("DISCONNECTED")).toBeInTheDocument();
    expect(result("Revoked calendar").queryByRole("button")).not.toBeInTheDocument();
    expect(result("Failed calendar").getByText("Check failed")).toBeInTheDocument();
    expect(result("Failed calendar").getByText("Provider unavailable")).toBeInTheDocument();
    expect(screen.getByText("Last check passed").nextElementSibling).toHaveTextContent(/^1$/);
  });

  it("shows disconnected only after a successful empty connection response and reads resolved sync history", async () => {
    const issue = { id: uuid(44), resource_id: null, booking_id: null, kind: "conflict", detail: "Resolved overlap",
      status: "RESOLVED", resolved_at: T, resolved_by_user_id: uuid(45), created_at: T };
    const server = start().on("GET /calendar-connections", []).on("GET /calendar-sync-issues", ({ query }: Call) => page(query.get("status") === "RESOLVED" ? [issue] : [], 50));
    await open("Calendars");
    expect(await screen.findByText("DISCONNECTED")).toBeInTheDocument();
    await userEvent.selectOptions(screen.getByRole("combobox", { name: "Show sync issues" }), "RESOLVED");
    expect(await screen.findByText("Resolved overlap", { exact: false })).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Resolved sync issues" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Mark resolved" })).not.toBeInTheDocument();
    expect(server.called("GET", "/calendar-sync-issues").at(-1)?.query.get("status")).toBe("RESOLVED");
  });

  it("does not turn an API read error into disconnected health", async () => {
    start().on("GET /calendar-connections", error(500, "unavailable", "Cannot read calendars")).on("GET /calendar-sync-issues", page([], 50));
    await open("Calendars");
    await screen.findByText("Cannot read calendars");
    expect(screen.queryByText("DISCONNECTED")).not.toBeInTheDocument();
    expect(screen.queryByText("Last check passed")).not.toBeInTheDocument();
  });

  it("tests a connection and resolves a sync issue", async () => {
    const connection = {
      id: uuid(10), name: "Main", provider: "MOCK", status: "ACTIVE", has_credentials: false, last_checked_at: null, last_error: null, revoked_at: null, created_at: T,
    };
    const issue = { id: uuid(11), resource_id: null, booking_id: null, kind: "conflict", detail: "Overlaps", status: "OPEN", resolved_at: null, resolved_by_user_id: null, created_at: T };
    const server = start().on("GET /calendar-connections", [connection]).on("GET /calendar-sync-issues", page([issue], 50))
      .on(`POST /calendar-connections/${uuid(10)}/test`, { ...connection, status: "ERROR", last_error: "down" })
      .on(`POST /calendar-sync-issues/${uuid(11)}/resolve`, issue);
    await open("Calendars");
    await press("Test");
    expect((await screen.findByText(/^Connection: /)).closest(".toast")).toHaveClass("toast-bad");
    await press("Mark resolved");
    expect(await screen.findByText("Resolved")).toBeInTheDocument();
    expect(server.called("GET", "/calendar-sync-issues").length).toBeGreaterThan(1);
  });

  it("connects a group, chooses its events and disconnects it", async () => {
    const group = { id: uuid(20), chat_id: -100, title: "Office chat", chat_type: "group", event_types: ["event.published"], status: "ACTIVE", created_at: T, revoked_at: null };
    const sent = { id: uuid(21), destination_id: group.id, text: "Party tonight", status: "FAILED", attempts: 3, last_error: "bot was kicked", created_at: T, sent_at: null };
    const server = start().on("GET /telegram/destinations", [group]).on("GET /telegram/group-messages", page([sent], 20))
      .on("GET /telegram/group-event-types", ["event.published", "food.opened"]).on("POST /telegram/destinations/link-code", { command: "/link 1234", expires_at: T })
      .on(`PATCH /telegram/destinations/${group.id}`, group).on(`POST /telegram/destinations/${group.id}/revoke`, group);
    await open("Telegram");
    expect(await screen.findByText("bot was kicked")).toBeInTheDocument();
    await press("Connect a group");
    expect(await screen.findByText("/link 1234")).toBeInTheDocument();
    await press("Choose events");
    await userEvent.click(await screen.findByLabelText("food.opened"));
    await userEvent.click(screen.getByLabelText("event.published"));
    await press("Save");
    await waitFor(() => expect(server.called("PATCH", /destinations/)[0]?.body).toEqual({ event_types: ["food.opened"] }));
    await press("Disconnect");
    await confirm("Disconnect");
    expect(await screen.findByText("Group disconnected")).toBeInTheDocument();
  });
});

describe("outbox and jobs", () => {
  const dead = { id: uuid(30), event_id: uuid(31), event_type: "event.published", payload_version: 1, payload: {}, correlation_id: null, consumer: "email", status: "DEAD", attempts: 8, next_attempt_at: T, last_error: "smtp", delivered_at: null, created_at: T };

  it("replays and discards dead deliveries and finds the discarded ones", async () => {
    const server = start().on("GET /outbox/deliveries", { ...page([dead], 25), total: 30 }).on(`POST /outbox/deliveries/${dead.id}/replay`, dead)
      .on(`POST /outbox/deliveries/${dead.id}/discard`, dead).on("POST /outbox/deliveries/replay-dead", {});
    await open("Outbox");
    await press("Replay");
    expect(await screen.findByText("Replay queued")).toBeInTheDocument();
    await press("Discard");
    await confirm("Discard");
    expect(await screen.findByText("Delivery discarded")).toBeInTheDocument();
    await press("Replay all dead");
    await confirm("Replay all dead");
    await waitFor(() => expect(server.called("POST", "/outbox/deliveries/replay-dead")).toHaveLength(1));
    await press("Next");
    await waitFor(() => expect(server.called("GET", "/outbox/deliveries").at(-1)?.query.get("offset")).toBe("25"));
    await userEvent.selectOptions(screen.getByLabelText("Status"), "DISCARDED");
    await waitFor(() => {
      const q = server.called("GET", "/outbox/deliveries").at(-1)!.query;
      expect([q.get("status"), q.get("offset")]).toEqual(["DISCARDED", "0"]);
    });
  });

  it("shows background jobs to platform operators only", async () => {
    const server = start(EMPLOYEE).on("GET /auth/me", { ...me, is_platform_operator: true }).on("GET /platform/jobs", [
      { name: "outbox", interval_seconds: 5, next_run_at: T, last_started_at: T, last_finished_at: T, last_status: "ok", last_error: "boom", last_result: null, run_count: 9, failure_count: 1 },
    ]);
    await open();
    expect(await screen.findByText("9 / 1")).toBeInTheDocument();
    expect(screen.getByText("boom")).toBeInTheDocument();
    expect(server.called("GET", "/webhooks")).toHaveLength(0);
  });

  it("is closed to everybody else", async () => {
    start(EMPLOYEE);
    await open();
    expect(await screen.findByText("You do not have access to this page.")).toBeInTheDocument();
  });
});
