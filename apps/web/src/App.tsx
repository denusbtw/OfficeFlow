import type { ReactNode } from "react";
import { Link, Navigate, Route, Routes, useLocation } from "react-router";
import { SessionProvider, useAuthState, useSession } from "./app/session";
import { useI18n } from "./i18n";
import { AppShell } from "./layout/AppShell";
import { Account } from "./pages/account/Account";
import { Activity } from "./pages/activity/Activity";
import { Admin } from "./pages/admin/Admin";
import { Assistant } from "./pages/ai/Assistant";
import { AcceptInvitation, Login, OrgSetup, Signup } from "./pages/auth/AuthPages";
import { Dashboard } from "./pages/Dashboard";
import { EventBuilder } from "./pages/events/EventBuilder";
import { EventDetail } from "./pages/events/EventDetail";
import { EventsList } from "./pages/events/EventsList";
import { Finance, FinanceRequestPage } from "./pages/finance/Finance";
import { FoodList, FoodSessionPage } from "./pages/food/Food";
import { Integrations } from "./pages/integrations/Integrations";
import { Resources } from "./pages/resources/Resources";
import { Loading } from "./ui/ui";

export function App() {
  const auth = useAuthState();
  if (auth.status === "loading") return <div className="auth"><Loading /></div>;
  if (auth.status === "anonymous") {
    return (
      <Routes>
        <Route path="/signup" element={<Signup />} />
        <Route path="*" element={<Login expired={auth.expired} />} />
      </Routes>
    );
  }
  const { session } = auth;
  if (!session.orgId) {
    return (
      <SessionProvider session={session}>
        <OrgSetup />
      </SessionProvider>
    );
  }
  return (
    <SessionProvider session={session}>
      <AppShell>
        <AppRoutes />
      </AppShell>
    </SessionProvider>
  );
}

/** Route guard for a module: a disabled module is explained, not a blank page or a 404. */
function ModuleRoute({ module, children }: { module: string; children: ReactNode }) {
  const s = useSession();
  const { t } = useI18n();
  if (!s.moduleOn(module)) {
    return <div className="state state-error" role="alert"><p><strong>{t("state.moduleOff")}</strong></p><Link to="/">{t("nav.dashboard")}</Link></div>;
  }
  return <>{children}</>;
}

function AuthRedirect() {
  const { search } = useLocation();
  const token = new URLSearchParams(search).get("token");
  return <Navigate to={token ? `/invite?token=${encodeURIComponent(token)}` : "/"} replace />;
}

export function AppRoutes() {
  return (
    <Routes>
      <Route path="/" element={<Dashboard />} />
      <Route path="/events" element={<ModuleRoute module="events"><EventsList /></ModuleRoute>} />
      <Route path="/events/new" element={<ModuleRoute module="events"><EventBuilder /></ModuleRoute>} />
      <Route path="/events/:id" element={<ModuleRoute module="events"><EventDetail /></ModuleRoute>} />
      <Route path="/resources" element={<ModuleRoute module="booking"><Resources /></ModuleRoute>} />
      <Route path="/food" element={<ModuleRoute module="food"><FoodList /></ModuleRoute>} />
      <Route path="/food/:id" element={<ModuleRoute module="food"><FoodSessionPage /></ModuleRoute>} />
      <Route path="/finance" element={<ModuleRoute module="finance"><Finance /></ModuleRoute>} />
      <Route path="/finance/:id" element={<ModuleRoute module="finance"><FinanceRequestPage /></ModuleRoute>} />
      <Route path="/assistant" element={<Assistant />} />
      <Route path="/activity" element={<Activity />} />
      <Route path="/admin" element={<Admin />} />
      <Route path="/integrations" element={<Integrations />} />
      <Route path="/account" element={<Account />} />
      <Route path="/invite" element={<AcceptInvitation />} />
      <Route path="/login" element={<AuthRedirect />} />
      <Route path="/signup" element={<AuthRedirect />} />
      <Route path="*" element={<NotFound />} />
    </Routes>
  );
}

function NotFound() {
  return <div className="state"><p><strong>Page not found.</strong></p><Link to="/">Dashboard</Link></div>;
}
