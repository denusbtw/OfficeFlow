import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import type { FrontendRouteManifest } from "../api/types";
import { en } from "../i18n/en";
import { uk } from "../i18n/uk";
import { cartToLines } from "../pages/food/Order";
import { ADMIN, ORG_ID, modules, signedIn } from "./fixtures";
import { renderApp } from "./render";
import { mockServer } from "./server";
import visitorLogRoute from "./visitorLogRoute.json";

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
  // The example plugin's own manifest, exported and checked by tests/test_module_sdk.py.
  const route = visitorLogRoute as FrontendRouteManifest;
  const visit = (id: string, visitor_name: string, status = "EXPECTED") => ({ id, visitor_name, company: "Partner LLC", purpose: "", status, badge_code: "secret" });
  const pluginManifest = (r: FrontendRouteManifest) => ({
    core_api_version: "1.0.0", organization_id: ORG_ID, enabled_modules: ["visitor_log"],
    modules: [{ id: "visitor_log", builtin: false, enabled: true, frontend_routes: [r], ai_tools: [] }],
  });

  it("lists, creates and acts on records using only the module's manifest", async () => {
    const server = signedIn(mockServer(), ADMIN)
      .on("GET /modules", [...modules(), { ...modules()[0]!, id: "visitor_log" }])
      .on("GET /modules/manifest", pluginManifest(route))
      .on("GET /visitor-log/entries", [visit("v-1", "Olena Koval"), visit("v-2", "Ivan Left", "CHECKED_OUT")])
      .on("POST /visitor-log/entries/v-1/check-in", visit("v-1", "Olena Koval", "CHECKED_IN"))
      .on("POST /visitor-log/entries", visit("v-3", "Taras Example"));
    renderApp("/modules/visitor_log");

    expect(await screen.findByRole("link", { name: "Visitor Log" })).toBeInTheDocument();
    const row = (await screen.findByText("Olena Koval")).closest("tr")!;
    expect(screen.queryByText("secret")).toBeNull(); // not among the declared columns
    // Actions follow the row's status.
    expect(within(row).queryByRole("button", { name: "Check out" })).toBeNull();
    const left = screen.getByText("Ivan Left").closest("tr")!;
    expect(within(left).queryAllByRole("button")).toHaveLength(0);

    server.on("GET /visitor-log/entries", [visit("v-1", "Olena Koval", "CHECKED_IN")]);
    await userEvent.click(within(row).getByRole("button", { name: "Check in" }));
    expect(await screen.findByRole("button", { name: "Check out" })).toBeInTheDocument();
    expect(server.called("POST", "/visitor-log/entries/v-1/check-in")).toHaveLength(1);

    await userEvent.click(screen.getByRole("button", { name: "New record" }));
    let dialog = within(screen.getByRole("dialog"));
    expect(dialog.getByRole("button", { name: "Save" })).toBeDisabled();
    await userEvent.type(dialog.getByLabelText("Visitor name"), "Discard me");
    await userEvent.click(dialog.getByRole("button", { name: "Cancel" }));
    expect(server.called("POST", "/visitor-log/entries")).toHaveLength(0);
    await userEvent.click(screen.getByRole("button", { name: "New record" }));
    dialog = within(screen.getByRole("dialog"));
    expect(dialog.getByLabelText("Visitor name")).toHaveValue("");
    await userEvent.type(dialog.getByLabelText("Visitor name"), "  Taras Example  ");
    server.on("GET /visitor-log/entries", [visit("v-3", "Taras Example")]);
    await userEvent.click(dialog.getByRole("button", { name: "Save" }));
    expect(await screen.findByText("Taras Example")).toBeInTheDocument();
    expect(server.called("POST", "/visitor-log/entries")[0]!.body).toEqual({ visitor_name: "Taras Example" });
  });

  it("shows no create button when the server withheld the form", async () => {
    signedIn(mockServer(), ADMIN)
      .on("GET /modules", [...modules(), { ...modules()[0]!, id: "visitor_log" }])
      .on("GET /modules/manifest", pluginManifest({ ...route, api_create_path: null, create_fields: [], row_actions: [] }))
      .on("GET /visitor-log/entries", { items: [visit("v-1", "Olena Koval")], total: 1, limit: 50, offset: 0 });
    renderApp("/modules/visitor_log");
    expect(await screen.findByText("Olena Koval")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "New record" })).toBeNull();
    expect(screen.queryByRole("columnheader", { name: "Actions" })).toBeNull();
  });
});
