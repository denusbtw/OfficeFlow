import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { streamMessage } from "../pages/ai/stream";
import { ADMIN, USER_ID, signedIn } from "./fixtures";
import { renderApp } from "./render";
import { error, mockServer } from "./server";

const sse = (chunks: string[]) =>
  new Response(new ReadableStream({
    start(c) {
      chunks.forEach((x) => c.enqueue(new TextEncoder().encode(x)));
      c.close();
    },
  }), { status: 200 });

describe("AI message stream", () => {
  it("accumulates deltas split across network chunks and returns the final reply", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => sse([
      'event: status\ndata: {"status":"RUNNING"}\n\nevent: delta\ndata: {"te', 'xt":"Hel"}\n\n',
      'event: delta\ndata: {"text":"lo"}\n\nevent: done\ndata: {"message":null,"run":{"id":"r1"}}\n\n',
    ])));
    const seen: string[] = [];
    const reply = await streamMessage("c1", "hi", (t) => seen.push(t), new AbortController().signal);
    expect(seen).toEqual(["Hel", "Hello"]);
    expect(reply.run.id).toBe("r1");
  });

  it("reports a stream that ends without a result", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => sse(['event: delta\ndata: {"text":"Hel"}\n\n'])));
    await expect(streamMessage("c1", "hi", () => {}, new AbortController().signal)).rejects.toMatchObject({ code: "stream_interrupted" });
  });

  it("shows the session-expired state when the session ends before a message is sent", async () => {
    const conv = { id: "c1", title: "Talk", created_at: "2026-12-01T00:00:00Z", updated_at: "2026-12-01T00:00:00Z" };
    signedIn(mockServer(), ADMIN)
      .on("GET /ai/status", { model: { provider: "ollama", model: "m" }, embedding: {}, can_use_tools: true })
      .on("GET /ai/conversations", [conv])
      .on("GET /ai/conversations/c1", { ...conv, messages: [] })
      .on("POST /ai/conversations/c1/messages/stream", error(401, "unauthenticated"));
    renderApp("/assistant");
    await userEvent.type(await screen.findByRole("textbox", { name: "Message" }), "hi{Enter}");
    expect(await screen.findByText(/session has expired/i)).toBeInTheDocument();
  });
});

describe("conversations", () => {
  it("offers to recover the conversation list after a transient error", async () => {
    const recovered = { id: "restored", title: "Recovered conversation", created_at: "2026-12-01T00:00:00Z", updated_at: "2026-12-01T00:00:00Z" };
    const server = signedIn(mockServer(), ADMIN)
      .on("GET /ai/status", { model: { provider: "ollama", model: "m" }, embedding: {}, can_use_tools: true })
      .on("GET /ai/conversations", error(503, "temporary_error", "Temporarily unavailable"));
    renderApp("/assistant");
    const retry = await screen.findByRole("button", { name: "Try again" });
    server.on("GET /ai/conversations", [recovered]).on("GET /ai/conversations/restored", { ...recovered, messages: [] });
    await userEvent.click(retry);
    expect(await screen.findByRole("button", { name: /Recovered conversation/ })).toBeInTheDocument();
    expect(server.called("GET", "/ai/conversations")).toHaveLength(2);
  });

  it("takes no text for the old conversation while a new one is being created", async () => {
    const conv = (id: string, title: string) => ({ id, title, created_at: "2026-12-01T00:00:00Z", updated_at: "2026-12-01T00:00:00Z" });
    let created!: () => void;
    const gate = new Promise<void>((resolve) => { created = resolve; });
    signedIn(mockServer(), ADMIN, { roles: ["org_admin"] })
      .on("GET /ai/status", { model: { provider: "ollama", model: "m" }, embedding: {}, can_use_tools: true })
      .on("GET /ai/conversations", [conv("old", "Old talk")])
      .on("GET /ai/conversations/old", { ...conv("old", "Old talk"), messages: [] })
      .on("GET /ai/conversations/new", { ...conv("new", "New conversation"), messages: [] })
      .on("POST /ai/conversations", async () => { await gate; return { status: 201, body: conv("new", "New conversation") }; });
    renderApp("/assistant");
    await screen.findByRole("textbox", { name: "Message" });
    await userEvent.click(screen.getByRole("button", { name: "New conversation" }));
    await waitFor(() => expect(screen.queryByRole("textbox", { name: "Message" })).toBeNull());
    created();
    const box = await screen.findByRole("textbox", { name: "Message" });
    await userEvent.type(box, "Hello");
    expect(box).toHaveValue("Hello");
  });
});

