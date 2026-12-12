import { QueryClientProvider } from "@tanstack/react-query";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { I18nProvider } from "../i18n";
import { makeQueryClient } from "../queryClient";
import "../styles.css";
import { ToastProvider } from "../ui/ui";
import { MiniApp, telegramWebApp } from "./Mini";

const tg = telegramWebApp();
tg?.ready();
tg?.expand();

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <QueryClientProvider client={makeQueryClient()}>
      <I18nProvider>
        <ToastProvider>
          <MiniApp initData={tg?.initData ?? null} />
        </ToastProvider>
      </I18nProvider>
    </QueryClientProvider>
  </StrictMode>,
);
