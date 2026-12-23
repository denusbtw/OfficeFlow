/**
 * The Telegram Mini App. It is a second shell over the web app's screens, so both clients
 * apply the same rules: booking, ordering, RSVP, approvals and the assistant are the web
 * components. Only the sign-in, navigation and the two short lists are specific to it.
 */
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useCallback, useEffect, useRef, useState } from "react";
import { Link, Navigate, Route, Routes, useLocation, useNavigate, useNavigationType } from "react-router";
import { ApiError, errorMessage, get, post } from "../api/client";
import type { EventT, FoodSession, Page } from "../api/types";
import { SessionProvider, useAuthState, useSession } from "../app/session";
import { useI18n, type MessageKey } from "../i18n";
import { Activity } from "../pages/activity/Activity";
import { Assistant } from "../pages/ai/Assistant";
import { EventDetail } from "../pages/events/EventDetail";
import { FinanceRequestPage } from "../pages/finance/Request";
import { Finance } from "../pages/finance/Finance";
import { SeriesDetail } from "../pages/events/Series";
import { FoodSessionPage } from "../pages/food/Food";
import { FindAndBook } from "../pages/resources/FindAndBook";
import { MyBookings } from "../pages/resources/MyBookings";
import { ErrorBoundary } from "../ui/ErrorBoundary";
import { DateTime, TimeRange } from "../ui/format";
import { Badge, Button, Card, LanguageSelect, Loading, Query } from "../ui/ui";
import { deepLink } from "./links";
import { startParam, telegramWebApp } from "./telegram";

type MiniIconName = "events" | "food" | "bookings" | "finance" | "inbox" | "ai" | "back" | "next";

const ICON_PATHS: Record<MiniIconName, string> = {
  events: "M8 2v4M16 2v4M3 10h18M5 4h14a2 2 0 0 1 2 2v13a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2Zm3 11h3m2 0h3",
  food: "M4 3v6a3 3 0 0 0 6 0V3M7 3v18M15 3c-2 3-2 6-2 9h5M18 3v18",
  bookings: "M4 4h16v13H4zM7 17v3m10-3v3M7 9h10M7 13h4",
  finance: "M4 6h15a2 2 0 0 1 2 2v11a1 1 0 0 1-1 1H5a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2h11M16 12h5v4h-5a2 2 0 1 1 0-4Z",
  inbox: "M5 4h14l3 11v5H2v-5L5 4Zm-3 11h6l2 3h4l2-3h6",
  ai: "M6 3h12a3 3 0 0 1 3 3v9a3 3 0 0 1-3 3h-7l-6 3v-3H6a3 3 0 0 1-3-3V6a3 3 0 0 1 3-3Zm2 7h8m-8 4h5",
  back: "m15 18-6-6 6-6",
  next: "m9 18 6-6-6-6",
};

function MiniIcon({ name }: { name: MiniIconName }) {
  return (
    <svg aria-hidden="true" focusable="false" width="20" height="20" viewBox="0 0 24 24"
      fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round">
      <path d={ICON_PATHS[name]} />
    </svg>
  );
}

function MiniBrand() {
  return <span className="mini-brand" aria-hidden="true">OF</span>;
}

const LINK_ERROR_KEYS: Record<string, MessageKey> = {
  telegram_not_linked: "mini.notLinked",
  invalid_init_data: "mini.invalidInitData",
  init_data_replayed: "mini.replayed",
};

type AuthStep = "auth" | "ready" | { error: unknown };

/** Signs in with Telegram's signed initData, then shows the mini app. */
export function MiniApp({ initData }: { initData: string | null }) {
  const { t } = useI18n();
  const qc = useQueryClient();
  const [state, setState] = useState<AuthStep>("auth");
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    if (!initData) return;
    let live = true;
    post("auth/telegram/mini-app", { init_data: initData }, { org: false })
      .catch(async (e) => {
        // A reload resends the same initData; the session from the first launch is still good.
        if (!(e instanceof ApiError && e.code === "init_data_replayed")) throw e;
        await get("auth/me", undefined, { org: false }).catch(() => { throw e; });
      })
      .then(async () => {
        await qc.invalidateQueries({ queryKey: ["me"] });
        if (live) setState("ready");
      })
      .catch((e) => { if (live) setState({ error: e }); });
    return () => { live = false; };
  }, [initData, qc, attempt]);
  if (!initData) return <Gate message={t("mini.openFromBot")} />;
  if (state === "auth") return <div className="mini-app mini-gate"><MiniBrand /><Loading /></div>;
  if (typeof state === "object") {
    const e = state.error;
    const key = e instanceof ApiError ? LINK_ERROR_KEYS[e.code] : undefined;
    return (
      <Gate message={key ? t(key) : errorMessage(e)}
        onRetry={key ? undefined : () => { setState("auth"); setAttempt((n) => n + 1); }} />
    );
  }
  return <MiniSession />;
}

