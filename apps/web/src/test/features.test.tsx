import { act, screen, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import userEvent from "@testing-library/user-event";
import type { AiRun, ToolProposal, EventT, FinanceRequest, FoodSession } from "../api/types";
import { ProposalReview } from "../pages/ai/Assistant";
import { stepsFor, validate, type Draft } from "../pages/events/draft";
import { EventBuilder } from "../pages/events/EventBuilder";
import { availableTransitions } from "../pages/events/EventDetail";
import { cartToLines } from "../pages/food/Food";
import { parseAmount } from "../pages/finance/amount";
import { notificationLink } from "../pages/activity/Activity";
import { bookingError } from "../pages/resources/Resources";
import { ApiError } from "../api/client";
import { SessionProvider, useAuthState } from "../app/session";
import { ADMIN, EMPLOYEE, OTHER_ID, USER_ID, signedIn } from "./fixtures";
import { renderApp, renderWith } from "./render";
import { error, mockServer } from "./server";

const future = (days: number, hour = 10) => {
  const d = new Date(Date.now() + days * 86400000);
  d.setUTCHours(hour, 0, 0, 0);
  return d.toISOString();
};

function event(over: Partial<EventT> = {}): EventT {
  return {
    id: "e1", organizer_user_id: USER_ID, department_id: null, template_id: null, template_version: null, category: "meeting",
    capabilities: ["rsvp"], requires_approval: true, title: "Team offsite", description: "", visibility: "ORGANIZATION",
    location_mode: "ONSITE", location_text: "Room A", online_url: null, starts_at: future(7), ends_at: future(7, 12),
    timezone: "Europe/Kyiv", capacity: null, registration_deadline: null, status: "DRAFT", status_reason: null, version: 1,
    created_at: "2026-01-01T00:00:00Z", updated_at: "2026-01-01T00:00:00Z", ...over,
  } as EventT;
}

describe("event lifecycle rules", () => {
  const can = (perms: string[]) => (p: string) => perms.includes(p);
  it("lets the organizer submit, not approve, an event that needs approval", () => {
    const a = availableTransitions(event(), USER_ID, can(ADMIN));
    expect(a).toContain("submit");
    expect(a).not.toContain("publish");
    expect(availableTransitions(event({ status: "PENDING_APPROVAL" }), USER_ID, can(ADMIN))).not.toContain("approve");
  });
  it("lets an approver who is not the organizer approve or reject", () => {
    const a = availableTransitions(event({ status: "PENDING_APPROVAL", organizer_user_id: OTHER_ID }), USER_ID, can(["events.approve"]));
    expect(a).toEqual(expect.arrayContaining(["approve", "reject"]));
  });
  it("publishes directly when no approval is needed", () => {
    expect(availableTransitions(event({ requires_approval: false }), USER_ID, can([]))).toEqual(expect.arrayContaining(["publish", "cancel"]));
  });
  it("offers nothing on a completed event", () => {
    expect(availableTransitions(event({ status: "COMPLETED" }), USER_ID, can(ADMIN))).toEqual([]);
  });
});

describe("event detail", () => {
  it("submits a draft for approval", async () => {
    const server = signedIn(mockServer())
      .on("GET /events/e1", event())
      .on("GET /events/e1/participants", { items: [], total: 0, limit: 200, offset: 0, summary: {} })
      .on("POST /events/e1/submit", event({ status: "PENDING_APPROVAL" }));
    renderApp("/events/e1");
    await userEvent.click(await screen.findByRole("button", { name: "Submit for approval" }));
    await waitFor(() => expect(server.called("POST", "/events/e1/submit")).toHaveLength(1));
    expect(await screen.findByText("pending approval")).toBeInTheDocument();
  });

  it("requires a reason to reject and sends it", async () => {
    const server = signedIn(mockServer(), ADMIN)
      .on("GET /events/e1", event({ status: "PENDING_APPROVAL", organizer_user_id: OTHER_ID }))
      .on("GET /events/e1/participants", { items: [], total: 0, limit: 200, offset: 0, summary: {} })
      .on("POST /events/e1/reject", event({ status: "REJECTED", organizer_user_id: OTHER_ID }));
    renderApp("/events/e1");
    await userEvent.click(await screen.findByRole("button", { name: "Reject" }));
    const dialogReject = screen.getAllByRole("button", { name: "Reject" }).at(-1)!;
    expect(dialogReject).toBeDisabled();
    await userEvent.type(screen.getByLabelText(/Reason/), "Budget is frozen");
    await userEvent.click(dialogReject);
    await waitFor(() => expect(server.called("POST", "/events/e1/reject")[0]?.body).toEqual({ reason: "Budget is frozen" }));
  });

  it("sends If-Match with the version when editing", async () => {
    const server = signedIn(mockServer())
      .on("GET /events/e1", event({ version: 7 }))
      .on("GET /events/e1/participants", { items: [], total: 0, limit: 200, offset: 0, summary: {} })
      .on("PATCH /events/e1", event({ version: 8, title: "Renamed" }));
    renderApp("/events/e1");
    await userEvent.click(await screen.findByRole("button", { name: "Edit" }));
    const title = screen.getByLabelText("Title");
    await userEvent.clear(title);
    await userEvent.type(title, "Renamed");
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(server.called("PATCH", "/events/e1")).toHaveLength(1));
    const call = server.called("PATCH", "/events/e1")[0];
    expect(call.headers["If-Match"]).toBe('"7"');
    expect((call.body as { title: string }).title).toBe("Renamed");
  });
});

