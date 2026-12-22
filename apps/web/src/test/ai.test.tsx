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
