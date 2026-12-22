import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { I18nProvider } from "../i18n";
import { BudgetBars } from "../pages/Dashboard";

vi.mock("../app/session", async (importOriginal) => ({
  ...await importOriginal<typeof import("../app/session")>(),
  useOrgFormat: () => ({ tz: "UTC", currency: "UAH" }),
}));

describe("dashboard budget meter accessibility", () => {
  it("uses an in-range meter while announcing actual over-budget utilization", () => {
    localStorage.setItem("officeflow.locale", "en");
    const qc = new QueryClient({ defaultOptions: { queries: { staleTime: Infinity, retry: false } } });
    qc.setQueryData(["finance", "budgets"], [{ id: "budget-1", name: "Office", used_minor: 12500, limit_minor: 10000, currency: "UAH", utilization_percent: 125 }]);
    render(<QueryClientProvider client={qc}><I18nProvider><BudgetBars /></I18nProvider></QueryClientProvider>);
    const meter = screen.getByRole("meter");
    expect(meter).toHaveAttribute("aria-valuemin", "0");
    expect(meter).toHaveAttribute("aria-valuemax", "100");
    expect(meter).toHaveAttribute("aria-valuenow", "100");
    expect(meter).toHaveAttribute("aria-valuetext", "125%");
    expect(meter.firstElementChild).toHaveStyle({ width: "100%" });
    expect(meter).toHaveClass("over");
  });
});