describe("event builder", () => {
  const base: Draft = {
    templateId: null, category: "meeting", title: "", description: "", visibility: "ORGANIZATION", departmentId: "",
    locationMode: "ONSITE", locationText: "", onlineUrl: "", capacity: "", caps: ["rsvp"], start: "", durationMinutes: 60,
    roomId: "", food: null, budget: null, inviteDepartments: [], inviteUsers: [],
  };
  it("shows only the steps the template and modules support", () => {
    expect(stepsFor(base, () => true)).toEqual(["template", "details", "when", "participants", "review"]);
    const all = { ...base, caps: ["rsvp", "booking", "food", "finance"] as Draft["caps"] };
    expect(stepsFor(all, () => true)).toEqual(["template", "details", "when", "room", "food", "budget", "participants", "review"]);
    expect(stepsFor(all, (m) => m !== "food")).not.toContain("food");
  });
  it("validates each step", () => {
    expect(validate(base, "details", null, "UAH")).toContain("Title is required.");
    expect(validate({ ...base, title: "x" }, "details", null, "UAH")).toEqual([]);
    expect(validate(base, "when", new Date(Date.now() - 60000).toISOString(), "UAH")).toContain("The start must be in the future.");
    expect(validate({ ...base, budget: { categoryId: "", amount: "0" } }, "budget", null, "UAH")).toHaveLength(2);
  });
  it("walks through the steps and creates the event with an idempotency key", async () => {
    const server = signedIn(mockServer())
      .on("GET /event-templates", [])
      .on("GET /organizations/current/members", { items: [], total: 0, limit: 200, offset: 0 })
      .on("GET /departments", [])
      .on("POST /events", event({ status: "DRAFT", requires_approval: false, title: "Lunch and learn" }))
      .on("POST /events/e1/publish", event({ status: "SCHEDULED", requires_approval: false }));
    renderWith(<Builder />);
    const next = () => userEvent.click(screen.getByRole("button", { name: "Next" }));
    await screen.findByRole("heading", { name: "Event builder" });
    await next(); // template
    await userEvent.type(screen.getByLabelText(/^Title/), "Lunch and learn");
    await next(); // details
    await next(); // when
    await next(); // participants
    await userEvent.click(await screen.findByRole("button", { name: /Save and (publish|submit)/ }));
    await waitFor(() => expect(server.called("POST", "/events")).toHaveLength(1));
    const create = server.called("POST", "/events")[0];
    expect(create.headers["Idempotency-Key"]).toMatch(/^builder-/);
    expect((create.body as { title: string }).title).toBe("Lunch and learn");
  });
});

function WithSession({ children }: { children: ReactNode }) {
  const auth = useAuthState();
  if (auth.status !== "ready") return null;
  return <SessionProvider session={auth.session}>{children}</SessionProvider>;
}
const Builder = () => <WithSession><EventBuilder /></WithSession>;