/** Shown instead of the app when the person cannot be signed in. */
function Gate({ message, onRetry }: { message: string; onRetry?: () => void }) {
  const { t } = useI18n();
  return (
    <div className="mini-app mini-gate">
      <MiniBrand />
      <h1>OfficeFlow</h1>
      <div className="notice bad" role="alert">{message}</div>
      {onRetry ? <Button variant="primary" onClick={onRetry}>{t("mini.retry")}</Button> : null}
      <LanguageSelect />
    </div>
  );
}

function MiniSession() {
  const { t } = useI18n();
  const auth = useAuthState();
  if (auth.status === "loading") return <div className="mini-app mini-gate"><MiniBrand /><Loading /></div>;
  if (auth.status === "anonymous") return <Gate message={t("mini.sessionEnded")} />;
  if (!auth.session.orgId) return <Gate message={t("mini.noOrg")} />;
  return <SessionProvider session={auth.session}><MiniShell /></SessionProvider>;
}

/** Telegram's own back button, plus the same action in the page for clients that lack it. */
function useBack(): (() => void) | null {
  const { pathname, key } = useLocation();
  const navType = useNavigationType();
  const navigate = useNavigate();
  const [section, detail] = pathname.split("/").filter(Boolean);
  const parent = `/${section}`;
  const back = useCallback(() => {
    // A deep link has no history to return to.
    if (key === "default" || navType === "REPLACE") void navigate(parent, { replace: true });
    else void navigate(-1);
  }, [key, navType, navigate, parent]);
  useEffect(() => {
    const button = telegramWebApp()?.BackButton;
    if (!detail || !button) return;
    button.show();
    button.onClick(back);
    return () => { button.offClick(back); button.hide(); };
  }, [detail, back]);
  return detail ? back : null;
}

export function MiniShell() {
  const { t } = useI18n();
  const s = useSession();
  const navigate = useNavigate();
  const { pathname } = useLocation();
  const back = useBack();
  const events = s.moduleOn("events");
  const food = s.moduleOn("food");
  const booking = s.moduleOn("booking");
  const finance = s.moduleOn("finance");
  const mainRef = useRef<HTMLElement>(null);
  const previousPath = useRef(pathname);
  useEffect(() => {
    if (previousPath.current !== pathname) {
      previousPath.current = pathname;
      mainRef.current?.focus();
    }
  }, [pathname]);
  const tabs = ([
    { to: "/events", icon: "events", label: t("nav.events"), show: events },
    { to: "/food", icon: "food", label: t("mini.food"), show: food },
    { to: "/bookings", icon: "bookings", label: t("mini.bookings"), show: booking },
    { to: "/finance", icon: "finance", label: t("nav.finance"), show: finance },
    { to: "/activity", icon: "inbox", label: t("mini.inbox"), show: true },
    { to: "/ai", icon: "ai", label: t("mini.ai"), show: true },
  ] satisfies { to: string; icon: MiniIconName; label: string; show: boolean }[]).filter((x) => x.show);
  const home = tabs[0].to;
  return (
    <div className="mini-app">
      <header className="mini-header">
        <div className="mini-identity">
          <MiniBrand />
          <div className="mini-account">
            <strong className="mini-product">OfficeFlow</strong>
            {s.me.memberships.length > 1 ? (
              <select aria-label={t("nav.organization")} value={s.orgId ?? ""}
                onChange={(e) => { s.switchOrg(e.target.value); void navigate("/activity", { replace: true }); }}>
                {s.me.memberships.map((m) => <option key={m.organization_id} value={m.organization_id}>{m.organization_name}</option>)}
              </select>
            ) : <span className="mini-org">{s.organization?.name}</span>}
          </div>
        </div>
        <div className="mini-language"><LanguageSelect /></div>
      </header>
      <main className="mini-content" ref={mainRef} tabIndex={-1}>
        {back ? <Button variant="ghost" className="mini-back" onClick={back}><MiniIcon name="back" />{t("common.back")}</Button> : null}
        <ErrorBoundary key={pathname}>
          <Routes>
            <Route path="/" element={<Navigate to={deepLink(startParam()) ?? home} replace />} />
            {events ? <Route path="/events" element={<MiniEvents />} /> : null}
            {events ? <Route path="/events/:id" element={<EventDetail />} /> : null}
            {events ? <Route path="/events/series/:id" element={<SeriesDetail />} /> : null}
            {food ? <Route path="/food" element={<MiniFood />} /> : null}
            {food ? <Route path="/food/:id" element={<FoodSessionPage />} /> : null}
            {booking ? <Route path="/bookings" element={<div className="stack"><FindAndBook /><MyBookings /></div>} /> : null}
            {finance ? <Route path="/finance" element={<Finance />} /> : null}
            {finance ? <Route path="/finance/:id" element={<FinanceRequestPage />} /> : null}
            {booking ? <Route path="/resources" element={<Navigate to="/bookings" replace />} /> : null}
            <Route path="/assistant" element={<Navigate to="/ai" replace />} />
            <Route path="/activity" element={<Activity />} />
            <Route path="/ai" element={<Assistant />} />
            <Route path="*" element={<div className="notice">{t("mini.webOnly")} <Link to={home}>{t("common.back")}</Link></div>} />
          </Routes>
        </ErrorBoundary>
      </main>
      <nav className="mini-nav" data-tabs={tabs.length} aria-label={t("mini.sections")}>
        {tabs.map((x) => (
          <button key={x.to} type="button" aria-current={pathname === x.to || pathname.startsWith(x.to + "/") ? "page" : undefined}
            onClick={() => void navigate(x.to)}>
            <MiniIcon name={x.icon} />
            <span>{x.label}</span>
          </button>
        ))}
      </nav>
    </div>
  );
}

