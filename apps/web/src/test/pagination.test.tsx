import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it } from "vitest";
import type { Notification, OutboxDelivery } from "../api/types";
import { checkContract, contractServer, uuid } from "./contract";
import { ADMIN, OTHER_ID, signedIn } from "./fixtures";
import { renderApp } from "./render";
import type { Call } from "./server";

afterEach(checkContract);

/** The rows a request asks for, out of `rows`. */
function slice<T>(rows: T[], { query }: Call) {
  const limit = Number(query.get("limit"));
  const offset = Number(query.get("offset"));
  return { items: rows.slice(offset, offset + limit), total: rows.length, limit, offset };
}

describe("a list that shrinks while its last page is open", () => {
  it("steps back when the last unread notification is read", async () => {
    let rows = Array.from({ length: 26 }, (_, i) => ({
      id: uuid(i), title: `Notice ${i}`, body: "", data: {}, read_at: null, created_at: "2026-12-01T08:00:00Z",
    }) as unknown as Notification);
    signedIn(contractServer(), ADMIN, { off: ["events", "finance"] })
      .on("GET /notifications", (c: Call) => slice(rows, c))
      .on("POST /notifications/:id/read", (_: Call, { id }: Record<string, string>) => { rows = rows.filter((n) => n.id !== id); return {}; });
    renderApp("/activity");
    await screen.findByText("Notice 0");
    await userEvent.click(screen.getByRole("checkbox", { name: "Unread only" }));
    await userEvent.click(await screen.findByRole("button", { name: "Next" }));
    await screen.findByText("Notice 25");
    await userEvent.click(screen.getByRole("button", { name: "Mark as read" }));
    expect(await screen.findByText("Notice 0")).toBeInTheDocument();
  });

  it("steps back when the last failed delivery is replayed", async () => {
    let rows = Array.from({ length: 26 }, (_, i) => ({
      id: uuid(i), event_type: `type.${i}`, consumer: "webhooks", status: "DEAD", attempts: 8, last_error: null,
      created_at: "2026-12-01T08:00:00Z", delivered_at: null,
    }) as unknown as OutboxDelivery);
    signedIn(contractServer(), ["outbox.operate"])
      .on("GET /outbox/deliveries", (c: Call) => slice(rows, c))
      .on("POST /outbox/deliveries/:id/replay", (_: Call, { id }: Record<string, string>) => { rows = rows.filter((x) => x.id !== id); return {}; });
    renderApp("/integrations");
    await userEvent.click(await screen.findByRole("button", { name: "Next" }));
    await screen.findByText("type.25");
    await userEvent.click(screen.getByRole("button", { name: "Replay" }));
    expect(await screen.findByText("type.0")).toBeInTheDocument();
  });

  it("steps back when the last pending booking is decided", async () => {
    let rows = Array.from({ length: 51 }, (_, i) => ({
      id: uuid(i), resource_id: uuid(900), user_id: OTHER_ID, purpose: `Purpose ${i}`, status: "PENDING_APPROVAL",
      starts_at: "2026-12-01T08:00:00Z", ends_at: "2026-12-01T09:00:00Z",
    }));
    const server = signedIn(contractServer(), ADMIN)
      .on("GET /bookings", (c: Call) => slice(rows, c))
      .on("GET /resources", []).on("GET /departments", []).on("GET /booking/quotas", [])
      .on("GET /organizations/current/members", { items: [], total: 0, limit: 200, offset: 0 })
      .on("POST /bookings/:id/approve", (_: Call, { id }: Record<string, string>) => { rows = rows.filter((b) => b.id !== id); return {}; });
    renderApp("/resources");
    await userEvent.click(await screen.findByRole("tab", { name: "Approvals & Quotas" }));
    await screen.findByText("Purpose 0");
    await userEvent.click(screen.getByRole("button", { name: "Next" }));
    await screen.findByText("Purpose 50");
    await userEvent.click(screen.getByRole("button", { name: "Approve" }));
    await waitFor(() => expect(server.called("POST", /approve$/)).toHaveLength(1));
    expect(await screen.findByText("Purpose 0")).toBeInTheDocument();
  });
});