describe("booking", () => {
  it("explains a 409 conflict and refreshes availability", async () => {
    const room = { id: "r1", resource_type: "ROOM", name: "Blue room", description: "", location: "2F", capacity: 8, max_booking_minutes: 240, status: "ACTIVE", calendar_mode: "INTERNAL", calendar_connection_id: null, external_calendar_id: null, last_pulled_at: null };
    const server = signedIn(mockServer())
      .on("GET /resources/availability", [{ resource: room, available: true }])
      .on("POST /bookings", error(409, "booking_conflict", "The resource is already booked for an overlapping period"));
    renderApp("/resources");
    await userEvent.click(await screen.findByRole("button", { name: "Book" }));
    await userEvent.click(screen.getByRole("button", { name: "Confirm booking" }));
    expect(await screen.findByText(/already booked this resource for an overlapping time/)).toBeInTheDocument();
    const call = server.called("POST", "/bookings")[0];
    expect(call.headers["Idempotency-Key"]).toMatch(/^book-/);
    await waitFor(() => expect(server.called("GET", "/resources/availability").length).toBeGreaterThan(1));
  });
  it("maps only booking_conflict to the conflict message", () => {
    expect(bookingError(new ApiError(409, "booking_conflict", "x"))).toMatch(/overlapping/);
    expect(bookingError(new ApiError(422, "validation_error", "Bad"))).toBe("Bad");
  });
});

describe("food order", () => {
  const fs: FoodSession = {
    id: "f1", organizer_user_id: OTHER_ID, title: "Friday pizza", event_id: null, audience: "ORGANIZATION", department_id: null,
    currency: "UAH", deadline_at: future(1), delivery_at: null, vendor_policy: "SINGLE", funding: "EMPLOYEE",
    company_allowance_minor: null, threshold_percent: null, finance_category_id: null, finance_request_id: null, status: "OPEN",
    status_reason: null, vendor_ids: ["v1"],
  } as FoodSession;
  it("drops zero lines from the cart", () => {
    expect(cartToLines({ a: 2, b: 0 })).toEqual([{ menu_item_id: "a", quantity: 2 }]);
  });
  it("saves my order with PUT", async () => {
    const server = signedIn(mockServer())
      .on("GET /food/sessions/f1", fs)
      .on("GET /food/vendors", [{ id: "v1", name: "Pizza Place", kind: "RESTAURANT", currency: "UAH", min_order_minor: 0, delivery_fee_minor: 5000, integration: "MANUAL", status: "ACTIVE" }])
      .on("GET /food/vendors/v1/menu", [{ id: "m1", vendor_id: "v1", category: "pizza", name: "Margherita", description: "", price_minor: 25000, dietary_labels: ["vegetarian"], available: true }])
      .on("GET /food/sessions/f1/my-order", { session_id: "f1", currency: "UAH", lines: [], shared: [], items_minor: 0, note: "" })
      .on("PUT /food/sessions/f1/my-order", (c: { body: unknown }) => ({ session_id: "f1", currency: "UAH", lines: [{ menu_item_id: "m1", vendor_id: "v1", name: "Margherita", quantity: 2, unit_price_minor: 25000, total_minor: 50000, note: "" }], shared: [], items_minor: 50000, note: "", _echo: c.body }));
    renderApp("/food/f1");
    const qty = await screen.findByLabelText("Quantity of Margherita");
    await userEvent.clear(qty);
    await userEvent.type(qty, "2");
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(server.called("PUT", "/food/sessions/f1/my-order")[0]?.body).toEqual({ lines: [{ menu_item_id: "m1", quantity: 2 }] }));
    // The organizer-only summary is not requested by a participant.
    expect(server.called("GET", "/food/sessions/f1/summary")).toHaveLength(0);
  });
});

