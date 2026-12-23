import { Suspense, useEffect, type ReactNode } from "react";
import { Link, Navigate, Route, Routes, useLocation } from "react-router";
import { routes, type AppRoute } from "./app/routes";
import { SessionProvider, useAuthState, useSession } from "./app/session";
import { useI18n, type MessageKey } from "./i18n";
import { AppShell } from "./layout/AppShell";
import { Login, OrgSetup, Signup } from "./pages/auth/AuthPages";
import { ForgotPassword, ResetPassword } from "./pages/auth/PasswordPages";
import { DynamicModulePage } from "./pages/DynamicModulePage";
import { ErrorBoundary } from "./ui/ErrorBoundary";
import { Loading } from "./ui/ui";
import { manifestLabel } from "./app/manifestLabel";

function Titled({ title, children }: { title: MessageKey; children: ReactNode }) {
  const { t } = useI18n();
  return <DocumentTitle text={t(title)}>{children}</DocumentTitle>;
}

function DocumentTitle({ text: page, children }: { text: string; children: ReactNode }) {
  const { t } = useI18n();
  const text = `${page} · ${t("app.name")}`;
  useEffect(() => {
    document.title = text;
  }, [text]);
  return <>{children}</>;
}

export function App() {
  const auth = useAuthState();
  const { pathname } = useLocation();
  // Reachable with or without a session: the link may open in a signed-in browser.
  if (pathname === "/forgot-password") return <Titled title="auth.forgotTitle"><ForgotPassword /></Titled>;
  if (pathname === "/reset-password") return <Titled title="auth.resetTitle"><ResetPassword /></Titled>;
  if (auth.status === "loading") return <div className="auth"><Loading /></div>;
  if (auth.status === "anonymous") {
    return (
      <Routes>
        <Route path="/signup" element={<Titled title="auth.signup"><Signup /></Titled>} />
        <Route path="*" element={<Titled title="auth.signin"><Login expired={auth.expired} /></Titled>} />
      </Routes>
    );
  }
  const { session } = auth;
  if (!session.orgId) {
    return (
      <SessionProvider session={session}>
        <Titled title="org.setupTitle"><OrgSetup /></Titled>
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

const page = (r: AppRoute) => {
  const content = <Titled title={r.title}><Suspense fallback={<Loading />}>{r.element}</Suspense></Titled>;
  return r.module ? <ModuleRoute module={r.module}>{content}</ModuleRoute> : content;
};

export function AppRoutes() {
  const { pathname } = useLocation();
  const s = useSession();
  const { locale } = useI18n();
  const pluginRoutes = (s.manifest?.modules ?? [])
    .filter((m) => !m.builtin)
    .flatMap((m) =>
      (m.frontend_routes ?? []).map((r) => ({
        moduleId: m.id,
        route: r,
        path: r.path.startsWith("/") ? r.path : `/${r.path}`,
      })),
    );
  return (
    <ErrorBoundary key={pathname}>
      <Routes>
        {routes.map((r) => <Route key={r.path} path={r.path} element={page(r)} />)}
        {pluginRoutes.map((p) => (
          <Route
            key={`${p.moduleId}:${p.path}`}
            path={p.path}
            element={
              <ModuleRoute module={p.moduleId}>
                <DocumentTitle text={manifestLabel(p.route, locale)}>
                  <DynamicModulePage moduleId={p.moduleId} route={p.route} />
                </DocumentTitle>
              </ModuleRoute>
            }
          />
        ))}
        <Route path="/login" element={<AuthRedirect />} />
        <Route path="/signup" element={<AuthRedirect />} />
        <Route path="*" element={s.manifestReady ? <Titled title="state.notFound"><NotFound /></Titled> : <Loading />} />
      </Routes>
    </ErrorBoundary>
  );
}

function NotFound() {
  const { t } = useI18n();
  return <div className="state"><p><strong>{t("state.notFound")}</strong></p><Link to="/">{t("nav.dashboard")}</Link></div>;
}
