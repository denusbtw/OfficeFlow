// First, so that the styles of a page win over the shared ones.
import "../styles.css";
import { QueryClientProvider } from "@tanstack/react-query";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { MemoryRouter } from "react-router";
import { applyTheme } from "../app/theme";
import { I18nProvider } from "../i18n";
import { makeQueryClient } from "../queryClient";
import "./mini.css";
import { ErrorBoundary } from "../ui/ErrorBoundary";
import { ToastProvider } from "../ui/ui";
import { MiniApp } from "./Mini";
import { telegramWebApp } from "./telegram";

const tg = telegramWebApp();
tg?.ready();
tg?.expand();
applyTheme();
tg?.onEvent?.("themeChanged", () => applyTheme());

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <QueryClientProvider client={makeQueryClient()}>
      <I18nProvider>
        <ToastProvider>
          {/* Telegram owns the address bar, so routing stays in memory. */}
          <MemoryRouter>
            <ErrorBoundary>
              <MiniApp initData={tg?.initData ?? null} />
            </ErrorBoundary>
          </MemoryRouter>
        </ToastProvider>
      </I18nProvider>
    </QueryClientProvider>
  </StrictMode>,
);