describe("finance approval", () => {
  const req = (over: Partial<FinanceRequest> = {}): FinanceRequest => ({
    id: "q1", requester_user_id: OTHER_ID, department_id: null, category_id: "c1", event_id: null, kind: "PURCHASE",
    title: "Projector", description: "", currency: "UAH", estimated_amount_minor: 1200000, approved_amount_minor: null,
    actual_amount_minor: 0, expected_on: "2027-01-10", status: "PENDING_APPROVAL", status_reason: null, policy_id: null,
    approval_round: 1, submitted_at: "2026-12-01T10:00:00Z", decided_at: null, version: 2, created_at: "2026-12-01T10:00:00Z",
    steps: [{ id: "s1", round: 1, position: 1, role: "finance_approver", scope: "ORGANIZATION", status: "PENDING", decided_by_user_id: null, on_behalf_of_user_id: null, comment: null, decided_at: null }],
    ...over,
  } as FinanceRequest);
  it("parses amounts into minor units", () => {
    expect(parseAmount("1 250,50", "UAH")).toBe(125050);
    expect(parseAmount("12", "UAH")).toBe(1200);
    expect(parseAmount("0", "UAH")).toBeNull();
    expect(parseAmount("1.234", "UAH")).toBeNull();
  });
  it("approves with an optional comment", async () => {
    const server = signedIn(mockServer(), ADMIN)
      .on("GET /finance/requests/q1", req())
      .on("POST /finance/requests/q1/approve", req({ status: "APPROVED" }));
    renderApp("/finance/q1");
    await userEvent.type(await screen.findByLabelText(/Comment/), "OK within budget");
    await userEvent.click(screen.getByRole("button", { name: "Approve" }));
    await waitFor(() => expect(server.called("POST", "/finance/requests/q1/approve")[0]?.body).toEqual({ comment: "OK within budget" }));
  });
  it("does not offer approval to the requester", async () => {
    // Without the inbox the page falls back to the permission, which this requester has.
    const inbox = vi.fn(() => ({ status: 503, body: { error: { code: "unavailable", message: "x" } } }));
    signedIn(mockServer(), ADMIN).on("GET /finance/requests/q1", req({ requester_user_id: USER_ID })).on("GET /finance/requests", inbox);
    renderApp("/finance/q1");
    await screen.findByRole("heading", { name: "Projector" });
    await waitFor(() => expect(inbox).toHaveBeenCalled());
    await act(() => new Promise((settled) => setTimeout(settled, 50)));
    expect(screen.queryByRole("button", { name: "Approve" })).toBeNull();
  });
});

