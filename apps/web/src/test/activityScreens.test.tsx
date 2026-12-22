import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";
import { checkContract, contractServer, page, uuid } from "./contract";
import { ADMIN, EMPLOYEE, OTHER_ID, signedIn } from "./fixtures";
import { renderApp } from "./render";
import { error, type Call } from "./server";

afterEach(() => {
  vi.unstubAllGlobals();
  localStorage.clear();
  checkContract();
});

const event = { id: uuid(1), title: "Offsite", starts_at: "2027-02-01T10:00:00Z", status: "PENDING_APPROVAL", organizer_user_id: OTHER_ID };
const request = { id: uuid(2), title: "Projector", estimated_amount_minor: 100000, currency: "UAH", status: "PENDING_APPROVAL" };

it("lists the events and requests that wait for this person", async () => {
  const server = signedIn(contractServer(), ADMIN).on("GET /notifications", page([], 20))
    .on("GET /events", (c: Call) => page(c.query.get("status") === "PENDING_APPROVAL" ? [event] : [], 10))
    .on("GET /finance/requests", error(500, "internal_error"));
  renderApp("/activity");
  expect(await screen.findByRole("link", { name: "Offsite" })).toHaveAttribute("href", `/events/${uuid(1)}`);
  const retry = await screen.findByRole("button", { name: /again|retry/i });
  server.on("GET /finance/requests", (c: Call) => page(c.query.get("awaiting_my_approval") ? [request] : [], 10));
  await userEvent.click(retry);
  expect(await screen.findByRole("link", { name: "Projector" })).toHaveAttribute("href", `/finance/${uuid(2)}`);
});

it("asks for no approvals on behalf of an employee", async () => {
  const server = signedIn(contractServer(), EMPLOYEE).on("GET /notifications", page([], 20)).on("GET /finance/delegations", []);
  renderApp("/activity");
  await waitFor(() => expect(server.called("GET", "/finance/delegations")).not.toHaveLength(0));
  expect(server.called("GET", /^\/(events|finance\/requests)$/)).toHaveLength(0);
});
