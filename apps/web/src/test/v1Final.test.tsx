import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";
import { en } from "../i18n/en";
import { uk } from "../i18n/uk";
import { I18nProvider } from "../i18n";
import { DynamicModulePage } from "../pages/DynamicModulePage";
import { cartToLines } from "../pages/food/Order";
import { ToastProvider } from "../ui/ui";

const placeholders = (s: string) => [...s.matchAll(/\{([a-zA-Z0-9_]+)\}/g)].map((m) => m[1]).sort();

describe("v1.0 localization parity (EN <-> UK)", () => {
  it("has 100% key parity, non-empty values, and matching interpolation placeholders", () => {
    const enKeys = Object.keys(en).sort();
    const ukKeys = Object.keys(uk).sort();
    expect(ukKeys).toEqual(enKeys);
    for (const key of enKeys) {
      const enVal = en[key as keyof typeof en];
      const ukVal = uk[key as keyof typeof uk];
      expect(enVal.trim().length, `empty EN key ${key}`).toBeGreaterThan(0);
      expect(ukVal.trim().length, `empty UK key ${key}`).toBeGreaterThan(0);
      expect(placeholders(ukVal), `placeholder mismatch for ${key}`).toEqual(placeholders(enVal));
    }
  });
});

describe("food dietary notes", () => {
  it("preserves optional dietary_note while dropping zero-quantity items", () => {
    const lines = cartToLines(
      { "item-1": 2, "item-2": 0, "item-3": 1 },
      { "item-1": "No nuts", "item-3": "   " },
    );
    expect(lines).toEqual([
      { menu_item_id: "item-1", quantity: 2, dietary_note: "No nuts" },
      { menu_item_id: "item-3", quantity: 1 },
    ]);
  });
});

describe("DynamicModulePage manifest-driven custom plugin UI", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("renders records, creates a record, and invokes a row action purely from manifest metadata", async () => {
    const rows = [
      { id: "v-1", visitor_name: "Olena Koval", company: "Partner LLC", status: "EXPECTED" },
    ];
    let createdPayload: unknown;
    const fetchMock = vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = typeof input === "string" ? input : input instanceof URL ? input.toString() : input.url;
      const method = init?.method ?? "GET";
      if (method === "GET" && url.includes("visitor-log/entries")) {
        return new Response(JSON.stringify(rows), { status: 200, headers: { "content-type": "application/json" } });
      }
      if (method === "POST" && url.includes("visitor-log/entries/v-1/check-in")) {
        rows[0] = { ...rows[0], status: "CHECKED_IN" };
        return new Response(JSON.stringify(rows[0]), { status: 200, headers: { "content-type": "application/json" } });
      }
      if (method === "POST" && url.endsWith("/visitor-log/entries")) {
        createdPayload = JSON.parse(String(init?.body));
        const row = { id: "v-2", visitor_name: (createdPayload as { visitor_name: string }).visitor_name, company: "", status: "EXPECTED" };
        rows.push(row);
        return new Response(JSON.stringify(row), { status: 201, headers: { "content-type": "application/json" } });
      }
      return new Response("{}", { status: 200, headers: { "content-type": "application/json" } });
    });

    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <MemoryRouter>
        <QueryClientProvider client={qc}>
          <I18nProvider>
            <ToastProvider>
              <DynamicModulePage
                moduleId="visitor_log"
                route={{
                  path: "/visitors",
                  label: "Visitor Log",
                  api_prefix: "/visitor-log/entries",
                  fields: [{ name: "visitor_name", label: "Visitor Name", required: true }],
                  actions: [{ name: "check-in", label: "Check In" }],
                }}
              />
            </ToastProvider>
          </I18nProvider>
        </QueryClientProvider>
      </MemoryRouter>,
    );

    expect(await screen.findByText("Olena Koval")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Check In" }));
    expect(await screen.findByText("checked in")).toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledTimes(3);
    await userEvent.click(screen.getByRole("button", { name: "New record" }));
    let dialog = within(screen.getByRole("dialog"));
    expect(dialog.getByRole("button", { name: "Save" })).toBeDisabled();
    await userEvent.type(dialog.getByLabelText("Visitor Name"), "Discard me");
    await userEvent.click(dialog.getByRole("button", { name: "Cancel" }));
    expect(fetchMock).toHaveBeenCalledTimes(3);
    await userEvent.click(screen.getByRole("button", { name: "New record" }));
    dialog = within(screen.getByRole("dialog"));
    expect(dialog.getByLabelText("Visitor Name")).toHaveValue("");
    expect(dialog.getByRole("button", { name: "Save" })).toBeDisabled();
    await userEvent.type(dialog.getByLabelText("Visitor Name"), "  Taras Example  ");
    await userEvent.click(dialog.getByRole("button", { name: "Save" }));
    expect(await screen.findByText("Taras Example")).toBeInTheDocument();
    expect(createdPayload).toEqual({ visitor_name: "Taras Example" });
    expect(fetchMock).toHaveBeenCalledTimes(5);
  });
});