describe("AI confirmation", () => {
  const run: AiRun = {
    id: "run1", conversation_id: "c1", kind: "AGENT", status: "AWAITING_CONFIRMATION", intent: null, result: {}, error_code: null, error: null,
    model: { provider: "fake", model: "deterministic", test_implementation: true },
    action: {
      id: "a1", status: "PENDING", proposal_hash: "hash123", expires_at: future(1), decided_at: null, results: {},
      proposal: {
        kind: "plan_event", title: "Team lunch", starts_at: future(3), ends_at: future(3, 12), timezone: "Europe/Kyiv", attendees: 12, visibility: "ORGANIZATION",
        room: { id: "r1", name: "Blue room", capacity: 14 }, food: null, expense: null, budget_minor: null, currency: "UAH",
        steps: ["create_event", "book_room"], warnings: [], policy_references: [], template: { key: "team_lunch", requires_approval: true },
      },
    },
  };
  it("confirms with the proposal hash", async () => {
    const done = vi.fn();
    const server = signedIn(mockServer()).on("POST /ai/actions/a1/confirm", { ...run, status: "DONE" });
    renderWith(<WithSession><ProposalReview run={run} onDone={done} /></WithSession>);
    expect(await screen.findByText(/Nothing has been created yet/)).toBeInTheDocument();
    expect(screen.getByText(/Blue room/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Confirm" }));
    await waitFor(() => expect(done).toHaveBeenCalled());
    expect(server.called("POST", "/ai/actions/a1/confirm")[0].body).toEqual({ proposal_hash: "hash123" });
    expect(await screen.findByText("Done")).toBeInTheDocument();
  });
  it("shows what a module's tool will be asked to do", async () => {
    const proposal: ToolProposal = {
      kind: "module_tool", tool: "register_visitor", module: "visitor_log", description: "Register an expected office visitor",
      arguments: { visitor_name: "Ada Lovelace", escort: false }, parameters: { visitor_name: "Full name of the visitor", escort: "Needs an escort" },
    };
    signedIn(mockServer());
    renderWith(<WithSession><ProposalReview run={{ ...run, action: { ...run.action!, proposal } }} onDone={() => undefined} /></WithSession>);
    expect(await screen.findByText("Register an expected office visitor")).toBeInTheDocument();
    expect(screen.getByText("Full name of the visitor").nextSibling).toHaveTextContent("Ada Lovelace");
    expect(screen.getByText("Needs an escort").nextSibling).toHaveTextContent("No");
    expect(screen.getByRole("button", { name: "Confirm" })).toBeEnabled();
  });
  it("offers to finish a confirmed plan that was interrupted", async () => {
    const stuck: AiRun = { ...run, status: "EXECUTING", action: { ...run.action!, status: "CONFIRMED", resumable: true } };
    const server = signedIn(mockServer())
      .on("GET /ai/status", { model: { provider: "fake", model: "deterministic" }, embedding: { provider: "hashing", model: "h", dimension: 64 }, can_use_tools: true })
      .on("GET /ai/conversations", [{ id: "c1", title: "Lunch", created_at: future(0), updated_at: future(0) }])
      .on("GET /ai/conversations/c1", { id: "c1", title: "Lunch", created_at: future(0), updated_at: future(0), messages: [
        { id: "m1", role: "assistant", content: "Working on it", data: { status: "EXECUTING" }, run_id: "run1", created_at: future(0) }] })
      .on("GET /ai/runs/run1", stuck)
      .on("POST /ai/actions/a1/resume", { ...stuck, status: "DONE", action: { ...stuck.action!, status: "EXECUTED", resumable: false } });
    renderApp("/assistant");
    await userEvent.click(await screen.findByText("Lunch"));
    await userEvent.click(await screen.findByRole("button", { name: "Check and finish" }));
    await waitFor(() => expect(server.called("POST", "/ai/actions/a1/resume")).toHaveLength(1));
    await waitFor(() => expect(screen.queryByRole("button", { name: "Check and finish" })).toBeNull());
  });
  it("explains an expired proposal", async () => {
    signedIn(mockServer()).on("POST /ai/actions/a1/confirm", error(409, "proposal_expired"));
    renderWith(<WithSession><ProposalReview run={run} onDone={() => undefined} /></WithSession>);
    await userEvent.click(await screen.findByRole("button", { name: "Confirm" }));
    expect(await screen.findByText(/This proposal expired/)).toBeInTheDocument();
  });
  it.each([
    [503, "ai_disabled", "AI is disabled for this deployment."],
    [403, "permission_denied", "You do not have access to this AI feature."],
    [502, "error", "The AI service is not available right now."],
  ] as const)("explains assistant status %s", async (status, code, message) => {
    signedIn(mockServer()).on("GET /ai/status", error(status, code));
    renderApp("/assistant");
    expect(await screen.findByText(message)).toBeInTheDocument();
  });
  it("degrades when the service is down", async () => {
    signedIn(mockServer()).on("GET /ai/status", error(503, "unavailable"));
    renderApp("/assistant");
    expect(await screen.findByText("The AI service is not available right now.")).toBeInTheDocument();
  });
  it("labels deterministic test answers", async () => {
    signedIn(mockServer())
      .on("GET /ai/status", { model: { provider: "fake", model: "deterministic" }, embedding: { provider: "hashing", model: "h", dimension: 64 }, can_use_tools: true })
      .on("GET /ai/conversations", []);
    renderApp("/assistant");
    expect(await screen.findByText(/Test mode/)).toBeInTheDocument();
  });
});

describe("activity", () => {
  it("links notifications to their objects", () => {
    expect(notificationLink({ data: { event_id: "e1" } })).toBe("/events/e1");
    expect(notificationLink({ data: { request_id: "q1" } })).toBe("/finance/q1");
    expect(notificationLink({ data: {} })).toBeNull();
  });
  it("marks all as read", async () => {
    const server = signedIn(mockServer(), EMPLOYEE)
      .on("GET /notifications", { items: [{ id: "n1", kind: "events.event_published", title: "Event published", body: "", data: { event_id: "e1" }, created_at: "2026-12-01T10:00:00Z", read_at: null }], total: 1, limit: 25, offset: 0 })
      .on("POST /notifications/read-all", { updated: 1 });
    renderApp("/activity");
    expect(await screen.findByRole("link", { name: "Event published" })).toHaveAttribute("href", "/events/e1");
    await userEvent.click(screen.getByRole("button", { name: "Mark all as read" }));
    await waitFor(() => expect(server.called("POST", "/notifications/read-all")).toHaveLength(1));
  });
});