function MiniEvents() {
  const { t } = useI18n();
  const q = useQuery({
    queryKey: ["events", "mini"],
    queryFn: async () => {
      const [active, scheduled] = await Promise.all([
        get<Page<EventT>>("events", { status: "ACTIVE", limit: 30 }),
        get<Page<EventT>>("events", { status: "SCHEDULED", from: new Date().toISOString(), limit: 30 }),
      ]);
      const byId = new Map([...active.items, ...scheduled.items].map((e) => [e.id, e]));
      return [...byId.values()].sort((a, b) => a.starts_at.localeCompare(b.starts_at));
    },
  });
  return (
    <Card className="mini-list-card" title={t("mini.upcomingEvents")} actions={q.data ? <span className="mini-count">{q.data.length}</span> : undefined}>
      <Query q={q} empty={(d) => d.length === 0}>
        {(rows) => (
          <ul className="mini-list">
            {rows.map((e) => (
              <li key={e.id}>
                <Link to={`/events/${e.id}`} className="mini-list-link">
                  <span className="mini-list-symbol"><MiniIcon name="events" /></span>
                  <span className="mini-list-copy">
                    <strong>{e.title}</strong>
                    <span className="mini-list-date"><TimeRange start={e.starts_at} end={e.ends_at} /></span>
                    {e.location_text ? <span className="mini-list-meta">{e.location_text}</span> : null}
                    <Badge value={e.status} />
                  </span>
                  <MiniIcon name="next" />
                </Link>
              </li>
            ))}
          </ul>
        )}
      </Query>
    </Card>
  );
}

function MiniFood() {
  const { t } = useI18n();
  const q = useQuery({ queryKey: ["food", "sessions", "OPEN"], queryFn: () => get<FoodSession[]>("food/sessions", { status: "OPEN" }) });
  return (
    <Card className="mini-list-card" title={t("mini.openFood")} actions={q.data ? <span className="mini-count">{q.data.length}</span> : undefined}>
      <Query q={q} empty={(d) => d.length === 0}>
        {(rows) => (
          <ul className="mini-list">
            {rows.map((f) => (
              <li key={f.id}>
                <Link to={`/food/${f.id}`} className="mini-list-link">
                  <span className="mini-list-symbol"><MiniIcon name="food" /></span>
                  <span className="mini-list-copy">
                    <strong>{f.title}</strong>
                    <span className="mini-list-date">{t("food.deadline")}: <DateTime iso={f.deadline_at} /></span>
                    <Badge value={f.status} />
                  </span>
                  <MiniIcon name="next" />
                </Link>
              </li>
            ))}
          </ul>
        )}
      </Query>
    </Card>
  );
}
