import { Finance, FinanceRequestPage } from "../../pages/finance/Finance";
import type { AppRoute } from "./types";

export const financeRoutes: AppRoute[] = [
  { path: "/finance", element: <Finance />, title: "nav.finance", module: "finance", nav: { label: "nav.finance" } },
  { path: "/finance/:id", element: <FinanceRequestPage />, title: "page.financeRequest", module: "finance" },
];