describe("answer checks", () => {
  const conv = { id: "c1", title: "Meals", created_at: "2026-12-01T00:00:00Z", updated_at: "2026-12-01T00:00:00Z" };
  const answer = (extra: object) => ({
    answer: "Up to 300 UAH.", grounded: true, abstained: false, conflict: false, conflict_note: null,
    citations: [{ ref: "S1", document_id: "d1", title: "Meal policy", version_no: 1, section: "Meals", approved: true, snippet: "Long text", quote: "up to 300 UAH per person" }],
    ...extra,
  });
  const open = (messages: object[]) => signedIn(mockServer(), ADMIN)
    .on("GET /ai/status", { model: { provider: "ollama", model: "m" }, embedding: {}, can_use_tools: true })
    .on("GET /ai/conversations", [conv])
    .on("GET /ai/conversations/c1", { ...conv, messages });

  it("warns when the wording has little support and shows the quoted passage", async () => {
    open([{ id: "m1", role: "assistant", content: "Up to 300 UAH.", run_id: null, created_at: "2026-12-01T00:00:00Z",
      data: { status: "ANSWERED", answer: answer({ grounding: { status: "PARTIAL", claims: [] } }) } }]);
    renderApp("/assistant");
    expect(await screen.findByText(/worded differently from its sources/)).toBeInTheDocument();
    expect(screen.getByText("up to 300 UAH per person")).toBeInTheDocument();
  });

  it.each([
    {
      title: "room availability",
      content: "Free 2026-12-24 14:00–15:00: Atlas DEMO Client Meeting Room (8 seats), Atlas DEMO Creative Room (4 seats).",
      answer: {
        rooms: [
          { id: "89c0ab2a-5f80-4cdc-bd47-dbe379aa57b9", name: "Atlas DEMO Client Meeting Room", capacity: 8 },
          { id: "8278b49e-897c-4f48-9307-ddff9f62eb8f", name: "Atlas DEMO Creative Room", capacity: 4 },
        ],
        starts_at: "2026-12-24T14:00:00+02:00", ends_at: "2026-12-24T15:00:00+02:00",
      },
    },
    {
      title: "ordinary read-only module result",
      content: "There are two upcoming events visible to you.",
      answer: { tool: "list_events" },
    },
  ])("keeps $title and the composer visible without inventing citations", async ({ content, answer: result }) => {
    open([{ id: "m3", role: "assistant", content, run_id: "read-only-run", created_at: "2026-12-01T00:00:00Z",
      data: { status: "ANSWERED", answer: result } }]);
    renderApp("/assistant");
    await screen.findByText(content);
    const log = screen.getByRole("log");
    expect(log).toHaveTextContent(content);
    expect(screen.getByRole("textbox", { name: "Message" })).toBeInTheDocument();
    expect(screen.queryByText(/^Sources \(/)).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Confirm" })).not.toBeInTheDocument();
  });

  it("shows a booking made by a confirmed proposal on the bookings page", async () => {
    const run = {
      id: "r1", conversation_id: "c1", kind: "AGENT", status: "AWAITING_CONFIRMATION", intent: null, result: {}, error_code: null, error: null,
      action: { id: "a1", status: "PENDING", proposal_hash: "h", expires_at: new Date(Date.now() + 3600_000).toISOString(), decided_at: null, results: {},
        proposal: { kind: "module_tool", module: "booking", tool: "book_room", description: "Book the Blue room", parameters: {}, arguments: {} } },
    };
    const bookings = (items: object[]) => ({ items, total: items.length, limit: 20, offset: 0 });
    const server = open([{ id: "m1", role: "assistant", content: "Shall I book it?", run_id: "r1", created_at: "2026-12-01T00:00:00Z", data: { status: "AWAITING_CONFIRMATION" } }])
      .on("GET /ai/runs/r1", run).on("GET /bookings", bookings([])).on("GET /resources", []).on("GET /waitlist", []);
    server.on("POST /ai/actions/a1/confirm", () => {
      server.on("GET /bookings", bookings([{ id: "b1", resource_id: "x", user_id: USER_ID, purpose: "Planning", status: "CONFIRMED", starts_at: "2027-01-10T08:00:00Z", ends_at: "2027-01-10T09:00:00Z" }]));
      return { ...run, status: "DONE", action: { ...run.action, status: "EXECUTED" } };
    });
    renderApp("/resources");
    await userEvent.click(await screen.findByRole("tab", { name: "My bookings" }));
    await waitFor(() => expect(server.called("GET", "/bookings").length).toBeGreaterThan(0));
    await userEvent.click(screen.getByRole("link", { name: "AI assistant" }));
    await userEvent.click(await screen.findByRole("button", { name: "Confirm" }));
    await screen.findByText("Done");
    await userEvent.click(screen.getByRole("link", { name: "Resources" }));
    await userEvent.click(await screen.findByRole("tab", { name: "My bookings" }));
    expect(await screen.findByText("Planning")).toBeInTheDocument();
  });

  it("marks streamed text as unchecked until the final answer replaces it", async () => {
    const server = open([]);
    let finish!: () => void;
    const enc = new TextEncoder();
    server.on("POST /ai/conversations/c1/messages/stream", () => new Response(new ReadableStream({
      start(c) {
        c.enqueue(enc.encode('event: delta\ndata: {"text":"Up to 900 UAH","provisional":true}\n\n'));
        finish = () => {
          c.enqueue(enc.encode('event: done\ndata: {"message":null,"run":{"id":"r1"}}\n\n'));
          c.close();
        };
      },
    }), { status: 200 }));
    renderApp("/assistant");
    await userEvent.type(await screen.findByRole("textbox", { name: "Message" }), "How much?{Enter}");
    expect(await screen.findByText("Up to 900 UAH")).toBeInTheDocument();
    expect(screen.getByText(/Not checked yet/)).toBeInTheDocument();
    server.on("GET /ai/conversations/c1", { ...conv, messages: [{ id: "m2", role: "assistant", content: "Up to 300 UAH.", run_id: null, created_at: "2026-12-01T00:00:00Z", data: { status: "ANSWERED", answer: answer({}) } }] });
    finish();
    expect(await screen.findByText("Up to 300 UAH.")).toBeInTheDocument();
    expect(screen.queryByText("Up to 900 UAH")).toBeNull();
  });
});

describe("knowledge documents", () => {
  it("deletes a document after confirmation", async () => {
    const doc = {
      id: "d1", title: "Travel policy", kind: "POLICY", approved: true, status: "ACTIVE", visibility: "ORGANIZATION",
      allowed_roles: [], department_ids: [], active_version_id: null, created_by: USER_ID,
      created_at: "2026-12-01T00:00:00Z", updated_at: "2026-12-01T00:00:00Z", versions: [],
    };
    const server = signedIn(mockServer(), [...ADMIN, "knowledge.upload", "knowledge.manage_acl"], { roles: ["org_admin"] })
      .on("GET /ai/status", { model: { provider: "ollama", model: "m" }, embedding: {}, can_use_tools: true })
      .on("GET /ai/conversations", [])
      .on("GET /knowledge/documents", [doc])
      .on("GET /knowledge/documents/d1", doc)
      .on("DELETE /knowledge/documents/d1", { status: 204 });
    renderApp("/assistant");
    await userEvent.click(await screen.findByRole("tab", { name: "Knowledge base" }));
    await userEvent.click(await screen.findByRole("button", { name: "Manage Travel policy" }));
    await userEvent.click(await screen.findByRole("button", { name: "Delete document" }));
    const buttons = screen.getAllByRole("button", { name: "Delete document" });
    await userEvent.click(buttons[buttons.length - 1]);
    await waitFor(() => expect(server.called("DELETE", "/knowledge/documents/d1")).toHaveLength(1));
  });
});
